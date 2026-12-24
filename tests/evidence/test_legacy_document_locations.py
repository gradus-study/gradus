"""Legacy inventory behavior retained independently of learning's catalog consumer."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.kb_catalog.books import (
    OCR_EXCLUDED,
    BookCatalog,
    CatalogRequest,
    LibraryRow,
    OcrQueue,
)


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    rows = []
    for name in ("a", "b"):
        (tmp_path / name / "raw" / "nested").mkdir(parents=True)
        rows.append(
            LibraryRow(
                kb_id=f"admin:kb:{name}",
                name=name,
                source="admin",
                read_only=False,
                available=True,
                base_dir=tmp_path,
                queue_key=name,
            )
        )
    monkeypatch.setattr(BookCatalog, "_libraries", lambda self: rows)
    return tmp_path, rows


@pytest.mark.parametrize("is_admin", [False, True])
def test_document_locations_respects_ocr_exclusions(libraries, monkeypatch, is_admin):
    root, rows = libraries
    for name in ("a", "b"):
        (root / name / "raw" / "same.pdf").write_bytes(b"synthetic")
    (root / "a" / "raw" / "excluded.pdf").write_bytes(b"synthetic")
    calls = []

    def queue_rows(queue_key):
        calls.append(queue_key)
        if queue_key == "a":
            return [
                SimpleNamespace(state=OCR_EXCLUDED, name=key)
                for key in ("same.pdf", "excluded.pdf")
            ]
        return [SimpleNamespace(state="ingested", name="same.pdf")]

    monkeypatch.setattr(OcrQueue, "for_scope", queue_rows)
    catalog = BookCatalog(is_admin=is_admin, user_id="learner", request=CatalogRequest())

    assert catalog.document_locations({"same.pdf", "excluded.pdf"}) == {
        "same.pdf": [row.kb_id for row in rows] if is_admin else [rows[1].kb_id],
        "excluded.pdf": [rows[0].kb_id] if is_admin else [],
    }
    assert calls == ([] if is_admin else ["a", "b"])


def test_document_locations_propagates_permission_errors(libraries, monkeypatch):
    root, _ = libraries
    raw = root / "a" / "raw"
    original = Path.resolve

    def resolve(path, *args, **kwargs):
        if path == raw:
            raise PermissionError("Synthetic unreadable inventory")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    catalog = BookCatalog(is_admin=True, user_id="admin", request=CatalogRequest())
    with pytest.raises(PermissionError):
        catalog.document_locations({"unique.pdf"})
