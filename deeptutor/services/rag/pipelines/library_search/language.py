"""Single-source language span model and query validation for library_search."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
import unicodedata


def normalize_key(text: str) -> str:
    """Normalize query identity using NFKC, case folding, and whitespace collapse."""
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join(normalized.split()).casefold()


class SpanKind(str, Enum):
    """Character-content categories used by every library_search language path."""

    HAN = "han"
    EN = "en"
    SYM = "sym"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class Span:
    """One classified unit of source or generated query text."""

    kind: SpanKind
    text: str


@dataclass(frozen=True, slots=True)
class ValidatedQuery:
    """A language-clean query together with validation warnings."""

    text: str
    warnings: tuple[str, ...]


class SpanSplitter:
    """Split text into ordered Han, English, symbol, and unknown-script spans."""

    _HAN_RANGES = "\u3400-\u4dbf\u4e00-\u9fff"
    _HAN_RE = re.compile(f"[{_HAN_RANGES}]")
    _HAN_RUN_RE = re.compile(f"[{_HAN_RANGES}]+")
    _GREEK_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
    _GREEK_RUN_RE = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]+")
    _LATEX_RE = re.compile(r"\\[A-Za-z]+")
    _DELIMITED_RE = re.compile(r"(?<!\$)\$(?!\$)([^$\n]+?)\$(?!\$)|\\\((.+?)\\\)")
    _WORDS_RE = re.compile(r"[A-Za-z]+")
    _MATH_CHARS = frozenset(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        "^_=+-*/(){}[]<>."
    )
    _MATH_OPERATORS = frozenset("^_=+-*/(){}[]<>.")

    @staticmethod
    def _math_kind(run: str) -> SpanKind:
        words = SpanSplitter._WORDS_RE.findall(run)
        has_ordinary_word = any(
            len(word) >= 2 and not (2 <= len(word) <= 6 and word.isupper())
            for word in words
        )
        return SpanKind.EN if has_ordinary_word else SpanKind.SYM

    def split(self, text: str) -> tuple[Span, ...]:
        """Return the ordered span inventory for ``text``."""
        source = str(text or "")
        spans: list[Span] = []
        index = 0
        while index < len(source):
            character = source[index]
            if character.isspace():
                index += 1
                continue
            item = self._delimited_spans(source, index)
            if item is not None:
                values, index = item
                spans.extend(values)
                continue
            item = self._latex_span(source, index)
            if item is not None:
                span, index = item
                spans.append(span)
                continue
            item = self._han_span(source, index)
            if item is not None:
                span, index = item
                spans.append(span)
                continue
            if character in self._MATH_CHARS:
                end = index + 1
                while end < len(source) and source[end] in self._MATH_CHARS:
                    end += 1
                spans.extend(self._ascii_run_spans(source[index:end].strip(".,")))
                index = end
                continue
            greek = self._GREEK_RUN_RE.match(source, index)
            if greek is not None:
                spans.append(Span(SpanKind.SYM, greek.group(0)))
                index = greek.end()
                continue
            if character.isdigit():
                end = index + 1
                while end < len(source) and source[end].isdigit():
                    end += 1
                spans.append(Span(SpanKind.SYM, source[index:end]))
                index = end
                continue
            if character.isalpha():
                end = index + 1
                while (
                    end < len(source)
                    and source[end].isalpha()
                    and not self._HAN_RE.fullmatch(source[end])
                    and not self._GREEK_RE.fullmatch(source[end])
                    and source[end] not in self._MATH_CHARS
                ):
                    end += 1
                spans.append(Span(SpanKind.OTHER, source[index:end]))
                index = end
                continue
            index += 1
        return tuple(spans)

    def _delimited_spans(
        self,
        source: str,
        index: int,
    ) -> tuple[tuple[Span, ...], int] | None:
        delimited = self._DELIMITED_RE.match(source, index)
        if delimited is None:
            return None
        body = str(delimited.group(1) or delimited.group(2) or "").strip()
        values = self.split(body)
        if values and all(span.kind is SpanKind.SYM for span in values):
            return (Span(SpanKind.SYM, body),), delimited.end()
        return values, delimited.end()

    def _latex_span(self, source: str, index: int) -> tuple[Span, int] | None:
        latex = self._LATEX_RE.match(source, index)
        if latex is None:
            return None
        return Span(SpanKind.SYM, latex.group(0)), latex.end()

    def _han_span(self, source: str, index: int) -> tuple[Span, int] | None:
        if not self._HAN_RE.fullmatch(source[index]):
            return None
        match = self._HAN_RUN_RE.match(source, index)
        assert match is not None
        return Span(SpanKind.HAN, match.group(0)), match.end()

    def _ascii_run_spans(self, run: str) -> tuple[Span, ...]:
        if not run:
            return ()
        if any(item in self._MATH_OPERATORS for item in run) or any(
            item.isdigit() for item in run
        ):
            return (Span(self._math_kind(run), run),)
        return tuple(
            Span(
                SpanKind.SYM
                if len(word) == 1
                or (2 <= len(word) <= 6 and word.isupper())
                else SpanKind.EN,
                word,
            )
            for word in self._WORDS_RE.findall(run)
        )


class LaneIsolationGuard:
    """Drop a final FTS query that still crosses its lane's language boundary."""

    def __init__(self, splitter: SpanSplitter | None = None) -> None:
        self.splitter = splitter or SpanSplitter()

    def allows(self, query: str, language: str) -> bool:
        """Return whether the untouched query belongs to the requested lane."""
        spans = self.splitter.split(query)
        if language == "zh":
            return not any(span.kind is SpanKind.EN for span in spans)
        if language == "en":
            return not any(span.kind is SpanKind.HAN for span in spans)
        return True


class QueryText:
    """Value object exposing content, rendering, and symbol inventory for one text."""

    _FUNCTION_HAN = frozenset("的了吗呢是和与及在把被请吧么什怎")
    _STOP_WORDS = frozenset(
        "a an the of to in on for and or is are was were be what which how why "
        "when where who whom does do did explain describe define please can could "
        "would should me i you it its this that these those with about between "
        "show tell give find".split()
    )

    def __init__(self, text: str, *, splitter: SpanSplitter | None = None) -> None:
        self.text = str(text or "")
        self.spans = (splitter or SpanSplitter()).split(self.text)

    def has_content(self, language: str) -> bool:
        """Return whether the text has a content stem in ``language``."""
        if language == "zh":
            return any(
                character not in self._FUNCTION_HAN
                for span in self.spans
                if span.kind is SpanKind.HAN
                for character in span.text
            )
        if language == "en":
            return any(
                span.kind is SpanKind.EN
                and span.text.casefold() not in self._STOP_WORDS
                for span in self.spans
            )
        return False

    @property
    def symbols(self) -> frozenset[str]:
        """Return the exact symbol inventory of the text."""
        return frozenset(
            span.text for span in self.spans if span.kind is SpanKind.SYM
        )

    @property
    def has_other(self) -> bool:
        """Return whether unknown-script spans are present."""
        return any(span.kind is SpanKind.OTHER for span in self.spans)

    @property
    def content_languages(self) -> tuple[str, ...]:
        """Return content-bearing languages in stable zh/en order."""
        return tuple(
            language
            for language in ("zh", "en")
            if self.has_content(language)
        )

    @property
    def primary_language(self) -> str:
        """Return zh, en, or neutral according to the source content."""
        languages = self.content_languages
        if languages:
            return languages[0]
        return "neutral"

    def render(self, language: str) -> str:
        """Render one language plus shared symbols in source order."""
        kept: list[str] = []
        for span in self.spans:
            if span.kind is SpanKind.SYM:
                kept.append(span.text)
            elif language == "zh" and span.kind is SpanKind.HAN:
                kept.append(span.text)
            elif (
                language == "en"
                and span.kind is SpanKind.EN
                and span.text.casefold() not in self._STOP_WORDS
            ):
                kept.append(span.text)
            elif language == "neutral" and span.kind is SpanKind.OTHER:
                kept.append(span.text)
        return " ".join(part for part in kept if part).strip()


class LanguageQueryValidator:
    """Validate generated text against one lane's language and source symbols."""

    def __init__(self, language: str, question: QueryText) -> None:
        self.language = str(language or "").strip().lower()
        self.question = question
        self.warnings: list[str] = []

    def validate(self, candidate: str) -> ValidatedQuery | None:
        """Return a cleaned language query, or ``None`` when no content remains."""
        warnings: set[str] = set()
        splitter = SpanSplitter()
        kept: list[Span] = []
        for span in splitter.split(str(candidate or "")):
            if span.kind is SpanKind.SYM:
                if self.language == "en":
                    kept.append(span)
                elif span.text in self.question.symbols:
                    kept.append(span)
                else:
                    warnings.add(f"invented_symbol:{span.text}")
                continue
            if span.kind is SpanKind.HAN:
                if self.language == "zh":
                    kept.append(span)
                else:
                    warnings.add("cross_language_dropped")
                continue
            if span.kind is SpanKind.EN:
                if (
                    self.language == "en"
                    and span.text.casefold() not in QueryText._STOP_WORDS
                ):
                    kept.append(span)
                elif self.language == "zh":
                    warnings.add("cross_language_dropped")
                continue
            if span.kind is SpanKind.OTHER:
                warnings.add("unknown_language")

        rendered = QueryText("", splitter=splitter)
        rendered.spans = tuple(kept)
        text = rendered.render(self.language)
        cleaned = QueryText(text, splitter=splitter)
        if not text or not cleaned.has_content(self.language):
            warnings.add("no_content")
            result = None
        else:
            result = ValidatedQuery(text, tuple(sorted(warnings)))
        self.warnings.extend(sorted(warnings))
        return result


__all__ = [
    "LaneIsolationGuard",
    "LanguageQueryValidator",
    "QueryText",
    "Span",
    "SpanKind",
    "SpanSplitter",
    "ValidatedQuery",
    "normalize_key",
]
