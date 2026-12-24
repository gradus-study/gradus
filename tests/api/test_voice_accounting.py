"""Voice UI successes reach the shared billing entry exactly once."""

import io
from types import SimpleNamespace
from unittest.mock import Mock
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import Principal
from deeptutor.access.entry import Resource, ResourceType
from deeptutor.api import voice_usage
from deeptutor.api.routers import settings, voice
from deeptutor.services import voice as voice_service
from deeptutor.services.config import provider_runtime
from deeptutor.services.voice import audio, preview
from deeptutor.services.voice.base import VoiceProviderError
from deeptutor.services.voice.config import STTConfig, TTSConfig
from tests.api.test_voice_preview import fixture_catalog


@pytest.mark.parametrize("endpoint", ["tts", "stt", "preview"])
@pytest.mark.parametrize("outcome", ["success", "provider_failure", "accounting_failure"])
def test_voice_accounting(endpoint, outcome, monkeypatch, caplog):
    principal = Principal("caller-id", "Caller")
    recorder = Mock()
    if outcome == "accounting_failure":
        # Neither the exception text nor its traceback may leak user content.
        recorder.side_effect = RuntimeError("private speech text and private audio")
    monkeypatch.setattr(voice_usage, "current_principal", lambda: principal)
    monkeypatch.setattr(voice_usage, "record_usage", recorder)
    monkeypatch.setattr(settings, "_require_settings_admin", lambda: None)
    monkeypatch.setattr(
        settings,
        "get_model_catalog_service",
        lambda: SimpleNamespace(load=fixture_catalog, resolve_connections=lambda catalog: catalog),
    )
    monkeypatch.setattr(
        provider_runtime,
        "resolve_tts_runtime_config",
        lambda *args, **kwargs: TTSConfig(model="speech", provider_name="provider"),
    )
    monkeypatch.setattr(
        provider_runtime,
        "resolve_stt_runtime_config",
        lambda *args, **kwargs: STTConfig(model="speech", provider_name="provider"),
    )

    async def synthesize(*args, **kwargs):
        if outcome == "provider_failure":
            raise VoiceProviderError("private speech text and private audio")
        return b"spoken-audio", "audio/mpeg"

    async def transcribe(*args, **kwargs):
        if outcome == "provider_failure":
            raise VoiceProviderError("private speech text and private audio")
        return "recognized text"

    adapter = SimpleNamespace(synthesize=synthesize)
    monkeypatch.setattr(voice_service, "get_tts_adapter", lambda _: adapter)
    monkeypatch.setattr(preview, "get_tts_adapter", lambda _: adapter)
    monkeypatch.setattr(
        voice_service, "get_stt_adapter", lambda _: SimpleNamespace(transcribe=transcribe)
    )

    app = FastAPI()
    app.include_router(voice.router, prefix="/voice")
    app.include_router(settings.router, prefix="/settings")
    with TestClient(app) as client:
        if endpoint == "tts":
            response = client.post("/voice/tts", json={"text": "**hello**"})
            quantity, unit = 5, "char"
        elif endpoint == "preview":
            response = client.post(
                "/settings/voice/preview",
                json={
                    "catalog": fixture_catalog(),
                    "profile_id": "p",
                    "model_id": "new",
                    "text": " hello ",
                },
            )
            quantity, unit = 5, "char"
        else:
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(b"\x00\x00" * 8000)
            response = client.post(
                "/voice/stt", files={"file": ("clip.wav", buffer.getvalue(), "audio/wav")}
            )
            quantity, unit = 0.5, "second"

    if outcome == "provider_failure":
        assert response.status_code == 502
        recorder.assert_not_called()
    else:
        assert response.status_code == 200
        recorder.assert_called_once_with(
            principal,
            Resource(ResourceType.model, "provider/speech"),
            quantity,
            unit,
        )
        if endpoint == "stt":
            assert response.json() == {"text": "recognized text"}
        else:
            assert response.content == b"spoken-audio"
    assert "private speech text" not in caplog.text
    assert "private audio" not in caplog.text


@pytest.mark.asyncio
async def test_unknown_audio_duration_falls_back_to_bytes(monkeypatch):
    async def unavailable(*args, **kwargs):
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", unavailable)
    assert await audio.audio_usage(b"unknown audio") == (13, "byte")


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [b"1.25", b"N/A", b"nan", b"inf", b"-1"])
async def test_compressed_audio_duration_is_finite_and_nonnegative(monkeypatch, duration):
    async def communicate():
        return duration, None

    async def probe(*args, **kwargs):
        return SimpleNamespace(returncode=0, communicate=communicate)

    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", probe)
    expected = (1.25, "second") if duration == b"1.25" else (13, "byte")
    assert await audio.audio_usage(b"unknown audio") == expected


@pytest.mark.asyncio
async def test_zero_rate_wav_does_not_fail_and_falls_back(monkeypatch):
    import struct

    header = (b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 0, 0, 2, 16)
              + b"data" + struct.pack("<I", 0))

    async def unavailable(*args, **kwargs):
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", unavailable)
    assert await audio.audio_usage(header) == (len(header), "byte")


@pytest.mark.asyncio
async def test_usage_measurement_error_keeps_the_transcription(monkeypatch):
    import deeptutor.services.voice as voice
    from deeptutor.services.voice import audio as audio_mod

    class Adapter:
        async def transcribe(self, *args, **kwargs):
            return "kept text"

    async def broken(_audio):
        raise ZeroDivisionError

    config = SimpleNamespace(adapter="x", provider_name="p", model="m", language=None)
    monkeypatch.setattr("deeptutor.services.config.provider_runtime.resolve_stt_runtime_config", lambda catalog=None: config)
    monkeypatch.setattr(voice, "get_stt_adapter", lambda _name: Adapter())
    monkeypatch.setattr(audio_mod, "audio_usage", broken)
    calls = []
    assert await voice.transcribe_audio(b"a", catalog={}, on_usage=lambda *a: calls.append(a)) == "kept text"
    assert calls == []
