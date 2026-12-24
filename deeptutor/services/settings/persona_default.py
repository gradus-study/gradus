# MIT-licensed project file (not derived from DeepTutor sources).
"""Default-persona preference.

One slug, stored per user in ``data/user/settings/persona.json``:

- ``default_persona`` — the persona a turn falls back to when the caller sends
  none. Empty means "no default", which is the behaviour of every deployment
  that never set one.

Per user rather than deployment-wide because it is a voice preference: it
changes how this learner is talked to, and reaches nothing other people share.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.path_service import get_path_service

logger = logging.getLogger(__name__)

DEFAULT_PERSONA_SETTING = ""
MAX_DEFAULT_PERSONA_LENGTH = 64


class PersonaDefaultSettings:
    """Read and write the per-user default persona."""

    FILE_NAME = "persona"

    def _settings_file(self):
        # Resolved on every call so a per-user PathService (installed after
        # auth) routes reads to the caller's own file rather than the admin
        # scope frozen at import time.
        return get_path_service().get_settings_file(self.FILE_NAME)

    def get(self) -> dict[str, Any]:
        """Current settings, with defaults filled in. Never raises."""
        try:
            path = self._settings_file()
            raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, json.JSONDecodeError):
            logger.debug("persona settings unreadable; using defaults", exc_info=True)
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        return {
            "version": 1,
            "default_persona": self._normalise(raw.get("default_persona")),
        }

    def save(self, default_persona: Any) -> dict[str, Any]:
        """Persist the chosen slug (``""`` clears it) and return what was written."""
        resolved = {
            "version": 1,
            "default_persona": self._normalise(default_persona),
        }
        atomic_write_json(self._settings_file(), resolved)
        return resolved

    def default_persona(self) -> str:
        """The stored slug, or ``""``. Never raises."""
        try:
            return str(self.get()["default_persona"])
        except Exception:
            logger.debug("persona settings unreadable; no default", exc_info=True)
            return DEFAULT_PERSONA_SETTING

    @staticmethod
    def _normalise(value: Any) -> str:
        if not isinstance(value, str):
            return DEFAULT_PERSONA_SETTING
        return value.strip()[:MAX_DEFAULT_PERSONA_LENGTH]


persona_default_settings = PersonaDefaultSettings()


__all__ = [
    "DEFAULT_PERSONA_SETTING",
    "MAX_DEFAULT_PERSONA_LENGTH",
    "PersonaDefaultSettings",
    "persona_default_settings",
]
