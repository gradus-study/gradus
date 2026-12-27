# Modified by the Gradus project, 2026.
"""Voice router tests — /tts and /stt request/response contracts."""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from typing import Any
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from deeptutor.api import voice_usage
from deeptutor.api.routers import voice as voice_router
from deeptutor.services import voice as voice_service
from deeptutor.services.config import provider_runtime
from deeptutor.services.config.model_catalog import get_model_catalog_service
from deeptutor.services.voice import failures
from deeptutor.services.voice.audio import FFMPEG_MISSING
from deeptutor.services.voice.base import VoiceProviderTimeout
from deeptutor.services.voice.config import STTConfig, TTSConfig


def test_voice_endpoints_are_mounted_by_the_application() -> None:
    from deeptutor.api.main import app
    from tests.api.route_introspection import iter_effective_route_paths

    paths = set(iter_effective_route_paths(app))
    assert "/api/voice/tts" in paths
    assert "/api/voice/stt" in paths


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(voice_router.router, prefix="/api/voice")
    return TestClient(app)


@pytest.fixture
def speech(monkeypatch: pytest.MonkeyPatch, explicit_account):
    catalog = {
        "services": {
            kind: {
                "active_profile_id": kind,
                "active_model_id": "model",
                "profiles": [
                    {
                        "id": kind,
                        "provider": "openai",
                        "api_key": "synthetic-speech-key",
                        "base_url": "https://speech.example/v1",
                        "models": [
                            {
                                "id": "model",
                                "model": model,
                                "voice": "alloy",
                            }
                        ],
                    }
                ],
            }
            for kind, model in (("tts", "tts-1"), ("stt", "whisper-1"))
        }
    }
    get_model_catalog_service().save(catalog)
    requests = []

    async def respond(request):
        if request.url.path.endswith("/transcriptions"):
            return httpx.Response(200, json={"text": "hello world"})
        return httpx.Response(
            200, content=b"synthetic-audio", headers={"content-type": "audio/mpeg"}
        )

    transport = httpx.MockTransport(respond)

    async def send(_self, request):
        requests.append(request)
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    app = FastAPI()
    app.include_router(voice_router.router, prefix="/voice")
    with TestClient(app) as speech_client:
        yield speech_client, requests, transport


def test_tts_returns_audio_bytes(speech) -> None:
    client, requests, _ = speech
    resp = client.post("/voice/tts", json={"text": "hello", "voice": "nova"})
    assert resp.status_code == 200
    assert resp.content == b"synthetic-audio"
    assert resp.headers["content-type"] == "audio/mpeg"
    assert resp.headers["cache-control"] == "no-store"
    [request] = requests
    assert str(request.url) == "https://speech.example/v1/audio/speech"
    assert json.loads(request.content) == {
        "model": "tts-1",
        "input": "hello",
        "voice": "nova",
        "response_format": "mp3",
    }


def test_tts_wraps_pcm_bytes_as_browser_playable_wav(speech) -> None:
    client, _, transport = speech
    pcm = b"\x00\x00\x01\x00" * 12
    transport.handler = lambda request: httpx.Response(
        200, content=pcm, headers={"content-type": "audio/pcm;rate=16000;channels=1"}
    )
    resp = client.post("/voice/tts", json={"text": "hello"})

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/wav"
    assert resp.content.startswith(b"RIFF")
    with wave.open(io.BytesIO(resp.content), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.readframes(wav.getnframes()) == pcm


def test_tts_rejects_empty_text(client: TestClient) -> None:
    resp = client.post("/api/voice/tts", json={"text": ""})
    assert resp.status_code == 422  # pydantic min_length


def test_tts_missing_config_is_400(speech) -> None:
    client, _, _ = speech
    get_model_catalog_service().save({"services": {}})
    resp = client.post("/voice/tts", json={"text": "hi"})
    assert resp.status_code == 400


def test_stt_returns_text(speech) -> None:
    client, requests, _ = speech
    resp = client.post("/voice/stt", files={"file": ("clip.webm", b"audiobytes", "audio/webm")})
    assert resp.status_code == 200
    assert resp.json() == {"text": "hello world"}
    [request] = requests
    assert str(request.url) == "https://speech.example/v1/audio/transcriptions"
    assert b"clip.webm" in request.content
    assert b"audiobytes" in request.content
    assert b"audio/webm" in request.content


def test_stt_sends_the_audio_type_without_its_codec(speech) -> None:
    """Browsers report ``audio/webm;codecs=opus``, which this provider refuses."""
    client, requests, _ = speech
    resp = client.post(
        "/voice/stt",
        files={"file": ("recording.webm", b"audiobytes", "audio/webm;codecs=opus")},
    )
    assert resp.status_code == 200
    [request] = requests
    assert b"Content-Type: audio/webm\r\n" in request.content


def test_stt_rejects_empty_upload(client: TestClient) -> None:
    resp = client.post(
        "/api/voice/stt",
        files={"file": ("empty.webm", b"", "audio/webm")},
    )
    assert resp.status_code == 400


def test_tts_records_capped_character_usage_in_the_account_audit(
    speech, make_user, mu_isolated_root
) -> None:
    from deeptutor.access.account import account_context

    client, requests, _ = speech
    student = make_user("voice-student", role="user")
    with account_context(student.id):
        response = client.post("/voice/tts", json={"text": "**hello** " + "a" * 5000})

    assert response.status_code == 200
    # The formatting is gone, and the model takes at most 4096 characters.
    assert json.loads(requests[0].content)["input"] == "hello " + "a" * 4090
    audit = (mu_isolated_root / "data" / "system" / "audit" / "usage.jsonl").read_text()
    record = json.loads(audit)
    assert record["resource_id"] == "openai/tts-1"
    assert record["extra"] == {"quantity": 4096, "unit": "char"}


def test_tts_provider_failure_does_not_record_usage(speech, make_user, mu_isolated_root) -> None:
    from deeptutor.access.account import account_context

    client, _, transport = speech
    transport.handler = lambda request: httpx.Response(503, json={"error": "synthetic failure"})
    student = make_user("voice-student", role="user")
    with account_context(student.id):
        response = client.post("/voice/tts", json={"text": "hello"})
    assert response.status_code == 502
    audit = mu_isolated_root / "data" / "system" / "audit" / "usage.jsonl"
    assert not audit.exists()


def test_stt_records_wav_duration_after_success(speech, make_user, mu_isolated_root) -> None:
    from deeptutor.access.account import account_context

    client, _, _ = speech
    audio_buffer = io.BytesIO()
    with wave.open(audio_buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 8000)

    student = make_user("voice-student", role="user")
    with account_context(student.id):
        response = client.post(
            "/voice/stt",
            files={"file": ("clip.wav", audio_buffer.getvalue(), "audio/wav")},
        )

    assert response.status_code == 200
    assert response.json() == {"text": "hello world"}
    audit = (mu_isolated_root / "data" / "system" / "audit" / "usage.jsonl").read_text()
    record = json.loads(audit)
    assert record["resource_id"] == "openai/whisper-1"
    assert record["extra"] == {"quantity": 0.5, "unit": "second"}


def test_stt_provider_failure_does_not_record_usage(speech, make_user, mu_isolated_root) -> None:
    from deeptutor.access.account import account_context

    client, _, transport = speech
    transport.handler = lambda request: httpx.Response(503, json={"error": "synthetic failure"})
    student = make_user("voice-student", role="user")
    with account_context(student.id):
        response = client.post(
            "/voice/stt", files={"file": ("clip.webm", b"audio-bytes", "audio/webm")}
        )
    assert response.status_code == 502
    audit = mu_isolated_root / "data" / "system" / "audit" / "usage.jsonl"
    assert not audit.exists()


def test_usage_recording_failure_does_not_change_tts_response(
    speech, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail_recording(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("accounting backend unavailable")

    client, _, _ = speech
    monkeypatch.setattr(voice_usage, "record_usage", fail_recording)

    response = client.post("/voice/tts", json={"text": "private request text"})

    assert response.status_code == 200
    assert response.content == b"synthetic-audio"
    assert "private request text" not in caplog.text


INTERNAL = "https://speech.example/v1"
KEY = "synthetic-speech-key"


_BODY = f"upstream {INTERNAL} rejected {KEY} sk-live-abc123 Authorization: Bearer tok-9f8e7d"
# Status, what a person reads for speech and for transcription, the cause in the log.
_FAILURES = {
    "settings": (400, failures.NOT_CONFIGURED, failures.NOT_CONFIGURED, "ValueError"),
    "no-result": (502, failures.TTS_FAILED, failures.STT_FAILED, "VoiceProviderError"),
    "auth": (502, *["Speech authentication failed. Check the API key and its region."] * 2,
             "VoiceProviderHTTPError HTTP 401"),
    "unavailable": (502, *["The speech provider is temporarily unavailable. Try again later."] * 2,
                    "VoiceProviderHTTPError HTTP 503"),
    "connection": (502, failures.CANNOT_CONNECT, failures.CANNOT_CONNECT, "ConnectError"),
    "bad-address": (502, failures.TTS_FAILED, failures.STT_FAILED, "InvalidURL"),
    "timeout": (None, str(VoiceProviderTimeout()), failures.STT_TIMED_OUT, "ReadTimeout"),
}  # fmt: skip


def _assert_translated(text: str) -> None:
    locales = Path(__file__).resolve().parents[2] / "web" / "locales"
    for language in ("en", "zh", "ja"):
        catalog = json.loads((locales / language / "app.json").read_text(encoding="utf-8"))
        assert catalog.get(text), (language, text)


@pytest.mark.parametrize("endpoint", ["tts", "stt"])
@pytest.mark.parametrize("case", _FAILURES)
def test_failures_answer_with_fixed_text_and_log_the_cause_without_keys(
    speech, caplog, endpoint, case
) -> None:
    client, _, transport = speech
    status, tts_text, stt_text, cause = _FAILURES[case]
    replies = {
        "no-result": httpx.Response(200, json={"note": _BODY} if endpoint == "stt" else None),
        "auth": httpx.Response(401, text=_BODY),
        "unavailable": httpx.Response(503, text=_BODY),
    }
    errors = {"connection": httpx.ConnectError, "timeout": httpx.ReadTimeout}
    addresses = {
        "connection": INTERNAL + "?token=tok-9f8e7d",
        "bad-address": "https://speech.example:port/v1",
    }

    def answer(request):
        if case in errors:
            raise errors[case](_BODY, request=request)
        return replies[case]

    transport.handler = answer
    catalog = get_model_catalog_service().load()
    if case == "settings":
        catalog["services"] = {}
    elif case in addresses:
        catalog["services"][endpoint]["profiles"][0]["base_url"] = addresses[case]
    get_model_catalog_service().save(catalog)
    if endpoint == "tts":
        response = client.post("/voice/tts", json={"text": "hello"})
    else:
        clip = {"file": ("clip.webm", b"audio", "audio/webm")}
        response = client.post("/voice/stt", files=clip)

    expected = tts_text if endpoint == "tts" else stt_text
    assert response.json() == {"detail": expected}
    assert response.status_code == (status or (504 if endpoint == "tts" else 502))
    _assert_translated(expected)
    [logged] = [r.getMessage() for r in caplog.records if r.name == failures.logger.name]
    assert cause in logged
    assert "speech.example" in logged or case == "settings"
    for secret in (KEY, "sk-live-abc123", "tok-9f8e7d"):
        assert secret not in caplog.text


def test_a_status_wrapped_by_the_adapter_still_names_the_cause(speech) -> None:
    """OpenRouter is asked twice; its second refusal carries the status only as a cause."""
    client, requests, transport = speech
    transport.handler = lambda request: httpx.Response(503, text=_BODY)
    catalog = get_model_catalog_service().load()
    catalog["services"]["tts"]["profiles"][0]["binding"] = "openrouter"
    get_model_catalog_service().save(catalog)

    response = client.post("/voice/tts", json={"text": "hello"})

    assert [request.url.path for request in requests] == [
        "/v1/audio/speech",
        "/v1/chat/completions",
    ]
    assert response.status_code == 502
    assert response.json() == {
        "detail": "The speech provider is temporarily unavailable. Try again later."
    }


def test_text_without_words_says_so(client, monkeypatch) -> None:
    monkeypatch.setattr(
        provider_runtime, "resolve_tts_runtime_config", lambda **kwargs: TTSConfig(model="m")
    )
    response = client.post("/api/voice/tts", json={"text": "```x```"})
    assert response.status_code == 502
    assert response.json()["detail"] == failures.NOTHING_TO_SPEAK


def _speak(client, monkeypatch, adapter: str, reply=None, **config):
    """Read text aloud through a real adapter whose provider answers ``reply``."""
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda _: reply))
    )
    settings = {
        "adapter": adapter, "provider_name": adapter, "model": "m", "api_key": KEY,
        "base_url": INTERNAL, "voice": "v", "response_format": "mp3",
    } | config  # fmt: skip
    monkeypatch.setattr(
        provider_runtime, "resolve_tts_runtime_config", lambda **kwargs: TTSConfig(**settings)
    )
    return client.post("/api/voice/tts", json={"text": "my private sentence"})


_REJECTED = "Speech parameters were rejected. Check the model, voice, language and audio format."
_ECHO = f"my private sentence {KEY}"


@pytest.mark.parametrize(
    ("adapter", "reply", "logged", "detail"),
    [
        ("minimax", httpx.Response(400, text=_ECHO), "HTTP 400", _REJECTED),
        ("volcengine", httpx.Response(400, text=_ECHO), "HTTP 400", _REJECTED),
        (
            "minimax",
            httpx.Response(200, json={"base_resp": {"status_code": 1004, "status_msg": _ECHO}}),
            "code 1004",
            failures.TTS_FAILED,
        ),
        (
            "volcengine",
            httpx.Response(200, text='data: {"code": 45000001, "message": "%s"}' % _ECHO),
            "code 45000001",
            failures.TTS_FAILED,
        ),
    ],
)
def test_log_keeps_the_providers_status_but_not_its_reply(
    client, monkeypatch, caplog, adapter, reply, logged, detail
) -> None:
    response = _speak(client, monkeypatch, adapter, reply)
    assert (response.status_code, response.json()["detail"]) == (502, detail)
    assert logged in caplog.text
    assert "my private sentence" not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize(
    ("status", "config", "detail"),
    [
        (502, {"adapter": "minimax", "voice": ""},
         "Choose a MiniMax voice ID for speech synthesis."),
        (502, {"adapter": "volcengine", "voice": ""},
         "Choose a Volcengine speaker ID for this model version."),
        (502, {"adapter": "gemini", "voice": "", "model": "gemini-tts"},
         "Choose a Google prebuilt voice name such as Kore or Puck for Gemini TTS."),
        (400, {"adapter": "dashscope", "model": "qwen-tts-realtime"},
         "Realtime speech models are not supported here. Select a non-realtime TTS model."),
    ],
)  # fmt: skip
def test_the_applications_own_hint_reaches_the_person(
    client, monkeypatch, caplog, status, config, detail
) -> None:
    response = _speak(client, monkeypatch, **config)
    assert (response.status_code, response.json()["detail"]) == (status, detail)
    assert detail in caplog.text


def test_every_authored_hint_is_translated() -> None:
    folder = Path(voice_service.__file__).parent
    hints = [FFMPEG_MISSING, "Edge speech is not installed on this server. Ask an administrator."]
    for source in folder.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in {
                "VoiceSetupError",
                "VoiceSettingsError",
            }:
                hints.append(ast.literal_eval(node.args[0]))
    assert len(hints) > 20
    for hint in hints:
        _assert_translated(hint)
