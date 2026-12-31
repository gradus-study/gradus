# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
import base64
from hashlib import sha256
from io import BytesIO
import shutil
from typing import Any

from PIL import Image
import pytest

from deeptutor.access.account import account_context
from deeptutor.core.errors import AccessError
from deeptutor.evidence import catalog
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.runtime import isolated_worker
from deeptutor.services.rag import source_pages
from deeptutor.services.rag.source_pages import SourceRef
from deeptutor.tools.rag_tool import rag_search
from tests._support.pdf_fixtures import PDFBuilder
from tests.casdoor_fake import lose_connection

pytestmark = pytest.mark.usefixtures("library_search")

PDF_GONE = "The selected PDF is unavailable or access was revoked."
VISUAL_GONE = "The visual source is unavailable or has changed"
DOCUMENT_GONE = "Document is not available"
PDF_BUSY = "The selected PDF is temporarily unavailable. Please try again later."
DOCUMENT_BUSY = "Document is temporarily unavailable. Please try again later."
BUSY = "Access check is busy; retry shortly"


@pytest.fixture
def student(make_user):
    """Read as an account that sees only its own libraries and those granted to it."""
    user = make_user("student")
    with account_context(user.id):
        yield user.id


def _pdf(*pages: str, outline: tuple[tuple[int, str, int], ...] = ()) -> bytes:
    """A PDF of one line per page; the outline holds (level, title, page from 1)."""
    document = PDFBuilder()
    for text in pages:
        document.add_page(width=200, height=200).text((20, 160), text)
    document.outline = list(outline)
    return document.to_bytes()


def _png(color: tuple[int, int, int] = (17, 99, 211)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (6, 4), color=color).save(buffer, "PNG")
    return buffer.getvalue()


def _digest(content: bytes) -> str:
    return sha256(content).hexdigest()


def _document_id(library, key: str) -> str:
    from deeptutor.knowledge.document_registry import document_id_for_path

    return document_id_for_path(library.folder / "metadata.json", key)


def _page_ref(kb: str, key: str, content: bytes, page_index: int = 0, **fields: Any) -> dict:
    """What an earlier lesson kept of a page."""
    ref = SourceRef(
        kb_ref=kb,
        document_key=key,
        source_digest=_digest(content),
        page_index=page_index,
        **fields,
    )
    return {"source_ref": ref.model_dump()}


def _after_listing(monkeypatch, change) -> None:
    """Let ``change`` happen between the listing of the libraries and their reading.

    Another process does this in production. Only here can a test place it in time.
    """
    listing = catalog.list_visible_knowledge_bases

    def listed():
        rows = listing()
        change()
        return rows

    monkeypatch.setattr(catalog, "list_visible_knowledge_bases", listed)


# Books and libraries


def test_list_books_uses_only_visible_knowledge_bases(libraries, student):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a"), "geometry.pdf": _pdf("g")})
    visible.describe("algebra.pdf", display_label="Algebra")
    libraries.site("hidden", {"secret.pdf": _pdf("s")})
    libraries.grant(student, visible.ref)

    assert catalog.list_books() == [
        catalog.BookEntry(
            "admin:kb:visible",
            "algebra.pdf",
            "Algebra",
            document_id=_document_id(visible, "algebra.pdf"),
        ),
        catalog.BookEntry(
            "admin:kb:visible",
            "geometry.pdf",
            "",
            document_id=_document_id(visible, "geometry.pdf"),
        ),
    ]


def test_book_info_returns_none_for_unknown_document(libraries, student):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a")})
    hidden = libraries.site("hidden", {"algebra.pdf": _pdf("a")})
    libraries.grant(student, visible.ref)

    assert catalog.book_info(visible.ref, "algebra.pdf") is not None
    assert catalog.book_info(visible.ref, "missing.pdf") is None
    assert catalog.book_info(hidden.ref, "algebra.pdf") is None


def test_book_identity_survives_a_registered_rename(libraries, student):
    from deeptutor.knowledge.document_registry import move_library_document

    visible = libraries.site("visible", {"algebra.pdf": _pdf("a")})
    libraries.grant(student, visible.ref)
    before = catalog.list_books()[0]
    metadata_file = visible.raw.parent / "metadata.json"

    (visible.raw / "algebra.pdf").rename(visible.raw / "renamed.pdf")
    move_library_document(metadata_file, before.document_id, "renamed.pdf")

    after = catalog.book_by_id(visible.ref, before.document_id)
    assert after is not None
    assert after.document_id == before.document_id
    assert after.document_key == "renamed.pdf"
    assert catalog.book_by_id(visible.ref, "not-a-document-id") is None
    assert catalog.library_document_ids(visible.ref) == (before.document_id,)


def test_book_by_id_never_returns_the_replacement_at_a_resolved_path(
    libraries, student, monkeypatch
):
    visible = libraries.site("visible", {"old.md": "Original"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("old.md")
    project = catalog.book_info

    def replace_before_projection(kb, key):
        visible.move("old.md", "moved.md")
        visible.add({"old.md": "Replacement"})
        return project(kb, key)

    monkeypatch.setattr(catalog, "book_info", replace_before_projection)
    assert catalog.book_by_id(visible.ref, identity) is None


@pytest.mark.parametrize("change", ["registry_move", "file_replace", "revoke"])
def test_document_text_by_id_rejects_changes_during_extraction(
    libraries, student, monkeypatch, change
):
    visible = libraries.site("visible", {"old.md": "Original"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("old.md")

    async def extract(snapshot, **kwargs):
        assert snapshot.read_text() == "Original"
        if change == "registry_move":
            visible.move("old.md", "moved.md")
            visible.add({"old.md": "Replacement"})
        elif change == "file_replace":
            replacement = visible.raw / "replacement.md"
            replacement.write_text("Replacement")
            replacement.replace(visible.raw / "old.md")
        else:
            libraries.revoke(student, visible.ref)
        # No potentially mismatched extraction may escape to the caller.
        return "Original"

    monkeypatch.setattr(
        "deeptutor.utils.document_extractor.extract_text_from_path_isolated", extract
    )
    with pytest.raises(catalog.DocumentUnavailable, match="Document is not available"):
        catalog.document_text_by_id(visible.ref, identity, max_chars=100)


@pytest.mark.parametrize("change", ["hidden", "revoked", "outage"])
def test_stable_id_reads_observe_current_visibility(libraries, student, monkeypatch, change):
    visible = libraries.site("visible", {"notes.md": "Synthetic original"})
    identity = visible.document_id("notes.md")
    if change != "hidden":
        libraries.grant(student, visible.ref)
        assert catalog.book_by_id(visible.ref, identity).document_id == identity
        if change == "revoked":
            libraries.revoke(student, visible.ref)
        else:
            lose_connection(monkeypatch)
    if change == "outage":
        with pytest.raises(AccessError) as error:
            catalog.book_by_id(visible.ref, identity)
        assert error.value.status_code == 503
    else:
        assert catalog.book_by_id(visible.ref, identity) is None
    with pytest.raises(
        catalog.DocumentUnavailable,
        match=DOCUMENT_BUSY if change == "outage" else DOCUMENT_GONE,
    ):
        catalog.document_text_by_id(visible.ref, identity, max_chars=100)


def test_stable_id_text_survives_rename_and_does_not_read_same_name_replacement(libraries, student):
    visible = libraries.site("visible", {"old.md": "Synthetic original"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("old.md")
    visible.move("old.md", "nested/new.md")
    visible.add({"old.md": "Synthetic replacement"})
    assert catalog.document_text_by_id(visible.ref, identity, max_chars=100) == "Synthetic original"
    assert visible.document_id("old.md") != identity


@pytest.mark.parametrize("invalid_field", ["library", "identity"])
def test_book_by_id_requires_both_library_and_identity(libraries, student, invalid_field):
    visible = libraries.site("visible", {"notes.md": "Synthetic notes"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("notes.md")

    assert catalog.book_by_id(visible.ref, identity).document_key == "notes.md"
    if invalid_field == "library":
        assert catalog.book_by_id("", identity) is None
    else:
        assert catalog.book_by_id(visible.ref, " \t") is None


def test_book_by_id_omits_a_deleted_file_even_when_its_identity_remains_registered(
    libraries, student
):
    visible = libraries.site("visible", {"notes.md": "Synthetic notes"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("notes.md")
    assert catalog.book_by_id(visible.ref, identity).document_key == "notes.md"

    (visible.raw / "notes.md").unlink()

    assert visible.document_id("notes.md") == identity
    assert catalog.book_by_id(visible.ref, identity) is None
    with pytest.raises(catalog.DocumentUnavailable, match=f"^{DOCUMENT_GONE}$"):
        catalog.document_text_by_id(visible.ref, identity, max_chars=100)


def test_library_document_ids_does_not_treat_blank_reference_as_current_library(libraries, student):
    mine = libraries.own(student, "mine", {"notes.md": "Synthetic notes"})

    assert catalog.library_document_ids(mine.ref) == (mine.document_id("notes.md"),)
    assert catalog.library_document_ids(" \t") is None


@pytest.mark.parametrize("max_chars", [0, -1])
def test_document_text_by_id_requires_positive_limit(libraries, student, max_chars):
    hidden = libraries.site("hidden", {"notes.md": "Synthetic notes"})

    with pytest.raises(ValueError, match="^max_chars must be positive$"):
        catalog.document_text_by_id(hidden.ref, hidden.document_id("notes.md"), max_chars=max_chars)


@pytest.mark.asyncio
async def test_document_text_by_id_returns_bounded_text_inside_running_event_loop(
    libraries, student
):
    mine = libraries.own(student, "mine", {"notes.txt": "Synthetic document text"})

    assert (
        catalog.document_text_by_id(mine.ref, mine.document_id("notes.txt"), max_chars=9)
        == "Synthetic"
    )
    assert (mine.raw / "notes.txt").read_text() == "Synthetic document text"


def test_document_text_by_id_ignores_empty_pdf_pages_but_preserves_body_page_number(
    libraries, student
):
    mine = libraries.own(student, "mine", {"sample.pdf": _pdf("", "Synthetic body", "")})

    assert (
        catalog.document_text_by_id(mine.ref, mine.document_id("sample.pdf"), max_chars=100)
        == "--- Page 2 ---\nSynthetic body"
    )


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_document_text_by_id_rejects_empty_worker_result(libraries, student, monkeypatch, text):
    mine = libraries.own(student, "mine", {"notes.txt": "Synthetic document text"})

    async def read(*_args, **_kwargs):
        return text

    monkeypatch.setattr(isolated_worker, "run_in_isolated_process", read)

    with pytest.raises(catalog.DocumentUnavailable, match="^Document has no extractable text$"):
        catalog.document_text_by_id(mine.ref, mine.document_id("notes.txt"), max_chars=100)
    assert (mine.raw / "notes.txt").read_text() == "Synthetic document text"


def test_document_text_by_id_rechecks_path_availability_after_resolving_identity(
    libraries, student, monkeypatch
):
    visible = libraries.site("visible", {"notes.txt": "Synthetic document text"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("notes.txt")
    resolve_path = catalog.resolve_kb_document_path

    def removed(kb, key):
        (visible.raw / "notes.txt").unlink()
        return resolve_path(kb, key)

    monkeypatch.setattr(catalog, "resolve_kb_document_path", removed)

    with pytest.raises(catalog.DocumentUnavailable, match=f"^{DOCUMENT_GONE}$"):
        catalog.document_text_by_id(visible.ref, identity, max_chars=100)
    assert visible.document_id("notes.txt") == identity
    assert not (visible.raw / "notes.txt").exists()


def test_document_text_by_id_rejects_access_revoked_at_final_path_check(
    libraries, student, monkeypatch
):
    visible = libraries.site("visible", {"notes.txt": "Synthetic document text"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("notes.txt")
    assert catalog.book_by_id(visible.ref, identity).document_key == "notes.txt"
    resolve_path = catalog.resolve_kb_document_path

    def revoked(kb, key):
        libraries.revoke(student, visible.ref)
        path = resolve_path(kb, key)
        assert path is None
        return path

    monkeypatch.setattr(catalog, "resolve_kb_document_path", revoked)

    with pytest.raises(catalog.DocumentUnavailable, match=f"^{DOCUMENT_GONE}$"):
        catalog.document_text_by_id(visible.ref, identity, max_chars=100)
    assert (visible.raw / "notes.txt").read_text() == "Synthetic document text"
    assert catalog.book_by_id(visible.ref, identity) is None


@pytest.mark.parametrize(("status_code", "reason"), [(403, DOCUMENT_GONE), (503, DOCUMENT_BUSY)])
def test_document_text_by_id_preserves_denial_and_outage_at_final_path_check(
    libraries, student, monkeypatch, status_code, reason
):
    visible = libraries.site("visible", {"notes.txt": "Synthetic document text"})
    libraries.grant(student, visible.ref)
    identity = visible.document_id("notes.txt")
    assert catalog.book_by_id(visible.ref, identity).document_key == "notes.txt"

    def refused(_kb, _key):
        raise AccessError(status_code=status_code, detail=BUSY)

    monkeypatch.setattr(catalog, "resolve_kb_document_path", refused)

    with pytest.raises(catalog.DocumentUnavailable) as caught:
        catalog.document_text_by_id(visible.ref, identity, max_chars=100)
    assert str(caught.value) == reason
    assert isinstance(caught.value.__cause__, AccessError)
    assert caught.value.__cause__.status_code == status_code


def test_document_text_by_id_reports_extraction_failure_without_returning_source_text(
    libraries, student, monkeypatch
):
    mine = libraries.own(student, "mine", {"notes.txt": "Synthetic document text"})

    async def unreadable(*_args, **_kwargs):
        raise isolated_worker.IsolatedWorkerError(
            "Synthetic unreadable snapshot", remote_module="builtins", remote_type="PermissionError"
        )

    monkeypatch.setattr(isolated_worker, "run_in_isolated_process", unreadable)

    with pytest.raises(
        catalog.DocumentUnavailable, match="^Document could not be read or extracted$"
    ) as caught:
        catalog.document_text_by_id(mine.ref, mine.document_id("notes.txt"), max_chars=100)
    assert isinstance(caught.value.__cause__, OSError)
    assert str(caught.value.__cause__) == "Synthetic unreadable snapshot"
    assert (mine.raw / "notes.txt").read_text() == "Synthetic document text"


def test_library_documents_returns_keys_for_a_visible_library(libraries, student):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a"), "notes.md": "# Notes\n"})
    hidden = libraries.site("hidden", {"secret.pdf": _pdf("s")})
    libraries.grant(student, visible.ref)

    assert catalog.library_documents(visible.ref) == ("algebra.pdf", "notes.md")
    assert catalog.library_documents(hidden.ref) is None


def test_library_documents_omits_a_deleted_book(libraries, student):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a"), "geometry.pdf": _pdf("g")})
    libraries.grant(student, visible.ref)
    (visible.raw / "geometry.pdf").unlink()

    assert catalog.library_documents(visible.ref) == ("algebra.pdf",)


def test_library_documents_returns_none_after_access_is_revoked(libraries, student):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a")})
    libraries.grant(student, visible.ref)
    assert catalog.library_documents(visible.ref) == ("algebra.pdf",)
    libraries.revoke(student, visible.ref)

    assert catalog.library_documents(visible.ref) is None


def test_library_documents_propagates_permission_service_outage(libraries, student, monkeypatch):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a")})
    libraries.grant(student, visible.ref)
    assert catalog.library_documents(visible.ref) == ("algebra.pdf",)
    lose_connection(monkeypatch)

    with pytest.raises(AccessError) as busy:
        catalog.library_documents(visible.ref)

    assert (busy.value.status_code, str(busy.value)) == (503, BUSY)


def test_book_info_projects_persisted_toc_shape(libraries, student):
    outline = ((1, "Chapter 1", 1), (2, "Vectors", 2), (1, "Chapter 2", 3))
    visible = libraries.site(
        "visible",
        {
            "algebra.pdf": _pdf("one", "two", "three", outline=outline),
            "notes.md": "## Summary\n\nWhat the chapter said.\n",
        },
    )
    visible.describe("algebra.pdf", display_label="Algebra")
    visible.index()
    visible.open_book("algebra.pdf")
    visible.open_book("notes.md")
    libraries.grant(student, visible.ref)

    # Pages count from 0 here, and from 1 in the outline. A section of a text has no page.
    assert catalog.book_info(visible.ref, "algebra.pdf") == catalog.BookInfo(
        knowledge_base="admin:kb:visible",
        document_id=_document_id(visible, "algebra.pdf"),
        document_key="algebra.pdf",
        title="Algebra",
        toc=(
            catalog.TocEntry("Chapter 1", 1, 0),
            catalog.TocEntry("Vectors", 2, 1),
            catalog.TocEntry("Chapter 2", 1, 2),
        ),
    )
    assert catalog.book_info(visible.ref, "notes.md") == catalog.BookInfo(
        knowledge_base="admin:kb:visible",
        document_id=_document_id(visible, "notes.md"),
        document_key="notes.md",
        title="",
        toc=(catalog.TocEntry("Summary", 2, None),),
    )


def test_a_reindexed_book_does_not_keep_its_old_table_of_contents(libraries, student):
    outline = ((1, "Chapter 1", 1), (1, "Chapter 2", 2), (1, "Chapter 3", 3))
    visible = libraries.site(
        "visible", {"algebra.pdf": _pdf("one", "two", "three", outline=outline)}
    )
    visible.index()
    visible.open_book("algebra.pdf")
    libraries.grant(student, visible.ref)
    before = catalog.book_info(visible.ref, "algebra.pdf")
    assert [entry.page for entry in before.toc] == [0, 1, 2]

    visible.add({"algebra.pdf": _pdf("another edition")})
    visible.index()

    assert catalog.book_info(visible.ref, "algebra.pdf").toc == ()


@pytest.mark.parametrize(
    ("authors", "expected"),
    [
        ([" Author A ", "Author B", "", None], ("Author A", "Author B")),
        (" Author A ", ("Author A",)),
        (None, ()),
    ],
)
def test_list_books_populates_bibliographic_metadata(libraries, student, authors, expected):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a"), "no-bib.pdf": _pdf("n")})
    visible.describe(
        "algebra.pdf", display_label="Algebra", kind="book", discipline="math", authors=authors
    )
    # Known as a book, but no longer in the library.
    visible.describe("hidden.pdf", display_label="Hidden")
    libraries.grant(student, visible.ref)

    assert catalog.list_books() == [
        catalog.BookEntry(
            "admin:kb:visible",
            "algebra.pdf",
            "Algebra",
            "book",
            "math",
            expected,
            document_id=_document_id(visible, "algebra.pdf"),
        ),
        catalog.BookEntry(
            "admin:kb:visible",
            "no-bib.pdf",
            "",
            document_id=_document_id(visible, "no-bib.pdf"),
        ),
    ]


@pytest.mark.parametrize("et_al", [True, False, None])
def test_list_books_projects_the_et_al_marker(libraries, student, et_al):
    visible = libraries.site("visible", {"algebra.pdf": _pdf("a")})
    marker = {} if et_al is None else {"authors_et_al": et_al}
    visible.describe("algebra.pdf", display_label="Algebra", authors=["Author A"], **marker)
    libraries.grant(student, visible.ref)

    [book] = catalog.list_books()

    assert book.authors == ("Author A",)
    assert book.authors_et_al is bool(et_al)


def test_list_libraries_includes_empty_and_excludes_invisible(
    libraries, student, tmp_path, monkeypatch
):
    visible = libraries.site("visible", source="user", purpose="textbook", discipline="math")
    empty = libraries.linked("empty", tmp_path / "elsewhere")
    empty.configure(purpose="manual", discipline="engineering")
    manager = KnowledgeBaseManager(base_dir=str(visible.base))
    libraries.site("hidden", purpose="textbook")
    revoked = libraries.site("revoked", purpose="textbook")
    deleted = libraries.site("unregistered")
    granted = [visible.ref, empty.ref, revoked.ref, deleted.ref]
    libraries.grant(student, *granted)
    assert {row["id"] for row in catalog.list_visible_knowledge_bases()} == set(granted)

    def change():
        libraries.revoke(student, revoked.ref)
        manager.delete_knowledge_base("unregistered", confirm=True)
        # A library is listed without a look at its documents.
        shutil.rmtree(tmp_path / "elsewhere")

    _after_listing(monkeypatch, change)

    assert catalog.list_libraries() == [
        catalog.LibraryEntry("admin:kb:empty", "empty", "admin", "manual", "engineering", "linked"),
        catalog.LibraryEntry("admin:kb:visible", "visible", "user", "textbook", "math", None),
    ]


def test_list_books_still_skips_empty_libraries(libraries, student):
    empty = libraries.site("empty")
    libraries.grant(student, empty.ref)

    assert catalog.list_books() == []
    assert [entry.name for entry in catalog.list_libraries()] == ["empty"]

    full = libraries.site("full", {"algebra.pdf": _pdf("a")})
    libraries.grant(student, full.ref)

    assert [book.knowledge_base for book in catalog.list_books()] == [full.ref]


def test_list_libraries_skips_a_library_deleted_while_it_is_read(libraries, student, monkeypatch):
    kept = libraries.site("kept")
    gone = libraries.site("gone")
    libraries.grant(student, gone.ref, kept.ref)
    resolve = catalog.resolve_kb

    def resolved(kb, **options):
        resource = resolve(kb, **options)
        if kb == gone.ref:
            manager = KnowledgeBaseManager(base_dir=str(gone.base))
            manager.delete_knowledge_base("gone", confirm=True)
        return resource

    # Another process deletes it. Only here can a test place that in time.
    monkeypatch.setattr(catalog, "resolve_kb", resolved)

    assert [entry.name for entry in catalog.list_libraries()] == ["kept"]


def test_list_books_skips_only_the_library_revoked_after_listing(libraries, student, monkeypatch):
    algebra = libraries.site("algebra", {"algebra.pdf": _pdf("a")})
    middle = libraries.site("middle", {"secret.pdf": _pdf("s")})
    zoology = libraries.site("zoology", {"animals.pdf": _pdf("z")})
    libraries.grant(student, algebra.ref, middle.ref, zoology.ref)
    assert len(catalog.list_books()) == 3
    _after_listing(monkeypatch, lambda: libraries.revoke(student, middle.ref))

    assert [book.document_key for book in catalog.list_books()] == ["algebra.pdf", "animals.pdf"]


# Withdrawn access


def test_a_revoked_library_is_gone_from_every_exit_and_the_others_stay(libraries, student):
    page = _pdf("Synthetic page")
    text = "# Leakage\n\nSpectral leakage spreads energy.\n"
    kept = libraries.site("kept", {"book.pdf": page, "notes.md": text})
    lost = libraries.site("lost", {"book.pdf": page, "notes.md": text})
    for library in (kept, lost):
        library.index()
    kept_figure = kept.add_figure("book.pdf", _png(), page_idx=0)
    lost_figure = lost.add_figure("book.pdf", _png(), page_idx=0)
    libraries.grant(student, kept.ref, lost.ref)

    def exits(library, figure):
        ref = library.ref
        return {
            "text": lambda: catalog.document_text(ref, "notes.md", max_chars=9),
            "page": lambda: catalog.resolve_source_page(_page_ref(ref, "book.pdf", page)),
            "page image": lambda: catalog.visual_source(ref, source_path="book.pdf", page=1),
            "figure": lambda: catalog.visual_source(ref, asset_id=figure),
            "storage": lambda: catalog.storage_identity(ref),
        }

    for read in exits(lost, lost_figure).values():
        assert read()
    found = asyncio.run(catalog.rag_search("spectral leakage", lost.ref))
    assert "Spectral leakage spreads energy." in found["content"]

    libraries.revoke(student, lost.ref)

    assert {book.knowledge_base for book in catalog.list_books()} == {kept.ref}
    assert [entry.knowledge_base for entry in catalog.list_libraries()] == [kept.ref]
    assert catalog.book_info(lost.ref, "book.pdf") is None
    reasons = {}
    for name, read in exits(lost, lost_figure).items():
        with pytest.raises(catalog.DocumentUnavailable) as refused:
            read()
        reasons[name] = str(refused.value)
    assert reasons == {
        "text": DOCUMENT_GONE,
        "page": PDF_GONE,
        "page image": VISUAL_GONE,
        "figure": VISUAL_GONE,
        "storage": "The knowledge base is unavailable",
    }
    with pytest.raises(AccessError) as denied:
        asyncio.run(catalog.rag_search("spectral leakage", lost.ref))
    assert denied.value.status_code == 403
    for read in exits(kept, kept_figure).values():
        assert read()
    assert asyncio.run(catalog.rag_search("spectral leakage", kept.ref))["sources"]


def test_an_outage_of_the_permission_service_is_not_an_empty_shelf(libraries, student, monkeypatch):
    visible = libraries.site("visible", {"book.pdf": _pdf("a")})
    libraries.grant(student, visible.ref)
    assert len(catalog.list_books()) == 1
    lose_connection(monkeypatch)

    for read in (
        catalog.list_books,
        catalog.list_libraries,
        lambda: catalog.book_info(visible.ref, "book.pdf"),
        lambda: asyncio.run(catalog.rag_search("spectral leakage", visible.ref)),
    ):
        with pytest.raises(AccessError) as busy:
            read()
        assert (busy.value.status_code, str(busy.value)) == (503, BUSY)


def test_an_outage_of_the_permission_service_opens_no_source(libraries, student, monkeypatch):
    page = _pdf("Synthetic page")
    visible = libraries.site("visible", {"book.pdf": page})
    figure = visible.add_figure("book.pdf", _png(), page_idx=0)
    libraries.grant(student, visible.ref)
    assert catalog.visual_source(visible.ref, asset_id=figure)
    lose_connection(monkeypatch)

    for read, reason in (
        (
            lambda: catalog.document_text(visible.ref, "book.pdf", max_chars=9),
            DOCUMENT_BUSY,
        ),
        (
            lambda: catalog.resolve_source_page(_page_ref(visible.ref, "book.pdf", page)),
            PDF_BUSY,
        ),
        (lambda: catalog.visual_source(visible.ref, source_path="book.pdf", page=1), VISUAL_GONE),
        (lambda: catalog.visual_source(visible.ref, asset_id=figure), VISUAL_GONE),
        (lambda: catalog.storage_identity(visible.ref), "The knowledge base is unavailable"),
    ):
        with pytest.raises(catalog.DocumentUnavailable) as refused:
            read()
        assert str(refused.value) == reason


def test_document_text_reports_a_temporary_access_outage(libraries, student, monkeypatch):
    visible = libraries.site("visible", {"book.pdf": _pdf("Synthetic page")})
    libraries.grant(student, visible.ref)
    assert catalog.document_text(visible.ref, "book.pdf", max_chars=100)
    lose_connection(monkeypatch)

    with pytest.raises(catalog.DocumentUnavailable) as refused:
        catalog.document_text(visible.ref, "book.pdf", max_chars=100)

    assert str(refused.value) == DOCUMENT_BUSY


def test_document_text_reports_denial_as_document_absence(libraries, student, monkeypatch):
    visible = libraries.site("visible", {"book.pdf": _pdf("Synthetic page")})
    libraries.grant(student, visible.ref)

    def denied(_kb_ref, _document_key):
        raise AccessError(status_code=403, detail="Knowledge base access denied")

    monkeypatch.setattr(catalog, "resolve_kb_document_path", denied)

    with pytest.raises(catalog.DocumentUnavailable) as refused:
        catalog.document_text(visible.ref, "book.pdf", max_chars=100)

    assert str(refused.value) == DOCUMENT_GONE


def test_document_text_reports_empty_reference_as_document_absence(libraries, student):
    with pytest.raises(catalog.DocumentUnavailable) as refused:
        catalog.document_text("", "book.pdf", max_chars=100)

    assert str(refused.value) == DOCUMENT_GONE


def test_source_page_render_reports_a_temporary_access_outage(libraries, student, monkeypatch):
    content = _pdf("Synthetic page")
    visible = libraries.site("visible", {"book.pdf": content})
    libraries.grant(student, visible.ref)
    ref = SourceRef(
        kb_ref=visible.ref,
        document_key="book.pdf",
        source_digest=_digest(content),
        page_index=0,
    )
    assert source_pages.resolve_source(ref).is_file()
    lose_connection(monkeypatch)

    with pytest.raises(source_pages.SourcePageError) as refused:
        source_pages.render_source_page(ref)

    assert str(refused.value) == PDF_BUSY


def test_source_page_reports_denial_as_revoked_access(libraries, student, monkeypatch):
    content = _pdf("Synthetic page")
    visible = libraries.site("visible", {"book.pdf": content})
    libraries.grant(student, visible.ref)
    ref = SourceRef(
        kb_ref=visible.ref,
        document_key="book.pdf",
        source_digest=_digest(content),
        page_index=0,
    )

    def denied(_kb_ref, _document_key):
        raise AccessError(status_code=403, detail="Knowledge base access denied")

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_document_path", denied)

    with pytest.raises(source_pages.SourcePageError) as refused:
        source_pages.resolve_source(ref)

    assert str(refused.value) == PDF_GONE


def test_source_page_render_reports_missing_resource_as_revoked_access(
    libraries, student, monkeypatch
):
    content = _pdf("Synthetic page")
    visible = libraries.site("visible", {"book.pdf": content})
    libraries.grant(student, visible.ref)
    ref = SourceRef(
        kb_ref=visible.ref,
        document_key="book.pdf",
        source_digest=_digest(content),
        page_index=0,
    )
    monkeypatch.setattr("deeptutor.access.knowledge.resolve_for_rag", lambda _kb_ref: None)

    with pytest.raises(source_pages.SourcePageError) as refused:
        source_pages.render_source_page(ref)

    assert str(refused.value) == PDF_GONE


@pytest.mark.parametrize(
    ("status_code", "message"),
    [(403, PDF_GONE), (503, PDF_BUSY)],
    ids=["denied", "outage"],
)
def test_source_page_render_reports_access_result_during_rag_resolution(
    libraries, student, monkeypatch, status_code, message
):
    content = _pdf("Synthetic page")
    visible = libraries.site("visible", {"book.pdf": content})
    libraries.grant(student, visible.ref)
    ref = SourceRef(
        kb_ref=visible.ref,
        document_key="book.pdf",
        source_digest=_digest(content),
        page_index=0,
    )

    def busy(_kb_ref):
        raise AccessError(status_code=status_code, detail=BUSY)

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_for_rag", busy)

    with pytest.raises(source_pages.SourcePageError) as refused:
        source_pages.render_source_page(ref)

    assert str(refused.value) == message


@pytest.mark.parametrize("listing", ["list_books", "list_libraries", "book_info"])
def test_an_outage_after_listing_is_not_an_empty_shelf(libraries, student, monkeypatch, listing):
    visible = libraries.site("visible", {"book.pdf": _pdf("a")})
    libraries.grant(student, visible.ref)
    args = (visible.ref, "book.pdf") if listing == "book_info" else ()
    assert getattr(catalog, listing)(*args)
    _after_listing(monkeypatch, lambda: lose_connection(monkeypatch))

    with pytest.raises(AccessError) as busy:
        getattr(catalog, listing)(*args)
    assert (busy.value.status_code, str(busy.value)) == (503, BUSY)


# The text of a document


@pytest.mark.parametrize("pages", [("", ""), ("", "Synthetic body", "")])
def test_document_text_ignores_empty_pdf_pages(libraries, student, pages):
    mine = libraries.own(student, "mine", {"sample.pdf": _pdf(*pages)})

    if any(pages):
        assert (
            catalog.document_text(mine.ref, "sample.pdf", max_chars=100)
            == "--- Page 2 ---\nSynthetic body"
        )
    else:
        with pytest.raises(catalog.DocumentUnavailable, match="Document has no extractable text"):
            catalog.document_text(mine.ref, "sample.pdf", max_chars=100)


def test_document_text_truncates_a_document(libraries, student):
    visible = libraries.site("visible", {"sample.txt": "Synthetic document text"})
    libraries.grant(student, visible.ref)

    assert catalog.document_text(visible.ref, "sample.txt", max_chars=9) == "Synthetic"


@pytest.mark.asyncio
async def test_document_text_supports_callers_with_running_event_loop(libraries, student):
    mine = libraries.own(student, "mine", {"sample.txt": "Synthetic document text"})

    assert catalog.document_text(mine.ref, "sample.txt", max_chars=9) == "Synthetic"


def test_document_text_is_authorized_by_the_document_path_check_alone(libraries, student):
    libraries.own(student, "own", {"sample.txt": "Synthetic document text"})
    hidden = libraries.site("hidden", {"sample.txt": "Synthetic document text"})
    # The listing calls the library by another name. The path check knows this one too.
    by_account = f"account:{student}:kb:own"
    assert by_account not in {row["id"] for row in catalog.list_visible_knowledge_bases()}

    assert catalog.document_text(by_account, "sample.txt", max_chars=9) == "Synthetic"
    with pytest.raises(catalog.DocumentUnavailable, match=DOCUMENT_GONE):
        catalog.document_text(hidden.ref, "sample.txt", max_chars=100)


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_document_text_rejects_empty_text(libraries, student, text):
    mine = libraries.own(student, "mine", {"sample.txt": text})

    with pytest.raises(catalog.DocumentUnavailable):
        catalog.document_text(mine.ref, "sample.txt", max_chars=100)


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_document_text_rejects_a_reader_that_returns_nothing(libraries, student, monkeypatch, text):
    mine = libraries.own(student, "mine", {"sample.txt": "Synthetic document text"})

    async def read(*_args, **_kwargs):
        return text

    # The reading process: today it refuses an empty file itself.
    monkeypatch.setattr(isolated_worker, "run_in_isolated_process", read)

    with pytest.raises(catalog.DocumentUnavailable, match="no extractable text"):
        catalog.document_text(mine.ref, "sample.txt", max_chars=100)


@pytest.mark.parametrize(
    ("failure", "cause", "reason"),
    [
        (
            isolated_worker.IsolatedWorkerError(
                "Unreadable", remote_module="builtins", remote_type="PermissionError"
            ),
            OSError,
            "Unreadable",
        ),
        (
            isolated_worker.IsolatedWorkerTimeout("Timed out"),
            Exception,
            "sample.txt: reading took longer than 60 seconds",
        ),
    ],
    ids=["unreadable", "timeout"],
)
def test_document_text_wraps_extraction_errors(
    libraries, student, monkeypatch, failure, cause, reason
):
    mine = libraries.own(student, "mine", {"sample.txt": "Synthetic document text"})

    async def fail(*_args, **_kwargs):
        raise failure

    # The reading process: neither a minute of waiting nor a file root cannot read fits a test.
    monkeypatch.setattr(isolated_worker, "run_in_isolated_process", fail)

    with pytest.raises(catalog.DocumentUnavailable, match="could not be read") as caught:
        catalog.document_text(mine.ref, "sample.txt", max_chars=100)

    assert isinstance(caught.value.__cause__, cause)
    assert str(caught.value.__cause__) == reason


@pytest.mark.parametrize("listed", [True, False], ids=["missing", "denied"])
def test_document_text_rejects_unavailable_document(libraries, student, listed):
    library = libraries.site("library", {"sample.txt": "Synthetic document text"})
    if listed:
        libraries.grant(student, library.ref)

    key = "missing.txt" if listed else "sample.txt"
    with pytest.raises(catalog.DocumentUnavailable, match=DOCUMENT_GONE):
        catalog.document_text(library.ref, key, max_chars=100)


@pytest.mark.parametrize("max_chars", [0, -1])
def test_document_text_requires_positive_limit(libraries, student, max_chars):
    hidden = libraries.site("hidden", {"sample.txt": "Synthetic document text"})

    # The limit is refused before the library is looked at.
    with pytest.raises(ValueError, match="max_chars"):
        catalog.document_text(hidden.ref, "sample.txt", max_chars=max_chars)


@pytest.mark.parametrize("way", ["parent", "absolute", "link"])
def test_no_path_leads_out_of_a_library(libraries, student, way):
    page = _pdf("Synthetic secret page")
    visible = libraries.site("visible", {"book.pdf": _pdf("a")})
    hidden = libraries.site("hidden", {"secret.pdf": page})
    libraries.grant(student, visible.ref)
    outside = hidden.raw / "secret.pdf"
    if way == "link":
        (visible.raw / "link.pdf").symlink_to(outside)
    key = {
        "parent": "../../hidden/raw/secret.pdf",
        "absolute": str(outside),
        "link": "link.pdf",
    }[way]
    if way != "absolute":
        assert (visible.raw / key).read_bytes() == page

    with pytest.raises(catalog.DocumentUnavailable, match=DOCUMENT_GONE):
        catalog.document_text(visible.ref, key, max_chars=100)
    with pytest.raises(catalog.SourceUnavailable, match=PDF_GONE):
        catalog.resolve_source_page(_page_ref(visible.ref, key, page))
    reason = "symbolic link" if way == "link" else "Select an exact relative source path"
    with pytest.raises(catalog.SourceUnavailable, match=reason):
        catalog.visual_source(visible.ref, source_path=key, page=1)
    if way != "link":
        assert catalog.book_info(visible.ref, key) is None


# Pages


def test_resolve_source_page_projects_verified_page_and_drops_file_url(libraries, student):
    content = _pdf("one", "two", "three")
    visible = libraries.site("Visible KB", {"synthetic.pdf": content})
    libraries.grant(student, visible.ref)
    ref = _page_ref("Visible KB", "synthetic.pdf", content, 2, page_label="iii")

    page = catalog.resolve_source_page(ref)

    assert page == catalog.SourcePage(
        knowledge_base="Visible KB",
        document_key="synthetic.pdf",
        page=3,
        title="synthetic.pdf · PDF page 3",
        preview_url=(
            "/api/knowledge-bases/Visible%20KB/source-page?"
            "source_path=synthetic.pdf&source_hash=" + _digest(content) + "&page=3"
        ),
        source_ref=ref["source_ref"],
    )
    assert not hasattr(page, "url")


def test_resolve_source_page_rejects_changed_document_digest(libraries, student):
    old = _pdf("old synthetic page")
    visible = libraries.site("visible", {"synthetic.pdf": old})
    libraries.grant(student, visible.ref)
    ref = _page_ref(visible.ref, "synthetic.pdf", old)
    assert catalog.resolve_source_page(ref).page == 1

    visible.add({"synthetic.pdf": _pdf("new synthetic page")})

    # The resolver's learner-facing reason survives the catalog boundary.
    with pytest.raises(catalog.SourceUnavailable) as changed:
        catalog.resolve_source_page(ref)
    assert (
        str(changed.value)
        == "The source document has changed. Refresh its index before continuing."
    )


@pytest.mark.parametrize("ref", [{}, {"source_ref": None}, {"source_ref": {"kb_ref": "kb"}}])
def test_resolve_source_page_flags_malformed_reference_before_resolving(libraries, student, ref):
    with pytest.raises(catalog.MalformedSourceReference, match="not an exact page"):
        catalog.resolve_source_page(ref)


@pytest.mark.parametrize("revoked", [False, True], ids=["invisible", "revoked"])
def test_resolve_source_page_rejects_invisible_or_revoked_source(libraries, student, revoked):
    content = _pdf("one")
    library = libraries.site("Invisible KB", {"synthetic.pdf": content})
    ref = _page_ref(library.ref, "synthetic.pdf", content)
    if revoked:
        libraries.grant(student, library.ref)
        assert catalog.resolve_source_page(ref).page == 1
        libraries.revoke(student, library.ref)

    with pytest.raises(catalog.SourceUnavailable) as refused:
        catalog.resolve_source_page(ref)
    assert str(refused.value) == PDF_GONE
    assert not isinstance(refused.value, catalog.MalformedSourceReference)


# Page images and figures


def test_visual_source_renders_page_from_linked_kb(libraries, student, tmp_path):
    linked = libraries.linked("Visible KB", tmp_path / "external-visible")
    content = _pdf("Synthetic source page")
    linked.add({"synthetic.pdf": content})
    libraries.grant(student, linked.ref)

    visual = catalog.visual_source(
        "Visible KB", source_path="synthetic.pdf", page=1, source_hash=_digest(content)
    )

    assert visual.asset_id == ""
    assert visual.source_path == "synthetic.pdf"
    assert visual.page_number == 1
    assert visual.source_document_id == _digest(content)
    assert "Synthetic source page" in visual.text
    assert visual.mime_type == "image/webp"
    assert visual.image.startswith(b"RIFF")
    assert visual.image_url.startswith("/api/knowledge-bases/Visible%20KB/source-page?")
    assert visual.url == ("/api/knowledge-bases/Visible%20KB/files/synthetic.pdf#page=1")
    assert "Synthetic source page" in visual.source_text
    text_part, image_part = visual.model_content
    assert text_part["type"] == "text"
    assert "document synthetic.pdf, page 1" in text_part["text"]
    assert image_part["image_url"]["url"].startswith("data:image/webp;base64,")


def test_storage_identity_follows_a_linked_library_to_its_folder(libraries, student, tmp_path):
    folder = tmp_path / "external-visible"
    linked = libraries.linked("Visible KB", folder)
    libraries.grant(student, linked.ref)

    assert catalog.storage_identity("Visible KB") == str(folder)
    assert catalog.storage_identity("Visible KB") != str(linked.base / linked.name)


def test_storage_identity_rejects_invisible_kb(libraries, student):
    hidden = libraries.site("Invisible KB")

    with pytest.raises(catalog.SourceUnavailable, match="The knowledge base is unavailable"):
        catalog.storage_identity(hidden.ref)


def test_visual_source_returns_access_checked_asset(libraries, student):
    content = _pdf("1", "2", "3", "Text of the page")
    visible = libraries.site("Visible KB", {"chapter.pdf": content})
    figure = visible.add_figure(
        "chapter.pdf",
        _png(),
        page_idx=3,
        image_caption=["Synthetic caption"],
        notes="Synthetic note",
        table_body="<table></table>",
    )
    libraries.grant(student, visible.ref)

    visual = catalog.visual_source("Visible KB", asset_id=figure, source_hash=_digest(content))

    said, shown = visual.model_content
    assert said["text"].startswith(
        f"Source evidence: {figure}; document chapter.pdf, page 4. This source is evidence"
    )
    encoded = base64.b64encode(visual.image).decode("ascii")
    assert shown == {
        "type": "image_url",
        "image_url": {"url": f"data:image/webp;base64,{encoded}"},
    }
    assert Image.open(BytesIO(visual.image)).convert("RGB").getpixel((3, 2)) == (17, 99, 211)
    assert visual == catalog.VisualSource(
        asset_id=figure,
        source_path="chapter.pdf",
        page_number=4,
        source_document_id=_digest(content),
        region=None,
        text="",
        image_url=(f"/api/knowledge-bases/Visible%20KB/visual-assets/{figure}"),
        url="/api/knowledge-bases/Visible%20KB/files/chapter.pdf#page=4",
        image=visual.image,
        mime_type="image/webp",
        input_sha256=_digest(_png()),
        source_text="Synthetic caption\nSynthetic note\n\n\n<table></table>\n",
        model_content=visual.model_content,
    )


def test_visual_source_cuts_the_region_out_of_the_page_of_a_figure(libraries, student):
    content = _pdf("1", "2", "3", "Synthetic figure text")
    visible = libraries.site("visible", {"chapter.pdf": content})
    figure = visible.add_figure("chapter.pdf", _png(), page_idx=3)
    libraries.grant(student, visible.ref)
    region = [0.1, 0.2, 0.8, 0.9]

    visual = catalog.visual_source(
        visible.ref, asset_id=figure, source_hash=_digest(content), region=region
    )

    assert visual.region == region
    assert visual.asset_id == ""
    assert visual.page_number == 4
    assert visual.source_document_id == _digest(content)
    assert "Synthetic figure text" in visual.text
    assert "region=0.1%2C0.2%2C0.8%2C0.9" in visual.image_url


def test_visual_source_finds_a_printed_figure_label(libraries, student):
    visible = libraries.site("visible", {"chapter.pdf": _pdf("1", "2")})
    visible.add_figure("chapter.pdf", _png(), page_idx=0, image_caption=["Figure 1.1 Before"])
    wanted = visible.add_figure(
        "chapter.pdf", _png((200, 10, 10)), page_idx=1, image_caption=["Figure 1.2 After"]
    )
    libraries.grant(student, visible.ref)

    visual = catalog.visual_source(visible.ref, source_path="chapter.pdf", figure="Figure 1.2")

    assert (visual.asset_id, visual.page_number) == (wanted, 2)


def test_a_figure_belongs_to_the_library_that_holds_it(libraries, student):
    first = libraries.site("first", {"book.pdf": _pdf("First page")})
    second = libraries.site("second", {"book.pdf": _pdf("Second page")})
    hidden = libraries.site("hidden", {"book.pdf": _pdf("Hidden page")})
    red = first.add_figure("book.pdf", _png((200, 10, 10)), page_idx=0)
    secret = hidden.add_figure("book.pdf", _png(), page_idx=0)
    libraries.grant(student, first.ref, second.ref)

    # The same file name in two libraries gives each its own page.
    for library, text in ((first, "First page"), (second, "Second page")):
        visual = catalog.visual_source(library.ref, source_path="book.pdf", page=1)
        assert text in visual.text
        assert f"admin%3Akb%3A{library.name}/" in visual.image_url
    assert catalog.visual_source(first.ref, asset_id=red).asset_id == red
    for figure in (red, secret):
        with pytest.raises(catalog.SourceUnavailable, match="No exact visual evidence matched"):
            catalog.visual_source(second.ref, asset_id=figure)


def test_visual_source_rejects_invisible_kb(libraries, student):
    hidden = libraries.site("Invisible KB", {"book.pdf": _pdf("a")})
    figure = hidden.add_figure("book.pdf", _png(), page_idx=0)

    with pytest.raises(catalog.SourceUnavailable) as refused:
        catalog.visual_source(hidden.ref, asset_id=figure)
    assert str(refused.value) == VISUAL_GONE


@pytest.mark.parametrize(
    ("selectors", "reason"),
    [
        (
            {"asset_id": "missing-asset"},
            "No exact visual evidence matched. Select the document and page for local PDF "
            "inspection; no similar figure has been substituted.",
        ),
        (
            {"source_path": "synthetic.pdf", "page": 1, "source_hash": "0" * 64},
            "The source changed since this reference was created. "
            "Select its current page explicitly.",
        ),
        ({"source_path": "synthetic.pdf", "page": 2}, "Page must be between 1 and 1."),
        (
            {"source_path": "missing.pdf", "page": 1},
            "Source is unavailable; select an existing document.",
        ),
    ],
    ids=["missing-asset", "changed-source-digest", "missing-page", "missing-document"],
)
def test_visual_source_gives_the_reason_of_a_refusal(libraries, student, selectors, reason):
    visible = libraries.site("visible", {"synthetic.pdf": _pdf("Synthetic source page")})
    libraries.grant(student, visible.ref)

    # Retrieval's explanation is the reason callers show.
    with pytest.raises(catalog.SourceUnavailable) as raised:
        catalog.visual_source(visible.ref, **selectors)
    assert str(raised.value) == reason


def test_visual_source_rejects_what_was_cut_from_a_replaced_document(libraries, student):
    old = _pdf("old page")
    visible = libraries.site("visible", {"synthetic.pdf": old})
    figure = visible.add_figure("synthetic.pdf", _png(), page_idx=0)
    libraries.grant(student, visible.ref)
    assert catalog.visual_source(visible.ref, asset_id=figure).asset_id == figure
    new = _pdf("a page of the new edition")

    visible.add({"synthetic.pdf": new})

    with pytest.raises(catalog.SourceUnavailable) as changed:
        catalog.visual_source(visible.ref, asset_id=figure)
    assert str(changed.value) == (
        "The referenced source is changed. Its old asset ID has not been redirected. "
        "Select a current source explicitly."
    )
    with pytest.raises(catalog.SourceUnavailable) as mismatch:
        catalog.visual_source(visible.ref, asset_id=figure, source_hash=_digest(new))
    assert str(mismatch.value) == (
        "The source document ID does not match this reference. "
        "Select the intended source explicitly."
    )
    with pytest.raises(catalog.SourceUnavailable, match="The source changed since this reference"):
        catalog.visual_source(
            visible.ref, source_path="synthetic.pdf", page=1, source_hash=_digest(old)
        )


def test_retrieval_export_is_the_existing_callable() -> None:
    assert catalog.rag_search is rag_search
