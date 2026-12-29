"""Environment-backed configuration for the tm-service adapter."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import os
from urllib.parse import urlsplit

from .errors import TmServiceError

_DEFAULT_CONNECT_TIMEOUT = 5.0
_DEFAULT_READ_TIMEOUT = 180.0
_DEFAULT_TURN_TIMEOUT = 600.0
_DEFAULT_MAX_EVENT_BYTES = 1_048_576
_DEFAULT_MAX_EVENTS = 10_000
_DEFAULT_MAX_ERROR_BYTES = 65_536
_SWITCH = {"": False, "0": False, "false": False, "1": True, "true": True}


def _config_error(detail: str) -> TmServiceError:
    return TmServiceError("tm_service_config", detail, retryable=False)


def _required(environ: Mapping[str, str], key: str) -> str:
    raw = environ.get(key, "")
    value = raw.strip() if isinstance(raw, str) else ""
    if not value:
        raise _config_error(f"missing required environment variable {key}")
    return value


def _positive_float(environ: Mapping[str, str], key: str, default: float) -> float:
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        raise _config_error(f"{key} must be a positive finite number") from None
    if not math.isfinite(value) or value <= 0:
        raise _config_error(f"{key} must be a positive finite number")
    return value


def _positive_int(environ: Mapping[str, str], key: str, default: int) -> int:
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        raise _config_error(f"{key} must be a positive integer") from None
    if value <= 0:
        raise _config_error(f"{key} must be a positive integer")
    return value


def _switch(environ: Mapping[str, str], key: str) -> bool:
    value = _SWITCH.get(str(environ.get(key) or "").strip().lower())
    if value is None:
        raise _config_error(f"{key} must be true or false")
    return value


def _validate_base_url(raw: str) -> str:
    if any(ch.isspace() for ch in raw):
        raise _config_error("TM_SERVICE_URL must not contain whitespace")
    # Reject the raw separator even when its value is empty: urlsplit() turns
    # a bare "?"/"#" into query="" / fragment="" but appending "/v1/turns"
    # would then put the path after the separator instead of at the origin.
    if "?" in raw or "#" in raw:
        raise _config_error("TM_SERVICE_URL must not include a query or fragment")
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise _config_error("TM_SERVICE_URL must be a valid http(s) URL") from None
    if parsed.scheme not in {"http", "https"}:
        raise _config_error("TM_SERVICE_URL must use http or https")
    if not parsed.hostname:
        raise _config_error("TM_SERVICE_URL must include a host")
    if parsed.username is not None or parsed.password is not None:
        raise _config_error("TM_SERVICE_URL must not include userinfo")
    if parsed.query or parsed.fragment:
        raise _config_error("TM_SERVICE_URL must not include a query or fragment")
    try:
        parsed.port
    except ValueError:
        raise _config_error("TM_SERVICE_URL must include a valid port") from None
    base = raw.rstrip("/")
    if not base:
        raise _config_error("TM_SERVICE_URL must include a host")
    return base


@dataclass(frozen=True, slots=True)
class TmServiceSettings:
    """Immutable, per-run settings; the token never enters repr/comparison."""

    url: str
    token: str = field(repr=False, compare=False)
    connect_timeout_seconds: float = _DEFAULT_CONNECT_TIMEOUT
    read_timeout_seconds: float = _DEFAULT_READ_TIMEOUT
    turn_timeout_seconds: float = _DEFAULT_TURN_TIMEOUT
    max_event_bytes: int = _DEFAULT_MAX_EVENT_BYTES
    max_events: int = _DEFAULT_MAX_EVENTS
    max_error_bytes: int = _DEFAULT_MAX_ERROR_BYTES
    #: Off until academic affairs can do what students will ask of it.
    accept_handoff: bool = False

    @property
    def turns_url(self) -> str:
        return f"{self.url}/v1/turns"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "TmServiceSettings":
        """Read settings at call time; importing this module never reads env."""

        source = os.environ if environ is None else environ
        url = _validate_base_url(_required(source, "TM_SERVICE_URL"))
        token = _required(source, "TM_SERVICE_TOKEN")
        return cls(
            url=url,
            token=token,
            connect_timeout_seconds=_positive_float(
                source,
                "TM_SERVICE_CONNECT_TIMEOUT_SECONDS",
                _DEFAULT_CONNECT_TIMEOUT,
            ),
            read_timeout_seconds=_positive_float(
                source,
                "TM_SERVICE_READ_TIMEOUT_SECONDS",
                _DEFAULT_READ_TIMEOUT,
            ),
            turn_timeout_seconds=_positive_float(
                source,
                "TM_SERVICE_TURN_TIMEOUT_SECONDS",
                _DEFAULT_TURN_TIMEOUT,
            ),
            max_event_bytes=_positive_int(
                source,
                "TM_SERVICE_MAX_EVENT_BYTES",
                _DEFAULT_MAX_EVENT_BYTES,
            ),
            max_events=_positive_int(
                source,
                "TM_SERVICE_MAX_EVENTS",
                _DEFAULT_MAX_EVENTS,
            ),
            max_error_bytes=_positive_int(
                source,
                "TM_SERVICE_MAX_ERROR_BYTES",
                _DEFAULT_MAX_ERROR_BYTES,
            ),
            accept_handoff=accepts_handoff(source),
        )


def accepts_handoff(environ: Mapping[str, str] | None = None) -> bool:
    """Whether academic affairs takes a turn that teaching passes on; each turn request says so."""

    return _switch(os.environ if environ is None else environ, "TM_SERVICE_ACCEPT_HANDOFF")


__all__ = ["TmServiceSettings", "accepts_handoff"]
