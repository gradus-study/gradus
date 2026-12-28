"""Shared offline harness for the course identity tests.

Everything here is offline: a scripted JEV client, a scripted task-model name suggester, a temporary
LearningStore and session DB, and the in-process FastAPI app. Sockets to non-loopback hosts are refused.

Interface assumptions (A1-A12). The implementation must satisfy these. Where an assumption is wrong the test
fails and the message says which assumption broke.

  A1  Routes. deeptutor/modules/manifests/mastery.json gains a route entry with options.prefix "/api/courses".
     The harness reads its "reference" ("module:attr") from the manifest, so the module name is
      not fixed. The mastery-path router ("/api/mastery-paths") is mounted from the same manifest.
  A2  Store root. LearningStore() without a root takes get_path_service() from deeptutor.learning.storage and
      prepare_mastery_v2_root() from deeptutor.learning.migration. The harness patches both (the workspace is
      tmp_path/"workspace"). The course tables live in LearningStore().db_path. Raw SQL reads
      use the course tables (tm_courses, tm_course_aliases, tm_session_courses, tm_turn_records,
      tm_course_proposals, tm_deleted_sessions).
  A3  JEV. The matcher gets its client by calling deeptutor.learning.fill_blank_jev.default_client() at match
      time (module attribute lookup). The client is async, client(body) -> dict, with body
      {"model", "state", "questions"}. Course questions are type "noul" and their instructions
      contain the canonical name wrapped in 《》. The discipline question is type "choice".
      Answer shape (assumed, the same as fill_blank_jev.parse_route): {"answers": {qid: {"noul": p}}} and
      {"answers": {qid: {"choice": "<discipline>"}}}. ScriptedJev answers in that shape.
  A4  Name suggestion. The task-model call goes through deeptutor.learning.topic_naming.suggest_topic_name,
      looked up as a module attribute at call time. Exceptions and ""
      both mean "no suggestion" (card keeps an empty name field).
  A5  Turns. deeptutor.services.session.turn_runtime.TurnRuntimeManager(store).start_turn(payload) returns
      (session, turn) with session["id"] and turn["id"]. Payload keys follow TurnRequest: content,
      capability "tm_mastery", workspace_mode "mastery_path", session_id, mastery_path_id, mastery_session_mode,
      language, knowledge_bases. The application service subscription yields events until done.
  A6  Context. The executor hands the orchestrator a UnifiedContext whose metadata carries "course" (the
      data block of schema deeptutor.course.v1) and "superseded_turn_id". The harness replaces ChatOrchestrator with a fake that records the context by
      context.runtime.turn_id, optionally blocks on a gate, and yields CONTENT then DONE.
  A7  Events. TurnRuntimeManager._publish_live_event(execution, event) is the publish point. The harness
      records (execution.turn_id, event) in publish order. Proposal events carry metadata["tm_course_proposal"]
      and SESSION_META carries metadata["tm_course"].
  A8  Wire. deeptutor.adapters.tm_service.capability.build_turn_request(context, attachments) is pure given a current
      user. TmMasteryCapability().run(context, stream) posts to the localhost tm-service stub, so the request
      body is observed through tests.adapters.tm_service_stub.TmServiceStub.
  A9  Practice. deeptutor.adapters.tm_service.practice.PracticeCardPoser(...).pose(request) publishes an
      unavailable notice whose event metadata "reason" is "practice_unavailable_unbound" when the turn has no
      path.
  A10 Store helpers. LearningStore exposes exists(), load(), list_all(), get_path_lease(), acquire_path_lease(),
      bind_session(), count_learning_evidence(), list_learning_evidence(). They already exist and are used as
      they are today.
  A11 Identity. deeptutor.learning.identity.resolve_mastery_path_binding(configured_path_id=..., session_id=...)
      uses the configured path, else the session id; no book maps to a path id.
  A12 Errors. Error bodies are {"detail": {"code": "<snake_case>", "message": "...", ...extra}}.
      Where no exact status is fixed (for example "rejected"), the test accepts any 4xx.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import importlib
from itertools import count
import json
from pathlib import Path
import re
import socket
import sqlite3
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from tests.uploads import as_sent
from tests.services.session.runtime_test_helpers import turn_application_service

# Each send is a new submission, as a browser would make; an edit or a repeat of the same
# text must not reuse an earlier id, and the field is capped at 100 characters.
_SUBMISSION_IDS = count(1)

DT_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = DT_ROOT / "deeptutor" / "modules" / "manifests" / "mastery.json"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PRE_COURSE_UPGRADE_SQL = FIXTURES / "pre_course_upgrade_mastery.sql"

NOT_IMPLEMENTED = "not implemented yet: {}"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

# Matching thresholds, asserted rather than imported (the gate must not inherit implementation defaults).
MAX_COURSES = 24
DEADLINE_S = 3.0
AUTO_MIN = 0.85
CANDIDATE_MIN = 0.40
SHIFT_OTHER_MIN = 0.85
SHIFT_CURRENT_MAX = 0.30


# ---------------------------------------------------------------------------
# Fake JEV client
# ---------------------------------------------------------------------------

_NAME_RE = re.compile(r"《(.+?)》")


def _course_name_in(instructions: str) -> str:
    match = _NAME_RE.search(instructions or "")
    return match.group(1) if match else ""


@dataclass
class ScriptedJev:
    """Fake JEV client. ``probs`` maps canonical course name -> p for the course questions.

    ``mode`` selects a failure: ok, timeout (never answers), error (HTTP 503), missing (no answers),
    nan, out_of_range (p = 1.7). ``unconfigured`` makes default_client() return None.
    """

    probs: dict[str, float] = field(default_factory=dict)
    discipline: str = "math"
    mode: str = "ok"
    bodies: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        if self.mode == "timeout":
            await asyncio.Event().wait()  # the implementation must cut this at deadline_s
        if self.mode == "error":
            raise RuntimeError("JEV HTTP 503")
        if self.mode == "missing":
            return {"answers": {}}
        answers: dict[str, Any] = {}
        for qid, question in body.get("questions", {}).items():
            if question.get("type") == "choice":
                answers[qid] = {"choice": self.discipline}
                continue
            p = self.probs.get(_course_name_in(question.get("instructions", "")), 0.0)
            if self.mode == "nan":
                p = float("nan")
            elif self.mode == "out_of_range":
                p = 1.7
            answers[qid] = {"noul": p}
        return {"answers": answers}

    @property
    def noul_bodies(self) -> list[dict[str, Any]]:
        return [
            b
            for b in self.bodies
            if any(q.get("type") == "noul" for q in b.get("questions", {}).values())
        ]

    @property
    def choice_bodies(self) -> list[dict[str, Any]]:
        return [
            b
            for b in self.bodies
            if any(q.get("type") == "choice" for q in b.get("questions", {}).values())
        ]


@dataclass
class FakeNamer:
    """Fake task-model name suggester."""

    name: str = "课程名称"
    calls: list[str] = field(default_factory=list)
    fail: bool = False

    async def __call__(
        self, goal: str, *, source_labels: list[str] | None = None, language: str = ""
    ) -> str:
        del source_labels, language
        self.calls.append(goal)
        if self.fail:
            raise RuntimeError("task model unavailable")
        return self.name


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


def manifest_routers() -> list[tuple[str, Any]]:
    """(prefix, router) pairs for the course and mastery-path routes, resolved from the manifest."""
    entries = json.loads(MANIFEST.read_text(encoding="utf-8"))["routes"]
    found: list[tuple[str, Any]] = []
    for entry in entries:
        prefix = str(entry.get("options", {}).get("prefix", ""))
        if prefix == "/api/courses" or prefix == "/api/mastery-paths":
            if entry.get("reference", "").endswith(":ws_router"):
                continue
            module_name, attr = entry["reference"].split(":")
            found.append((prefix, getattr(importlib.import_module(module_name), attr)))
    return found


class CourseApi:
    """Async REST client over the in-process app (httpx ASGI transport, no sockets)."""

    def __init__(self, routers: list[tuple[str, Any]]) -> None:
        app = FastAPI()
        for prefix, router in routers:
            app.include_router(router, prefix=prefix)
        # Only the course prefix is gated: the mastery-path routes stay usable while course routes are missing.
        self._has_course_routes = any(prefix == "/api/courses" for prefix, _ in routers)
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if path.startswith("/api/courses") and not self._has_course_routes:
            pytest.fail(
                NOT_IMPLEMENTED.format(
                    f"{method} {path}: no route with prefix /api/courses in mastery.json (A1)"
                )
            )
        return await self._client.request(method, path, **kwargs)

    async def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", path, **kwargs)

    async def aclose(self) -> None:
        await self._client.aclose()


def error_code(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail", {})
    except Exception:  # noqa: BLE001 - a non-JSON error body is a failed assertion below
        return ""
    return detail.get("code", "") if isinstance(detail, dict) else ""


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------


@dataclass
class TurnResult:
    session_id: str
    turn_id: str
    context: Any
    events: list[Any]

    @property
    def course(self) -> dict[str, Any]:
        return (self.context.metadata or {}).get("course", {})


class TurnDriver:
    """Drives real start_turn through TurnRuntimeManager with a fake orchestrator (A5-A7)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from deeptutor.services.session.sqlite_store import SQLiteSessionStore
        from deeptutor.services.session.turn_runtime import TurnRuntimeManager

        self.store = SQLiteSessionStore(tmp_path / "chat_history.db")
        self.runtime = TurnRuntimeManager(self.store)
        self.published: list[tuple[str, Any]] = []
        self.contexts: dict[str, Any] = {}
        self.reply = "已回答"
        self.gate: asyncio.Event | None = None
        self.entered = 0
        driver = self

        original_publish = self.runtime._publish_live_event

        async def record_publish(execution: Any, event: Any) -> Any:
            driver.published.append((execution.turn_id, event))
            return await original_publish(execution, event)

        monkeypatch.setattr(self.runtime, "_publish_live_event", record_publish)

        async def _noop(*_args: Any, **_kwargs: Any) -> None:
            return None

        monkeypatch.setattr(TurnRuntimeManager, "_maybe_generate_session_title", _noop)

        class FakeContextBuilder:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def build(self, **_kwargs: Any) -> SimpleNamespace:
                return SimpleNamespace(
                    conversation_history=[],
                    conversation_summary="",
                    context_text="",
                    token_count=0,
                    budget=0,
                )

        class FakeOrchestrator:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                pass

            async def handle(self, context: Any):
                from deeptutor.core.stream import StreamEvent, StreamEventType

                driver.contexts[context.runtime.turn_id] = context
                driver.entered += 1
                if driver.gate is not None:
                    await driver.gate.wait()
                yield StreamEvent(
                    type=StreamEventType.CONTENT,
                    source="chat",
                    stage="responding",
                    content=driver.reply,
                    metadata={"call_kind": "llm_final_response"},
                )
                yield StreamEvent(type=StreamEventType.DONE, source="chat")

        monkeypatch.setattr(
            "deeptutor.services.llm.config.get_llm_config", lambda: SimpleNamespace()
        )
        monkeypatch.setattr(
            "deeptutor.services.session.context_builder.ContextBuilder", FakeContextBuilder
        )
        # Tutoring turns use MasteryContextBuilder through the same assembler seam; both are faked.
        monkeypatch.setattr(
            "deeptutor.services.session.turns.context_assembler.TurnContextAssembler._create_context_builder",
            lambda self, *, tutoring=False: FakeContextBuilder(),
        )
        monkeypatch.setattr("deeptutor.runtime.orchestrator.ChatOrchestrator", FakeOrchestrator)
        # The wire looks up a turn's files in the store that holds the turn.
        from deeptutor.services.session.ports import adapt_session_store

        reader = adapt_session_store(self.store).reader
        monkeypatch.setattr(
            "deeptutor.adapters.tm_service.turn_attachments.session_reader", lambda: reader
        )
        monkeypatch.setattr(
            "deeptutor.services.skill.get_skill_service",
            lambda: SimpleNamespace(
                summary_entries=lambda: [],
                load_for_context=lambda _skills: "",
                list_skills=lambda: [],
            ),
        )
        monkeypatch.setattr(
            "deeptutor.services.persona.get_persona_service",
            lambda: SimpleNamespace(load_for_context=lambda name: ""),
        )

    def payload(self, session_id: str | None, content: str, **extra: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "content": content,
            "capability": "tm_mastery",
            "workspace_mode": "mastery_path",
            "session_id": session_id,
            "language": "zh",
            "knowledge_bases": ["kb-a"],
            "tools": [],
            "attachments": [],
            "client_submission_id": f"sub-{next(_SUBMISSION_IDS)}",
            "mastery_session_mode": "study",
        }
        data.update(extra)
        data["attachments"] = [as_sent(record) for record in data["attachments"]]
        return data

    async def start(self, session_id: str | None, content: str, **extra: Any) -> tuple[str, str]:
        """Start a turn without waiting for it. Returns (session_id, turn_id)."""
        session, turn = await self.runtime.start_turn(self.payload(session_id, content, **extra))
        return session["id"], turn["id"]

    async def drain(self, turn_id: str) -> None:
        service = turn_application_service(self.runtime)
        async for _event in service.subscribe_turn(turn_id, after_seq=0):
            pass

    async def send(self, session_id: str | None, content: str, **extra: Any) -> TurnResult:
        sid, turn_id = await self.start(session_id, content, **extra)
        await self.drain(turn_id)
        return self.result(sid, turn_id)

    def result(self, session_id: str, turn_id: str) -> TurnResult:
        events = [event for tid, event in self.published if tid == turn_id]
        return TurnResult(
            session_id=session_id,
            turn_id=turn_id,
            context=self.contexts.get(turn_id),
            events=events,
        )

    def events_for(self, turn_id: str) -> list[Any]:
        return [event for tid, event in self.published if tid == turn_id]


def proposals_of(events: list[Any]) -> list[dict[str, Any]]:
    return [
        event.metadata["tm_course_proposal"]
        for event in events
        if isinstance(getattr(event, "metadata", None), dict)
        and "tm_course_proposal" in event.metadata
    ]


def first_index(events: list[Any], predicate: Callable[[Any], bool]) -> int:
    for index, event in enumerate(events):
        if predicate(event):
            return index
    return -1


def is_content(event: Any) -> bool:
    return getattr(event.type, "value", str(event.type)) == "content"


def is_done(event: Any) -> bool:
    return getattr(event.type, "value", str(event.type)) == "done"


def has_proposal(event: Any) -> bool:
    return (
        isinstance(getattr(event, "metadata", None), dict)
        and "tm_course_proposal" in event.metadata
    )


# ---------------------------------------------------------------------------
# Raw SQL on the store
# ---------------------------------------------------------------------------


def rows(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def one(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    found = rows(db_path, sql, params)
    return found[0] if found else None


def table_names(db_path: Path) -> set[str]:
    return {
        row["name"] for row in rows(db_path, "SELECT name FROM sqlite_master WHERE type='table'")
    }


# ---------------------------------------------------------------------------
# Environment bundle
# ---------------------------------------------------------------------------


@dataclass
class CourseEnv:
    root: Path
    workspace: Path
    db_path: Path
    api: Any
    jev: ScriptedJev
    namer: FakeNamer
    turns: TurnDriver

    # convenience -------------------------------------------------------
    async def create_course(
        self, name: str, discipline: str = "math", *, status_code: int = 201, **extra: Any
    ) -> dict[str, Any]:
        body = {"discipline": discipline, "canonical_name": name, **extra}
        response = await self.api.post("/api/courses", json=body)
        assert response.status_code == status_code, response.text
        return response.json()["course"] if status_code == 201 else response.json()

    async def binding(self, session_id: str) -> dict[str, Any] | None:
        response = await self.api.get(f"/api/courses/sessions/{session_id}")
        assert response.status_code == 200, response.text
        return response.json()["binding"]

    async def session_view(self, session_id: str) -> dict[str, Any]:
        response = await self.api.get(f"/api/courses/sessions/{session_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def turn_record(self, turn_id: str) -> dict[str, Any] | None:
        return one(self.db_path, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (turn_id,))

    def binding_rows(self, session_id: str) -> list[dict[str, Any]]:
        return rows(
            self.db_path,
            "SELECT * FROM tm_session_courses WHERE session_id = ? ORDER BY created_at",
            (session_id,),
        )

    def proposal_rows(self, session_id: str) -> list[dict[str, Any]]:
        return rows(
            self.db_path,
            "SELECT * FROM tm_course_proposals WHERE session_id = ? ORDER BY created_at",
            (session_id,),
        )


def _block_external_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect

    def guarded_connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else str(address)
        if str(host) not in LOOPBACK:
            raise AssertionError(f"course identity test attempted an external connection to {host!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


def build_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CourseEnv:
    """Temporary LearningStore, session DB, scripted JEV and namer, and the course REST client."""
    _block_external_sockets(monkeypatch)
    from deeptutor.learning import fill_blank_jev, topic_naming
    from deeptutor.services.path_service import PathService
    from deeptutor.services.task_board import TaskBoardStore

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)

    # LearningStore() default root -> temp workspace, no migration of a developer tree.
    monkeypatch.setattr(
        "deeptutor.learning.storage.get_path_service",
        lambda: SimpleNamespace(get_workspace_dir=lambda: workspace),
    )
    monkeypatch.setattr(
        "deeptutor.learning.migration.prepare_mastery_v2_root", lambda root: Path(root)
    )

    # Workspace services used by the turn runtime (same isolation as the runtime tests in tests/api).
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr("deeptutor.services.workspace.service.get_path_service", lambda: paths)
    board = TaskBoardStore(tmp_path / "tasks.sqlite")
    monkeypatch.setattr("deeptutor.services.task_board.get_task_board_store", lambda **_kw: board)
    monkeypatch.setattr(
        "deeptutor.services.skill.runtime.skill_sources",
        lambda **_kw: [
            (
                SimpleNamespace(
                    summary_entries=lambda: [],
                    load_for_context=lambda _skills: "",
                    list_skills=lambda: [],
                ),
                None,
                "account",
            )
        ],
    )

    jev = ScriptedJev()
    namer = FakeNamer()
    # The matcher reads default_client() at call time. unconfigured -> None.
    monkeypatch.setattr(
        fill_blank_jev,
        "default_client",
        lambda: None if jev.mode == "unconfigured" else jev,
    )
    # The task-model name suggester.
    monkeypatch.setattr(topic_naming, "suggest_topic_name", namer)

    api: Any = CourseApi(manifest_routers())
    turns = TurnDriver(monkeypatch, tmp_path)
    return CourseEnv(
        root=workspace / "learning",
        workspace=workspace,
        db_path=workspace / "learning" / "mastery.sqlite3",
        api=api,
        jev=jev,
        namer=namer,
        turns=turns,
    )


# ---------------------------------------------------------------------------
# tm-service wire
# ---------------------------------------------------------------------------

_TM_ENV = (
    "TM_SERVICE_URL",
    "TM_SERVICE_TOKEN",
    "TM_SERVICE_CONNECT_TIMEOUT_SECONDS",
    "TM_SERVICE_READ_TIMEOUT_SECONDS",
    "TM_SERVICE_TURN_TIMEOUT_SECONDS",
    "TM_SERVICE_MAX_EVENT_BYTES",
    "TM_SERVICE_MAX_EVENTS",
    "TM_SERVICE_MAX_ERROR_BYTES",
)


def configure_tm_env(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    from tests.adapters.tm_service_stub import SYNTHETIC_TOKEN

    for key in _TM_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TM_SERVICE_URL", url + "/")
    monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_TOKEN)
    monkeypatch.setenv("TM_SERVICE_READ_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")


class _TmStream:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def emit(self, event: Any) -> None:
        self.events.append(event)

    def stage(self, name: str, *, source: str = ""):  # pragma: no cover - tm_mastery uses emit only
        raise AssertionError("tm_mastery must only use stream.emit")


def current_user(user_id: str = "student-1") -> Any:
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from tests.account_fixtures import persist_account

    return persist_account(
        CurrentUser(
            id=user_id,
            username=user_id,
            role="student",  # type: ignore[arg-type]
            scope=UserScope(kind="user", user_id=user_id, root=Path("/tmp/deeptutor-p3-gates")),
        )
    )


async def tm_wire_body(monkeypatch: pytest.MonkeyPatch, stub: Any, context: Any) -> dict[str, Any]:
    """Run TmMasteryCapability.run on ``context`` against the localhost stub and return the request body."""
    from deeptutor.access.account import reset_current_user, set_current_user
    from deeptutor.adapters.tm_service.capability import TmMasteryCapability

    configure_tm_env(monkeypatch, stub.url)
    context.config_overrides = {**(context.config_overrides or {}), "stub_mode": "ok"}
    token = set_current_user(current_user())
    try:
        await TmMasteryCapability().run(context, _TmStream())
    finally:
        reset_current_user(token)
    snapshot = stub.snapshot()
    assert snapshot, "tm-service stub received no request"
    return snapshot[0].body


def build_tm_request(context: Any) -> dict[str, Any]:
    """Pure wire mapping of a context. Needs a current user, as the capability does."""
    from deeptutor.access.account import reset_current_user, set_current_user
    from deeptutor.adapters.tm_service.capability import build_turn_request

    token = set_current_user(current_user())
    try:
        return build_turn_request(context, [])
    finally:
        reset_current_user(token)


async def eventually(predicate: Callable[[], Any], *, timeout: float = 2.0) -> bool:
    """Poll ``predicate`` on the loop until it is truthy or ``timeout`` passes. Returns the last truth value."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        value = predicate()
        if value:
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0)
