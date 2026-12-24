"""First-use notation: the identity of a symbol or term and the event payload rule.

Two parties must agree on the answers here. The tutor computes ``norm_key`` and emits a
``notation_introduced`` learning event; DeepTutor recomputes the key from the same fields and keeps the item
in ``tm_notation``. DeepTutor also decides whether a payload is
acceptable: a wire ``norm_key`` that disagrees with the recomputed one is
invalid, and the six notation fields belong to no other event type.

The normalisation is deliberately textual: braces are never removed, only the handful of LaTeX spacing
commands listed in the spec disappear, and ``\\lg x`` collapses onto ``\\lgx``. That collision is accepted and
locked by the shared examples. The exact steps and their order are fixed, because the tutor computes
the same key.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar
import unicodedata


class NotationKey:
    """The shared ``norm_key`` of a notation item.

    ``kind=symbol`` normalises the LaTeX symbol, ``kind=term`` the English name (else the Chinese one). The
    200-code-point cap covers the whole key, prefix included; an item that normalises to nothing is
    invalid and yields ``""``.
    """

    SYMBOL_PREFIX = "sym:"
    TERM_PREFIX = "term:"
    KINDS: ClassVar[tuple[str, ...]] = ("symbol", "term")
    MAX_KEY_CHARS = 200
    #: Order matters: ``\qquad`` is deleted before ``\quad``.
    SPACING_COMMANDS = ("\\qquad", "\\quad", "\\,", "\\;", "\\!")
    #: The narrow trailing set. Brackets, quotes and ``·`` are never removed.
    TRAILING_PUNCTUATION = ".,;:!?。，；：！？、．…"

    @classmethod
    def compute(
        cls, *, kind: str, symbol: str = "", term_zh: str = "", term_en: str = ""
    ) -> str:
        """The ``norm_key`` of one item, or ``""`` when it is invalid (unknown kind / nothing left)."""
        if any(cls._has_control(value) for value in (symbol, term_zh, term_en)):
            return ""  # A control character in any item text field makes the whole item invalid
        if kind == "symbol":
            normalised = cls._symbol(symbol)
            prefix = cls.SYMBOL_PREFIX
        elif kind == "term":
            english = term_en if isinstance(term_en, str) else ""
            normalised = cls._term(english if english.strip() else term_zh)
            prefix = cls.TERM_PREFIX
        else:
            return ""
        if not normalised:
            return ""
        return (prefix + normalised)[: cls.MAX_KEY_CHARS]

    @classmethod
    def _symbol(cls, value: Any) -> str:
        """The key of a symbol; the order of the steps matters. The ``$`` loop drops one character at each end and does not strip."""
        text = cls._nfkc(value).strip()
        while len(text) >= 2 and text.startswith("$") and text.endswith("$"):
            text = text[1:-1]
        text = "".join(char for char in text if not char.isspace())
        for command in cls.SPACING_COMMANDS:
            text = text.replace(command, "")
        if not text.strip("$"):
            return ""  # Empty, or nothing left but ``$``
        return text

    @classmethod
    def _term(cls, value: Any) -> str:
        """The key of a term: NFKC, casefold, one-space collapse, strip, rstrip the narrow set, strip again."""
        text = " ".join(cls._nfkc(value).casefold().split())
        return text.rstrip(cls.TRAILING_PUNCTUATION).strip()

    @staticmethod
    def _has_control(value: Any) -> bool:
        """Any character below code point 32 in an item text field invalidates the item."""
        return isinstance(value, str) and any(ord(char) < 32 for char in value)

    @staticmethod
    def _nfkc(value: Any) -> str:
        return unicodedata.normalize("NFKC", value if isinstance(value, str) else "")


@dataclass(frozen=True, slots=True)
class NotationDefinition:
    """One accepted ``notation_introduced`` payload: the fields ``tm_notation`` keeps."""

    kind: str
    norm_key: str
    symbol: str = ""
    meaning: str = ""
    term_zh: str = ""
    term_en: str = ""
    source_book: str = ""


class NotationPayload:
    """The consumer side of the ``notation_introduced`` payload shape and limits.

    The six fields belong to this event type only. Values are stored verbatim; the only rewriting is the
    ``norm_key`` recomputation that decides validity.
    """

    EVENT_TYPE = "notation_introduced"
    KIND_FIELD = "notation_kind"
    #: Keys only ``notation_introduced`` may carry; every other event type has them stripped.
    FIELDS: ClassVar[tuple[str, ...]] = (
        "notation_kind",
        "symbol",
        "meaning",
        "term_zh",
        "term_en",
        "norm_key",
    )
    TEXT_FIELDS: ClassVar[tuple[str, ...]] = ("symbol", "meaning", "term_zh", "term_en")
    MAX_TEXT_CHARS = 200
    MAX_NORM_KEY_CHARS = 210

    @classmethod
    def kind(cls, value: Any) -> str | None:
        """``symbol`` / ``term``, or ``None`` for anything else."""
        return value if isinstance(value, str) and value in NotationKey.KINDS else None

    @classmethod
    def text(cls, value: Any) -> str | None:
        """A free-text notation field of at most 200 code points, kept verbatim; ``None`` when unusable."""
        if (
            isinstance(value, str)
            and len(value) <= cls.MAX_TEXT_CHARS
            and not any(ord(char) < 32 for char in value)
        ):
            return value
        return None

    @classmethod
    def norm_key_text(cls, value: Any) -> str | None:
        """The wire ``norm_key``: free text (``term:特征值`` is legal) of at most 210 code points."""
        if (
            isinstance(value, str)
            and value.strip()
            and len(value) <= cls.MAX_NORM_KEY_CHARS
            and not any(ord(char) < 32 for char in value)
        ):
            return value
        return None

    @classmethod
    def validate(cls, payload: Mapping[str, Any]) -> NotationDefinition | None:
        """The definition of a payload that has a valid item shape, or ``None`` when the item is invalid.

        ``source_book`` is not part of that item shape; the ingest fills it from the filtered payload.
        """
        if not isinstance(payload, Mapping):
            return None
        kind = cls.kind(payload.get(cls.KIND_FIELD))
        if kind is None:
            return None
        fields: dict[str, str] = {}
        for name in cls.TEXT_FIELDS:
            value = cls.text(payload.get(name, ""))
            if value is None:
                return None
            fields[name] = value
        wire_key = cls.norm_key_text(payload.get("norm_key", ""))
        if wire_key is None:
            return None
        if kind == "symbol" and not fields["symbol"].strip():
            return None
        if kind == "term" and not (fields["term_zh"].strip() or fields["term_en"].strip()):
            return None
        recomputed = NotationKey.compute(
            kind=kind,
            symbol=fields["symbol"],
            term_zh=fields["term_zh"],
            term_en=fields["term_en"],
        )
        # The wire value is compared with the recomputed key *cut to its maximum length*: a longer wire string
        # agrees when its first 200 code points do, because the rest is beyond the key anyway.
        if not recomputed or wire_key[: NotationKey.MAX_KEY_CHARS] != recomputed:
            return None
        return NotationDefinition(
            kind=kind,
            norm_key=recomputed,
            symbol=fields["symbol"],
            meaning=fields["meaning"],
            term_zh=fields["term_zh"],
            term_en=fields["term_en"],
        )

    @classmethod
    def strip(cls, payload: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
        """The payload without the notation fields, plus how many were present."""
        if not isinstance(payload, Mapping):
            return {}, 0
        kept: dict[str, Any] = {}
        removed = 0
        for key, value in payload.items():
            if isinstance(key, str) and key in cls.FIELDS:
                removed += 1
                continue
            kept[key] = value
        return kept, removed


#: A module-level entry: the bound classmethod, still
#: keyword-only, so ``notation_norm_key(kind=..., symbol=...)`` is exactly ``NotationKey.compute``.
notation_norm_key = NotationKey.compute


__all__ = [
    "NotationDefinition",
    "NotationKey",
    "NotationPayload",
    "notation_norm_key",
]
