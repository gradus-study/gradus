"""The library search: finds material in a library's books over its page-located full-text index."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from .config import LibrarySearchConfig
from .pipeline import LibrarySearchPipeline

__all__ = ["LibrarySearchConfig", "LibrarySearchPipeline"]
