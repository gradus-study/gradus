"""The files a teaching turn sends the tutor, from the page's send to the request body.

Real session store, turn executor, attachment store, orchestrator and capability; tm-service is a
localhost stub that records the body it receives.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import base64
import errno
import io
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.turn_attachments import collect_turn_attachments
from deeptutor.learning.explanation_memory import MasteryContextBuilder
from deeptutor.runtime.orchestrator import ChatOrchestrator
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import (
    attachment_parse_status,
    attachment_source,
    search_attachment_chunks,
)
from deeptutor.services.rag.attachment_store import LocalDiskAttachmentStore
from deeptutor.services.session import attachments as session_attachments
from deeptutor.services.session.context_builder import ContextBuilder
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from tests.acceptance.course_identity.harness import build_env, configure_tm_env
from tests.acceptance.learning_data.harness import bound_turn
from tests.adapters.test_tm_retrieval_grant import (
    SYNTHETIC_RETRIEVAL_SECRET,
    SYNTHETIC_RETRIEVAL_TOKEN,
)
from tests.adapters.tm_service_stub import TmServiceStub
from tests.uploads import as_sent, name_of, upload_id

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("library_search")]

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def sent(name: str, data: bytes = _PNG, mime_type: str = "image/png") -> dict[str, Any]:
    kind = "image" if mime_type.startswith("image/") else "file"
    return {
        "type": kind,
        "id": name.split(".")[0],
        "filename": name,
        "mime_type": mime_type,
        "base64": base64.b64encode(data).decode(),
    }


class Lesson:
    def __init__(self, turns: Any, stub: TmServiceStub, files: LocalDiskAttachmentStore) -> None:
        self.turns = turns
        self.stub = stub
        self.files = files
        self.sid: str | None = None
        self.reader = SQLiteSessionReader(turns.store.db_path)

    def body(self, turn_id: str) -> dict[str, Any]:
        [body] = [r.body for r in self.stub.snapshot() if r.body.get("turn_id") == turn_id]
        return body

    async def ask(self, text: str, attachments: Any = (), **extra: Any) -> dict[str, Any]:
        result = await self.turns.send(self.sid, text, attachments=list(attachments), **extra)
        assert not [e.content for e in result.events if e.type.value == "error"]
        self.sid = result.session_id
        return self.checked(result.turn_id)

    def checked(self, turn_id: str) -> dict[str, Any]:
        """The request body, whose files must all be readable through the single-file lookup."""
        body = self.body(turn_id)
        # Without this turn's grant the tutor could not fetch any of them.
        grant = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET).verify(body["retrieval_grant"])
        assert grant.turn_id == turn_id
        for item in body["attachments"]:
            found = self.reader.get_turn_attachment(turn_id, item["attachment_id"])
            assert found == {
                "session_id": self.sid,
                **{k: item[k] for k in ("attachment_id", "filename", "mime_type")},
            }
        return body

    async def messages(self) -> list[dict[str, Any]]:
        return await self.turns.store.get_messages(self.sid)


def ages(body: dict[str, Any]) -> list[tuple[str, int]]:
    return [(name_of(item["attachment_id"]), item["turns_ago"]) for item in body["attachments"]]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    env = build_env(monkeypatch, tmp_path)
    # A source checkout has no installed entry point for the capability.
    registry = SimpleNamespace(
        get={"tm_mastery": TmMasteryCapability()}.get, list_capabilities=lambda: ["tm_mastery"]
    )
    monkeypatch.setattr(
        "deeptutor.runtime.orchestrator.ChatOrchestrator", lambda: ChatOrchestrator(registry)
    )
    files = LocalDiskAttachmentStore(tmp_path / "attachments")
    monkeypatch.setattr(session_attachments, "get_attachment_store", lambda: files)
    monkeypatch.setattr(
        "deeptutor.services.rag.attachment_store.get_attachment_store", lambda: files
    )
    monkeypatch.setattr(attachment_source, "get_attachment_store", lambda: files)
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.rag.attachments.get_path_service", lambda: paths)
    env.files = files
    return env


@pytest.fixture
def lesson(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    with TmServiceStub() as stub:
        configure_tm_env(monkeypatch, stub.url)
        monkeypatch.setenv("TM_RETRIEVAL_SECRET", SYNTHETIC_RETRIEVAL_SECRET)
        monkeypatch.setenv("TM_RETRIEVAL_TOKEN", SYNTHETIC_RETRIEVAL_TOKEN)
        yield Lesson(env.turns, stub, env.files)


async def test_a_turn_without_files_sends_an_empty_list(lesson: Lesson) -> None:
    body = await lesson.ask("什么是特征值？")
    assert body["schema_version"] == "tm.turn_request.v10"
    assert body["attachments"] == []


async def test_a_picture_without_words_reaches_the_tutor(lesson: Lesson) -> None:
    body = await lesson.ask("", [sent("photo.png")])
    assert body["messages"][-1] == {"role": "user", "content": ""}
    assert body["attachments"] == [
        {
            "attachment_id": upload_id("photo"),
            "kind": "image",
            "filename": "photo.png",
            "mime_type": "image/png",
            "turns_ago": 0,
        }
    ]


@pytest.fixture
def real_history(lesson: Lesson, monkeypatch: pytest.MonkeyPatch) -> None:
    """The course harness replaces both history builders."""
    monkeypatch.setattr("deeptutor.services.session.context_builder.ContextBuilder", ContextBuilder)
    monkeypatch.setattr(
        "deeptutor.services.session.turns.context_assembler.TurnContextAssembler"
        "._create_context_builder",
        lambda self, *, tutoring=False: MasteryContextBuilder(self.store),
    )


@pytest.mark.parametrize("named", [True, False], ids=["page", "resend"])
async def test_regenerating_sends_the_question_once(
    lesson: Lesson, real_history: None, named: bool
) -> None:
    async def again() -> list[tuple[str, str]]:
        # The page names the answer it shows; other callers name nothing.
        last = (await lesson.messages())[-1]["id"] if named else None
        _session, turn = await lesson.turns.runtime.regenerate_last_turn(
            lesson.sid, message_id=last
        )
        await lesson.turns.drain(turn["id"])
        return [(m["role"], m["content"]) for m in lesson.checked(turn["id"])["messages"]]

    await lesson.ask("第一问")
    assert await again() == [("user", "第一问")]
    second = await lesson.ask("第二问")
    asked = [(m["role"], m["content"]) for m in second["messages"]]
    assert [role for role, _text in asked] == ["user", "assistant", "user"]
    assert await again() == asked
    assert await again() == asked


async def test_a_picture_only_question_stays_in_the_history(
    lesson: Lesson, real_history: None
) -> None:
    await lesson.ask("", [sent("photo.png")])
    body = await lesson.ask("第二步为什么这样写？")
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][0]["content"] == ""
    assert ages(body) == [("photo", 1)]


async def test_a_refused_picture_only_question_shows_the_tutors_sentence(lesson: Lesson) -> None:
    result = await lesson.turns.send(
        None,
        "",
        attachments=[sent("photo.png")],
        config={"stub_mode": "error_code=empty_message|请写下你想问的问题，再发一次。"},
    )
    [error] = [e for e in result.events if e.type.value == "error"]
    assert error.content == "请写下你想问的问题，再发一次。"
    assert error.metadata["retryable"] is False
    assert (await lesson.turns.store.get_turn(result.turn_id))["error"] == error.content


async def test_turns_ago_counts_picture_only_messages(lesson: Lesson) -> None:
    await lesson.ask("这题怎么做", [sent("first.png")])
    await lesson.ask("先等等")
    await lesson.ask("", [sent("second.png")])
    body = await lesson.ask("继续")
    assert ages(body) == [("second", 1), ("first", 3)]


async def test_files_of_one_message_keep_their_order(lesson: Lesson) -> None:
    await lesson.ask("旧的", [sent("z.png"), sent("a.png")])
    body = await lesson.ask("三张", [sent("c.png"), sent("a2.png"), sent("b.png")])
    assert ages(body) == [("c", 0), ("a2", 0), ("b", 0), ("z", 1), ("a", 1)]


async def test_the_oldest_files_beyond_twenty_are_dropped(lesson: Lesson) -> None:
    for turn in range(3):
        body = await lesson.ask("图", [sent(f"t{turn}n{n}.png") for n in range(8)])
    expected = [(f"t{2 - age}n{n}", age) for age in range(3) for n in range(8)]
    assert ages(body) == expected[:20]


async def test_a_file_sent_again_is_listed_once_at_its_latest_place(lesson: Lesson) -> None:
    await lesson.ask("看图", [sent("photo.png"), sent("other.png")])
    [record, _other] = (await lesson.messages())[0]["attachments"]
    again = {"type": "image", "id": record["id"]}
    body = await lesson.ask("再看这张", [again])
    assert ages(body) == [("photo", 0), ("other", 1)]


async def test_each_branch_sends_only_its_own_files(lesson: Lesson) -> None:
    await lesson.ask("第一问", [sent("root.png")])
    await lesson.ask("第二问", [sent("old.png")])
    root_answer, old_question, old_answer = (await lesson.messages())[1:4]

    edited = await lesson.ask(
        "改过的第二问",
        [sent("new.png")],
        parent_message_id=root_answer["id"],
        edited_message_id=old_question["id"],
        newest_seen_message_id=10**9,
    )
    assert ages(edited) == [("new", 0), ("root", 1)]

    # Back on the first version, and on the edited one again.
    back = await lesson.ask("回到旧分支", parent_message_id=old_answer["id"])
    assert ages(back) == [("old", 1), ("root", 2)]
    new_answer = next(
        m
        for m in await lesson.messages()
        if m["role"] == "assistant" and m["metadata"].get("turn_id") == edited["turn_id"]
    )
    forward = await lesson.ask("回到新分支", parent_message_id=new_answer["id"])
    assert ages(forward) == [("new", 1), ("root", 2)]


async def test_regenerating_sends_the_files_of_the_original_question(lesson: Lesson) -> None:
    await lesson.ask("第一问", [sent("root.png")])
    await lesson.ask("第二问", [sent("photo.png")])
    _session, again = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(again["id"])
    assert ages(lesson.checked(again["id"])) == [("photo", 0), ("root", 1)]


def docx_with_picture() -> bytes:
    from docx import Document
    from PIL import Image

    picture = io.BytesIO()
    Image.effect_noise((300, 300), 90).save(picture, "PNG")
    picture.seek(0)
    document = Document()
    document.add_paragraph("A worksheet with one drawing.")
    document.add_picture(picture)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


async def test_only_what_the_student_sent_is_listed(lesson: Lesson) -> None:
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    quote = {"type": "quote", "text": "引用"}
    svg = sent("drawing.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml")
    body = await lesson.ask("看看", [quote, sent("sheet.docx", docx_with_picture(), docx), svg])
    kinds = {name_of(item["attachment_id"]): item["kind"] for item in body["attachments"]}
    assert kinds == {"sheet": "file", "drawing": "file"}

    question = (await lesson.messages())[0]
    records = [r for r in question["attachments"] if r["type"] != "quote"]
    assert any(r.get("embedded") for r in records)
    # The page resends an edited question's records without their ``embedded`` mark.
    kept = ("type", "id", "filename", "mime_type", "url")
    edited = await lesson.ask(
        "改一下",
        [{key: r[key] for key in kept} for r in records],
        parent_message_id=None,
        edited_message_id=question["id"],
        newest_seen_message_id=10**9,
    )
    assert edited["attachments"] == body["attachments"]


async def test_an_earlier_file_whose_original_is_gone_is_left_out(lesson: Lesson) -> None:
    await lesson.ask("看图", [sent("gone.png"), sent("kept.png")])
    lesson.files.resolve_path(
        session_id=lesson.sid, attachment_id=upload_id("gone"), filename="gone.png"
    ).unlink()
    assert ages(await lesson.ask("继续")) == [("kept", 1)]


async def test_a_file_lost_while_it_was_sent_is_still_listed(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tutor then says it could not be read, instead of seeing an empty message."""
    executor = lesson.turns.runtime
    read = executor._read_new_files

    async def lose(session_id: str, records: Any, new_ids: Any) -> None:
        for path in lesson.files.root.rglob("*photo.png"):
            path.unlink()
        await read(session_id, records, new_ids)

    with monkeypatch.context() as patch:
        patch.setattr(executor, "_read_new_files", lose)
        assert ages(await lesson.ask("", [sent("photo.png")])) == [("photo", 0)]
    assert ages(await lesson.ask("继续")) == []


async def test_a_full_disk_refuses_the_message_and_keeps_its_files(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.rag import unsent_uploads

    def disk_full(*_args: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    photo = as_sent(sent("photo.png"))
    with monkeypatch.context() as patch:
        patch.setattr(unsent_uploads, "move_file", disk_full)
        with pytest.raises(RuntimeError, match="no room"):
            await lesson.turns.runtime.start_turn(
                {"content": "看图", "language": "en", "attachments": [photo]}
            )
    assert unsent_uploads.UnsentUploads.of_account().get(photo["upload_id"])


async def test_a_request_outside_the_contract_shows_the_general_sentence(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from deeptutor.adapters.tm_service import capability

    # Two entries for one file: only the request model refuses this.
    async def twice(turn_id: str) -> list[Any]:
        return await collect_turn_attachments(turn_id) * 2

    monkeypatch.setattr(capability, "collect_turn_attachments", twice)
    result = await lesson.turns.send(None, "看图", attachments=[sent("photo.png")])
    [error] = [e for e in result.events if e.type.value == "error"]
    assert error.content.startswith("Something went wrong on the server.")
    assert error.metadata["error_code"] == "tm_service_input"
    assert (await lesson.turns.store.get_turn(result.turn_id))["error"] == error.content
    assert "does not satisfy tm.turn_request.v10" in caplog.text
    assert lesson.stub.snapshot() == []


@pytest.mark.parametrize("fault", ["database", "unknown_turn"])
async def test_a_failed_lookup_fails_the_turn_and_can_be_retried(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def broken(*_args: Any) -> None:
        if fault == "database":
            raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteSessionReader, "list_turn_attachments", broken)
        failed = await lesson.turns.send(None, "看图", attachments=[sent("photo.png")])
    lesson.sid = failed.session_id
    [error] = [e for e in failed.events if e.type.value == "error"]
    assert error.metadata["error_code"] == "tm_turn_attachments_unavailable"
    assert error.metadata["retryable"] is True
    assert "locked" not in error.content and "tm-service" not in error.content
    assert lesson.stub.snapshot() == []

    _session, again = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(again["id"])
    assert ages(lesson.checked(again["id"])) == [("photo", 0)]


async def test_an_outline_that_needs_replanning_answers_without_a_file_notice(
    env: Any, lesson: Lesson, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder

    lesson.sid = (await bound_turn(env))["session_id"]
    before = len(lesson.stub.snapshot())
    monkeypatch.setattr(MasterySnapshotBuilder, "build_for_turn", lambda *_a, **_k: (True, None))
    result = await lesson.turns.send(lesson.sid, "看图", attachments=[sent("photo.png")])
    content = [e.content for e in result.events if e.type.value == "content"]
    assert content == [TmMasteryCapability.REPLAN_NOTICE["en"]]
    assert len(lesson.stub.snapshot()) == before


async def test_a_linear_session_from_before_branches_keeps_its_files(
    env: Any, lesson: Lesson
) -> None:
    """Rows written before messages had a parent, continued by a page that names none."""
    path = env.turns.store.db_path
    await env.turns.store.create_session("Old", "old-session")
    for name in ("one", "two"):
        await lesson.files.put(
            session_id="old-session", attachment_id=name, filename=f"{name}.png", data=_PNG
        )
    with sqlite3.connect(path) as conn:
        for role, name in (("user", "one"), ("assistant", ""), ("user", "two"), ("assistant", "")):
            records = [{"type": "image", "id": name, "filename": f"{name}.png"}] if name else []
            conn.execute(
                "INSERT INTO messages(session_id,role,content,attachments_json,created_at) "
                "VALUES('old-session',?,'old',?,1)",
                (role, json.dumps(records)),
            )
        conn.execute("DROP INDEX idx_messages_parent")
        conn.execute("ALTER TABLE messages DROP COLUMN parent_message_id")
    SQLiteSessionStore(path)  # The upgrade a server start performs.

    lesson.sid = "old-session"
    body = await lesson.ask("继续", [sent("three.png")])
    assert [(i["attachment_id"], i["turns_ago"]) for i in body["attachments"]] == [
        (upload_id("three"), 0),
        ("two", 1),
        ("one", 2),
    ]


# ---- waiting for a file that is still being parsed ----------------------------------------------


def scanned_pdf() -> dict[str, Any]:
    import pikepdf

    with pikepdf.Pdf.new() as document:
        document.add_blank_page()
        out = io.BytesIO()
        document.save(out)
    return sent("scan.pdf", out.getvalue(), "application/pdf")


class SlowOcr:
    """Never finishes until the test gives it a page."""

    page: str | None = None
    page_count = 1
    gate: asyncio.Event | None
    expected_reads: int
    reads_started: int
    all_reads_started: asyncio.Event

    def __init__(self) -> None:
        self.gate = None
        self.expected_reads = 0
        self.reads_started = 0
        self.all_reads_started = asyncio.Event()

    async def submit(self, request: Any, **_kwargs: Any) -> SimpleNamespace:
        return await self.get(request.request_id)

    async def get(self, request_id: str, **_kwargs: Any) -> SimpleNamespace:
        if self.gate is not None:
            self.reads_started += 1
            if self.reads_started >= self.expected_reads:
                self.all_reads_started.set()
            await self.gate.wait()
        result = None
        if self.page is not None:
            pages = [
                SimpleNamespace(page_index=index, markdown=self.page, elements=())
                for index in range(self.page_count)
            ]
            result = SimpleNamespace(page_count=self.page_count, pages=pages)
        state = "parsed" if result else "parsing"
        return SimpleNamespace(request_id=request_id, state=state, failure=None, result=result)


@pytest.fixture
def endless_ocr(monkeypatch: pytest.MonkeyPatch) -> SlowOcr:
    service = SlowOcr()
    monkeypatch.setattr("deeptutor.services.ocr.get_ocr_service", lambda: service)
    return service


async def _send_scan(lesson: Lesson, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        _use_attachment_clock(patch)
        assert ages(await lesson.ask("看文件", [scanned_pdf()])) == [("scan", 0)]


def _use_attachment_clock(patch: Any) -> None:
    from deeptutor.services.rag import attachment_execution

    clock = SimpleNamespace(now=0.0)

    class NoTimeout:
        def __init__(self, delay):
            self.delay = delay

        async def __aenter__(self):
            clock.now += self.delay
            return self

        async def __aexit__(self, *_args):
            return False

    async def sleep(delay: float) -> None:
        clock.now += delay
        await asyncio.sleep(0)

    fake_asyncio = SimpleNamespace(
        **{
            **vars(asyncio),
            "get_running_loop": lambda: SimpleNamespace(time=lambda: clock.now),
            "sleep": sleep,
            "timeout": NoTimeout,
        }
    )
    patch.setattr(attachment_execution, "asyncio", fake_asyncio)


async def _read_as_tutor(lesson: Lesson, body: dict[str, Any], patch: Any) -> dict[str, Any]:
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
    from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
    from deeptutor.adapters.tm_service.source_text import TmSourceTextService
    from deeptutor.adapters.tm_service.source_text_v3_contract import SourceTextRequest

    [item] = body["attachments"]
    request = SourceTextRequest(
        schema_version="dt.source_text.v3",
        turn_id=body["turn_id"],
        user_id=body["user"]["id"],
        grant=body["retrieval_grant"],
        material={
            "document_id": item["attachment_id"],
        },
        range={"kind": "all"},
    )
    result = await TmSourceTextService(
        RetrievalGrantVerifier(TmRetrievalSettings.from_env().secret)
    ).handle(request)
    return {**result, "status": result["outcome"], "reason": result["reason_code"]}


async def _longest_stall(stop: asyncio.Event) -> float:
    last = time.monotonic()  # noqa: TID251 -- measures real event-loop stalls during the parse wait
    longest = 0.0
    while not stop.is_set():
        await asyncio.sleep(0.01)  # noqa: TID251 -- real scheduling interval for the loop-stall probe
        now = time.monotonic()  # noqa: TID251 -- compares actual loop scheduling against the probe
        longest, last = max(longest, now - last), now
    return longest


@pytest.mark.wall_clock
async def test_an_endless_parse_holds_the_turn_for_about_five_seconds(
    lesson: Lesson, endless_ocr: SlowOcr
) -> None:
    stop = asyncio.Event()
    ticker = asyncio.create_task(_longest_stall(stop))
    turn = asyncio.create_task(lesson.ask("看文件", [scanned_pdf(), sent("photo.png")]))
    while not lesson.stub.snapshot():
        assert not turn.done(), turn.result()
        await asyncio.sleep(0)
    reached = time.time()  # noqa: TID251 -- measures the real parse-wait window under test
    stop.set()
    # From the first word on the parse; accepting and reading the file comes before the wait.
    first = next(
        e.timestamp
        for _turn, e in lesson.turns.published
        if e.source == "attachment_parsing" and e.stage == "parsing"
    )
    assert 4.5 <= reached - first < 7.0
    assert await ticker < 1.0
    body = await turn
    assert [(name_of(i["attachment_id"]), i["kind"]) for i in body["attachments"]] == [
        ("scan", "file"),
        ("photo", "image"),
    ]


@pytest.mark.parametrize("files", [[], [sent("photo.png")]], ids=["words", "photo"])
async def test_a_turn_without_a_new_file_does_not_wait_for_an_old_one(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, endless_ocr: SlowOcr, files: list[Any]
) -> None:
    await _send_scan(lesson, monkeypatch)
    _refuse_parse_wait(monkeypatch)
    body = await lesson.ask("先问别的", files)
    assert ("scan", 1) in ages(body)


async def test_an_old_file_can_be_read_once_its_parse_has_finished(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, endless_ocr: SlowOcr
) -> None:
    await _send_scan(lesson, monkeypatch)
    waiting = await _read_as_tutor(lesson, await lesson.ask("先问别的"), monkeypatch)
    assert (waiting["status"], waiting["reason"]) == ("not_ready", "parsing")

    endless_ocr.page = "第一题：求特征值。"
    found = await _read_as_tutor(lesson, await lesson.ask("现在看文件"), monkeypatch)
    assert (found["status"], found["reason"]) == ("ok", "returned")
    assert [page["text"] for page in found["pages"]] == ["第一题：求特征值。"]


async def test_a_turn_makes_a_finished_long_file_searchable(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, endless_ocr: SlowOcr
) -> None:
    await _send_scan(lesson, monkeypatch)
    assert search_attachment_chunks(lesson.sid, "resonance") == []
    endless_ocr.page, endless_ocr.page_count = "resonance notes", 21
    # The stub never reads a file, as in a handout turn, whose tutor only searches.
    body = await lesson.ask("讲讲共振")
    assert ages(body) == [("scan", 1)]
    assert attachment_parse_status(lesson.sid, upload_id("scan"))["state"] == "parsed"
    found = search_attachment_chunks(lesson.sid, "resonance", top_k=30)
    assert {hit["page"] for hit in found} == set(range(1, 22))


async def test_only_the_new_file_is_waited_for(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, endless_ocr: SlowOcr
) -> None:
    await _send_scan(lesson, monkeypatch)
    _refuse_parse_wait(monkeypatch)
    body = await lesson.ask("看新的", [sent("notes.txt", b"plain notes", "text/plain")])
    assert ages(body) == [("notes", 0), ("scan", 1)]
    assert attachment_parse_status(lesson.sid, upload_id("notes"))["state"] == "parsed"

    _session, again = await lesson.turns.runtime.regenerate_last_turn(lesson.sid)
    await lesson.turns.drain(again["id"])
    assert ages(lesson.checked(again["id"])) == [("notes", 0), ("scan", 1)]
    assert attachment_parse_status(lesson.sid, upload_id("scan"))["state"] == "parsing"


def _refuse_parse_wait(monkeypatch) -> None:
    from deeptutor.services.rag import attachment_execution

    async def unexpected_wait(_delay):
        pytest.fail("An old parsing file must not hold the turn's new-file wait open")

    monkeypatch.setattr(
        attachment_execution,
        "asyncio",
        SimpleNamespace(**{**vars(asyncio), "sleep": unexpected_wait}),
    )


async def _old_files(lesson: Lesson, monkeypatch: pytest.MonkeyPatch, count: int) -> list[str]:
    with monkeypatch.context() as patch:
        _use_attachment_clock(patch)
        for start in range(0, count, 10):
            files = [{**scanned_pdf(), "id": f"old{i}"} for i in range(start, start + 10)]
            await lesson.ask("看文件", files)
    return [upload_id(f"old{i}") for i in range(count)]


async def test_every_old_file_is_brought_up_to_date(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, endless_ocr: SlowOcr
) -> None:
    old = await _old_files(lesson, monkeypatch, 30)
    endless_ocr.page = "resonance notes"
    body = await lesson.ask("继续")
    assert len(body["attachments"]) == 20

    async def updated() -> bool:
        return all(attachment_parse_status(lesson.sid, i)["state"] == "parsed" for i in old)

    # On a busy machine the last ones may finish just after the turn went on.
    async with asyncio.timeout(10):
        while not await updated():
            await asyncio.sleep(0)


async def test_slow_checks_of_old_files_do_not_add_up_and_still_finish(
    lesson: Lesson, monkeypatch: pytest.MonkeyPatch, endless_ocr: SlowOcr
) -> None:
    old = await _old_files(lesson, monkeypatch, 10)
    endless_ocr.page, endless_ocr.gate = "resonance notes", asyncio.Event()
    endless_ocr.expected_reads = 4
    endless_ocr.reads_started = 0

    from deeptutor.services.rag import attachment_execution

    async def pending_checks(tasks, *, timeout):
        await endless_ocr.all_reads_started.wait()
        return set(), set(tasks)

    monkeypatch.setattr(
        attachment_execution,
        "asyncio",
        SimpleNamespace(**{**vars(asyncio), "wait": pending_checks}),
    )
    try:
        async with asyncio.timeout(10):
            body = await lesson.ask("继续")
        assert len(body["attachments"]) == len(old)
        assert endless_ocr.reads_started == 4
        assert all(attachment_parse_status(lesson.sid, aid)["state"] == "parsing" for aid in old)
    finally:
        endless_ocr.gate.set()
    async with asyncio.timeout(10):
        while any(attachment_parse_status(lesson.sid, i)["state"] != "parsed" for i in old):
            await asyncio.sleep(0)


async def test_cancelling_while_a_file_is_parsed_stops_at_once(
    lesson: Lesson, endless_ocr: SlowOcr
) -> None:
    _sid, turn_id = await lesson.turns.start(None, "看文件", attachments=[scanned_pdf()])

    def parsing() -> bool:
        return any(
            e.source == "attachment_parsing" and e.stage == "parsing"
            for e in lesson.turns.events_for(turn_id)
        )

    async with asyncio.timeout(4):
        while not parsing():
            await asyncio.sleep(0)
    assert await lesson.turns.runtime.cancel_turn(turn_id)
    assert (await lesson.turns.store.get_turn(turn_id))["status"] == "cancelled"
    assert lesson.stub.snapshot() == []
