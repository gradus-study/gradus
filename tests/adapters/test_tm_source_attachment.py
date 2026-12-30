"""Attachments through the real endpoint, session store, attachment store and parse records."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import logging
import re
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from deeptutor.adapters.tm_service import retrieval_endpoint, source_text
from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope
from deeptutor.multi_user import identity, paths
from deeptutor.services.rag import (
    attachment_parse_status,
    attachment_source,
    attachments,
    cleanup_inactive_attachment_products,
)
from deeptutor.services.rag.attachment_store import get_attachment_store
from deeptutor.services.session import get_session_store
from deeptutor.utils import pdf_backend
from tests._support.pdf_fixtures import PDFBuilder
from tests._support.timing import HANG_GUARD_S
from tests.attachments import accept_attachment
from tests.contracts.helpers import CONTRACTS, errors

SECRET = "synthetic-source-attachment-secret-0123456789"
TOKEN = "synthetic-source-attachment-token-0123456789"
ROUTE = "/internal/tm/source/text"
SCHEMA = CONTRACTS / "dt.source_text.v3.json"
MARKER = "Synthetic private sentence"
pytestmark = pytest.mark.usefixtures("library_search")


class _ImmediateTimeout:
    async def __aenter__(self):
        self.task = asyncio.current_task()
        asyncio.get_running_loop().call_soon(self.task.cancel)
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        if exc_type is asyncio.CancelledError:
            self.task.uncancel()
            raise TimeoutError from exc
        return False


class SyntheticOcr:
    """Replaces the paid conversion service; states advance only when a test says so."""

    def __init__(self) -> None:
        self.state = "pending"
        self.pages: list[str] = []
        self.submitted: list[str] = []

    def _task(self, request_id):
        from deeptutor.services.ocr.interface import OcrFailure

        done, failed = self.state == "parsed", self.state == "failed"
        return SimpleNamespace(
            request_id=request_id,
            state=self.state,
            failure=OcrFailure("recognition_failed", "Synthetic failure.", True)
            if failed
            else None,
            result=SimpleNamespace(
                page_count=len(self.pages),
                pages=[
                    SimpleNamespace(page_index=index, markdown=text, elements=())
                    for index, text in enumerate(self.pages)
                ],
            )
            if done
            else None,
        )

    async def submit(self, request, *, retry_of=None):
        self.submitted.append(request.request_id)
        return self._task(request.request_id)

    async def get(self, request_id, *, billing_context):
        return self._task(request_id)


@pytest.fixture
def world(tmp_path, monkeypatch, make_user, synthetic_casdoor):
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")
    monkeypatch.setattr(paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(paths, "_path_services", {})
    for name in ("student-a", "student-b", "test-admin"):
        make_user(name)
    ocr = SyntheticOcr()
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: ocr)
    app = FastAPI()
    assert mount_tm_retrieval(app, {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN})
    with TestClient(app) as client:
        yield World(client, ocr)


class World:
    def __init__(self, client, ocr) -> None:
        self.client, self.ocr = client, ocr

    @staticmethod
    def run(action, user="student-a"):
        async def scoped():
            with InternalUserScope(user, ""):
                return await action()

        return asyncio.run(scoped())

    def turn(self, session, turn, files=(), *, user="student-a", upload=True, **message):
        """One student turn: uploads, the message naming them, then the turn row."""

        async def act():
            store = get_session_store()
            if await store.get_session(session) is None:
                await store.create_session(session_id=session)
            records = []
            for aid, name, mime, data in files:
                if upload:
                    await accept_attachment(
                        session_id=session,
                        attachment_id=aid,
                        filename=name,
                        data=data,
                        mime_type=mime,
                    )
                records.append({"id": aid, "type": "file", "filename": name, "mime_type": mime})
            mid = await store.add_message(
                session,
                "user",
                "Synthetic question.",
                attachments=records,
                metadata={"turn_id": turn},
                **message,
            )
            await store.begin_turn(session, "tm_mastery", turn_id=turn)
            await store.update_turn_status(turn, "completed")
            reply = await store.add_message(session, "assistant", "Synthetic reply.")
            return mid, reply

        return self.run(act, user)

    def read(self, aid, *, session="s", turn="t", user="student-a", **patch):
        body = dict(
            schema_version="dt.source_text.v3",
            turn_id=turn,
            user_id=user,
            grant=RetrievalGrantSigner(SECRET).issue(user, "", [], turn, 300, session_id=session),
            material=dict(document_id=aid),
            range=dict(kind="all"),
            include_page_images=True,
        )
        response = self.client.post(
            ROUTE, json={**body, **patch}, headers={"Authorization": f"Bearer {TOKEN}"}
        )
        if response.status_code == 200:
            assert errors(SCHEMA, "response", response.json()) == []
            return response.json()
        return response


def photo(orientation=1, size=(120, 80)):
    image = Image.new("RGB", size, "white")
    image.paste("red", (0, 0, size[0] // 2, size[1]))
    if orientation == 6:
        image = image.transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[0x0112] = orientation
    output = BytesIO()
    image.save(output, "JPEG", exif=exif)
    return output.getvalue()


def pdf(pages, *, figure=()):
    builder = PDFBuilder()
    for index in range(pages):
        page = builder.add_page()
        page.text((72, 72), f"{MARKER} number {index} with enough letters")
        if index in figure:
            page.image((72, 172, 172, 272), stream=photo())
    return builder.to_bytes()


def test_unread_pages_of_a_partly_scanned_pdf_come_as_pictures(world):
    builder = PDFBuilder()
    for text in (f"{MARKER} with enough letters", "", "Fig. 3"):
        page = builder.add_page()
        page.text((72, 72), text)
        page.image((72, 172, 172, 272), stream=photo())
    world.ocr.state = "failed"
    world.turn("s", "t", [("d", "n.pdf", "application/pdf", builder.to_bytes())])
    result = world.read("d", max_page_images=1)
    assert MARKER in result["pages"][0]["text"]
    # Nothing at all was read on the second page, and a few characters on the third.
    assert [page["text"] is None for page in result["pages"]] == [False, True, False]
    assert "Fig. 3" in result["pages"][2]["text"]
    assert ["image" in page for page in result["pages"]] == [False, True, False]
    # The tutor finds the unread pages by exactly this sentence. Change it only together with it.
    assert (
        "These pages could not be read, so their text is missing or incomplete: 2, 3."
        in result["notes"]
    )
    without = world.read("d", include_page_images=False)
    assert without["images_omitted"] == 1


def scan(pages=1):
    """No text layer, so parsing must go through recognition."""
    builder = PDFBuilder()
    for _ in range(pages):
        builder.add_page().image((0, 0, 300, 300), stream=photo())
    return builder.to_bytes()


def test_a_pdf_over_the_attachment_limit_is_too_long_and_not_unreadable(world):
    world.turn("s", "t", [("d", "book.pdf", "application/pdf", pdf(151))])
    for turn in ("t", "later"):
        if turn == "later":
            world.turn("s", turn)
        result = world.read("d", turn=turn)
        assert (result["outcome"], result["reason_code"]) == ("refused", "too_long")
        assert result["page_count"] == 151
    assert world.ocr.submitted == []


def test_a_long_damaged_pdf_is_unreadable_and_not_too_long(world):
    """Its pages can still be counted, but nothing in them can be read."""
    page = rb"<<[^<>]*(<<.*?>>[^<>]*)*?/Type /Page\b.*?endobj"
    data = re.sub(page, lambda found: b"endobj".rjust(len(found[0])), pdf(200), flags=re.S)
    assert pdf_backend.page_count(data) == 200
    world.turn("s", "t", [("d", "book.pdf", "application/pdf", data)])
    result = world.read("d")
    assert (result["outcome"], result["reason_code"]) == ("not_ready", "parse_failed")
    assert world.ocr.submitted == []


def test_a_scan_that_recognition_refuses_for_its_length_is_too_long(world, monkeypatch):
    """The recognition service counts the pages itself; the stored failure holds no number."""
    from deeptutor.services.ocr.interface import OcrError, OcrFailure

    async def refuse(request, *, retry_of=None):
        raise OcrError(OcrFailure("limit_exceeded", "Synthetic limit.", False))

    monkeypatch.setattr(world.ocr, "submit", refuse)
    world.turn("s", "t", [("d", "book.pdf", "application/pdf", scan(30))])
    result = world.read("d")
    assert (result["reason_code"], result["page_count"]) == ("too_long", 30)


@pytest.mark.parametrize("problem", ["unreadable", "short"])
def test_a_limit_failure_without_a_usable_page_count_stays_a_failure(world, monkeypatch, problem):
    """``too_long`` must carry a true page count above the short limit."""
    from deeptutor.services.ocr.interface import OcrError, OcrFailure

    async def refuse(request, *, retry_of=None):
        raise OcrError(OcrFailure("limit_exceeded", "Synthetic limit.", False))

    monkeypatch.setattr(world.ocr, "submit", refuse)
    if problem == "unreadable":

        async def broken(*_args, **_kwargs):
            raise ValueError("broken")

        monkeypatch.setattr(attachment_source.pdf_backend, "async_page_count", broken)
    pages = 30 if problem == "unreadable" else 2
    world.turn("s", "t", [("d", "book.pdf", "application/pdf", scan(pages))])
    assert world.read("d")["reason_code"] == "parse_failed"


PHOTO = ("p", "photo.jpg", "image/jpeg", photo(6))
NOT_READABLE = {
    "schema_version": "dt.source_text.v3",
    "outcome": "refused",
    "reason_code": "not_readable",
    "notes": [],
}


# ---- photos -------------------------------------------------------------------------------------


def test_photo_is_returned_upright_without_text(world):
    world.turn("s", "t", [PHOTO])
    result = world.read("p")
    assert result["material"] == {
        "source_type": "chat_attachment",
        "title": "photo.jpg",
        "document_id": "p",
        "page_count": 1,
    }
    [page] = result["pages"]
    assert page["text"] is None and result["images_omitted"] == 0
    image = Image.open(BytesIO(base64.b64decode(page["image"]["data_base64"])))
    assert image.size == (120, 80)
    assert image.getpixel((10, 40))[1] < 60 and image.getpixel((110, 40))[1] > 200
    assert world.ocr.submitted == []


def test_the_tutor_can_ask_for_a_turned_photo_and_the_original_stays(world):
    world.turn("s", "t", [PHOTO])
    [page] = world.read("p", image_rotation=90)["pages"]
    image = Image.open(BytesIO(base64.b64decode(page["image"]["data_base64"])))
    assert image.size == (80, 120) == (page["image"]["width"], page["image"]["height"])
    # Red was on the left; clockwise it is on top.
    assert image.getpixel((40, 10))[1] < 60 and image.getpixel((40, 110))[1] > 200
    [again] = world.read("p")["pages"]
    assert again["image"]["width"] == 120
    for wrong in (45, -90, 360, "90", True):
        assert world.read("p", image_rotation=wrong).status_code == 400


def test_an_attachment_page_can_be_turned(world):
    world.turn("s", "t", [("d", "n.pdf", "application/pdf", pdf(2, figure=(0, 1)))])
    one = dict(kind="pages", page_start=1, page_end=2)
    upright = world.read("d", range=one)["pages"][0]["image"]
    turned = world.read("d", range=one, image_rotation=270)["pages"][0]["image"]
    assert upright["width"] != upright["height"]
    assert (turned["width"], turned["height"]) == (upright["height"], upright["width"])


def test_photo_without_images_says_it_was_not_shown(world):
    world.turn("s", "t", [PHOTO])
    result = world.read("p", include_page_images=False)
    assert result["images_omitted"] == 1 and "image" not in result["pages"][0]


@pytest.mark.parametrize("images", [True, False])
@pytest.mark.parametrize(
    "name,mime,data",
    [
        ("IMG_1.HEIC", "image/heic", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic"),
        ("drawing.svg", "image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
        ("broken.jpg", "image/jpeg", b"not an image"),
    ],
)
def test_unreadable_picture_is_parse_failed(world, images, name, mime, data):
    world.turn("s", "t", [("x", name, mime, data)])
    result = world.read("x", include_page_images=images)
    assert (result["reason_code"], result["parse_state"]) == ("parse_failed", "failed")


@pytest.mark.parametrize(
    "scope",
    [dict(kind="pages", page_start=0, page_end=2), dict(kind="section", heading="Any")],
)
def test_photo_has_one_page_and_no_headings(world, scope):
    world.turn("s", "t", [PHOTO])
    assert world.read("p", range=scope).status_code == 400


# ---- ownership ----------------------------------------------------------------------------------


def test_signed_conversation_can_read_all_its_documents_without_turn_lookup(world):
    world.turn("s", "t", [PHOTO])
    world.turn("s", "t2")
    world.turn("s", "t3", [("later", "later.jpg", "image/jpeg", photo())])
    assert world.read("p", turn="t2")["reason_code"] == "returned"
    assert world.read("later", turn="t2")["reason_code"] == "returned"
    assert world.read("p", turn="not-in-session-storage")["reason_code"] == "returned"


def test_unknown_foreign_and_other_conversation_answers_are_identical(world):
    _, reply = world.turn("s", "t", [PHOTO])
    world.turn("s", "branch-1", [("b1", "b1.jpg", "image/jpeg", photo())], parent_message_id=reply)
    world.turn("s", "branch-2", parent_message_id=reply)
    world.turn("own-other", "to", [("o", "o.jpg", "image/jpeg", photo())])
    world.turn("foreign", "tf", [("f", "f.jpg", "image/jpeg", photo())], user="student-b")
    assert world.read("p", turn="branch-2")["reason_code"] == "returned"
    assert world.read("b1", turn="branch-1")["reason_code"] == "returned"
    assert world.read("b1", turn="branch-2")["reason_code"] == "returned"
    for refused in (
        world.read("missing", turn="branch-2"),
        world.read("o", turn="branch-2"),
        world.read("f", session="foreign", turn="tf"),
        world.read("p", session="own-other", turn="branch-2"),
    ):
        assert refused == NOT_READABLE


def test_regenerated_turn_follows_the_original_message(world):
    mid, _ = world.turn("s", "t", [PHOTO])

    async def regenerate():
        store = get_session_store()
        await store.begin_turn("s", "tm_mastery", turn_id="again")
        await store.append_turn_event(
            "again",
            {
                "type": "session",
                "source": "turn_runtime",
                "stage": "",
                "content": "",
                "metadata": {"regenerated_from_message_id": mid},
            },
        )

    world.run(regenerate)
    assert world.read("p", turn="again")["reason_code"] == "returned"


def test_message_references_without_evidence_documents_are_not_readable(world):
    async def seed():
        store = get_session_store()
        await store.create_session(session_id="s")
        await store.add_message(
            "s", "assistant", "Reply", attachments=[{"id": "made", "filename": "made.png"}]
        )
        await store.add_message(
            "s",
            "user",
            "Q",
            metadata={"turn_id": "t"},
            attachments=[{"id": "q", "type": "quote", "filename": "quote.md"}],
        )
        await store.begin_turn("s", "tm_mastery", turn_id="t")

    world.run(seed)
    assert world.read("made") == world.read("q") == NOT_READABLE

    world.turn("gone", "tg", [PHOTO])

    async def remove():
        from deeptutor.services.rag.attachment_catalog import delete_conversation_library

        await asyncio.to_thread(delete_conversation_library, "gone")

    world.run(remove)
    assert world.read("p", session="gone", turn="tg") == NOT_READABLE


def test_missing_original_is_unavailable(world):
    world.turn("s", "t", [PHOTO])

    async def lose():
        get_attachment_store().resolve_path(
            session_id="s", attachment_id="p", filename="photo.jpg"
        ).unlink()

    world.run(lose)
    assert world.read("p")["reason_code"] == "dependency_unavailable"


# ---- files --------------------------------------------------------------------------------------


def test_short_pdf_returns_text_and_images_of_pages_with_figures(world):
    world.turn("s", "t", [("d", "notes.pdf", "application/pdf", pdf(4, figure=(1, 2, 3)))])
    result = world.read("d", max_page_images=2)
    assert result["material"]["page_count"] == 4
    assert [p["page_index"] for p in result["pages"]] == [0, 1, 2, 3]
    assert all(MARKER in p["text"] for p in result["pages"])
    assert [p["page_index"] for p in result["pages"] if "image" in p] == [1, 2]
    assert result["images_omitted"] == 1
    part = world.read("d", range=dict(kind="pages", page_start=2, page_end=3))
    assert [p["page"] for p in part["pages"]] == ["3"]
    past = world.read("d", range=dict(kind="pages", page_start=2, page_end=5))
    assert past.status_code == 400
    plain = world.read("d", include_page_images=False)
    assert plain["images_omitted"] == 0 and all("image" not in p for p in plain["pages"])
    assert world.ocr.submitted == []


@pytest.mark.parametrize("pages", [20, 21])
def test_full_attachment_read_limit_is_twenty_pages(world, pages):
    world.turn("s", "t", [("d", "notes.pdf", "application/pdf", pdf(pages))])
    result = world.read("d")
    assert result["reason_code"] == ("returned" if pages == 20 else "too_long")
    if pages == 21:
        assert "按页范围或按节读取" in result["notes"][0]
        part = world.read("d", range=dict(kind="pages", page_start=0, page_end=2))
        assert part["reason_code"] == "returned"
        assert [page["page_index"] for page in part["pages"]] == [0, 1]


def test_scan_goes_pending_parsing_then_text(world):
    world.turn("s", "t", [("d", "scan.pdf", "application/pdf", scan(2))])
    for state in ("pending", "parsing"):
        world.ocr.state = state
        result = world.read("d")
        assert (result["reason_code"], result["parse_state"]) == ("parsing", state)
    world.ocr.state = "parsed"
    world.ocr.pages = ["# One\nFirst $x=1$.\n## Part\nInner.", "More.\n# Two\nEnd."]
    result = world.read("d")
    assert [p["text"] for p in result["pages"]] == world.ocr.pages
    assert all("image" in p for p in result["pages"])
    section = world.read("d", range=dict(kind="section", heading="One"))
    assert section["section_heading"] == "One"
    assert [p["text"] for p in section["pages"]] == [world.ocr.pages[0], "More."]
    assert world.read("d", range=dict(kind="section", heading="None")).status_code == 400


def test_failed_recognition_is_reported_and_not_resubmitted(world):
    world.turn("s", "t", [("d", "scan.pdf", "application/pdf", scan())])
    world.ocr.state = "failed"
    for _ in range(2):
        result = world.read("d")
        assert (result["reason_code"], result["parse_state"]) == ("parse_failed", "failed")
    assert len(world.ocr.submitted) == 1


def test_cleaned_products_are_parsed_again_from_the_original(world):
    world.turn("s", "t", [("d", "scan.pdf", "application/pdf", scan())])
    world.ocr.state, world.ocr.pages = "parsed", ["Recognized page."]
    assert world.read("d")["reason_code"] == "returned"

    async def clean():
        return await cleanup_inactive_attachment_products(activity_lookup=lambda _sid: 0.0)

    assert world.run(clean) == 1
    world.ocr.state = "parsing"
    assert world.read("d")["reason_code"] == "parsing"
    world.ocr.state = "parsed"
    assert world.read("d")["pages"][0]["text"] == "Recognized page."


def test_slow_start_answers_parsing_and_finishes_in_the_background(world, monkeypatch):
    world.turn("s", "t", [("d", "notes.pdf", "application/pdf", pdf(1))])

    async def forget():
        with attachments._database() as db:
            db.execute("DELETE FROM attachment_jobs")

    world.run(forget)
    real, calls = attachment_source.submit_attachment_parse, []
    started, release = threading.Event(), threading.Event()

    async def slow(*args, **kwargs):
        calls.append(1)
        started.set()
        assert await asyncio.to_thread(release.wait, HANG_GUARD_S)
        return await real(*args, **kwargs)

    class AsyncioWithSelectedImmediateWait:
        def __init__(self) -> None:
            self.wait_calls = 0

        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def wait(self, aws, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
            self.wait_calls += 1
            if self.wait_calls <= 2:
                return set(), set(aws)
            return await asyncio.wait(aws, timeout=timeout, return_when=return_when)

    controlled_asyncio = AsyncioWithSelectedImmediateWait()
    monkeypatch.setattr(attachment_source, "asyncio", controlled_asyncio)
    monkeypatch.setattr(attachment_source, "submit_attachment_parse", slow)
    assert world.read("d")["parse_state"] == "parsing"
    assert started.wait(HANG_GUARD_S)
    assert world.read("d")["parse_state"] == "parsing"
    assert len(calls) == 1
    release.set()
    assert world.read("d")["reason_code"] == "returned"
    assert len(calls) == 1


def test_lost_page_product_is_never_an_empty_page(world):
    world.turn("s", "t", [("d", "notes.pdf", "application/pdf", pdf(2))])
    assert world.read("d")["reason_code"] == "returned"

    async def lose():
        request_id = attachment_parse_status("s", "d")["request_id"]
        get_attachment_store().resolve_path(
            session_id="s",
            attachment_id="d",
            filename=f"{attachments._product_prefix(request_id)}-p1.md",
        ).unlink()

    world.run(lose)
    assert world.read("d")["reason_code"] == "dependency_unavailable"


def test_a_page_that_cannot_be_rendered_costs_only_itself(world, monkeypatch):
    world.turn("s", "t", [("d", "n.pdf", "application/pdf", pdf(5, figure=range(5)))])
    real = source_text.pdf_page_jpeg

    async def second_fails(original, index, *rest):
        if index == 1:
            raise ValueError("x")
        return await real(original, index, *rest)

    monkeypatch.setattr(source_text, "pdf_page_jpeg", second_fails)
    result = world.read("d", max_page_images=3)
    assert [p["page_index"] for p in result["pages"] if "image" in p] == [0, 2]
    assert result["images_omitted"] == 2
    assert len(result["notes"]) == 1 and "unavailable: 2." in result["notes"][0]
    assert all(MARKER in p["text"] for p in result["pages"])


def test_page_images_stop_at_the_time_limit(world, monkeypatch):
    world.turn("s", "t", [("d", "n.pdf", "application/pdf", pdf(3, figure=range(3)))])
    real = source_text.pdf_page_jpeg

    async def slow_after_first(original, index, *rest):
        if index:
            await asyncio.Event().wait()
        return await real(original, index, *rest)

    class AsyncioWithSelectedImmediateTimeout:
        def __init__(self) -> None:
            self.timeout_calls = 0

        def __getattr__(self, name):
            return getattr(asyncio, name)

        def timeout_at(self, deadline):
            self.timeout_calls += 1
            if self.timeout_calls >= 3:
                return _ImmediateTimeout()
            return asyncio.timeout_at(deadline)

    monkeypatch.setattr(source_text, "pdf_page_jpeg", slow_after_first)
    monkeypatch.setattr(
        source_text,
        "asyncio",
        AsyncioWithSelectedImmediateTimeout(),
    )
    result = world.read("d")
    assert [p["page_index"] for p in result["pages"] if "image" in p] == [0]
    assert result["images_omitted"] == 0 and "unavailable: 2, 3." in result["notes"][0]


def test_work_stops_when_the_caller_is_gone(monkeypatch):
    from deeptutor.adapters.tm_service.retrieval_endpoint import _while_connected

    started = asyncio.Event()

    class AsyncioWithImmediatePoll:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def wait(self, aws, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
            await started.wait()
            tasks = set(aws)
            return set(), tasks

    monkeypatch.setattr(retrieval_endpoint, "asyncio", AsyncioWithImmediatePoll())

    async def scenario():
        cancelled = asyncio.Event()

        async def work():
            try:
                started.set()
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        async def gone():
            return True

        with pytest.raises(ConnectionError):
            await _while_connected(SimpleNamespace(is_disconnected=gone), work())
        async with asyncio.timeout(HANG_GUARD_S):
            await cancelled.wait()

    asyncio.run(scenario())


def test_overlapping_first_reads_share_one_parse_and_keep_the_original(world, monkeypatch):
    data = pdf(2)
    world.turn("s", "t", [("d", "n.pdf", "application/pdf", data)], upload=False)

    async def put():
        await get_attachment_store().put(
            session_id="s", attachment_id="d", filename="n.pdf", data=data
        )

    world.run(put)
    started, gate, real = threading.Event(), threading.Event(), attachments._native_pages
    submit = attachment_source.submit_attachment_parse
    submissions = []

    async def counted_submit(*args, **kwargs):
        submissions.append(1)
        return await submit(*args, **kwargs)

    async def slow(*args):
        started.set()
        assert await asyncio.to_thread(gate.wait, HANG_GUARD_S)
        return await real(*args)

    async def not_found(*_args, **_kwargs):
        from deeptutor.services.ocr.interface import OcrError, OcrFailure

        raise OcrError(OcrFailure("not_found", "OCR task not found.", False))

    monkeypatch.setattr(attachments, "_native_pages", slow)
    monkeypatch.setattr(attachment_source, "submit_attachment_parse", counted_submit)
    world.ocr.get = not_found
    second_waiting = threading.Event()

    class AsyncioWithObservedWait:
        def __init__(self) -> None:
            self.wait_calls = 0

        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def wait(self, aws, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
            self.wait_calls += 1
            if self.wait_calls == 2:
                second_waiting.set()
            return await asyncio.wait(aws, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(attachment_source, "asyncio", AsyncioWithObservedWait())
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(world.read, "d")
        assert started.wait(HANG_GUARD_S)
        second = pool.submit(world.read, "d")
        assert second_waiting.wait(HANG_GUARD_S)
        gate.set()
        results = [first.result(), second.result()]
    assert [r["reason_code"] for r in results] == ["returned", "returned"]
    assert len(submissions) == 1

    async def original():
        return get_attachment_store().resolve_path(
            session_id="s", attachment_id="d", filename="n.pdf"
        )

    assert world.run(original).read_bytes() == data


def test_text_file_is_one_page_without_images(world):
    world.turn("s", "t", [("n", "notes.md", "text/markdown", b"# Title\nBody.")])
    result = world.read("n")
    assert [p["text"] for p in result["pages"]] == ["# Title\nBody."]
    assert result["notes"] == ["Page images are available for PDF attachments only."]


# ---- logs ---------------------------------------------------------------------------------------


def test_logs_hold_no_content_even_when_reading_breaks(world, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    world.turn("s", "t", [PHOTO, ("d", "notes.pdf", "application/pdf", pdf(2, figure=(0,)))])
    image = world.read("p")["pages"][0]["image"]["data_base64"]
    assert MARKER in world.read("d")["pages"][0]["text"]

    def broken(*_args):
        raise RuntimeError(MARKER + image)

    async def broken_page(*_args):
        broken()

    monkeypatch.setattr(source_text, "pdf_page_visuals", broken_page)
    assert world.read("d")["notes"]
    monkeypatch.setattr(source_text, "photo_jpeg", broken)
    assert world.read("p")["reason_code"] == "dependency_unavailable"
    logged = caplog.text + json.dumps([str(record.__dict__) for record in caplog.records])
    assert "RuntimeError" in logged
    assert MARKER not in logged and image[:60] not in logged
