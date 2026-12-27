"""Compatibility imports for catalog callers outside the evidence context.

Catalog implementation lives in ``book_catalog``; no retrieval fallback is exposed.
"""

from .book_catalog import (
    _CATALOG_RULE_VERSION,
    DocumentSectionCatalog,
    TreeCatalogBuilder,
    TreeDocument,
    TreeSection,
)

__all__ = [
    "DocumentSectionCatalog",
    "TreeCatalogBuilder",
    "TreeDocument",
    "TreeSection",
    "_CATALOG_RULE_VERSION",
]
