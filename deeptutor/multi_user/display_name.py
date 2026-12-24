"""Validation and record handling for the optional user display name.

The username remains the login name and the record key. A display name is
presentation only: it may repeat across accounts, and an account without one
falls back to its username in the UI. Records that never set the field keep no
``display_name`` key at all.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any
import unicodedata

_WHITESPACE_RUN = re.compile(r"\s+")
# Code points that render as blank space but are neither ``str.isspace()``
# nor category C* (Hangul fillers and the blank Braille pattern). A name made
# only of these would display as nothing, so it is rejected like whitespace.
_BLANK_FILLERS = frozenset("\u115f\u1160\u2800\u3164\uffa0")


class InvalidDisplayName(ValueError):
    """Raised when a display name cannot be normalised into a storable value."""


class DisplayNameRecordMissing(LookupError):
    """Raised when the account record vanished before the name was stored."""


class DisplayNameField:
    """Normalise, read, and apply the optional ``display_name`` user field."""

    MAX_LENGTH = 40

    @classmethod
    def normalize(cls, value: Any) -> str | None:
        """Return the canonical value, or ``None`` when asked to clear it.

        An empty string (or ``None`` from an internal caller) clears the field.
        Whitespace-only input is rejected because it would render as no name
        rather than as an intentional fallback to the username.
        """
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise InvalidDisplayName("display_name must be a string")

        text = value.strip()
        if not text:
            raise InvalidDisplayName("display_name must contain a visible character")
        if any(unicodedata.category(character).startswith("C") for character in text):
            raise InvalidDisplayName("display_name contains unsupported characters")

        text = _WHITESPACE_RUN.sub(" ", text)
        text = unicodedata.normalize("NFC", text)
        if all(character.isspace() or character in _BLANK_FILLERS for character in text):
            raise InvalidDisplayName("display_name must contain a visible character")
        if not 1 <= len(text) <= cls.MAX_LENGTH:
            raise InvalidDisplayName(
                f"display_name must be 1-{cls.MAX_LENGTH} characters after trimming"
            )
        return text

    @classmethod
    def read(cls, record: Mapping[str, Any] | None) -> str | None:
        """Return the stored value as a validated display name, or ``None``.

        Absent, empty, or invalid stored values (too long, control characters,
        visually blank) read as unset. Reading never rewrites the record.
        """
        if not isinstance(record, Mapping):
            return None
        value = record.get("display_name")
        if not isinstance(value, str) or not value:
            return None
        try:
            return cls.normalize(value)
        except InvalidDisplayName:
            return None

    @classmethod
    def copy_into(cls, source: Mapping[str, Any] | None, target: dict[str, Any]) -> None:
        """Preserve the stored value verbatim when a record is rebuilt.

        Copying raw values — even invalid or empty ones — keeps ``load_users``
        from rewriting the file merely because a stored value fails read
        validation; responses still see ``None`` through :meth:`read`.
        """
        if isinstance(source, Mapping) and "display_name" in source:
            target["display_name"] = source["display_name"]

    @classmethod
    def apply(cls, record: dict[str, Any], value: Any) -> bool:
        """Set or clear ``record['display_name']``; return whether it changed."""
        normalized = cls.normalize(value)
        if normalized is None:
            if "display_name" not in record:
                return False
            del record["display_name"]
            return True
        if record.get("display_name") == normalized:
            return False
        record["display_name"] = normalized
        return True


class AdminCreateDisplayName:
    """Resolve and store the optional display name of an admin-created account.

    ``POST /api/auth/users`` keeps the field optional: only an omitted field,
    ``None`` or ``""`` leaves the new record without a display name. Every
    other string is normalised by :class:`DisplayNameField`, so whitespace-only
    or invisible-only names are rejected exactly like the self-service
    endpoint. Callers resolve the value before the account is created and pass
    the resolved value to :meth:`apply` afterwards, so a rejected name never
    leaves a half-created user behind.
    """

    @classmethod
    def resolve(cls, value: Any) -> str | None:
        """Return the canonical value to store, or ``None`` when left unset."""
        return DisplayNameField.normalize(value)

    @classmethod
    def apply(cls, username: str, normalized: str | None) -> str | None:
        """Store an already-resolved value and return what responses read.

        ``None`` means no name was requested and nothing is written. If the
        record disappeared between creation and this write, raise
        :class:`DisplayNameRecordMissing` so the caller can report an error
        instead of a silent success.
        """
        if normalized is None:
            return None

        from deeptutor.multi_user.identity import set_display_name

        record = set_display_name(username, normalized)
        if record is None:
            raise DisplayNameRecordMissing(username)
        return DisplayNameField.read(record)
