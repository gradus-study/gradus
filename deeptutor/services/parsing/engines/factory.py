# Modified by the Gradus project, 2026.
"""Registry for built-in and cache-only document parsers."""

from __future__ import annotations

from typing import Any, Callable

from ..base import Parser
from ..types import ParserError


def _text_only_class():
    from .text_only.engine import TextOnlyParser

    return TextOnlyParser


def _ovisocr_class():
    from .ocr_cache import OvisOcrCacheParser

    return OvisOcrCacheParser


def _paddlevl_class():
    from .ocr_cache import PaddleVlCacheParser

    return PaddleVlCacheParser


def _mineru_class():
    from .ocr_cache import MineruCacheParser

    return MineruCacheParser


_CACHE_ONLY_ENGINES = frozenset({"ovisocr", "paddlevl", "mineru"})
_ENGINE_LOADERS: dict[str, Callable[[], Any]] = {
    "text_only": _text_only_class,
    "ovisocr": _ovisocr_class,
    "paddlevl": _paddlevl_class,
    "mineru": _mineru_class,
}
KNOWN_ENGINES = frozenset(set(_ENGINE_LOADERS) - _CACHE_ONLY_ENGINES)
_ENGINE_META: dict[str, dict[str, Any]] = {
    "text_only": {
        "name": "Text-only",
        "description": (
            "Built-in plain text extraction for PDF/Office/text files. No "
            "optional parser package, no model download, no layout structure."
        ),
        "needs_local_models": False,
    }
}


def _normalize_name(name: str) -> str:
    return (name or "").strip().lower().replace("-", "_").replace(" ", "_")


def get_parser(name: str) -> Parser:
    """Return an engine instance for ``name`` (raises if unknown)."""
    loader = _ENGINE_LOADERS.get(_normalize_name(name))
    if loader is None:
        raise ParserError(f"Unknown document-parsing engine: {name!r}")
    return loader()()


def is_engine_available(name: str) -> bool:
    loader = _ENGINE_LOADERS.get(_normalize_name(name))
    if loader is None:
        return False
    try:
        return bool(loader().is_available())
    except Exception:
        return False


def list_engines() -> list[dict[str, Any]]:
    """Describe selectable engines for settings without importing dependencies."""
    return [
        {
            "id": engine_id,
            **meta,
            "available": is_engine_available(engine_id),
        }
        for engine_id, meta in _ENGINE_META.items()
    ]


__all__ = ["KNOWN_ENGINES", "get_parser", "is_engine_available", "list_engines"]
