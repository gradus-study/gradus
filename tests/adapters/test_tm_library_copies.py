# MIT-licensed project file (not derived from DeepTutor sources).
"""A file over a limit of attachments is also kept in the student's own library.

Accounts, conversations, parsing, libraries and access lists are real. Indexing of the library, the
reranker, paid recognition and the policy server are stand-ins.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import errno
import importlib
from io import BytesIO
import json
from pathlib import Path
import threading
import tracemalloc

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pikepdf
import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.access.account import account_context
from deeptutor.access.knowledge import account_kb_manager
from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.api.routers import knowledge
from deeptutor.knowledge.add_documents import remove_raw_document
from deeptutor.knowledge.library_work import working_on
from deeptutor.knowledge.unfinished import finish_files
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services.config import runtime_settings
from deeptutor.services.ocr.interface import OcrError, OcrFailure
from deeptutor.services.rag import (
    attachment_parse_status,
    attachment_source,
    install_library_ports,
    is_saved,
    library_copies,
    library_copy_state,
)
from deeptutor.services.rag.attachments import AttachmentSessionCleanup
from deeptutor.services.session import get_session_store, ports
from deeptutor.services.session.attachments import (
    queue_attachment_parse,
    resolve_attachment_original,
)
from deeptutor.services.session.events import SessionDeleted, SessionScope
from tests._support.pdf_fixtures import PDFBuilder
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_own_materials import LECTURE, NOW, World, found, outcome
from tests.adapters.test_tm_own_materials import SECRET as SEARCH_SECRET
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.adapters.test_tm_source_attachment import scan
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.attachments import accept_attachment

SECRET = "synthetic-long-pdf-secret-0123456789-abcdef"
TOKEN = "synthetic-long-pdf-token-0123456789-abcdef"
NAME = "book.pdf"
MINE = "我的资料"
real_session_reader = ports.session_reader


def book(pages: int = 151, *, text: str = "Spectral leakage and the Hann window") -> bytes:
    builder = PDFBuilder()
    for index in range(pages):
        builder.add_page().text((72, 72), f"{text}, page {index + 1} of the book")
    return builder.to_bytes()


BOOK = book()


class RefusesLongScans:
    """The recognition service, which checks the page count before anything is paid for."""

    async def submit(self, _request, **_kwargs):
        raise OcrError(OcrFailure("limit_exceeded", "More than 150 pages.", False))


class Chat:
    def __init__(self, world: World, knowledge, monkeypatch) -> None:  # noqa: F811
        self.world, self.knowledge, self.monkeypatch = world, knowledge, monkeypatch
        self.indexed: list[tuple[str, list[str]]] = []

    def send(self, *files: tuple[str, str, bytes], user="bob", session="s", turn="turn-1"):
        """One turn; its files arrive at the same time."""

        async def act():
            store = get_session_store()
            if await store.get_session(session) is None:
                await store.create_session(session_id=session)
            await asyncio.gather(
                *(
                    accept_attachment(session_id=session, attachment_id=a, filename=name, data=data)
                    for a, name, data in files
                )
            )
            # On a busy machine the copies outlast the short wait for them in the product.
            await asyncio.gather(*library_copies._running.values())
            records = [{"id": a, "type": "file", "filename": name} for a, name, _ in files]
            await store.add_message(
                session, "user", "Q", attachments=records, metadata={"turn_id": turn}
            )
            await store.begin_turn(session, "tm_mastery", turn_id=turn)
            await store.update_turn_status(turn, "completed")
            await store.add_message(session, "assistant", "A")

        with account_context(user):
            asyncio.run(act())

    def read(self, attachment="a", *, user="bob", session="s", turn="turn-1") -> dict:
        """What the tutor gets when it opens the file."""
        app = FastAPI()
        env = {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN}
        assert mount_tm_retrieval(app, env)
        body = {
            "schema_version": "dt.source_text.v3",
            "turn_id": turn,
            "user_id": self.id(user),
            "grant": RetrievalGrantSigner(SECRET).issue(
                self.id(user), "", [], turn, 300, session_id=session
            ),
            "material": {"document_id": attachment},
            "range": {"kind": "all"},
            "include_page_images": False,
        }
        with TestClient(app) as client:
            response = client.post(
                "/internal/tm/source/text",
                json=body,
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
        assert response.status_code == 200, response.text
        return response.json()

    def id(self, user: str) -> str:
        return self.world.shared.users[user].id

    def libraries(self, user="bob") -> dict[str, list[str]]:
        with account_context(user):
            base = account_kb_manager().base_dir
            return {
                name: sorted(
                    path.relative_to(base / name / "raw").as_posix()
                    for path in (base / name / "raw").rglob("*")
                    if path.is_file()
                )
                for name in account_kb_manager().list_knowledge_bases()
            }

    def state(self, attachment="a", *, user="bob", session="s"):
        with account_context(user):
            return library_copy_state(session, attachment)

    def delete_copy(self, user="bob") -> None:
        with account_context(user):
            folder = account_kb_manager().base_dir / MINE
            for path in list((folder / "raw").rglob("*.pdf")):
                remove_raw_document(folder, path)


@pytest.fixture
def chat(world, monkeypatch) -> Chat:  # noqa: F811
    knowledge = importlib.import_module("deeptutor.api.routers.knowledge")
    monkeypatch.setattr(ports, "session_reader", real_session_reader)
    monkeypatch.setattr(library_copies, "_locks", {})
    monkeypatch.setattr(library_copies, "_running", {})
    chat = Chat(world, knowledge, monkeypatch)
    world.grant = lambda user="bob": RetrievalGrantSigner(SEARCH_SECRET, clock=lambda: NOW).issue(
        user, "", [], "turn-1", 300, session_id="s"
    )

    async def index(*args, **kwargs):
        chat.indexed.append((args, kwargs))

    monkeypatch.setattr(knowledge, "run_upload_processing_task", index)

    def no_ocr():
        pytest.fail("Paid recognition must not start")

    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", no_ocr)
    install_library_ports(knowledge.library_copy_ports())
    yield chat
    install_library_ports(None)


def test_a_long_pdf_is_kept_in_a_new_library_and_can_be_used_at_once(chat):
    from tests.services.rag.long_attachment import store_attachment

    chat.send(("a", NAME, BOOK))
    with account_context("bob"):
        store_attachment(
            ["Hann window leakage in the sheet."],
            session_id="s",
            attachment_id="sheet",
            name="sheet.pdf",
        )
    ((library, files),) = chat.libraries().items()
    assert (library, len(files), len(chat.indexed)) == (MINE, 1, 1)
    # The library has not indexed it yet.
    answer = chat.read()
    assert (answer["outcome"], answer["reason_code"]) == ("refused", "too_long")
    assert answer["page_count"] == 151
    response = chat.world.ask(material_kind="from_student", query="Hann window leakage")
    assert outcome(response) == ("results", "retrieved")
    assert {row[0] for row in found(response)} == {"from_student"}
    assert {row["file_name"] for row in response["sources"]} == {NAME, "sheet.pdf"}
    assert all("library_ref" not in row for row in response["sources"])


def test_a_moved_file_without_parse_records_stays_in_the_first_tier_with_stable_ids(
    chat, monkeypatch
):
    from deeptutor.services.rag import attachments
    from deeptutor.services.rag.attachment_catalog import owned_document
    from deeptutor.services.rag.library_search_client import (
        LibrarySearchClient,
        read_documents_passages_batch,
    )
    from tests.services.rag.long_attachment import store_attachment

    before = []
    move = LibrarySearchClient.move_document

    async def record_move(self, payload):
        before.extend(await read_documents_passages_batch(payload["source_library_id"], ["a"]))
        return await move(self, payload)

    monkeypatch.setattr(LibrarySearchClient, "move_document", record_move)
    chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    chat.send(("a", NAME, BOOK))
    with account_context("bob"):
        document = owned_document("s", "a")
        assert document["saved_reference"]
        after = asyncio.run(read_documents_passages_batch(document["library_id"], ["a"]))
        assert before and after
        assert {(row["document_key"], row["chunk_id"]) for row in before} == {
            (row["document_key"], row["chunk_id"]) for row in after
        }
        with attachments._database() as db:
            db.execute("DELETE FROM attachment_jobs WHERE session_id='s' AND attachment_id='a'")
            db.execute("DELETE FROM attachment_parses WHERE session_id='s' AND attachment_id='a'")
        store_attachment(
            ["Hann window leakage in the sheet."],
            session_id="s",
            attachment_id="sheet",
            name="sheet.pdf",
        )
        assert attachments.other_language_passages("s", "汉宁窗的频谱泄漏", attachment_ids={"a"})
    response = chat.world.ask(material_kind="from_student", query="Hann window leakage")
    assert outcome(response) == ("results", "retrieved")
    assert {row["file_name"] for row in response["sources"]} == {NAME, "sheet.pdf"}
    assert {row["source_identity"] for row in response["sources"]} == {"from_student"}
    moved = [row for row in response["sources"] if row["file_name"] == NAME]
    assert moved
    assert {(row["document_id"], row["chunk_id"]) for row in moved} <= {
        (row["document_key"], row["chunk_id"]) for row in before
    }
    assert {(row["file_name"], row["document_id"]) for row in response["sources"]} == {
        (NAME, "a"),
        ("sheet.pdf", "sheet"),
    }
    assert all("document_key" not in row for row in response["sources"])
    assert all("library_ref" not in row for row in response["sources"])
    chat.world.web.assert_not_awaited()


@pytest.mark.parametrize("selected", [None, {"a"}, set(), {"b"}])
def test_moved_files_are_searched_and_read_only_in_their_conversation(chat, selected):
    from deeptutor.services.rag import attachments
    from deeptutor.services.rag.attachment_catalog import conversation_library

    chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    chat.send(("a", NAME, BOOK))
    chat.send(("b", "other.pdf", BOOK), session="other", turn="other-turn")
    with account_context("bob"):
        rows = attachments.search_attachment_chunks(
            "s", "Hann window leakage", attachment_ids=selected
        )
        others = attachments.other_language_passages(
            "s", "汉宁窗的频谱泄漏", attachment_ids=selected
        )
        expected = {"a"} if selected is None or "a" in selected else set()
        assert {row["attachment_id"] for row in rows} == expected
        assert {row["attachment_id"] for row in others} == expected
        if expected:
            assert attachments.attachment_passage_texts(
                "s", [rows[0]["chunk_id"], "not-a-passage"]
            ) == [rows[0]["text"]]
        with pytest.raises(ValueError, match="not this conversation attachment library"):
            attachments.search_attachment_chunks(
                "s", "Hann window leakage", library_id=conversation_library("other")
            )


def test_it_goes_to_the_library_the_student_has(chat):
    chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    chat.send(("a", NAME, BOOK))
    assert list(chat.libraries()) == ["notes"]
    assert len(chat.libraries()["notes"]) == 2


@pytest.mark.parametrize("why", ["read_by_others", "paid_recognition", "needs_reindex"])
def test_a_library_that_cannot_take_it_is_left_alone(chat, why):
    library = chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    if why == "read_by_others":
        chat.world.shared.grant("carol", ref="account:bob:kb:notes", by="bob")
    elif why == "paid_recognition":
        library.configure(ocr_mode="modal_batch")
    else:
        library.configure(needs_reindex=True)
    chat.send(("a", NAME, BOOK))
    assert chat.libraries()["notes"] == ["lecture.md"]
    assert len(chat.libraries()[MINE]) == 1


def test_a_library_that_is_being_rebuilt_takes_it(chat):
    library = chat.world.own("bob", "notes", {"lecture.md": LECTURE})
    library.configure(needs_reindex=True)
    with account_context("bob"):
        folder = account_kb_manager().base_dir / "notes"
    with working_on(folder):
        chat.send(("a", NAME, BOOK))
    assert list(chat.libraries()) == ["notes"]


def test_an_administrators_file_does_not_enter_the_shared_catalog(chat):
    chat.send(("a", NAME, BOOK), user="operator")
    assert chat.libraries("operator") == {}
    assert chat.read(user="operator")["reason_code"] == "too_long"


@pytest.mark.parametrize("same", [True, False])
def test_a_book_the_shared_library_has_is_not_saved_again(chat, same):
    chat.world.textbook({"other.md": LECTURE})
    raw = get_admin_path_service().get_knowledge_bases_root() / "textbooks" / "raw"
    (raw / "shared.pdf").write_bytes(BOOK if same else book(152))
    chat.send(("a", NAME, BOOK))
    assert bool(chat.libraries()) is not same
    # The student is not told, and the file stays usable.
    with account_context("bob"):
        assert is_saved("s", "a") is not same
    assert chat.read()["reason_code"] == "too_long"


def test_distinct_sent_documents_keep_their_ids_when_moved(chat):
    chat.send(("a", NAME, BOOK), ("b", "copy.pdf", BOOK))
    chat.send(("c", NAME, BOOK), turn="turn-2")
    chat.send(("d", NAME, BOOK), session="other", turn="turn-3")
    assert [len(files) for files in chat.libraries().values()] == [4]
    assert len(chat.indexed) == 4
    for name, session in (("a", "s"), ("b", "s"), ("c", "s"), ("d", "other")):
        assert chat.state(name, session=session) == "kept"
        with account_context("bob"):
            metadata = account_kb_manager().base_dir / MINE / "metadata.json"
            material = json.loads(metadata.read_text())["attachment_saves"][name]
            assert json.loads(metadata.read_text())["library_search_documents"][material] == {
                "document_id": name,
                "path": material,
            }
            assert resolve_attachment_original(session, name, "copy.pdf" if name == "b" else NAME)


def test_different_files_sent_together_share_one_new_library(chat):
    chat.send(("a", "one.pdf", BOOK), ("b", "two.pdf", book(152)))
    assert [len(files) for files in chat.libraries().values()] == [2]


def test_failed_dispatch_keeps_the_moved_file_and_the_next_use_tries_again(chat):
    with chat.monkeypatch.context() as patch:

        def refuse(*_args, **_kwargs):
            raise RuntimeError("cannot start")

        patch.setattr(library_copies.UploadSubmission, "submit", refuse)
        chat.send(("a", NAME, BOOK))
    ((library, (material,)),) = chat.libraries().items()
    assert (library, chat.state(), chat.indexed) == (MINE, None, [])
    assert opened(chat, material) == BOOK
    with account_context("bob"):
        assert not is_saved("s", "a")

    with account_context("bob"):
        original = resolve_attachment_original("s", "a", NAME)

    async def use():
        parse = await attachment_source.attachment_parse(
            "s", "a", filename=NAME, media_type="application/pdf", original=original
        )
        # The tutor is not kept waiting for the copy.
        await asyncio.gather(*library_copies._running.values())
        return parse

    with account_context("bob"):
        assert asyncio.run(use()).page_count == 151
    assert [len(files) for files in chat.libraries().values()] == [1]
    assert chat.state() == "kept"
    assert chat.libraries() == {MINE: [material]}


def test_failed_indexing_is_not_started_again_by_reading(chat):
    chat.send(("a", NAME, BOOK))
    with account_context("bob"):
        # As the upload task leaves it.
        finish_files(account_kb_manager().base_dir / MINE, chat.libraries()[MINE])
        account_kb_manager().update_kb_status(MINE, "error")
    for _ in range(2):
        assert chat.read()["reason_code"] == "too_long"
    assert len(chat.indexed) == 1


def test_deleting_the_conversation_keeps_the_copy(chat):
    chat.send(("a", NAME, BOOK))
    before = chat.libraries()
    with account_context("bob"):
        scope = SessionScope(chat.id("bob"), "")
        AttachmentSessionCleanup(scope)(
            SessionDeleted("event", chat.id("bob"), "", "s", "2026-01-01T00:00:00Z")
        )
    assert chat.libraries() == before
    assert chat.state() is None
    with account_context("bob"):
        assert resolve_attachment_original("s", "a", NAME).read_bytes() == BOOK


def test_deleting_the_copy_deletes_it_for_old_conversations_too(chat):
    chat.send(("a", NAME, BOOK))
    chat.delete_copy()
    assert chat.state() == "deleted"
    answer = chat.read()
    assert (answer["outcome"], answer["reason_code"]) == ("refused", "not_readable")
    response = chat.world.ask(material_kind="from_student", query="Hann window leakage")
    assert found(response) == []
    assert chat.libraries() == {MINE: []}
    with account_context("bob"):
        assert asyncio.run(get_session_store().get_session("s")) is not None


def test_the_page_is_told_of_the_copy_only_while_there_is_one(chat):
    from deeptutor.api.routers import attachments as router

    app = FastAPI()
    app.include_router(router.router, prefix="/files/attachments")
    chat.send(("a", NAME, BOOK))
    with account_context("bob"), TestClient(app) as client:
        assert client.get("/files/attachments/s/a/parse").json()["saved_to_library"] is True
        assert client.get(f"/files/attachments/s/a/{NAME}").content == BOOK
    chat.delete_copy()
    with account_context("bob"), TestClient(app) as client:
        assert client.get("/files/attachments/s/a/parse").json()["saved_to_library"] is False
        # The reader says that this file was deleted.
        assert client.get(f"/files/attachments/s/a/{NAME}").status_code == 404


def test_a_turn_with_a_long_pdf_asks_for_permissions_off_the_event_loop(chat):
    """The permission service refuses calls on the event loop; its stand-in in tests does not."""
    from deeptutor.services.rag.attachment_execution import parse_attachment_records

    chat.send(("a", NAME, BOOK))

    def checked(call):
        def run(*args, **kwargs):
            with pytest.raises(RuntimeError):
                asyncio.get_running_loop()
            return call(*args, **kwargs)

        return run

    for name in ("account_kb_manager", "resolve_kb", "list_visible_knowledge_bases"):
        chat.monkeypatch.setattr(library_copies, name, checked(getattr(library_copies, name)))
    seen = []

    async def turn(records, **options):
        await parse_attachment_records(
            records,
            attachment_store=library_copies.get_attachment_store(),
            session_id="s",
            document_texts=[],
            attachment_is_image=lambda *_: False,
            resolve_attachment_original=resolve_attachment_original,
            on_progress=lambda _aid, state, _text, detail: seen.append((state, detail)),
            **options,
        )

    with account_context("bob"):
        asyncio.run(turn([{"id": "a", "type": "file", "filename": NAME}]))
        # The next turn brings no file, and the one of the turn before is looked at again.
        asyncio.run(turn([], wait_for_earlier=False))
    assert [(state, detail["saved_to_library"]) for state, detail in seen] == [("parsed", True)] * 2


def test_sending_a_deleted_file_again_saves_it_again(chat):
    chat.send(("a", NAME, BOOK))
    chat.delete_copy()
    chat.send(("b", NAME, BOOK), turn="turn-2")
    # A new upload has its own document id and cannot restore a deleted reference.
    assert (chat.state("a"), chat.state("b")) == ("deleted", "kept")
    with account_context("bob"):
        assert resolve_attachment_original("s", "a", NAME) is None
        assert resolve_attachment_original("s", "b", NAME).read_bytes() == BOOK
    assert opened(chat, chat.libraries()[MINE][0]) == BOOK


def opened(chat, name: str) -> bytes | None:
    """What a citation of this file shows; None if it says that the file was deleted."""
    from tests._support.document_registry import register_documents

    with account_context("bob"):
        try:
            manager, resolved, _ = knowledge._writable_kb(MINE)
            kb_dir = manager.get_knowledge_base_path(resolved)
            doc_id = register_documents(
                kb_dir / "metadata.json", [name], raw_dir=kb_dir / "raw"
            ).get(name)
            if not doc_id:
                return None
            response = asyncio.run(knowledge.serve_kb_raw_file(MINE, doc_id, None))
        except HTTPException as error:
            assert error.status_code == 404
            return None
    return Path(response.path).read_bytes()


def opened_document(document_id: str) -> bytes | None:
    """What a citation by document id shows; None if it says that the document was deleted."""
    with account_context("bob"):
        try:
            response = asyncio.run(knowledge.serve_kb_raw_file(MINE, document_id, None))
        except HTTPException as error:
            assert error.status_code in {403, 404}
            return None
    return Path(response.path).read_bytes()


def test_a_deleted_book_is_never_opened_through_another_one_of_its_name(chat):
    chat.send(("a", NAME, BOOK))
    (cited,) = chat.libraries()[MINE]
    assert opened(chat, cited) == BOOK
    chat.delete_copy()
    others = [book(text=f"Another book {index}") for index in range(2)]
    chat.send(("b", NAME, others[0]), ("c", NAME, others[1]), turn="turn-2")
    names = chat.libraries()[MINE]
    # Names may be reused; citations hold the document id, which never moves to another file.
    assert opened_document("a") is None
    assert [chat.state(attachment) for attachment in "abc"] == ["deleted", "kept", "kept"]
    assert sorted(opened(chat, name) for name in names) == sorted(others)
    # The same bytes sent again still have a new document id.
    chat.send(("d", NAME, BOOK), turn="turn-3")
    assert opened_document("a") is None
    assert [chat.state(attachment) for attachment in "abcd"] == ["deleted", "kept", "kept", "kept"]
    assert sorted(opened(chat, name) for name in chat.libraries()[MINE]) == sorted([*others, BOOK])
    # Deleting everything once more still leaves the first document deleted.
    chat.delete_copy()
    chat.send(("e", NAME, others[1]), turn="turn-4")
    assert opened_document("a") is None
    assert opened(chat, chat.libraries()[MINE][0]) == others[1]


def test_accounts_do_not_see_each_others_copies(chat):
    chat.send(("a", NAME, BOOK), user="bob")
    chat.send(("a", NAME, BOOK), user="carol", turn="turn-2")
    assert len(chat.libraries("bob")[MINE]) == len(chat.libraries("carol")[MINE]) == 1
    chat.delete_copy(user="carol")
    assert (chat.state(user="bob"), chat.state(user="carol")) == ("kept", "deleted")
    assert chat.state(user="outsider") is None


@pytest.mark.parametrize("pages", [1, 150])
def test_an_ordinary_pdf_stays_an_attachment(chat, pages):
    chat.send(("a", NAME, book(pages)))
    assert (chat.libraries(), chat.state()) == ({}, None)


def test_long_slides_stay_an_attachment(chat):
    async def read(*_args, **_kwargs):
        return ["Slide text with enough readable characters to avoid OCR."] * 151

    chat.monkeypatch.setattr(
        "deeptutor.utils.document_extractor.extract_native_pages_isolated", read
    )
    chat.send(("a", "slides.pptx", b"synthetic slides"))
    assert chat.libraries() == {}


def test_long_slides_of_pictures_are_too_long_and_not_unreadable(chat):
    async def read(*_args, **_kwargs):
        return [""] * 151

    async def render(*_args, **_kwargs):
        return book(151)

    chat.monkeypatch.setattr(
        "deeptutor.utils.document_extractor.extract_native_pages_isolated", read
    )
    chat.monkeypatch.setattr("deeptutor.services.office_preview.render_office_pdf", render)
    chat.monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", RefusesLongScans)
    chat.send(("a", "slides.ppt", b"synthetic slides"))
    with account_context("bob"):
        assert attachment_parse_status("s", "a")["failure"]["code"] == "limit_exceeded"
    answer = chat.read()
    assert (answer["reason_code"], answer["page_count"]) == ("too_long", 151)


def long_scan() -> bytes:
    pdf = pikepdf.open(BytesIO(scan(1)))
    for _ in range(150):
        pdf.pages.append(pdf.pages[0])
    data = BytesIO()
    pdf.save(data)
    return data.getvalue()


def test_a_long_scan_is_saved_and_not_recognized_in_the_conversation(chat):
    from deeptutor.api.routers import attachments as router

    data = long_scan()
    chat.send(("a", "scan.pdf", data))
    assert [len(files) for files in chat.libraries().values()] == [1]
    # The library has not looked at it yet; test_tm_library_scans.py goes on from here.
    assert chat.read()["reason_code"] == "parsing"
    app = FastAPI()
    app.include_router(router.router, prefix="/files/attachments")
    with account_context("bob"), TestClient(app) as client:
        status = client.get("/files/attachments/s/a/parse").json()
        assert (status["state"], status["failure"]) == ("parsing", None)
        assert status["saved_to_library"] is True
        assert client.get("/files/attachments/s/a/scan.pdf").content == data
    chat.delete_copy()
    assert chat.read()["reason_code"] == "not_readable"


@pytest.fixture
def small_limit(chat):
    """Every test file but the smallest is over the size limit of attachments."""
    limits = replace(runtime_settings.get_chat_attachment_limits(), max_file_bytes=500)
    for module in (runtime_settings, library_copies):
        chat.monkeypatch.setattr(module, "get_chat_attachment_limits", lambda: limits)


@pytest.mark.parametrize("name", ["short.pdf", "notes.md", "deck.pptx", "data.csv"])
def test_a_large_file_of_a_format_libraries_take_is_saved(chat, small_limit, name):
    data = book(2) if name.endswith(".pdf") else b"Spectral leakage and the Hann window. " * 50
    chat.send(("a", name, data))
    ((library, files),) = chat.libraries().items()
    assert (library, len(files), len(chat.indexed)) == (MINE, 1, 1)
    assert chat.state() == "kept"
    with account_context("bob"):
        # Synthetic slides cannot be read, but the file is kept.
        state = attachment_parse_status("s", "a")["state"]
    assert state == ("failed" if name == "deck.pptx" else "parsed")


@pytest.mark.parametrize("name, size", [("notes.md", 400), ("film.mp4", 5000)])
def test_a_small_file_or_an_unknown_format_is_not_saved(chat, small_limit, name, size):
    chat.send(("a", name, b"x" * size))
    assert chat.libraries() == {}


def test_a_large_scan_is_saved_and_not_recognized(chat, small_limit):
    chat.send(("a", "scan.pdf", scan(2)))
    assert [len(files) for files in chat.libraries().values()] == [1]
    with account_context("bob"):
        assert attachment_parse_status("s", "a")["failure"]["code"] == "limit_exceeded"


def again(chat, attachment="a", name=NAME) -> None:
    """A message that was edited, stopped or sent again brings the same file once more."""
    with account_context("bob"):
        original = resolve_attachment_original("s", attachment, name)

        async def act():
            await queue_attachment_parse("s", attachment, name, "application/pdf", original)
            await asyncio.gather(*library_copies._running.values())

        asyncio.run(act())


def test_editing_or_sending_a_message_again_does_not_move_the_same_document_twice(chat):
    chat.send(("a", NAME, BOOK))
    again(chat)
    chat.send(("b", NAME, BOOK), turn="turn-2")
    again(chat, "b")
    assert [len(files) for files in chat.libraries().values()] == [2]
    assert len(chat.indexed) == 2
    assert (chat.state("a"), chat.state("b")) == ("kept", "kept")


def test_stopping_the_turn_does_not_stop_or_repeat_the_move(chat):
    from deeptutor.services.rag import attachment_library

    started, release = threading.Event(), threading.Event()
    rename = attachment_library.os.rename

    def slow(source, target):
        started.set()
        assert release.wait(HANG_GUARD_S)
        return rename(source, target)

    chat.monkeypatch.setattr(attachment_library.os, "rename", slow)
    chat.send(("b", "short.pdf", book(1)))

    async def stopped():
        path = await tmp_book()
        turn = asyncio.create_task(queue_attachment_parse("s", "a", NAME, "application/pdf", path))
        assert await asyncio.to_thread(started.wait, HANG_GUARD_S)
        turn.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await turn
        finally:
            release.set()
        await asyncio.gather(*library_copies._running.values())

    with account_context("bob"):
        asyncio.run(stopped())
    again(chat)
    assert [len(files) for files in chat.libraries().values()] == [1]
    assert (len(chat.indexed), chat.state()) == (1, "kept")


async def tmp_book() -> Path:
    """The file as a sent message leaves it, before it is read."""
    from deeptutor.services.rag.attachment_store import get_attachment_store

    await get_attachment_store().put(session_id="s", attachment_id="a", filename=NAME, data=BOOK)
    return resolve_attachment_original("s", "a", NAME)


@pytest.mark.parametrize("step", ["moving", "metadata"])
def test_an_interrupted_move_leaves_the_original_and_the_next_use_retries(chat, step):
    from deeptutor.services.rag import attachment_library

    rename = attachment_library.os.rename

    def killed(source, target):
        if "conversation" in Path(target).parts:
            raise OSError("stopped here")
        return rename(source, target)

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with chat.monkeypatch.context() as patch:
        if step == "metadata":
            patch.setattr(attachment_library, "atomic_write_json", full)
        else:
            patch.setattr(attachment_library.os, "rename", killed)
        chat.send(("a", NAME, BOOK))
    assert (chat.libraries(), chat.state(), chat.indexed) == ({MINE: []}, None, [])
    with account_context("bob"):
        assert resolve_attachment_original("s", "a", NAME).read_bytes() == BOOK
    again(chat)
    ((library, (file,)),) = chat.libraries().items()
    with account_context("bob"):
        folder = account_kb_manager().base_dir / library
    assert (folder / "raw" / file).read_bytes() == BOOK
    assert (len(chat.indexed), chat.state()) == (1, "kept")


def test_a_very_large_file_is_never_read_into_this_process(chat, tmp_path):
    pdf = pikepdf.open(BytesIO(book(2)))
    pdf.Root.Padding = pdf.make_stream(b"\0" * (120 * 1024 * 1024))
    path = tmp_path / NAME
    pdf.save(path, compress_streams=False)
    del pdf
    chat.send(("b", "short.pdf", book(1)))
    assert path.stat().st_size > 120 * 1024 * 1024
    with account_context("bob"):
        asyncio.run(
            library_copies.get_attachment_store().put(
                session_id="s", attachment_id="a", filename=NAME, data=path.read_bytes()
            )
        )
    tracemalloc.start()
    try:
        again(chat)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert chat.state() == "kept"
    with account_context("bob"):
        assert attachment_parse_status("s", "a")["state"] == "parsed"
    assert peak < 20 * 1024 * 1024


def test_the_copy_records_who_added_it(chat):
    chat.send(("a", NAME, BOOK))
    with account_context("bob"):
        metadata = account_kb_manager().base_dir / MINE / "metadata.json"
    assert json.loads(metadata.read_text())["adders"] == {chat.libraries()[MINE][0]: chat.id("bob")}
