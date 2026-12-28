# MIT-licensed project file (not derived from DeepTutor sources).
"""Engine-independent internal OCR boundary and durable application provider."""

from importlib import import_module
from typing import Any

__all__ = [
    "OcrService",
    "StoredTask",
    "compact_ocr_storage",
    "discard_ocr_scopes",
    "discard_ocr_tasks",
    "get_ocr_service",
    "list_ocr_tasks",
]


def __getattr__(name: str) -> Any:
    """Load service exports on demand so page-preparation workers stay lightweight."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "OcrService":
        module = ".interface"
    elif name == "StoredTask":
        module = ".retention"
    else:
        module = ".factory"
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
