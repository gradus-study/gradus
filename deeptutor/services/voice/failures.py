# MIT-licensed project file (not derived from DeepTutor sources).
"""Tell a person why speech failed, and keep the technical cause in the log.

A provider's error can quote an internal address, a credential or the request.
Callers get one of a few fixed texts, which the frontend translates.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote

import httpx

from deeptutor.services.voice.base import VoiceProviderError, VoiceProviderHTTPError
from deeptutor.services.voice.config import STTConfig, TTSConfig
from deeptutor.services.voice.preview import preview_failure_message

logger = logging.getLogger(__name__)

NOT_CONFIGURED = (
    "Speech is not set up correctly. Ask an administrator to check the speech model settings."
)
NOTHING_TO_SPEAK = "This text has nothing to read aloud."
TTS_FAILED = "Speech playback failed. Check the speech model settings and provider connection."
STT_FAILED = "Transcription failed"
STT_TIMED_OUT = "Transcription timed out. Try a shorter recording or try again later."
CANNOT_CONNECT = (
    "Could not connect to the speech provider. Check the provider URL and network connection."
)

_CREDENTIAL = re.compile(
    r"(?i)(\bbearer\s+|\b[\w-]*(?:key|token|secret|password|authorization|signature|credential)"
    r"[\"']?\s*[:=]\s*[\"']?(?:bearer\s+)?)[^\s\"',;&}]+"
)
_KEY_LIKE = re.compile(r"\b(?:sk|pk|ak|xai|gsk)-[\w*.-]{4,}")
_URL_USER = re.compile(r"(?<=://)[^/\s@]+@")
_MAX_LOG_CHARS = 1000


def failure_message(error: Exception, fallback: str) -> str:
    """The fixed text for a provider failure, chosen by its cause."""
    if getattr(error, "public_message", None):
        return error.public_message
    # Adapters wrap the transport's error, which tells the cause apart better.
    if isinstance(error.__cause__, (VoiceProviderHTTPError, httpx.HTTPError)):
        error = error.__cause__
    if isinstance(error, VoiceProviderError):
        return preview_failure_message(error, fallback)
    if isinstance(error, (TimeoutError, httpx.TimeoutException)) and fallback == STT_FAILED:
        return STT_TIMED_OUT
    return CANNOT_CONNECT if isinstance(error, httpx.HTTPError) else fallback


def _without_secrets(text: str, config: TTSConfig | STTConfig | None) -> str:
    if config is not None:
        # The configured values are known exactly, whatever shape they have.
        for secret in (config.api_key, config.app_id, *config.extra_headers.values()):
            if len(secret) >= 4:
                for spelling in (secret, quote(secret, safe="")):
                    text = text.replace(spelling, "[redacted]")
    text = _CREDENTIAL.sub(r"\1[redacted]", text)
    text = _KEY_LIKE.sub("[redacted]", text)
    return _URL_USER.sub("[redacted]@", text)


def log_failure(action: str, error: Exception, config: TTSConfig | STTConfig | None) -> None:
    """Log the cause and the connection it happened on, without credentials.

    A provider's reply may quote what the person said, so of a provider error
    only the kind, the status and the application's own words are logged. Every
    other error is logged in full.
    """
    parts: list[str] = []
    current: BaseException | None = error
    while current is not None and len(parts) < 5:
        name = type(current).__name__
        if isinstance(current, VoiceProviderHTTPError):
            parts.append(f"{name} HTTP {current.status_code}")
        elif isinstance(current, VoiceProviderError):
            code = "" if current.code is None else f" code {current.code}"
            parts.append(f"{name}{code}: {current.public_message or 'no detail'}")
        else:
            parts.append(f"{name}: {current}")
        current = current.__cause__
    text = " <- ".join(parts)
    if config is not None:
        text += f" (provider={config.provider_name} model={config.model} url={config.base_url})"
    # Redacted before it is cut, so a cut never leaves part of a credential.
    text = " ".join(_without_secrets(text, config).split())
    logger.warning("%s failed: %s", action, text[:_MAX_LOG_CHARS])
