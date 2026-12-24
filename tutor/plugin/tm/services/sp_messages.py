"""XML building blocks of the model user messages.

Inputs are tags holding data, and an empty value is an empty tag with ``status="empty"``. This module only
lays the data out; it holds no instructions.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Tuple


class XmlText:
    """XML escaping for data placed inside input tags: the message stays well-formed XML, and text never opens
    or closes a tag (``a < b``, ``x<3`` and ``&`` included)."""

    @staticmethod
    def text(value: Any) -> str:
        """Element text: ``&``, ``<`` and ``>`` escaped."""
        text = str(value if value is not None else "")
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    @staticmethod
    def attr(value: Any) -> str:
        """A double-quoted attribute value: ``&``, ``<`` and ``"`` escaped, line breaks as spaces."""
        text = str(value if value is not None else "")
        return (text.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")
                .replace("\r", " ").replace("\n", " "))

    @classmethod
    def attrs(cls, pairs: Iterable[Tuple[str, Any]]) -> str:
        return "".join(f' {key}="{cls.attr(value)}"' for key, value in pairs if value is not None)

    @classmethod
    def element(cls, tag: str, body: Any, attrs: Iterable[Tuple[str, Any]] = (), *, raw: bool = False) -> str:
        """``<tag a="…">body</tag>``; an empty body gives ``<tag status="empty"/>``."""
        attr_text = cls.attrs(attrs)
        content = str(body if body is not None else "")
        if not content.strip():
            return f'<{tag}{attr_text} status="empty"/>'
        return f"<{tag}{attr_text}>{content if raw else cls.text(content)}</{tag}>"


class SourceEntries:
    """``[来源: …]`` source strings as ``(locator, body)``."""

    _HEADER = re.compile(r"^\[(?:S:\d+\|)?来源: ([^\]]*)\]\s*")
    _NUMBERED = re.compile(r"^\[S:\d+\]\s*")

    @classmethod
    def parse(cls, source: str) -> Tuple[str, str]:
        """``(locator, body)`` of one source string; a web page's locator is its address."""
        text = str(source or "")
        match = cls._HEADER.match(text)
        if not match:
            return "", cls._NUMBERED.sub("", text, count=1)
        header, body = match.group(1).strip(), text[match.end():]
        if header.startswith("web|"):
            return header[4:].strip(), body
        return header.split(";", 1)[0].strip(), body


class TurnLanguage:
    """The answer language for ``<output_language>``; anything else falls back to ``zh``."""

    CODES = ("en", "zh", "fr", "de", "uk", "pl", "pt", "vi", "tr", "ja")
    DEFAULT = "zh"

    @classmethod
    def code(cls, value: Any) -> str:
        head = re.split(r"[-_]", str(value or "").strip().lower(), maxsplit=1)[0]
        return head if head in cls.CODES else cls.DEFAULT


__all__ = ["SourceEntries", "TurnLanguage", "XmlText"]
