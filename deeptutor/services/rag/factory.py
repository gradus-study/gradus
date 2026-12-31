# Modified by the Gradus project, 2026.
"""Factory for the supported library-search retrieval pipeline."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

LIBRARY_SEARCH_PROVIDER = "library_search"
DEFAULT_PROVIDER = LIBRARY_SEARCH_PROVIDER
NEW_KB_DEFAULT_PROVIDER = LIBRARY_SEARCH_PROVIDER
KNOWN_PROVIDERS = frozenset({LIBRARY_SEARCH_PROVIDER})
_PIPELINE_CACHE: Dict[Tuple[Optional[str], str], Any] = {}


def normalize_provider_name(name: Optional[str] = None) -> str:
    """Return the core provider, defaulting unknown persisted values."""
    candidate = (name or "").strip().lower()
    return candidate if candidate in KNOWN_PROVIDERS else DEFAULT_PROVIDER


def resolve_provider_name(name: Optional[str]) -> str:
    """Normalize a requested provider and reject unknown names."""
    candidate = (name or "").strip().lower()
    if candidate in KNOWN_PROVIDERS:
        return candidate
    available = ", ".join(sorted(KNOWN_PROVIDERS))
    raise ValueError(f"Unknown RAG provider: {name!r}. Available providers: {available}")


def version_matches_provider(entry: dict[str, Any], provider: Optional[str]) -> bool:
    """Return whether a version entry belongs to the core provider."""
    resolved = normalize_provider_name(provider)
    entry_provider = str(entry.get("provider") or "").strip().lower()
    signature = str(entry.get("signature") or "").strip().lower()
    return entry_provider == resolved or signature == resolved


def _build_pipeline(provider: str, kb_base_dir: Optional[str], **kwargs: Any):
    if provider != LIBRARY_SEARCH_PROVIDER:
        raise ValueError(f"Unknown RAG provider: {provider}")
    from .pipelines.library_search.pipeline import LibrarySearchPipeline

    if kb_base_dir is not None:
        kwargs.setdefault("kb_base_dir", kb_base_dir)
    return LibrarySearchPipeline(**kwargs)


def get_pipeline(
    name: str = DEFAULT_PROVIDER,
    kb_base_dir: Optional[str] = None,
    **kwargs: Any,
):
    """Return a cached core library-search pipeline."""
    provider = resolve_provider_name(name)
    if kwargs:
        return _build_pipeline(provider, kb_base_dir, **kwargs)
    cache_key = (kb_base_dir, provider)
    if cache_key not in _PIPELINE_CACHE:
        _PIPELINE_CACHE[cache_key] = _build_pipeline(provider, kb_base_dir)
    return _PIPELINE_CACHE[cache_key]


def list_pipelines() -> List[Dict[str, Any]]:
    """Describe the supported retrieval pipeline for the UI."""
    return [
        {
            "id": LIBRARY_SEARCH_PROVIDER,
            "name": "Library search",
            "description": (
                "Finds material in your books and documents: every page goes into a full-text "
                "index, the search matches both the words and the meaning, ranks what it finds "
                "and checks that it fits the question. Each source points to its page. "
                "Needs no other service."
            ),
            "configured": True,
            "requires_api_key": False,
        }
    ]


__all__ = [
    "DEFAULT_PROVIDER",
    "LIBRARY_SEARCH_PROVIDER",
    "KNOWN_PROVIDERS",
    "get_pipeline",
    "list_pipelines",
    "normalize_provider_name",
    "resolve_provider_name",
    "version_matches_provider",
]
