"""What ``start_turn`` and ``regenerate_last_turn`` prepare, remember and refuse.

Everything before the hand-over is real: the conversation store, workspaces, uploads, accounts and
the permission checks (against the in-memory Casdoor). Only the part that would call a model is
replaced; it records the request it was handed.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from deeptutor.access import entry
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.learning.turn_operations import AcademicTurnService
from deeptutor.services.i18n import t
from deeptutor.services.session import get_session_store
from deeptutor.services.session.turn_runtime import TurnRuntimeManager
from deeptutor.services.session.unsent_uploads import UnsentUploads
from deeptutor.services.workspace import get_content_workspace_service
from deeptutor.services.workspace.context import workspace_context
from deeptutor.services.workspace.models import WorkspaceError
from tests.acceptance.course_identity.harness import CourseEnv, build_env
from tests.casdoor_fake import save_grant
from tests.services.session.test_tm_learning_turns import _open_card
from tests.uploads import upload, upload_id

pytestmark = pytest.mark.asyncio

MODEL = {"profile_id": "team", "model_id": "m"}
OTHER_MODEL = {"profile_id": "team", "model_id": "expensive"}


class RecordingRuntime(TurnRuntimeManager):
    """The turn runtime, with a runner that ends each turn instead of answering it."""

    def __init__(self, store: Any) -> None:
        super().__init__(store)
        self.requests: list[dict[str, Any]] = []

    async def _run_turn(self, execution: Any) -> None:
        self.requests.append(execution.payload)
        await self.store.transition_turn(execution.turn_id, "completed")

    async def finish(self, started: tuple[dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
        """Wait for a started turn; returns the request it ran with."""
        session, turn = started
        execution = self._executions.get(turn["id"])
        if execution is not None:
            await execution.task
        return {**self.requests[-1], "session_id": session["id"], "turn_id": turn["id"]}

    async def send(self, content: str = "什么是特征值？", **fields: Any) -> dict[str, Any]:
        return await self.finish(await self.start_turn({"content": content, **fields}))

    async def preferences(self, session_id: str) -> dict[str, Any]:
        session = await self.store.get_session(session_id)
        assert session is not None
        return session["preferences"]

    def saved(self) -> dict[str, int]:
        """How much of anything a turn leaves behind is stored."""
        with self.store._connect() as db:
            return {
                table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("turns", "messages")
            }


@pytest.fixture
def runtime() -> RecordingRuntime:
    return RecordingRuntime(get_session_store())


# --- Which mode a turn runs in ------------------------------------------------------------------


@pytest.mark.parametrize(("once", "kept"), [(True, "chat"), (False, "tm_mastery")])
async def test_a_turn_in_another_mode_for_once_leaves_the_mode_of_the_conversation(
    runtime: RecordingRuntime, once: bool, kept: str
) -> None:
    sid = (await runtime.send(capability="chat"))["session_id"]
    request = await runtime.send(session_id=sid, capability="tm_mastery", capability_once=once)
    assert request["capability"] == "tm_mastery"
    assert (await runtime.preferences(sid))["capability"] == kept


async def test_answering_again_repeats_a_mode_that_was_chosen_for_once(
    runtime: RecordingRuntime,
) -> None:
    sid = (await runtime.send(capability="chat"))["session_id"]
    snapshot = {"capability": "tm_mastery", "capabilityOnce": True}
    await runtime.store.add_message(
        sid, "user", "讲讲", capability="tm_mastery", metadata={"request_snapshot": snapshot}
    )
    again = await runtime.finish(await runtime.regenerate_last_turn(sid))
    assert again["capability"] == "tm_mastery"
    assert (await runtime.preferences(sid))["capability"] == "chat"


async def test_an_ordinary_turn_that_names_a_course_path_remembers_it_and_its_mode(
    runtime: RecordingRuntime,
) -> None:
    named = await runtime.send(mastery_path_id="path-1", mastery_session_mode="review")
    sid = named["session_id"]
    later = await runtime.send(session_id=sid)
    assert (later["mastery_path_id"], later["mastery_session_mode"]) == ("path-1", "review")
    assert "_tm_course" not in later

    cleared = await runtime.send(session_id=sid, mastery_path_id=None)
    assert cleared["mastery_path_id"] == ""
    assert (await runtime.send(session_id=sid))["mastery_path_id"] == ""


# --- What the student chose ---------------------------------------------------------------------


async def test_every_kind_of_source_reaches_the_turn(runtime: RecordingRuntime) -> None:
    request = await runtime.send(
        knowledge_bases=["admin:kb:algebra", "user:kb:notes"],
        book_references=[{"book_id": "book-1", "page_ids": ["p3", "p4"]}],
        history_references=["earlier"],
        question_notebook_references=[7],
        attachments=[
            upload("notes", "notes.txt", "text/plain", b"abc"),
            {"type": "quote", "text": "这一段"},
            {"type": "upload", "upload_id": upload_id("notes")},
        ],
    )
    assert request["knowledge_bases"] == ["admin:kb:algebra", "user:kb:notes"]
    assert request["book_references"] == [{"book_id": "book-1", "page_ids": ["p3", "p4"]}]
    assert request["history_references"] == ["earlier"]
    assert request["question_notebook_references"] == [7]
    file, quote = request["attachments"]  # A file named twice is one file.
    assert (file["id"], file["filename"], file["type"]) == (
        upload_id("notes"),
        "notes.txt",
        "file",
    )
    assert quote["extracted_text"] == "这一段"
    assert (await runtime.preferences(request["session_id"]))["knowledge_bases"] == [
        "admin:kb:algebra",
        "user:kb:notes",
    ]


async def test_leaving_the_libraries_out_clears_them_for_the_conversation(
    runtime: RecordingRuntime,
) -> None:
    sid = (await runtime.send(knowledge_bases=["admin:kb:algebra"]))["session_id"]
    request = await runtime.send(session_id=sid)
    assert not request.get("knowledge_bases")
    assert (await runtime.preferences(sid))["knowledge_bases"] == []


@pytest.mark.parametrize("field", ["skills", "mcp"])
async def test_a_narrowed_choice_lasts_until_it_is_emptied(
    runtime: RecordingRuntime, field: str
) -> None:
    sid = (await runtime.send(**{field: ["only-this"]}))["session_id"]
    assert (await runtime.send(session_id=sid))[field] == ["only-this"]
    assert (await runtime.send(session_id=sid, **{field: []}))[field] == []
    assert (await runtime.send(session_id=sid))[field] == []


async def test_what_is_chosen_while_answering_again_wins_over_the_conversation(
    runtime: RecordingRuntime,
) -> None:
    sid = (
        await runtime.send(
            skills=["old"],
            mcp=["old"],
            knowledge_bases=["old"],
            mastery_path_id="path-1",
            mastery_session_mode="study",
        )
    )["session_id"]
    snapshot = {"bookReferences": [{"book_id": "old", "page_ids": []}]}
    await runtime.store.add_message(sid, "user", "讲讲", metadata={"request_snapshot": snapshot})

    plain = await runtime.finish(await runtime.regenerate_last_turn(sid))
    kept = {
        "skills": ["old"],
        "mcp": ["old"],
        "book_references": [{"book_id": "old", "page_ids": []}],
        "mastery_path_id": "path-1",
        "mastery_session_mode": "study",
    }
    assert {name: plain[name] for name in kept} == kept

    chosen: dict[str, Any] = {
        "skills": ["new"],
        "mcp": [],
        "book_references": [],
        "history_references": ["earlier"],
        "mastery_path_id": "",
        "mastery_session_mode": "review",
    }
    again = await runtime.finish(await runtime.regenerate_last_turn(sid, chosen))
    assert {name: again[name] for name in chosen} == chosen


@pytest.mark.parametrize(("resent", "routed"), [(True, False), (False, None)])
async def test_a_resend_repeats_whether_the_question_could_change_its_mode(
    runtime: RecordingRuntime, resent: bool, routed: bool | None
) -> None:
    sid = (await runtime.send())["session_id"]
    snapshot = {"autoRoute": False, "bookReferences": [{"book_id": "old", "page_ids": ["p1"]}]}
    await runtime.store.add_message(sid, "user", "讲讲", metadata={"request_snapshot": snapshot})
    again = await runtime.finish(
        await runtime.regenerate_last_turn(sid, {"replay_snapshot": resent})
    )
    assert again.get("auto_route") is routed
    assert again["book_references"] == [{"book_id": "old", "page_ids": ["p1"]}]


@pytest.mark.parametrize("resent", [True, False])
async def test_answering_again_takes_the_files_without_what_was_read_from_them(
    runtime: RecordingRuntime, resent: bool
) -> None:
    """The turn reads them again; the page once waited forever when the old text came along."""
    sid = (await runtime.send())["session_id"]
    file = {
        "type": "file",
        "url": "/files/attachments/s1/att-1/a.pdf",
        "filename": "a.pdf",
        "mime_type": "application/pdf",
        "id": "att-1",
    }
    read = {"base64": "", "extracted_chars": 67619, "extracted_text": "--- Page 1 --- body text"}
    await runtime.store.add_message(sid, "user", "讲讲", attachments=[{**file, **read}])
    again = await runtime.finish(
        await runtime.regenerate_last_turn(sid, {"replay_snapshot": resent})
    )
    assert again["attachments"] == [file]


async def test_answering_again_replaces_the_turn_of_an_answer_saved_by_an_older_version(
    runtime: RecordingRuntime,
) -> None:
    """Such an answer names its turn only in its events."""
    first = await runtime.send()
    sid = first["session_id"]
    question = await runtime.store.add_message(sid, "user", "讲讲")
    await runtime.store.add_message(
        sid,
        "assistant",
        "旧回答",
        events=[{"type": "content"}, {"type": "content", "turn_id": first["turn_id"]}],
        parent_message_id=question,
    )
    again = await runtime.finish(await runtime.regenerate_last_turn(sid))
    assert again["superseded_turn_id"] == first["turn_id"]
    assert [row["content"] for row in await runtime.store.get_messages(sid)] == ["讲讲"]


# --- What an account may use --------------------------------------------------------------------


@dataclass
class Student:
    grant: Callable[..., None]
    runtime: RecordingRuntime


@pytest.fixture
def student(make_user: Any, casdoor_models: Any) -> Iterator[Student]:
    """Runs the test as an account that may use one of the site's two models."""
    models = [{"id": name, "name": name, "model": name} for name in ("m", "expensive")]
    casdoor_models(
        {
            "services": {
                "llm": {
                    "profiles": [
                        {
                            "id": "team",
                            "binding": "openai",
                            "api_key": "synthetic-key",
                            "models": models,
                        }
                    ],
                    "active_profile_id": "team",
                    "active_model_id": "expensive",
                }
            }
        }
    )
    user = make_user("student")

    def grant(**fields: Any) -> None:
        save_grant(
            user.id,
            {"models": {"llm": [{"profile_id": "team", "model_ids": ["m"]}]}, **fields},
        )

    grant()
    with account_context(user.id):
        yield Student(grant, RecordingRuntime(get_session_store()))


async def test_a_student_runs_on_a_granted_model_and_not_on_the_default_of_the_site(
    student: Student,
) -> None:
    request = await student.runtime.send()
    assert request["llm_selection"] == MODEL
    assert (await student.runtime.preferences(request["session_id"]))["llm_selection"] == MODEL


async def test_a_model_that_is_not_granted_starts_nothing(student: Student) -> None:
    sid = (await student.runtime.send())["session_id"]
    before = student.runtime.saved()
    upload("notes", "notes.txt", "text/plain", b"abc")
    with pytest.raises(RuntimeError, match="model"):
        await student.runtime.send(
            session_id=sid,
            llm_selection=OTHER_MODEL,
            attachments=[{"type": "upload", "upload_id": upload_id("notes")}],
        )
    assert student.runtime.saved() == before
    assert (await student.runtime.preferences(sid))["llm_selection"] == MODEL
    assert UnsentUploads.of_account().get(upload_id("notes")) is not None


async def test_a_rejected_first_message_does_not_leave_a_conversation(student: Student) -> None:
    with pytest.raises(RuntimeError, match="model"):
        await student.runtime.send(llm_selection=OTHER_MODEL)
    assert await student.runtime.store.list_sessions() == []


async def test_a_rejected_message_keeps_its_existing_conversation_and_messages(
    student: Student,
) -> None:
    sid = (await student.runtime.send())["session_id"]
    before = await student.runtime.store.get_messages(sid)
    with pytest.raises(RuntimeError, match="model"):
        await student.runtime.send(session_id=sid, llm_selection=OTHER_MODEL)
    assert await student.runtime.store.get_session(sid) is not None
    assert await student.runtime.store.get_messages(sid) == before


async def test_a_cleanup_failure_does_not_hide_the_model_rejection(
    student: Student, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def cannot_read_messages(_session_id: str) -> list[dict[str, Any]]:
        raise RuntimeError("synthetic storage outage")

    monkeypatch.setattr(student.runtime.store, "get_messages", cannot_read_messages)
    with pytest.raises(RuntimeError, match="model"):
        await student.runtime.send(llm_selection=OTHER_MODEL)
    assert "could not remove the empty conversation created for a rejected send" in caplog.text


@pytest.mark.parametrize(
    ("granted", "asked", "used"),
    [
        (["brainstorm"], ["brainstorm", "web_search"], ["brainstorm"]),
        (["brainstorm"], None, ["brainstorm"]),
        (["brainstorm"], [], []),
        ([], ["brainstorm"], []),
        (None, ["brainstorm", "web_search"], ["brainstorm", "web_search"]),
    ],
)
async def test_a_turn_gets_only_the_tools_its_account_may_use(
    student: Student,
    granted: list[str] | None,
    asked: list[str] | None,
    used: list[str],
) -> None:
    student.grant(enabled_tools=granted)
    request = await student.runtime.send(**({} if asked is None else {"tools": asked}))
    assert request["tools"] == used
    assert (await student.runtime.preferences(request["session_id"]))["tools"] == used


@contextmanager
def permission_service_down(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("synthetic outage", request=request)

    transport = httpx.MockTransport(unreachable)
    client = CasdoorClient(
        Config("http://casdoor.test", "gradus", "app", "id", "secret", "gradus/model-gradus"),
        transport=transport,
        async_transport=transport,
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            entry, "_CASDOOR_BACKEND", CasdoorBackend(client, account_reader=lambda _: "someone")
        )
        yield
    client.close()


async def test_a_student_is_asked_to_try_again_while_permissions_cannot_be_checked(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = (await student.runtime.send())["session_id"]
    before = student.runtime.saved()
    with permission_service_down(monkeypatch):
        with pytest.raises(RuntimeError) as refused:
            await student.runtime.send(session_id=sid)
    assert str(refused.value) == t("api.access_busy")
    assert student.runtime.saved() == before
    assert (await student.runtime.send(session_id=sid))["llm_selection"] == MODEL


@pytest.mark.parametrize("asked", [None, ["brainstorm"]])
async def test_a_turn_goes_on_without_tools_while_they_cannot_be_checked(
    runtime: RecordingRuntime, monkeypatch: pytest.MonkeyPatch, asked: list[str] | None
) -> None:
    """The administrator's model needs no check, so only the tools are undecided."""
    with permission_service_down(monkeypatch):
        request = await runtime.send(**({} if asked is None else {"tools": asked}))
    assert request["tools"] == []


# --- Whose conversation and which workspace -----------------------------------------------------


async def test_a_conversation_of_another_account_is_not_found(
    make_user: Any, student: Student
) -> None:
    other = make_user("other")
    save_grant(other.id, {"models": {"llm": [{"profile_id": "team", "model_ids": ["m"]}]}})
    mine = student.runtime
    sid = (await mine.send())["session_id"]
    with account_context(other.id):
        theirs = RecordingRuntime(get_session_store())
        with pytest.raises(RuntimeError, match="Conversation not found"):
            await theirs.send(session_id=sid)
        assert theirs.saved() == {"turns": 0, "messages": 0}
        assert await theirs.store.get_session(sid) is None
    assert mine.saved()["turns"] == 1


async def test_a_message_for_another_workspace_than_its_connection_is_refused() -> None:
    service = get_content_workspace_service()
    algebra, biology = (service.create_workspace(name)["workspace_id"] for name in "AB")
    with workspace_context(algebra):
        runtime = RecordingRuntime(get_session_store())
        with pytest.raises(RuntimeError, match="does not match its connection"):
            await runtime.send(workspace_id=biology)
        assert runtime.saved()["turns"] == 0
        sid = (await runtime.send(workspace_id=algebra))["session_id"]
        assert (await runtime.preferences(sid))["workspace_id"] == algebra


async def test_naming_the_general_workspace_is_the_same_as_naming_none(
    runtime: RecordingRuntime,
) -> None:
    general = get_content_workspace_service().general_binding().workspace_id
    sid = (await runtime.send(workspace_id=general))["session_id"]
    assert (await runtime.preferences(sid))["workspace_id"] is None
    assert (await runtime.send(session_id=sid, workspace_id=None))["session_id"] == sid


async def test_nothing_is_asked_in_an_archived_workspace_until_it_is_restored() -> None:
    service = get_content_workspace_service()
    workspace = service.create_workspace("A")["workspace_id"]
    with workspace_context(workspace):
        runtime = RecordingRuntime(get_session_store())
        sid = (await runtime.send())["session_id"]
        await runtime.store.add_message(sid, "user", "讲讲")
        await runtime.store.add_message(sid, "assistant", "回答")
    before = runtime.saved()
    service.update_workspace(workspace, archived=True)
    with workspace_context(workspace):
        with pytest.raises(WorkspaceError, match="Restore this workspace"):
            await runtime.send(session_id=sid)
        with pytest.raises(RuntimeError, match="Restore this workspace"):
            await runtime.regenerate_last_turn(sid)
    assert runtime.saved() == before
    service.update_workspace(workspace, archived=False)
    with workspace_context(workspace):
        assert (await runtime.send(session_id=sid))["session_id"] == sid


# --- Side conversations -------------------------------------------------------------------------


def about(parent: str, **fields: Any) -> dict[str, Any]:
    return {"selection_tutor_context": {"parent_session_id": parent, **fields}}


async def test_a_side_conversation_works_in_the_workspace_of_its_parent(
    runtime: RecordingRuntime,
) -> None:
    service = get_content_workspace_service()
    workspace = service.create_workspace("A", instructions="用几何讲")["workspace_id"]
    parent = (await runtime.send(workspace_id=workspace))["session_id"]
    side = await runtime.send(**about(parent))
    assert side["_content_workspace_id"] == workspace
    assert side["_workspace_instructions"] == "用几何讲"
    preferences = await runtime.preferences(side["session_id"])
    assert preferences["workspace_id"] == workspace
    assert preferences["parent_session_id"] == parent


@pytest.mark.parametrize(
    ("parent", "reason"),
    [
        ("itself", "cannot parent itself"),
        ("its own side conversation", "parent cycle"),
        ("missing", "parent conversation.*could not be found"),
    ],
)
async def test_a_side_conversation_needs_a_parent_above_it(
    runtime: RecordingRuntime, parent: str, reason: str
) -> None:
    sid = (await runtime.send())["session_id"]
    side = (await runtime.send(**about(sid)))["session_id"]
    named = {"itself": sid, "its own side conversation": side, "missing": "gone"}[parent]
    before, preferences = runtime.saved(), await runtime.preferences(sid)
    with pytest.raises(RuntimeError, match=reason):
        await runtime.send(session_id=sid, **about(named))
    assert runtime.saved() == before
    assert await runtime.preferences(sid) == preferences


async def test_a_side_conversation_with_a_deleted_parent_shows_a_chinese_message(
    runtime: RecordingRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_turn_response_language",
        lambda: "zh",
    )
    sid = (await runtime.send())["session_id"]

    with pytest.raises(RuntimeError) as raised:
        await runtime.send(
            language="zh",
            **about("deleted-parent"),
        )

    assert str(raised.value) == "找不到旁支对话的父对话，请刷新后重试。"
    assert "deleted-parent" not in str(raised.value)


async def test_a_passage_that_its_message_does_not_contain_starts_nothing(
    runtime: RecordingRuntime,
) -> None:
    parent = (await runtime.send())["session_id"]
    source = await runtime.store.add_message(parent, "assistant", "特征值是缩放的倍数。")
    before = runtime.saved()
    with pytest.raises(RuntimeError, match="Selected text was not found"):
        await runtime.send(**about(parent, source_message_id=source, selected_text="没有这句"))
    assert runtime.saved() == before
    side = await runtime.send(**about(parent, source_message_id=source, selected_text="缩放的倍数"))
    assert side["selection_tutor_context"]["source_message_text"] == "特征值是缩放的倍数。"


# --- The same message twice, and edits ----------------------------------------------------------


async def test_a_message_that_arrives_twice_runs_once(runtime: RecordingRuntime) -> None:
    """Two connections can both pass the earlier check of the application service."""
    sid = await runtime.store.reserve_submission("message-1", "digest", None)
    message = {
        "session_id": sid,
        "client_submission_id": "message-1",
        "attachments": [upload("notes", "notes.txt", "text/plain", b"abc")],
    }
    first = await runtime.send(**message)
    # The runner saves the message, which uses the file up.
    await runtime.store.add_message(
        sid,
        "user",
        "什么是特征值？",
        attachments=first["attachments"],
        metadata={"client_submission_id": "message-1"},
    )
    second = await runtime.send(**message)
    assert second["turn_id"] == first["turn_id"]
    assert len(runtime.requests) == 1
    assert runtime.saved()["turns"] == 1
    # The repeat left the conversation free for the next message.
    assert (await runtime.send(session_id=sid))["turn_id"] != first["turn_id"]


@pytest.mark.parametrize("extra", [{"persist_user_message": False}, {"regenerate": True}])
async def test_an_edit_without_a_new_message_discards_nothing(
    runtime: RecordingRuntime, extra: dict[str, Any]
) -> None:
    sid = (await runtime.send())["session_id"]
    question = await runtime.store.add_message(sid, "user", "讲讲")
    answer = await runtime.store.add_message(sid, "assistant", "回答", parent_message_id=question)
    before = await runtime.store.get_messages(sid)
    with pytest.raises(RuntimeError, match="must send a new user message"):
        await runtime.send(
            session_id=sid, edited_message_id=question, newest_seen_message_id=answer, **extra
        )
    assert await runtime.store.get_messages(sid) == before
    assert runtime.saved()["turns"] == 1


# --- Learning turns while the academic side fails -----------------------------------------------


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    return build_env(monkeypatch, tmp_path)


async def _lesson(env: CourseEnv) -> tuple[str, str]:
    """A conversation about a course, as (conversation, course path)."""
    course = await env.create_course("线性代数")
    env.jev.probs = {"线性代数": 0.95}
    first = await env.turns.send(None, "线性代数的特征值")
    assert first.course["status"] == "bound"
    return first.session_id, course["path_id"]


async def test_an_answer_to_a_card_is_refused_while_it_cannot_be_recorded(
    env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.learning.models import InteractionStatus
    from deeptutor.learning.service import LearningService

    sid, path_id = await _lesson(env)
    card = _open_card(path_id, "q-synthetic")
    answer = {"question_id": card, "text": "B"}
    ran, messages = env.turns.entered, await env.turns.store.get_messages(sid)

    async def down(_self: Any, _request: Any) -> None:
        raise RuntimeError("academic side down")

    with monkeypatch.context() as patch:
        patch.setattr(AcademicTurnService, "course_context", down)
        with pytest.raises(RuntimeError, match="retry the answer"):
            await env.turns.send(sid, "B", mastery_answer=answer)
    assert env.turns.entered == ran
    assert await env.turns.store.get_messages(sid) == messages
    cards = LearningService().store
    assert cards.get_interaction(path_id, card).status == InteractionStatus.REGISTERED

    await env.turns.send(sid, "B", mastery_answer=answer)
    assert env.turns.entered == ran + 1
    assert cards.get_interaction(path_id, card).status in {
        InteractionStatus.ANSWERED,
        InteractionStatus.GRADED,
    }


async def test_a_turn_cancelled_while_its_course_is_read_does_not_run(
    env: CourseEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid, _path_id = await _lesson(env)
    ran = env.turns.entered
    read = AcademicTurnService.course_context
    cancelled = []

    async def cancel_meanwhile(self: Any, request: Any) -> Any:
        active = await env.turns.store.get_active_turn(sid)
        cancelled.append(active["id"])
        await env.turns.store.update_turn_status(active["id"], "cancelled")
        return await read(self, request)

    with monkeypatch.context() as patch:
        patch.setattr(AcademicTurnService, "course_context", cancel_meanwhile)
        with pytest.raises(RuntimeError, match="cancelled while starting"):
            await env.turns.send(sid, "继续")
    assert env.turns.entered == ran
    assert (await env.turns.store.get_turn(cancelled[0]))["status"] == "cancelled"
    assert (await env.turns.send(sid, "继续")).course["status"] == "bound"
