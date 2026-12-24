"""Settings for the tm-service retrieval bridge."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import os

from .errors import TmServiceError

_SECRET_MIN_LENGTH = 16


@dataclass(frozen=True, slots=True)
class TmRetrievalSettings:
    """Independent service credentials for the reverse retrieval direction."""

    secret: str = field(default="", repr=False, compare=False)
    token: str = field(default="", repr=False, compare=False)
    grant_grace_seconds: int = 60
    configured: bool = False

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str] | None = None
    ) -> "TmRetrievalSettings":
        source = os.environ if environ is None else environ
        secret = cls._value(source, "TM_RETRIEVAL_SECRET")
        token = cls._value(source, "TM_RETRIEVAL_TOKEN")

        if not secret and not token:
            return cls()
        if not secret or not token:
            raise cls._error("TM_RETRIEVAL_SECRET and TM_RETRIEVAL_TOKEN must be configured together")
        if len(secret) < _SECRET_MIN_LENGTH:
            raise cls._error("TM_RETRIEVAL_SECRET must be at least 16 characters")
        if secret == token:
            raise cls._error("TM_RETRIEVAL_SECRET and TM_RETRIEVAL_TOKEN must differ")

        service_token = cls._value(source, "TM_SERVICE_TOKEN")
        if service_token and (secret == service_token or token == service_token):
            raise cls._error("TM retrieval credentials must differ from TM_SERVICE_TOKEN")

        return cls(secret=secret, token=token, configured=True)

    @staticmethod
    def _value(environ: Mapping[str, str], key: str) -> str:
        raw = environ.get(key, "")
        return raw.strip() if isinstance(raw, str) else ""

    @staticmethod
    def _error(detail: str) -> TmServiceError:
        return TmServiceError("tm_service_config", detail, retryable=False)


__all__ = ["TmRetrievalSettings"]
