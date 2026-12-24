# MIT-licensed project file (not derived from DeepTutor sources).
"""Vendor converters: vendor raw output -> v2 page elements.

Shared by the server side and the GPU container. Vendor shapes exist only in these modules.
The OvisOCR3 converter belongs to the OCR pipeline in gradus-ocr (``ocr_serving.rescan.vendors``);
this repository keeps the MinerU and PaddleOCR-VL converters used by ``ocr_incremental.cloud_http``.
"""

from .archive import VendorArchive
from .base import ConvertedPage, VendorConverter
from .mineru import MinerUVlmConverter
from .paddle import PaddleVlConverter

__all__ = [
    "ConvertedPage",
    "MinerUVlmConverter",
    "PaddleVlConverter",
    "VendorArchive",
    "VendorConverter",
]
