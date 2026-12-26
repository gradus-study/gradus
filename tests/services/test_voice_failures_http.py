# MIT-licensed project file (not derived from DeepTutor sources).
"""Speech failures and prepared text through the real router and HTTP adapter."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from deeptutor.api.routers.voice import router
from deeptutor.services.config.model_catalog import get_model_catalog_service


@pytest.fixture
def speech(monkeypatch, explicit_account):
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
                        "models": [{"id": "model", "model": model, "voice": "alloy"}],
                    }
                ],
            }
            for kind, model in (("tts", "tts-1"), ("stt", "whisper-1"))
        }
    }
    get_model_catalog_service().save(catalog)
    requests = []

    async def respond(request):
        return httpx.Response(
            200, content=b"synthetic-audio", headers={"content-type": "audio/mpeg"}
        )

    transport = httpx.MockTransport(respond)

    async def send(_self, request):
        requests.append(request)
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    app = FastAPI()
    app.include_router(router, prefix="/voice")
    with TestClient(app) as client:
        yield client, requests, transport


@pytest.mark.parametrize(
    "kind,upstream,status,message",
    [
        ("tts", 401, 502, "Speech authentication failed. Check the API key and its region."),
        (
            "tts",
            429,
            502,
            "Speech quota or rate limit was reached. Check your balance and quota, or retry later.",
        ),
        ("tts", 503, 502, "The speech provider is temporarily unavailable. Try again later."),
        (
            "tts",
            "empty",
            502,
            "Speech playback failed. Check the speech model settings and provider connection.",
        ),
        (
            "tts",
            "timeout",
            504,
            "Speech synthesis timed out. Increase Request timeout (seconds) in the speech "
            "model settings or try shorter text.",
        ),
        ("stt", 401, 502, "Speech authentication failed. Check the API key and its region."),
        ("stt", 503, 502, "The speech provider is temporarily unavailable. Try again later."),
        (
            "stt",
            "timeout",
            502,
            "Transcription timed out. Try a shorter recording or try again later.",
        ),
    ],
)
def test_provider_failure_reaches_student_without_upstream_body(
    speech, caplog, kind, upstream, status, message
):
    client, _, transport = speech
    private_body = "synthetic-speech-key private recording transcript"

    def respond(request):
        if upstream == "timeout":
            raise httpx.ReadTimeout(private_body, request=request)
        if upstream == "empty":
            return httpx.Response(200, content=b"")
        return httpx.Response(upstream, json={"error": private_body})

    transport.handler = respond
    if kind == "tts":
        response = client.post("/voice/tts", json={"text": "Read this sentence."})
    else:
        response = client.post(
            "/voice/stt", files={"file": ("clip.wav", b"synthetic-recording", "audio/wav")}
        )
    assert response.status_code == status
    assert response.json() == {"detail": message}
    assert private_body not in response.text
    assert "synthetic-speech-key" not in caplog.text


def test_math_code_links_and_tables_are_prepared_before_the_provider(speech):
    client, requests, _ = speech
    response = client.post(
        "/voice/tts",
        json={
            "text": "# Result\n"
            r"$\frac{1}{2} + x^2$"
            "\nRead [the notes](https://notes.example/private) and `file_name`."
            "\n```python\nsecret_code()\n```\n"
            "| Hidden | Value |\n| --- | --- |\n| cell | 17 |\n"
            "Continue."
        },
    )
    assert response.status_code == 200
    assert response.content == b"synthetic-audio"
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.headers["cache-control"] == "no-store"
    [request] = requests
    assert str(request.url) == "https://speech.example/v1/audio/speech"
    assert (
        json.loads(request.content)["input"].split()
        == ("Result 1 over 2 + x squared Read the notes and file_name. Continue.").split()
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("A" * 4096, "A" * 4096),
        ("A" * 4097, "A" * 4096),
        ("A" * 4080 + ". " + "B" * 30, "A" * 4080 + "."),
    ],
    ids=["at-limit", "no-word-boundary", "last-sentence"],
)
def test_long_speech_is_capped_before_sending_one_request(speech, text, expected):
    client, requests, _ = speech
    response = client.post("/voice/tts", json={"text": text})
    assert response.status_code == 200
    assert response.content == b"synthetic-audio"
    [request] = requests
    assert json.loads(request.content)["input"] == expected
