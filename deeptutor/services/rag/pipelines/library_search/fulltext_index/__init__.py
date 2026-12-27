"""The library search's full-text index: one SQLite FTS5 index per library, page by page."""
# MIT-licensed project file (not derived from DeepTutor sources).

from .pipeline import FulltextIndex

__all__ = ["FulltextIndex"]
