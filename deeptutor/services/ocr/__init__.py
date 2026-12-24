# MIT-licensed project file (not derived from DeepTutor sources).
"""Engine-independent internal OCR boundary and durable application provider."""

from .factory import (
    compact_ocr_storage,
    discard_ocr_scopes,
    discard_ocr_tasks,
    get_ocr_service,
    list_ocr_tasks,
)
from .interface import OcrService
from .retention import StoredTask

__all__ = [
    "OcrService",
    "StoredTask",
    "compact_ocr_storage",
    "discard_ocr_scopes",
    "discard_ocr_tasks",
    "get_ocr_service",
    "list_ocr_tasks",
]
