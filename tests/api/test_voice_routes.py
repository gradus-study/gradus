# Modified by the Gradus project, 2026.
"""Voice router tests — /tts and /stt request/response contracts."""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from types import SimpleNamespace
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
from deeptutor.services.voice import VoiceProviderError, failures
from deeptutor.services.voice.audio import FFMPEG_MISSING
from deeptutor.services.voice.base import VoiceProviderHTTPError, VoiceProviderTimeout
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


def test_tts_returns_audio_bytes(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_synth(text: str, *, voice=None, response_format=None, **_: Any):
        captured["text"] = text
        captured["voice"] = voice
        captured["format"] = response_format
        return b"audio-bytes", "audio/mpeg"

    monkeypatch.setattr(voice_router, "synthesize_speech", fake_synth)
    resp = client.post("/api/voice/tts", json={"text": "hello", "voice": "nova"})
    assert resp.status_code == 200
    assert resp.content == b"audio-bytes"
    assert resp.headers["content-type"] == "audio/mpeg"
    assert captured == {"text": "hello", "voice": "nova", "format": None}


def test_tts_wraps_pcm_bytes_as_browser_playable_wav(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcm = b"\x00\x00\x01\x00" * 12

    async def fake_synth(text: str, *, voice=None, response_format=None, **_: Any):
        return pcm, "audio/pcm;rate=24000;channels=1"

    monkeypatch.setattr(voice_router, "synthesize_speech", fake_synth)
    resp = client.post("/api/voice/tts", json={"text": "hello"})

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/wav"
    assert resp.content.startswith(b"RIFF")
    with wave.open(io.BytesIO(resp.content), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.readframes(wav.getnframes()) == pcm


def test_tts_rejects_empty_text(client: TestClient) -> None:
    resp = client.post("/api/voice/tts", json={"text": ""})
    assert resp.status_code == 422  # pydantic min_length


def test_tts_provider_error_is_502(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*_: Any, **__: Any):
        raise VoiceProviderError("upstream down")

    monkeypatch.setattr(voice_router, "synthesize_speech", boom)
    resp = client.post("/api/voice/tts", json={"text": "hi"})
    assert resp.status_code == 502
    assert resp.json()["detail"] == failures.TTS_FAILED


def test_tts_missing_config_is_400(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_config(*_: Any, **__: Any):
        raise ValueError("No active TTS model is configured.")

    monkeypatch.setattr(voice_router, "synthesize_speech", no_config)
    resp = client.post("/api/voice/tts", json={"text": "hi"})
    assert resp.status_code == 400


def test_tts_timeout_is_504_with_an_actionable_setting(client, monkeypatch) -> None:
    async def timeout(*args, **kwargs):
        raise VoiceProviderTimeout()

    monkeypatch.setattr(voice_router, "synthesize_speech", timeout)
    resp = client.post("/api/voice/tts", json={"text": "hello"})
    assert resp.status_code == 504
    assert "Request timeout (seconds)" in resp.json()["detail"]


def test_stt_returns_text(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_transcribe(
        audio: bytes, *, filename: str, content_type: str, language=None, **kwargs
    ):
        captured["bytes"] = len(audio)
        captured["filename"] = filename
        captured["content_type"] = content_type
        return "hello world"

    monkeypatch.setattr(voice_router, "transcribe_audio", fake_transcribe)
    resp = client.post(
        "/api/voice/stt",
        files={"file": ("clip.webm", b"audiobytes", "audio/webm")},
    )
    assert resp.status_code == 200
    assert resp.json() == {"text": "hello world"}
    assert captured["filename"] == "clip.webm"
    assert captured["bytes"] == 10
    assert captured["content_type"] == "audio/webm"


def test_stt_forwards_the_browser_reported_mime_verbatim(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route reports what the client sent; the adapter owns wire shaping.

    Stripping the codec parameter happens once, at the boundary that puts the
    value on the wire (``OpenAICompatSTTAdapter._post_multipart``), so the route
    must not normalize it a second time.
    """
    captured: dict[str, Any] = {}

    async def fake_transcribe(
        audio: bytes, *, filename: str, content_type: str, language=None, **kwargs
    ):
        captured["content_type"] = content_type
        return "hello"

    monkeypatch.setattr(voice_router, "transcribe_audio", fake_transcribe)
    resp = client.post(
        "/api/voice/stt",
        files={"file": ("recording.webm", b"audiobytes", "audio/webm;codecs=opus")},
    )
    assert resp.status_code == 200
    assert captured["content_type"] == "audio/webm;codecs=opus"


def test_stt_rejects_empty_upload(client: TestClient) -> None:
    resp = client.post(
        "/api/voice/stt",
        files={"file": ("empty.webm", b"", "audio/webm")},
    )
    assert resp.status_code == 400


def test_tts_records_one_character_usage_after_success(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[tuple[str, str, int, str]] = []

    async def synth(*args: Any, **kwargs: Any):
        return b"audio-bytes", "audio/mpeg"

    monkeypatch.setattr(
        voice_service, "get_tts_adapter", lambda _: SimpleNamespace(synthesize=synth)
    )
    monkeypatch.setattr(
        provider_runtime,
        "resolve_tts_runtime_config",
        lambda **kwargs: TTSConfig(provider_name="edge", model="edge-tts", max_input_chars=5),
    )
    monkeypatch.setattr(voice_usage, "record_voice_usage", lambda *args: recorded.append(args))

    response = client.post("/api/voice/tts", json={"text": "**hello** world"})

    assert response.status_code == 200
    assert recorded == [("edge", "edge-tts", 5, "char")]


def test_tts_provider_failure_does_not_record_usage(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[tuple[Any, ...]] = []

    async def fail(*args: Any, **kwargs: Any):
        raise VoiceProviderError("provider unavailable")

    monkeypatch.setattr(voice_router, "synthesize_speech", fail)
    monkeypatch.setattr(voice_usage, "record_voice_usage", lambda *args: recorded.append(args))

    response = client.post("/api/voice/tts", json={"text": "hello"})

    assert response.status_code == 502
    assert recorded == []


def test_stt_records_wav_duration_after_success(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[tuple[Any, ...]] = []
    audio_buffer = io.BytesIO()
    with wave.open(audio_buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 8000)

    async def transcribe(*args: Any, **kwargs: Any) -> str:
        return "recognized words"

    monkeypatch.setattr(
        voice_service, "get_stt_adapter", lambda _: SimpleNamespace(transcribe=transcribe)
    )
    monkeypatch.setattr(
        provider_runtime,
        "resolve_stt_runtime_config",
        lambda **kwargs: STTConfig(provider_name="openai", model="whisper"),
    )
    monkeypatch.setattr(voice_usage, "record_voice_usage", lambda *args: recorded.append(args))

    response = client.post(
        "/api/voice/stt",
        files={"file": ("clip.wav", audio_buffer.getvalue(), "audio/wav")},
    )

    assert response.status_code == 200
    assert recorded == [("openai", "whisper", 0.5, "second")]


def test_stt_provider_failure_does_not_record_usage(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[tuple[Any, ...]] = []

    async def fail(*args: Any, **kwargs: Any) -> str:
        raise VoiceProviderError("provider unavailable")

    monkeypatch.setattr(voice_router, "transcribe_audio", fail)
    monkeypatch.setattr(voice_usage, "record_voice_usage", lambda *args: recorded.append(args))

    response = client.post(
        "/api/voice/stt",
        files={"file": ("clip.webm", b"audio-bytes", "audio/webm")},
    )

    assert response.status_code == 502
    assert recorded == []


def test_usage_recording_failure_does_not_change_tts_response(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def synth(*args: Any, **kwargs: Any):
        return b"audio-bytes", "audio/mpeg"

    def fail_recording(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("accounting backend unavailable")

    monkeypatch.setattr(
        voice_service, "get_tts_adapter", lambda _: SimpleNamespace(synthesize=synth)
    )
    monkeypatch.setattr(
        provider_runtime,
        "resolve_tts_runtime_config",
        lambda **kwargs: TTSConfig(provider_name="edge", model="edge-tts"),
    )
    monkeypatch.setattr(voice_usage, "current_principal", lambda: object())
    monkeypatch.setattr(voice_usage, "record_usage", fail_recording)

    response = client.post("/api/voice/tts", json={"text": "private request text"})

    assert response.status_code == 200
    assert "private request text" not in caplog.text


INTERNAL = "http://10.0.0.7:8080/v1/audio"
KEY = "plain secret value"


def _wrapped(message: str, cause: Exception) -> VoiceProviderError:
    error = VoiceProviderError(message)
    error.__cause__ = cause
    return error


_BODY = f"upstream {INTERNAL} rejected {KEY} sk-live-abc123 Authorization: Bearer tok-9f8e7d"
_FAILURES = {
    "settings": (ValueError(_BODY), 400, failures.NOT_CONFIGURED, failures.NOT_CONFIGURED),
    "unknown": (VoiceProviderError(_BODY), 502, failures.TTS_FAILED, failures.STT_FAILED),
    "auth": (VoiceProviderHTTPError(_BODY, status_code=401, body=_BODY), 502,
             *["Speech authentication failed. Check the API key and its region."] * 2),
    "wrapped-status": (_wrapped(_BODY, VoiceProviderHTTPError(_BODY, status_code=503)), 502,
                       *["The speech provider is temporarily unavailable. Try again later."] * 2),
    "connection": (_wrapped(_BODY, httpx.ConnectError(_BODY)), 502,
                   failures.CANNOT_CONNECT, failures.CANNOT_CONNECT),
    "bad-address": (httpx.InvalidURL(_BODY), 502, failures.TTS_FAILED, failures.STT_FAILED),
    "timeout": (_wrapped(_BODY, httpx.ReadTimeout(_BODY)), None,
                str(VoiceProviderTimeout()), failures.STT_TIMED_OUT),
}  # fmt: skip


def _assert_translated(text: str) -> None:
    locales = Path(__file__).resolve().parents[2] / "web" / "locales"
    for language in ("en", "zh", "ja"):
        catalog = json.loads((locales / language / "app.json").read_text(encoding="utf-8"))
        assert catalog.get(text), (language, text)


@pytest.mark.parametrize("endpoint", ["tts", "stt"])
@pytest.mark.parametrize("case", _FAILURES)
def test_failures_answer_with_fixed_text_and_log_the_cause_without_keys(
    client, monkeypatch, caplog, endpoint, case
) -> None:
    error, status, tts_text, stt_text = _FAILURES[case]

    async def fail(*args: Any, **kwargs: Any):
        raise error

    adapter = SimpleNamespace(synthesize=fail, transcribe=fail)
    monkeypatch.setattr(voice_service, f"get_{endpoint}_adapter", lambda _: adapter)
    config = {"tts": TTSConfig, "stt": STTConfig}[endpoint](
        model="m", api_key=KEY, base_url=INTERNAL + "?token=tok-9f8e7d"
    )
    monkeypatch.setattr(
        provider_runtime, f"resolve_{endpoint}_runtime_config", lambda **kwargs: config
    )
    if endpoint == "tts":
        response = client.post("/api/voice/tts", json={"text": "hello"})
    else:
        clip = {"file": ("clip.webm", b"audio", "audio/webm")}
        response = client.post("/api/voice/stt", files=clip)

    expected = tts_text if endpoint == "tts" else stt_text
    assert response.json() == {"detail": expected}
    assert response.status_code == (status or (504 if endpoint == "tts" else 502))
    _assert_translated(expected)
    assert INTERNAL in caplog.text and type(error).__name__ in caplog.text
    for secret in (KEY, "sk-live-abc123", "tok-9f8e7d"):
        assert secret not in caplog.text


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
