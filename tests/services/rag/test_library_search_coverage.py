"""Coverage reports backed by the real library-search read interface."""

from __future__ import annotations

from pathlib import Path
import socket

import pytest

from deeptutor.services.rag import library_copies
from deeptutor.services.rag.library_search_client import LibrarySearchServiceError
from deeptutor.services.rag.pipelines.library_search.coverage import (
    audit_kb_coverage,
    indexed_and_unread_documents,
)
from tests._support.library_seed import seed_library


def test_service_inventory_matches_registered_raw_documents(tmp_path: Path, library_search) -> None:
    root = tmp_path / "books"
    seed_library(
        root,
        library_search.fresh_label(),
        {"alpha.md": "# Alpha\n\nSynthetic alpha.", "nested/beta.txt": "Synthetic beta."},
    )

    result = audit_kb_coverage(root)

    assert result["status"] == "complete"
    assert result["source_documents"] == 2
    assert result["indexed_documents"] == 2
    assert result["covered_documents"] == 2
    assert result["missing_document_keys"] == []


def test_service_inventory_reports_a_new_raw_document_as_unread(
    tmp_path: Path, library_search
) -> None:
    root = tmp_path / "books"
    seed_library(root, library_search.fresh_label(), {"alpha.md": "Synthetic alpha."})
    (root / "raw" / "later.md").write_text("Not indexed yet.", encoding="utf-8")

    present, unread, unsupported = indexed_and_unread_documents(root)

    assert present == ["alpha.md"]
    assert unread == 1
    assert unsupported == 0


def test_shared_seed_helper_writes_registry_and_real_service_rows(
    tmp_path: Path, library_search
) -> None:
    root = tmp_path / "books"
    ids = seed_library(
        root,
        library_search.fresh_label(),
        {"synthetic.md": "# Synthetic heading\n\nSynthetic body."},
    )

    result = audit_kb_coverage(root)

    assert result["covered_documents"] == 1
    assert result["missing_document_keys"] == []
    assert ids["synthetic.md"]


def test_service_outage_is_not_reported_as_unread_material(
    tmp_path: Path, library_search, monkeypatch
) -> None:
    root = tmp_path / "books"
    seed_library(root, library_search.fresh_label(), {"alpha.md": "Synthetic alpha."})
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL", f"http://127.0.0.1:{port.getsockname()[1]}"
        )
        with pytest.raises(LibrarySearchServiceError):
            indexed_and_unread_documents(root)


def test_library_copy_search_reports_service_outage(
    tmp_path: Path, library_search, monkeypatch
) -> None:
    root = tmp_path / "books"
    seed_library(root, library_search.fresh_label(), {"alpha.md": "Synthetic alpha."})
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv(
            "LIBRARY_SEARCH_SERVICE_URL", f"http://127.0.0.1:{port.getsockname()[1]}"
        )
        with pytest.raises(LibrarySearchServiceError):
            library_copies._searchable(root)


def test_audit_kb_coverage_reports_schema_mismatch_on_index_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "books"
    (root / "raw").mkdir(parents=True)
    (root / "raw" / "alpha.md").write_text("Synthetic alpha.", encoding="utf-8")

    def boom(_root: Path) -> set[str]:
        raise RuntimeError("broken index")

    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.library_search.coverage._indexed_documents",
        boom,
    )
    result = audit_kb_coverage(root)
    assert result["status"] == "schema_mismatch"
    assert result["detail"] == "broken index"
    assert result["missing_document_keys"] == ["alpha.md"]
