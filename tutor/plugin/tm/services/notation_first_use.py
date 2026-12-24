"""First-use checks for symbols and terms.

The behaviour lives in small classes; the module-level names are thin
entry points that delegate to those classes:

* :class:`NormKey` - the shared ``norm_key`` normalisation;
* :class:`PlannerNotationItem` - one validated blueprint item;
* :class:`SnapshotNotationItem` - one validated snapshot ``notation`` row;
* :class:`NotationSnapshotReader` - reads ``mastery_snapshot.notation`` with defaults for missing fields;
* :class:`NewNotationFilter` - drops known/invalid planner items and caps the list at five;
* :class:`NotationEmissionSelector` - applies the "actually appears" rule and builds payloads;
* :class:`NotationPromptSections` - the writer's segments for symbols the student has met.

No model calls, network access or valve reads happen here.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Optional

from ..infra.prompt_registry import PromptRegistry

MAX_ITEMS = 5
MAX_TEXT_CHARS = 200
MAX_NORM_KEY_CHARS = 200


class NotationText:
    """Text hygiene shared by item parsing and prompt rendering."""

    TEXT_KEYS = ("symbol", "meaning", "term_zh", "term_en")

    @staticmethod
    def has_control(value: Any) -> bool:
        """A character with ``ord < 32`` in any text field invalidates the item."""
        return isinstance(value, str) and any(ord(ch) < 32 for ch in value)

    @classmethod
    def item_has_control(cls, raw: Any) -> bool:
        if not isinstance(raw, Mapping):
            return False
        return any(cls.has_control(raw.get(key)) for key in cls.TEXT_KEYS)

    @staticmethod
    def fold_newlines(value: Any) -> str:
        """Prompt fallback: collapse any surviving newline run into one space."""
        return re.sub(r"[\r\n]+", " ", str(value or ""))


class NormKey:
    """The one exact normalisation shared by the tutor and the receiving side."""

    SYMBOL_PREFIX = "sym:"
    TERM_PREFIX = "term:"
    #: Order matters: delete ``\qquad`` before ``\quad``.
    SPACING_COMMANDS = ("\\qquad", "\\quad", "\\,", "\\;", "\\!")
    #: The narrow trailing-punctuation set. Brackets, quotes and ``·`` stay.
    TRAILING_PUNCTUATION = ".,;:!?。，；：！？、．…"

    @classmethod
    def _nfkc(cls, value: Any) -> str:
        return unicodedata.normalize("NFKC", str(value or ""))

    @classmethod
    def _delete_whitespace(cls, value: str) -> str:
        return "".join(ch for ch in value if not ch.isspace())

    @classmethod
    def _strip_spacing_commands(cls, value: str) -> str:
        for command in cls.SPACING_COMMANDS:
            value = value.replace(command, "")
        return value

    @classmethod
    def symbol_text(cls, symbol: Any) -> str:
        """The key text of a symbol: NFKC, strip ends, peel ``$`` pairs, drop whitespace then spacing
        commands; an empty or all-``$`` result is invalid (braces stay)."""
        text = cls._nfkc(symbol).strip()
        while len(text) >= 2 and text.startswith("$") and text.endswith("$"):
            text = text[1:-1]
        text = cls._strip_spacing_commands(cls._delete_whitespace(text))
        if not text or set(text) == {"$"}:
            return ""
        return text

    @classmethod
    def match_text(cls, body: Any) -> str:
        """The reply text as it is searched for a symbol: NFKC, every ``$`` removed, whitespace and spacing commands removed."""
        text = cls._nfkc(body).replace("$", "")
        return cls._strip_spacing_commands(cls._delete_whitespace(text))

    @classmethod
    def term_text(cls, term_zh: Any = "", term_en: Any = "") -> str:
        """The key text of a term; the English name wins when there is one."""
        source = term_en if str(term_en or "").strip() else term_zh
        text = cls._nfkc(source).casefold()
        text = " ".join(text.split())
        text = text.rstrip(cls.TRAILING_PUNCTUATION).strip()
        return text

    @classmethod
    def of(cls, kind: str, symbol: Any = "", term_zh: Any = "", term_en: Any = "") -> str:
        # Any control character (ord < 32) in symbol / term_zh / term_en invalidates
        # the key itself, not just the parsed item, so the tutor and DT agree on the wire.
        if any(NotationText.has_control(value) for value in (symbol, term_zh, term_en)):
            return ""
        if kind == "symbol":
            normalised = cls.symbol_text(symbol)
            prefix = cls.SYMBOL_PREFIX
        elif kind == "term":
            normalised = cls.term_text(term_zh, term_en)
            prefix = cls.TERM_PREFIX
        else:
            return ""
        if not normalised:
            return ""
        return (prefix + normalised)[:MAX_NORM_KEY_CHARS]


class AppearanceMatcher:
    """Whether a symbol or term actually appears in the body."""

    @classmethod
    def symbol_in(cls, symbol: Any, body: Any) -> bool:
        needle = NormKey.symbol_text(symbol)
        return bool(needle) and needle in NormKey.match_text(body)

    @classmethod
    def term_in(cls, term_zh: Any, term_en: Any, body: Any) -> bool:
        haystack = str(body or "").casefold()
        for candidate in (term_zh, term_en):
            text = str(candidate or "").strip().casefold()
            if text and text in haystack:
                return True
        return False


@dataclass(frozen=True)
class PlannerNotationItem:
    """One planner ``new_notation`` item (the wire shape minus ``norm_key``)."""

    raw: Mapping[str, Any]
    kind: str
    symbol: str
    meaning: str
    term_zh: str
    term_en: str

    ALLOWED_KEYS = frozenset({"notation_kind", "symbol", "meaning", "term_zh", "term_en"})
    TEXT_KEYS = ("symbol", "meaning", "term_zh", "term_en")

    @classmethod
    def parse(cls, raw: Any) -> Optional["PlannerNotationItem"]:
        if not isinstance(raw, Mapping):
            return None
        if NotationText.item_has_control(raw):
            return None
        if set(raw) - cls.ALLOWED_KEYS:
            return None
        kind = raw.get("notation_kind")
        if kind not in ("symbol", "term"):
            return None
        values: Dict[str, str] = {}
        for key in cls.TEXT_KEYS:
            value = raw.get(key)
            if value is None:
                value = ""
            if not isinstance(value, str) or len(value) > MAX_TEXT_CHARS:
                return None
            values[key] = value
        if kind == "symbol" and not values["symbol"].strip():
            return None
        if kind == "term" and not (values["term_zh"].strip() or values["term_en"].strip()):
            return None
        item = cls(raw=raw, kind=kind, **values)
        return item if item.norm_key else None

    @property
    def norm_key(self) -> str:
        return NormKey.of(self.kind, self.symbol, self.term_zh, self.term_en)

    def appears_in(self, body: Any) -> bool:
        if self.kind == "symbol":
            return AppearanceMatcher.symbol_in(self.symbol, body)
        return AppearanceMatcher.term_in(self.term_zh, self.term_en, body)

    def as_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"notation_kind": self.kind}
        for key in self.TEXT_KEYS:
            value = getattr(self, key)
            if value:
                payload[key] = value
        payload["norm_key"] = self.norm_key
        return payload


@dataclass(frozen=True)
class SnapshotNotationItem:
    """One snapshot ``notation`` row with defaults applied for missing fields."""

    kind: str
    norm_key: str
    symbol: str
    meaning: str
    term_zh: str
    term_en: str
    introduced_in_session: bool
    last_used_at: Any

    @classmethod
    def parse(cls, raw: Any) -> Optional["SnapshotNotationItem"]:
        if not isinstance(raw, Mapping):
            return None
        if NotationText.item_has_control(raw):
            return None
        kind = raw.get("kind")
        norm_key = raw.get("norm_key")
        if kind not in ("symbol", "term") or not isinstance(norm_key, str) or not norm_key.strip():
            return None

        def text(key: str) -> str:
            value = raw.get(key)
            return value if isinstance(value, str) else ""

        return cls(
            kind=kind,
            norm_key=norm_key,
            symbol=text("symbol"),
            meaning=text("meaning"),
            term_zh=text("term_zh"),
            term_en=text("term_en"),
            introduced_in_session=raw.get("introduced_in_session") is True,
            last_used_at=raw.get("last_used_at"),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "norm_key": self.norm_key,
            "symbol": self.symbol,
            "meaning": self.meaning,
            "term_zh": self.term_zh,
            "term_en": self.term_en,
            "introduced_in_session": self.introduced_in_session,
            "last_used_at": self.last_used_at,
        }

    def appears_in(self, body: Any) -> bool:
        if self.kind == "symbol":
            return AppearanceMatcher.symbol_in(self.symbol, body)
        return AppearanceMatcher.term_in(self.term_zh, self.term_en, body)

    def label(self) -> str:
        if self.kind == "symbol":
            return self.symbol
        if self.term_zh and self.term_en:
            return f"{self.term_zh}（{self.term_en}）"
        return self.term_zh or self.term_en


class NotationSnapshotReader:
    """Read ``metadata.deeptutor.mastery_snapshot.notation``."""

    @classmethod
    def _snapshot(cls, metadata: Any) -> Any:
        deeptutor = metadata.get("deeptutor") if isinstance(metadata, Mapping) else None
        if not isinstance(deeptutor, Mapping):
            return None
        return deeptutor.get("mastery_snapshot")

    @classmethod
    def read(cls, metadata: Any) -> List[Dict[str, Any]]:
        snapshot = cls._snapshot(metadata)
        if not isinstance(snapshot, Mapping):
            return []
        raw = snapshot.get("notation")
        if not isinstance(raw, list):
            return []
        items: List[Dict[str, Any]] = []
        for entry in raw:
            item = SnapshotNotationItem.parse(entry)
            if item is not None:
                items.append(item.as_dict())
        return items

    @classmethod
    def keys(cls, notation: Any) -> set:
        if not isinstance(notation, (list, tuple)):
            return set()
        keys = set()
        for entry in notation:
            item = SnapshotNotationItem.parse(entry)
            if item is not None:
                keys.add(item.norm_key)
        return keys


class NewNotationFilter:
    """The planner list after dropping known and invalid items."""

    @classmethod
    def drop_known(cls, items: Any, notation: Any = None) -> Any:
        """Drop items already in ``notation`` without rejecting extra keys or capping at five."""
        known = NotationSnapshotReader.keys(notation)
        if not known or not isinstance(items, list):
            return items
        kept: List[Any] = []
        for raw in items:
            if isinstance(raw, Mapping):
                key = NormKey.of(
                    raw.get("notation_kind") if isinstance(raw.get("notation_kind"), str) else "",
                    raw.get("symbol") if isinstance(raw.get("symbol"), str) else "",
                    raw.get("term_zh") if isinstance(raw.get("term_zh"), str) else "",
                    raw.get("term_en") if isinstance(raw.get("term_en"), str) else "",
                )
                if key and key in known:
                    continue
            kept.append(raw)
        return kept

    @classmethod
    def filter(cls, items: Any, notation: Any = None) -> List[Mapping[str, Any]]:
        if not isinstance(items, (list, tuple)):
            return []
        known = NotationSnapshotReader.keys(notation)
        kept: List[Mapping[str, Any]] = []
        for raw in items:
            item = PlannerNotationItem.parse(raw)
            if item is None or item.norm_key in known:
                continue
            kept.append(raw)
            if len(kept) >= MAX_ITEMS:
                break
        return kept


class NotationEmissionSelector:
    """Build the payload of each ``notation_introduced`` event."""

    @classmethod
    def select(cls, items: Any, body: Any) -> List[Dict[str, Any]]:
        if not isinstance(items, (list, tuple)):
            return []
        payloads: List[Dict[str, Any]] = []
        seen: set = set()
        for raw in items:
            item = PlannerNotationItem.parse(raw)
            if item is None or not item.appears_in(body):
                continue
            if item.norm_key in seen:
                continue
            seen.add(item.norm_key)
            payloads.append(item.as_payload())
            if len(payloads) >= MAX_ITEMS:
                break
        return payloads


class StandardSymbols:
    """Symbols defined in ``global_symbols.json`` never need a per-answer explanation.

    writing-format §11: only symbols outside the standard table are explained at their
    first appearance in each answer. A row counts as standard when ``standard_ref`` names an
    external standard; ``无`` marks a course convention that still needs a first-use explanation.
    The table is bundled data; the cache is keyed by runtime dir plus the table file's
    mtime/size, so editing the table is visible without restarting the process.
    """

    _CACHE: ClassVar[dict[tuple[str, str, int, int], frozenset]] = {}
    UNICODE_ALIASES: ClassVar[dict[str, str]] = {
        "π": r"\pi", "∑": r"\sum", "∫": r"\int", "∞": r"\infty",
        "θ": r"\theta", "φ": r"\varphi", "ω": r"\omega",
    }
    #: Generic placeholder rows (``mat.matrix`` = ``A``, ``vec.vector`` = ``a``) are context
    #: variables, not named standard symbols: every answer still explains the letter it binds.
    PLACEHOLDER_IDS: ClassVar[frozenset[str]] = frozenset({"mat.matrix", "vec.vector"})
    #: A few standard names sit inside a larger table expression. They are listed explicitly so a
    #: bare letter of the same shape is not swept in by accident (``O`` is big-O, not any ``O``).
    EXTRA_TOKENS: ClassVar[frozenset[str]] = frozenset(
        NormKey.symbol_text(value) for value in (r"\varnothing", r"\det", r"\lim", "O")
    )
    FALLBACK = frozenset(NormKey.symbol_text(value)
                         for value in (r"\pi", r"\sum", r"\int", r"\infty", "e", r"\theta", r"\nabla")
                         if NormKey.symbol_text(value))

    @classmethod
    def _is_standard_row(cls, entry: Any) -> bool:
        ref = str(getattr(entry, "standard_ref", "") or "").strip()
        return bool(ref) and ref != "无" and getattr(entry, "id", "") not in cls.PLACEHOLDER_IDS

    @classmethod
    def from_runtime(cls, runtime_dir: Any = "") -> frozenset:
        runtime = str(runtime_dir or "")
        table_path = ""
        notation_cls = None
        try:
            from .notation import NotationConvention

            notation_cls = NotationConvention
            table_path = notation_cls(runtime).path()
        except Exception:  # noqa: BLE001 - a missing table must not break the writer prompt
            table_path = ""
        try:
            stat = os.stat(table_path) if table_path else None
        except OSError:
            stat = None
        stamp = (os.path.abspath(table_path), stat.st_mtime_ns, stat.st_size) if stat else ("", 0, 0)
        key = (runtime, *stamp)
        cached = cls._CACHE.get(key)
        if cached is not None:
            return cached
        values = set(cls.FALLBACK) | set(cls.EXTRA_TOKENS)
        table = None
        try:
            table = notation_cls(runtime).table() if notation_cls is not None else None
        except Exception:  # noqa: BLE001 - a missing table must not break the writer prompt
            table = None
        for entry in (table.entries if table is not None else ()):
            if not cls._is_standard_row(entry):
                continue
            fields = [entry.latex_global, *entry.overrides.values(), *entry.variant_latex()]
            for field in fields:
                normalised = NormKey.symbol_text(field)
                if len(normalised) == 1 and normalised.isascii() and entry.id != "const.e":
                    continue
                values.add(normalised)
        for unicode_form, latex_form in cls.UNICODE_ALIASES.items():
            values.add(NormKey.symbol_text(unicode_form))
            values.add(NormKey.symbol_text(latex_form))
        result = frozenset(value for value in values if value)
        cls._CACHE[key] = result
        return result

    @classmethod
    def covers(cls, item: Any, standard: Any = None) -> bool:
        if getattr(item, "kind", "") != "symbol":
            return False
        needle = NormKey.symbol_text(getattr(item, "symbol", ""))
        if not needle:
            return False
        known = standard if standard is not None else cls.FALLBACK
        if needle in known:
            return True
        # A named operator/constant may carry its argument in the same symbol field (``\det A``,
        # ``\lim_{x\to0} f(x)``, ``O(n)``). Match the token only when a real argument follows.
        for token in cls.EXTRA_TOKENS:
            if token not in known:
                continue
            if not token or token == needle or not needle.startswith(token):
                continue
            rest = needle[len(token):]
            if token.startswith("\\"):
                if not rest or rest[0] in "_{([\\" or rest[0].isalpha() or rest[0].isdigit():
                    return True
            elif token == "O" and (not rest or rest[0] in "(_["):
                return True
        return False


class NotationPromptSections:
    """Earlier-course and last-turn symbol segments."""

    @classmethod
    def existing(cls, notation: Any, planned_text: Any, *, introduced_in_session: bool,
                 standard: Any = None,
                 header: str, intro: str, symbols_only: bool = False,
                 runtime_dir: str = "") -> str:
        if not isinstance(notation, (list, tuple)):
            return ""
        registry = PromptRegistry(runtime_dir or None)
        lines: List[str] = []
        for entry in notation:
            item = SnapshotNotationItem.parse(entry)
            if item is None or item.introduced_in_session != introduced_in_session:
                continue
            if symbols_only and item.kind != "symbol":
                continue
            if not item.appears_in(planned_text) or StandardSymbols.covers(item, standard):
                continue
            label = NotationText.fold_newlines(item.label())
            meaning = NotationText.fold_newlines(item.meaning)
            detail = registry.render("notation/existing_detail", meaning=meaning) if meaning else ""
            lines.append(registry.render("notation/existing_item", label=label, detail=detail))
        if not lines:
            return ""
        return "\n".join([header, intro, *lines])

    @classmethod
    def recap(cls, notation: Any, planned_text: Any, standard: Any = None, *,
              runtime_dir: str = "") -> str:
        registry = PromptRegistry(runtime_dir or None)
        return cls.existing(
            notation, planned_text, introduced_in_session=False, standard=standard,
            header=registry.get("notation/recap_header"),
            intro=registry.get("notation/recap_intro"), runtime_dir=runtime_dir)

    @classmethod
    def reused(cls, notation: Any, planned_text: Any, standard: Any = None, *,
               runtime_dir: str = "") -> str:
        registry = PromptRegistry(runtime_dir or None)
        return cls.existing(
            notation, planned_text, introduced_in_session=True, standard=standard,
            header=registry.get("notation/reused_header"),
            intro=registry.get("notation/reused_intro"),
            symbols_only=True, runtime_dir=runtime_dir)

    @classmethod
    def sections(cls, notation: Any, planned_text: Any, runtime_dir: Any = "") -> str:
        standard = StandardSymbols.from_runtime(runtime_dir)
        parts = [
            cls.recap(notation, planned_text, standard, runtime_dir=runtime_dir),
            cls.reused(notation, planned_text, standard, runtime_dir=runtime_dir),
        ]
        return "\n\n".join(part for part in parts if part)


# Frozen gate entry points: thin wrappers around the classes above.
def norm_key(kind: str, symbol: str = "", term_zh: str = "", term_en: str = "") -> str:
    return NormKey.of(kind, symbol, term_zh, term_en)


def read_notation_snapshot(metadata: Any) -> List[Dict[str, Any]]:
    return NotationSnapshotReader.read(metadata)


def filter_new_notation(items: List[Dict[str, Any]], notation: Optional[List[Dict[str, Any]]] = None
                        ) -> List[Dict[str, Any]]:
    return NewNotationFilter.filter(items, notation)


def select_emissions(new_notation: List[Dict[str, Any]], body: str) -> List[Dict[str, Any]]:
    return NotationEmissionSelector.select(new_notation, body)


def recap_segment(notation: Optional[List[Dict[str, Any]]], planned_text: str) -> str:
    return NotationPromptSections.recap(notation, planned_text)


__all__ = [
    "AppearanceMatcher",
    "NewNotationFilter",
    "NormKey",
    "NotationEmissionSelector",
    "NotationPromptSections",
    "NotationSnapshotReader",
    "NotationText",
    "PlannerNotationItem",
    "SnapshotNotationItem",
    "filter_new_notation",
    "norm_key",
    "read_notation_snapshot",
    "recap_segment",
    "select_emissions",
]
