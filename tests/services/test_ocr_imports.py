"""OCR page preparation must not initialize the recognition service in a fresh worker."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


def test_preparing_worker_import_does_not_load_recognition_services():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, json; import deeptutor.services.ocr.prepare; "
            "print(json.dumps(sorted(sys.modules)))",
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = set(json.loads(result.stdout))
    assert "deeptutor.services.ocr.prepare" in loaded
    unwanted = {
        "deeptutor.services.ocr.factory",
        "deeptutor.services.ocr.provider",
        "deeptutor.services.ocr.billing",
        "deeptutor.services.ocr.engines",
        "deeptutor.services.ocr.retention",
    } & loaded
    assert unwanted == set(), f"Page preparation loaded recognition services: {sorted(unwanted)}"


def test_public_service_exports_keep_their_original_objects():
    import deeptutor.services.ocr as ocr
    from deeptutor.services.ocr import factory, interface, retention

    assert ocr.OcrService is interface.OcrService
    assert ocr.StoredTask is retention.StoredTask
    assert ocr.compact_ocr_storage is factory.compact_ocr_storage
    assert ocr.discard_ocr_scopes is factory.discard_ocr_scopes
    assert ocr.discard_ocr_tasks is factory.discard_ocr_tasks
    assert ocr.get_ocr_service is factory.get_ocr_service
    assert ocr.list_ocr_tasks is factory.list_ocr_tasks
    with pytest.raises(AttributeError, match="has no attribute 'unknown_export'"):
        getattr(ocr, "unknown_export")
