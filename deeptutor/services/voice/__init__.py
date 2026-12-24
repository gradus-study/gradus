# Modified by the Gradus project, 2026.
"""Voice UI services — text-to-speech and speech-to-text.

Public facade used by the API router and the config test runner. Config is
resolved from the model catalog (``services.tts`` / ``services.stt``) exactly
like embedding/LLM, so voice providers are configured through the same
Settings catalog UI. Voice belongs to the user interface as an accessibility
surface; it changes input/output mode, not learning content.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

import httpx

from deeptutor.services.voice.adapters import get_stt_adapter, get_tts_adapter
from deeptutor.services.voice.base import (
    VoiceProviderError,
    strip_markdown_for_speech,
    synthesize_with_timeout,
)
from deeptutor.services.voice.config import STTConfig, TTSConfig
from deeptutor.services.voice.failures import NOTHING_TO_SPEAK, log_failure

logger = logging.getLogger(__name__)


def _math_speak_from_settings() -> bool:
    """Read the Math Speak UI preference; default on if settings are unavailable."""
    try:
        from deeptutor.services.settings.interface_settings import get_ui_settings

        return bool(get_ui_settings().get("voice_math_speak", True))
    except Exception:
        return True


async def synthesize_speech(
    text: str,
    *,
    catalog: dict[str, Any] | None = None,
    voice: str | None = None,
    response_format: str | None = None,
    strip_markdown: bool = True,
    math_speak: bool | None = None,
    on_usage: Callable[[str, str, int, str], None] | None = None,
) -> tuple[bytes, str]:
    """Synthesize ``text`` using the active TTS catalog selection.

    Returns ``(audio_bytes, content_type)``. ``voice`` / ``response_format``
    override the catalog defaults for this call. ``math_speak`` defaults to
    the Settings › Text-to-Speech preference (on).
    """
    from deeptutor.services.config.provider_runtime import resolve_tts_runtime_config

    config = None
    try:
        config = resolve_tts_runtime_config(catalog=catalog)
        if voice:
            config.voice = voice
        if response_format:
            config.response_format = response_format
        speak_math = _math_speak_from_settings() if math_speak is None else math_speak
        prepared = (
            strip_markdown_for_speech(text, max_chars=config.max_input_chars, math_speak=speak_math)
            if strip_markdown
            else text.strip()
        )
        if not prepared:
            raise VoiceProviderError(
                "Nothing to speak after cleaning the text.", public_message=NOTHING_TO_SPEAK
            )
        adapter = get_tts_adapter(config.adapter)
        result = await synthesize_with_timeout(adapter, prepared, config)
    except (ValueError, VoiceProviderError) as exc:
        log_failure("Speech synthesis", exc, config)
        raise
    except (OSError, httpx.HTTPError, httpx.InvalidURL) as exc:
        log_failure("Speech synthesis", exc, config)
        raise VoiceProviderError("Speech synthesis request error.") from exc
    if on_usage is not None:
        on_usage(config.provider_name, config.model, len(prepared), "char")
    return result


async def transcribe_audio(
    audio: bytes,
    *,
    catalog: dict[str, Any] | None = None,
    filename: str = "audio.webm",
    content_type: str = "application/octet-stream",
    language: str | None = None,
    on_usage: Callable[[str, str, float | int, str], None] | None = None,
) -> str:
    """Transcribe ``audio`` using the active STT catalog selection."""
    from deeptutor.services.config.provider_runtime import resolve_stt_runtime_config

    config = None
    try:
        config = resolve_stt_runtime_config(catalog=catalog)
        if language:
            config.language = language
        adapter = get_stt_adapter(config.adapter)
        text = await adapter.transcribe(audio, config, filename=filename, content_type=content_type)
    except (ValueError, VoiceProviderError) as exc:
        log_failure("Transcription", exc, config)
        raise
    except (OSError, httpx.HTTPError, httpx.InvalidURL) as exc:
        log_failure("Transcription", exc, config)
        raise VoiceProviderError("Transcription request error.") from exc
    if on_usage is not None:
        from deeptutor.services.voice.audio import audio_usage

        try:
            quantity, unit = await audio_usage(audio)
            on_usage(config.provider_name, config.model, quantity, unit)
        except Exception:
            # Measuring or recording usage must never fail a transcription the provider already did.
            logger.warning("Voice usage measurement failed")
    return text


__all__ = [
    "VoiceProviderError",
    "TTSConfig",
    "STTConfig",
    "synthesize_speech",
    "transcribe_audio",
    "strip_markdown_for_speech",
]
