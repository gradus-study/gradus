"""JEV endpoint settings shared by retrieval and grading.

Only the credential variable name is stored; its value is read at request time.
The existing environment names remain valid for both callers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
import os
from urllib.parse import urlsplit

DEFAULT_JEV_MODEL = "typesafe/jev-1.16"
DEFAULT_JEV_API_KEY_ENV = "OPENROUTER_API_KEY"
#: Limit of one JEV attempt. Measured: figure choice with images (the largest request) took 2.8 s in
#: the median and 7.6 s at most over 60 questions, text requests under 1.8 s. The figure choice may
#: try twice, and the tutor waits 30 s for a whole search, so the limit cannot be much higher.
DEFAULT_JUDGE_TIMEOUT_SECONDS = 10.0


def _validate_jev_url(raw: str) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("DEEPTUTOR_CHEAP_FIRST_JEV_URL must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("DEEPTUTOR_CHEAP_FIRST_JEV_URL must not include userinfo")
    return value


@dataclass(frozen=True, slots=True)
class JevConfig:
    """Immutable transport settings without a stored credential value."""

    jev_url: str = ""
    jev_model: str = DEFAULT_JEV_MODEL
    jev_api_key_env: str = DEFAULT_JEV_API_KEY_ENV
    judge_timeout_seconds: float = DEFAULT_JUDGE_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> JevConfig:
        source = os.environ if environ is None else environ
        try:
            timeout = float(
                source.get(
                    "DEEPTUTOR_CHEAP_FIRST_JUDGE_TIMEOUT_SECONDS", DEFAULT_JUDGE_TIMEOUT_SECONDS
                )
            )
        except (TypeError, ValueError):
            timeout = DEFAULT_JUDGE_TIMEOUT_SECONDS
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = DEFAULT_JUDGE_TIMEOUT_SECONDS
        return cls(
            jev_url=_validate_jev_url(str(source.get("DEEPTUTOR_CHEAP_FIRST_JEV_URL") or "")),
            jev_model=str(
                source.get("DEEPTUTOR_CHEAP_FIRST_JEV_MODEL") or DEFAULT_JEV_MODEL
            ).strip(),
            jev_api_key_env=str(
                source.get("DEEPTUTOR_CHEAP_FIRST_JEV_API_KEY_ENV") or DEFAULT_JEV_API_KEY_ENV
            ).strip(),
            judge_timeout_seconds=timeout,
        )

    def jev_api_key(self, environ: Mapping[str, str] | None = None) -> str:
        source = os.environ if environ is None else environ
        return str(source.get(self.jev_api_key_env) or "").strip()

    def is_configured(self, environ: Mapping[str, str] | None = None) -> bool:
        return bool(self.jev_url and self.jev_api_key(environ))
