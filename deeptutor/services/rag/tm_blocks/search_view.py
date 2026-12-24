"""Deterministic search-view derivation for tm_blocks chunk content."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import html
import re
import unicodedata


class LatexSimplifier:
    """Turn chunk-safe LaTeX fragments into stable lexical text."""

    _FONT_COMMANDS = (
        "mathcal|mathbb|mathbf|mathrm|mathit|mathsf|mathfrak|text|textbf|"
        "textit|operatorname|boldsymbol|bm"
    )
    _SPACING_COMMANDS = (
        "left|right|big|Big|bigg|Bigg|bigl|bigr|quad|qquad|displaystyle|"
        "textstyle|scriptstyle|scriptscriptstyle|limits|nolimits|hfill"
    )
    _SYMBOL_SPACING = re.compile(r"\\[,;:! ]")

    def simplify(self, value: str) -> str:
        """Simplify already-isolated math without requiring balanced syntax."""
        text = str(value)
        text = re.sub(
            r"\\(?:hspace|vspace)\s*\{[^{}]*\}",
            " ",
            text,
        )
        text = re.sub(
            r"\\(?:hspace|vspace)\s*\{[^}]*\Z",
            " ",
            text,
        )
        text = re.sub(
            r"\\(?:begin|end)\s*\{[^{}]*\}",
            " ",
            text,
        )
        text = re.sub(
            r"\\(?:begin|end)\s*\{[^}]*\Z",
            " ",
            text,
        )
        previous = None
        while previous != text:
            previous = text
            text = re.sub(
                r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}",
                r" \1 \2 ",
                text,
            )
            text = re.sub(
                r"\\sqrt\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}",
                r" \1 ",
                text,
            )
        text = re.sub(
            rf"\\(?:{self._FONT_COMMANDS})\s*\{{([^{{}}]*)\}}\s*\(([^()]*)\)",
            r" \1 \2 ",
            text,
        )
        text = re.sub(rf"\\(?:{self._FONT_COMMANDS})\b", " ", text)
        text = re.sub(rf"\\(?:{self._SPACING_COMMANDS})\b", " ", text)
        text = self._SYMBOL_SPACING.sub(" ", text)
        text = re.sub(r"\\([A-Za-z]+)", r" \1 ", text)
        text = text.replace("\\$", "$")
        text = re.sub(r"\\(?:\\|\s)", " ", text)
        text = re.sub(r"[\^_{}&<>]", " ", text)
        text = text.replace("\\", " ")
        return re.sub(r"\s+", " ", text).strip()


class HtmlTextExtractor:
    """Reduce table-oriented HTML fragments to their visible cell text."""

    _VISIBLE_HTML_TAGS = (
        "table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col|br|"
        "b|strong|i|em|span|p|div|ul|ol|li|code|pre|sub|sup|img"
    )
    _INCOMPLETE_HTML_TAGS = (
        "table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col|br|"
        "strong|em|span|div|ul|ol|li|code|pre|sub|sup|img"
    )
    _ATTRIBUTE = (
        r"""[^\s=<>/]+(?:\s*=\s*)"""
        r"""(?:"[^"<]*"|'[^'<]*'|[^\s"'<>]+)"""
    )
    _COMPLETE_TAG = re.compile(
        rf"""
        <
        (?:
            /(?:{_VISIBLE_HTML_TAGS})(?:\s*)>
            |
            (?:{_VISIBLE_HTML_TAGS})
            (?:
                \s*/?>
                |
                \s+{_ATTRIBUTE}(?:\s+{_ATTRIBUTE})*\s*/?>
            )
        )
        """,
        flags=re.IGNORECASE | re.VERBOSE,
    )
    # Possessive quantifiers (Python 3.11+) keep this linear: with nested ``*``
    # over ``+`` the original form backtracked exponentially when the tail did
    # not end the string. The groups are atomic and their branches start with
    # disjoint characters, so the accepted language is unchanged.
    _INCOMPLETE_TAG = re.compile(
        rf"""
        </?(?:{_INCOMPLETE_HTML_TAGS})(?=[\s/>]|\Z)
        (?:
            (?:[^<>"']++|"[^"<]*+"|'[^'<]*+')*+
            (?:"[^"<]*+\Z|'[^'<]*+\Z|[^<>"']*+)
        )?+
        \Z
        """,
        flags=re.IGNORECASE | re.VERBOSE,
    )

    def extract(self, value: str) -> str:
        text = self._COMPLETE_TAG.sub(" ", value)
        text = self._INCOMPLETE_TAG.sub("", text)
        return html.unescape(text)


class SearchViewBuilder:
    """Build the versioned search view from one chunk's original-view text."""

    name = "search_view"
    version = "1"

    _IMAGE_PATH = re.compile(
        r"(?:\.\.?/)?images/[^\s)\]}>]+?\.(?:jpe?g|png|gif|webp|svg)\b",
        flags=re.IGNORECASE,
    )
    _MARKDOWN_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)", flags=re.DOTALL)

    def __init__(
        self,
        *,
        latex: LatexSimplifier | None = None,
        html_text: HtmlTextExtractor | None = None,
    ) -> None:
        self.latex = latex or LatexSimplifier()
        self.html_text = html_text or HtmlTextExtractor()

    def _plain(self, value: str) -> str:
        text = self.html_text.extract(value.replace("\\$", "$"))
        if re.search(r"\\[A-Za-z]+|[\^_]", text):
            return self.latex.simplify(text)
        return re.sub(r"[<>]", " ", text)

    def _math(self, value: str) -> str:
        pieces: list[str] = []
        text_start = 0
        index = 0
        while index < len(value):
            if value[index] == "\\" and index + 1 < len(value) and value[index + 1] == "$":
                index += 2
                continue
            if value[index] != "$":
                index += 1
                continue
            delimiter = "$$" if value.startswith("$$", index) else "$"
            start = index
            closing = index + len(delimiter)
            while closing < len(value):
                if (
                    value[closing] == "\\"
                    and closing + 1 < len(value)
                    and value[closing + 1] == "$"
                ):
                    closing += 2
                    continue
                if value.startswith(delimiter, closing):
                    break
                closing += 1
            if start > text_start:
                pieces.append(self._plain(value[text_start:start]))
            if closing >= len(value):
                following = value[start + len(delimiter) :]
                if delimiter == "$" and following[:1].isdigit():
                    literal = html.unescape(following.replace("\\$", "$"))
                    pieces.append(f"${literal}")
                else:
                    pieces.append(self.latex.simplify(html.unescape(following)))
                text_start = len(value)
                break
            pieces.append(
                self.latex.simplify(
                    html.unescape(value[start + len(delimiter) : closing])
                )
            )
            index = closing + len(delimiter)
            text_start = index
        if text_start < len(value):
            pieces.append(self._plain(value[text_start:]))
        return " ".join(pieces)

    def build(self, text: str) -> str:
        """Derive a search view while tolerating chunk-truncated syntax."""
        value = unicodedata.normalize("NFKC", str(text or ""))
        value = self._IMAGE_PATH.sub("", value)
        value = self._MARKDOWN_IMAGE.sub(r"\1", value)
        value = self._math(value)
        return re.sub(r"\s+", " ", value).strip()


__all__ = ["HtmlTextExtractor", "LatexSimplifier", "SearchViewBuilder"]
