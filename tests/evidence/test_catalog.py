# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from deeptutor.core.errors import AccessError
from deeptutor.evidence import catalog
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.tools.rag_tool import rag_search


def _install_catalog_stubs(
    monkeypatch: Any,
    tmp_path: Path,
    *,
    document_keys: tuple[str, ...] = ("algebra.pdf",),
) -> None:
    visible_rows = [{"id": "admin:kb:visible", "name": "visible"}]
    resource = SimpleNamespace(name="visible", base_dir=tmp_path)
    manifest = SimpleNamespace(
        enumerable=True,
        matched=len(document_keys),
        documents=tuple(SimpleNamespace(name=key) for key in document_keys),
    )

    def resolve_manifest(_kb: str, *, limit: int, pattern: str = ""):
        assert pattern == ""
        return SimpleNamespace(
            enumerable=True,
            matched=len(document_keys),
            documents=manifest.documents[:limit],
        )

    monkeypatch.setattr(catalog, "list_visible_knowledge_bases", lambda: visible_rows)
    monkeypatch.setattr(catalog, "resolve_kb", lambda *_args, **_kwargs: resource)
    monkeypatch.setattr(catalog, "resolve_kb_manifest", resolve_manifest)
    (tmp_path / "visible").mkdir(exist_ok=True)
    (tmp_path / "visible" / "doc_meta.json").write_text(
        json.dumps(
            {
                "algebra.pdf": {"bib": {"display_label": "Algebra"}},
            }
        ),
        encoding="utf-8",
    )


def test_list_books_uses_only_visible_knowledge_bases(monkeypatch: Any, tmp_path: Path) -> None:
    _install_catalog_stubs(
        monkeypatch,
        tmp_path,
        document_keys=("algebra.pdf", "geometry.pdf"),
    )

    books = catalog.list_books()

    assert books == [
        catalog.BookEntry("admin:kb:visible", "algebra.pdf", "Algebra"),
        catalog.BookEntry("admin:kb:visible", "geometry.pdf", ""),
    ]


def test_book_info_returns_none_for_unknown_document(monkeypatch: Any, tmp_path: Path) -> None:
    _install_catalog_stubs(monkeypatch, tmp_path)

    assert catalog.book_info("admin:kb:visible", "missing.pdf") is None
    assert catalog.book_info("admin:kb:hidden", "algebra.pdf") is None


def test_book_info_projects_persisted_toc_shape(monkeypatch: Any, tmp_path: Path) -> None:
    _install_catalog_stubs(monkeypatch, tmp_path)
    sections = (
        {"title": "Chapter 1", "level": 1, "start_page": 0},
        {"title": "Summary", "level": 2, "start_page": None},
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.cheap_first.book_catalog.TreeCatalogBuilder"
        ".cached_document_sections",
        lambda _resource, _key: SimpleNamespace(sections=sections),
    )

    info = catalog.book_info("admin:kb:visible", "algebra.pdf")

    assert info == catalog.BookInfo(
        knowledge_base="admin:kb:visible",
        document_key="algebra.pdf",
        title="Algebra",
        toc=(
            catalog.TocEntry("Chapter 1", 1, 0),
            catalog.TocEntry("Summary", 2, None),
        ),
    )


@pytest.mark.parametrize("authors", [[" Author A ", "Author B", "", None], " Author A ", None])
def test_list_books_populates_bibliographic_metadata(monkeypatch, tmp_path, authors):
    _install_catalog_stubs(monkeypatch, tmp_path, document_keys=("algebra.pdf", "no-bib.pdf"))
    (tmp_path / "visible" / "doc_meta.json").write_text(
        json.dumps(
            {
                "algebra.pdf": {
                    "bib": {
                        "display_label": "Algebra",
                        "kind": "book",
                        "discipline": "math",
                        "authors": authors,
                    }
                },
                "hidden.pdf": {"bib": {"display_label": "Hidden"}},
            }
        ),
        encoding="utf-8",
    )

    books = catalog.list_books()

    expected_authors = (
        ("Author A", "Author B") if isinstance(authors, list) else ("Author A",) if authors else ()
    )
    assert books == [
        catalog.BookEntry(
            "admin:kb:visible", "algebra.pdf", "Algebra", "book", "math", expected_authors
        ),
        catalog.BookEntry("admin:kb:visible", "no-bib.pdf", ""),
    ]


@pytest.mark.parametrize("et_al", [True, False, None])
def test_list_books_projects_the_et_al_marker(monkeypatch, tmp_path, et_al):
    _install_catalog_stubs(monkeypatch, tmp_path)
    bib = {"display_label": "Algebra", "authors": ["Author A"]}
    if et_al is not None:
        bib["authors_et_al"] = et_al
    (tmp_path / "visible" / "doc_meta.json").write_text(
        json.dumps({"algebra.pdf": {"bib": bib}}), encoding="utf-8"
    )

    [book] = catalog.list_books()

    assert book.authors == ("Author A",)
    assert book.authors_et_al is bool(et_al)


def test_list_libraries_includes_empty_and_excludes_subagent_and_invisible(monkeypatch, tmp_path):
    entries = {
        "visible": {"source": "user", "purpose": "textbook", "discipline": "math"},
        "empty": {"type": "linked", "purpose": "manual", "discipline": "engineering"},
        "subagent": {"type": "subagent"},
        "hidden": {"purpose": "textbook"},
        "revoked": {"purpose": "textbook"},
    }
    for name in entries:
        (tmp_path / name).mkdir()
    (tmp_path / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": entries}), encoding="utf-8"
    )
    manager = KnowledgeBaseManager(tmp_path)
    monkeypatch.setattr(catalog, "manager_for_resource", lambda resource: manager)
    rows = [
        {"id": f"admin:kb:{name}"}
        for name in ("visible", "empty", "subagent", "revoked", "unregistered")
    ]
    monkeypatch.setattr(catalog, "list_visible_knowledge_bases", lambda: rows)
    resolved = []

    def resolve(kb, *, require_write):
        assert require_write is False
        assert kb != "admin:kb:hidden"
        name = kb.removeprefix("admin:kb:")
        resolved.append(name)
        if name == "revoked":
            raise AccessError(status_code=403, detail="No longer visible")
        return SimpleNamespace(name=name, base_dir=tmp_path, source="admin")

    monkeypatch.setattr(catalog, "resolve_kb", resolve)
    manifest = Mock(side_effect=AssertionError("Library listing must not require documents"))
    monkeypatch.setattr(catalog, "resolve_kb_manifest", manifest)

    assert catalog.list_libraries() == [
        catalog.LibraryEntry("admin:kb:visible", "visible", "user", "textbook", "math", None),
        catalog.LibraryEntry("admin:kb:empty", "empty", "admin", "manual", "engineering", "linked"),
    ]
    assert resolved == ["visible", "empty", "subagent", "revoked", "unregistered"]
    manifest.assert_not_called()


def test_list_books_still_skips_empty_libraries(monkeypatch, tmp_path):
    _install_catalog_stubs(monkeypatch, tmp_path, document_keys=())

    assert catalog.list_books() == []


def _install_document_stubs(monkeypatch, tmp_path):
    _install_catalog_stubs(monkeypatch, tmp_path, document_keys=("sample.txt",))
    path = tmp_path / "visible" / "sample.txt"
    path.write_text("Synthetic document text", encoding="utf-8")
    resolver = Mock(return_value=path)
    monkeypatch.setattr(catalog, "resolve_kb_document_path", resolver)
    extractor = AsyncMock(return_value="Synthetic document text")
    monkeypatch.setattr(
        "deeptutor.utils.document_extractor.extract_text_from_path_isolated", extractor
    )
    return path, resolver, extractor


def test_document_text_truncates_and_uses_isolated_extractor(monkeypatch, tmp_path):
    path, resolver, extractor = _install_document_stubs(monkeypatch, tmp_path)

    assert catalog.document_text("admin:kb:visible", "sample.txt", max_chars=9) == "Synthetic"

    resolver.assert_called_once_with("admin:kb:visible", "sample.txt")
    extractor.assert_awaited_once_with(path, max_chars=9, timeout=60.0)


def test_document_text_extracts_synthetic_file_in_isolated_process(monkeypatch, tmp_path):
    _install_catalog_stubs(monkeypatch, tmp_path, document_keys=("sample.txt",))
    path = tmp_path / "visible" / "sample.txt"
    path.write_text("Synthetic document text", encoding="utf-8")
    monkeypatch.setattr(catalog, "resolve_kb_document_path", lambda _kb, _key: path)

    assert catalog.document_text("admin:kb:visible", "sample.txt", max_chars=9) == "Synthetic"


@pytest.mark.asyncio
async def test_document_text_supports_callers_with_running_event_loop(monkeypatch, tmp_path):
    path, _, extractor = _install_document_stubs(monkeypatch, tmp_path)

    assert catalog.document_text("admin:kb:visible", "sample.txt", max_chars=9) == "Synthetic"
    extractor.assert_awaited_once_with(path, max_chars=9, timeout=60.0)


def test_document_text_is_authorized_by_the_document_path_check_alone(monkeypatch, tmp_path):
    path, resolver, extractor = _install_document_stubs(monkeypatch, tmp_path)
    # A Casdoor account id or an explicit learning source is absent from the
    # ambient visible list; the facade's path check is what authorizes it.
    monkeypatch.setattr(
        catalog,
        "list_visible_knowledge_bases",
        Mock(side_effect=AssertionError("document_text must not narrow the facade check")),
    )

    assert catalog.document_text("account:d:kb:own", "sample.txt", max_chars=9) == "Synthetic"
    resolver.assert_called_once_with("account:d:kb:own", "sample.txt")

    resolver.reset_mock(return_value=True)
    resolver.return_value = None
    extractor.reset_mock()
    with pytest.raises(catalog.DocumentUnavailable):
        catalog.document_text("admin:kb:hidden", "sample.txt", max_chars=100)
    extractor.assert_not_called()


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_document_text_rejects_empty_text(monkeypatch, tmp_path, text):
    _, _, extractor = _install_document_stubs(monkeypatch, tmp_path)
    extractor.return_value = text

    with pytest.raises(catalog.DocumentUnavailable):
        catalog.document_text("admin:kb:visible", "sample.txt", max_chars=100)


@pytest.mark.parametrize("failure", [PermissionError("Unreadable"), TimeoutError("Timed out")])
def test_document_text_wraps_extraction_errors(monkeypatch, tmp_path, failure):
    _, _, extractor = _install_document_stubs(monkeypatch, tmp_path)
    extractor.side_effect = failure

    with pytest.raises(catalog.DocumentUnavailable) as caught:
        catalog.document_text("admin:kb:visible", "sample.txt", max_chars=100)

    assert caught.value.__cause__ is failure


@pytest.mark.parametrize("failure", [None, AccessError(status_code=403, detail="Denied")])
def test_document_text_rejects_unavailable_document(monkeypatch, tmp_path, failure):
    _, resolver, extractor = _install_document_stubs(monkeypatch, tmp_path)
    resolver.return_value = None
    resolver.side_effect = failure

    with pytest.raises(catalog.DocumentUnavailable):
        catalog.document_text("admin:kb:visible", "missing.txt", max_chars=100)

    extractor.assert_not_called()


@pytest.mark.parametrize("max_chars", [0, -1])
def test_document_text_requires_positive_limit(monkeypatch, tmp_path, max_chars):
    _, resolver, extractor = _install_document_stubs(monkeypatch, tmp_path)

    with pytest.raises(ValueError, match="max_chars"):
        catalog.document_text("admin:kb:visible", "sample.txt", max_chars=max_chars)

    resolver.assert_not_called()
    extractor.assert_not_called()


def test_resolve_source_page_projects_verified_page_and_drops_file_url(monkeypatch, tmp_path):
    from deeptutor.services.rag import source_pages

    source_path = tmp_path / "synthetic.pdf"
    source_path.write_bytes(b"synthetic PDF bytes")
    digest = sha256(source_path.read_bytes()).hexdigest()
    ref = source_pages.SourceRef(
        kb_ref="Visible KB",
        document_key="synthetic.pdf",
        source_digest=digest,
        page_index=2,
        page_label="iii",
    )
    monkeypatch.setattr(
        "deeptutor.access.knowledge.resolve_kb_document_path",
        lambda kb, key: source_path if (kb, key) == ("Visible KB", "synthetic.pdf") else None,
    )

    page = catalog.resolve_source_page({"source_ref": ref.model_dump()})

    assert page == catalog.SourcePage(
        knowledge_base="Visible KB",
        document_key="synthetic.pdf",
        page=3,
        title="synthetic.pdf · PDF page 3",
        preview_url=(
            "/api/knowledge-bases/Visible%20KB/source-page?"
            "source_path=synthetic.pdf&source_hash=" + digest + "&page=3"
        ),
        source_ref=ref.model_dump(),
    )
    assert not hasattr(page, "url")


def test_resolve_source_page_rejects_changed_document_digest(monkeypatch, tmp_path):
    from deeptutor.services.rag import source_pages

    source_path = tmp_path / "synthetic.pdf"
    source_path.write_bytes(b"new synthetic PDF bytes")
    ref = source_pages.SourceRef(
        kb_ref="Visible KB",
        document_key="synthetic.pdf",
        source_digest=sha256(b"old synthetic PDF bytes").hexdigest(),
        page_index=0,
    )
    monkeypatch.setattr(
        "deeptutor.access.knowledge.resolve_kb_document_path", lambda _kb, _key: source_path
    )

    # The resolver's learner-facing reason survives the catalog boundary.
    with pytest.raises(catalog.SourceUnavailable, match="source document has changed"):
        catalog.resolve_source_page({"source_ref": ref.model_dump()})


@pytest.mark.parametrize("ref", [{}, {"source_ref": None}, {"source_ref": {"kb_ref": "kb"}}])
def test_resolve_source_page_flags_malformed_reference_before_resolving(monkeypatch, ref):
    resolver = Mock()
    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_document_path", resolver)

    with pytest.raises(catalog.MalformedSourceReference):
        catalog.resolve_source_page(ref)

    resolver.assert_not_called()


@pytest.mark.parametrize("denied", [False, True], ids=["invisible", "revoked"])
def test_resolve_source_page_rejects_invisible_or_revoked_source(monkeypatch, denied):
    resolver = Mock(return_value=None)
    if denied:
        resolver.side_effect = AccessError(status_code=403, detail="Revoked")
    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_document_path", resolver)

    with pytest.raises(catalog.SourceUnavailable):
        catalog.resolve_source_page(
            {
                "source_ref": {
                    "kb_ref": "Invisible KB",
                    "document_key": "synthetic.pdf",
                    "source_digest": "a" * 64,
                    "page_index": 0,
                }
            }
        )


@pytest.fixture
def synthetic_visual_kb(monkeypatch, tmp_path):
    from tests._support.pdf_fixtures import PDFBuilder

    monkeypatch.setattr("deeptutor.services.workspace.context.workspace_url", lambda url: url)
    kb_dir = tmp_path / "external-visible"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    path = raw / "synthetic.pdf"
    document = PDFBuilder()
    sheet = document.add_page(width=200, height=200)
    sheet.text((20, 160), "Synthetic source page")
    document.write(path)
    (tmp_path / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"visible": {"type": "linked", "external_path": str(kb_dir)}}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        catalog,
        "resolve_kb",
        lambda _kb, **_kwargs: SimpleNamespace(name="visible", base_dir=tmp_path),
    )
    return kb_dir, path, sha256(path.read_bytes()).hexdigest()


def test_visual_source_renders_page_from_linked_kb(synthetic_visual_kb):
    _, _, digest = synthetic_visual_kb

    visual = catalog.visual_source(
        "Visible KB", source_path="synthetic.pdf", page=1, source_hash=digest
    )

    assert visual.asset_id == ""
    assert visual.source_path == "synthetic.pdf"
    assert visual.page_number == 1
    assert visual.source_document_id == digest
    assert "Synthetic source page" in visual.text
    assert visual.mime_type == "image/webp"
    assert visual.image.startswith(b"RIFF")
    assert visual.image_url.startswith("/api/knowledge-bases/Visible%20KB/source-page?")
    assert visual.url == "/api/knowledge-bases/Visible%20KB/files/synthetic.pdf#page=1"
    assert "Synthetic source page" in visual.source_text
    text_part, image_part = visual.model_content
    assert text_part["type"] == "text"
    assert "document synthetic.pdf, page 1" in text_part["text"]
    assert image_part["image_url"]["url"].startswith("data:image/webp;base64,")


def test_storage_identity_follows_a_linked_library_to_its_folder(synthetic_visual_kb, tmp_path):
    kb_dir, _, _ = synthetic_visual_kb

    assert catalog.storage_identity("Visible KB") == str(kb_dir)
    assert catalog.storage_identity("Visible KB") != str(tmp_path / "visible")


def test_storage_identity_rejects_invisible_kb(monkeypatch):
    monkeypatch.setattr(
        catalog, "resolve_kb", Mock(side_effect=AccessError(status_code=403, detail="Denied"))
    )

    with pytest.raises(catalog.SourceUnavailable):
        catalog.storage_identity("Invisible KB")


def test_visual_source_rejects_missing_asset_in_synthetic_kb(synthetic_visual_kb):
    with pytest.raises(catalog.SourceUnavailable):
        catalog.visual_source("Visible KB", asset_id="missing-asset")


def test_visual_source_rejects_changed_source_in_synthetic_kb(synthetic_visual_kb):
    with pytest.raises(catalog.SourceUnavailable):
        catalog.visual_source(
            "Visible KB", source_path="synthetic.pdf", page=1, source_hash="0" * 64
        )


def _install_visual_stubs(monkeypatch, tmp_path, *, evidence):
    resource = SimpleNamespace(base_dir=tmp_path, name="visible")
    resolve_kb = Mock(return_value=resource)
    resolve_dir = Mock(return_value=tmp_path / "resolved-visible")
    retrieve_visual = Mock(return_value=evidence)
    monkeypatch.setattr(catalog, "resolve_kb", resolve_kb)
    monkeypatch.setattr("deeptutor.services.rag.kb_paths.resolve_kb_dir", resolve_dir)
    monkeypatch.setattr("deeptutor.services.rag.source_visuals.retrieve_visual", retrieve_visual)
    return resolve_kb, resolve_dir, retrieve_visual


def test_visual_source_returns_access_checked_asset_and_resolves_kb_directory(
    monkeypatch, tmp_path
):
    image = b"synthetic image bytes"
    from deeptutor.services.rag.source_visuals import VisualEvidence

    record = {
        "asset_id": "asset-1",
        "source_path": "chapter.pdf",
        "page_number": 4,
        "source_document_id": "digest-1",
        "region": [0.1, 0.2, 0.8, 0.9],
        "text": "Synthetic figure text",
        "caption": "Synthetic caption",
        "notes": "Synthetic note",
        "mime_type": "image/webp",
        "input_sha256": "ingest-digest",
    }
    source = {
        "visual_asset_url": "/visual/asset-1",
        "url": "/file/chapter.pdf#page=4",
    }
    evidence = VisualEvidence("Synthetic evidence", sources=[source], images=[(record, image)])
    resolve_kb, resolve_dir, retrieve = _install_visual_stubs(
        monkeypatch, tmp_path, evidence=evidence
    )

    visual = catalog.visual_source(
        "Visible KB", asset_id="asset-1", source_hash="digest-1", region=record["region"]
    )

    assert visual == catalog.VisualSource(
        asset_id="asset-1",
        source_path="chapter.pdf",
        page_number=4,
        source_document_id="digest-1",
        region=[0.1, 0.2, 0.8, 0.9],
        text="Synthetic figure text",
        image_url="/visual/asset-1",
        url="/file/chapter.pdf#page=4",
        image=image,
        mime_type="image/webp",
        input_sha256="ingest-digest",
        source_text="Synthetic caption\n\nSynthetic figure text\n\n\nSynthetic note",
        model_content=tuple(evidence.model_message()["content"]),
    )
    resolve_kb.assert_called_once_with("Visible KB", require_write=False)
    resolve_dir.assert_called_once_with(tmp_path, "visible")
    retrieve.assert_called_once_with(
        tmp_path / "resolved-visible",
        "Visible KB",
        asset_id="asset-1",
        region=record["region"],
        source_hash="digest-1",
    )


def test_visual_source_rejects_invisible_kb(monkeypatch, tmp_path):
    resolve_kb = Mock(side_effect=AccessError(status_code=403, detail="Denied"))
    retrieve = Mock()
    monkeypatch.setattr(catalog, "resolve_kb", resolve_kb)
    monkeypatch.setattr("deeptutor.services.rag.source_visuals.retrieve_visual", retrieve)

    with pytest.raises(catalog.SourceUnavailable):
        catalog.visual_source("Invisible KB", asset_id="asset-1")

    retrieve.assert_not_called()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        ("not_found", "No indexed visual matched asset-1."),
        ("source_changed", "The source document changed."),
    ],
    ids=["missing-asset", "changed-source-digest"],
)
def test_visual_source_rejects_missing_asset_or_changed_digest(
    monkeypatch, tmp_path, error, reason
):
    from deeptutor.services.rag.source_visuals import VisualEvidence

    _install_visual_stubs(monkeypatch, tmp_path, evidence=VisualEvidence(reason, error=error))

    # Retrieval's explanation is the reason callers show.
    with pytest.raises(catalog.SourceUnavailable) as raised:
        catalog.visual_source("Visible KB", asset_id="asset-1")
    assert str(raised.value) == reason


def test_retrieval_export_is_the_existing_callable() -> None:
    assert catalog.rag_search is rag_search
