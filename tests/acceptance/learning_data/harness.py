"""Shared offline harness for the learning data tests (tm_* tables, ingest, supersede).

Everything here is offline. The course world (LearningStore in a temp workspace, scripted JEV, turn driver with a
fake chat orchestrator) is the course identity harness, imported as tests.acceptance.course_identity.harness. The tm-service side is
a loopback NDJSON stub defined in this file, so a gate can script any stream, including learning_event lines that
the production stub does not know about.

Interface assumptions (B1-B14). The implementation must satisfy these. A failing assertion names the assumption that broke.

  B1  Tables. The learning data tables (tm_events, tm_attempt_meta, tm_misconceptions, tm_misconception_evidence,
      tm_error_tags, tm_kp_facets, tm_notation) and the view tm_events_effective exist in LearningStore().db_path.
      tm_turn_records gains events_count, rejected_count, ingest_status, ingest_error.
  B2  Migrations. mastery_schema_migrations(name) holds tm_learning_data_v1 once and tm_error_tags_seed_v1 once.
      The table has columns (name, applied_at), as storage.py:529 and :653 already use.
  B3  Stream. A stream line is {"type": <str>, "data": {...}} as in tests/adapters/tm_service_stub.py. The new type
      is "learning_event" with data = the tm.learning_event.v6 envelope. It is accepted only
      when the request carries metadata.deeptutor.learning_ingest == {"schema": "tm.learning_event.v6"}.
  B4  Capability. deeptutor.adapters.tm_service.capability.TmMasteryCapability().run(context, stream) is the
      ingest point. It is driven with TM_SERVICE_URL pointing at ScriptedTm (env set by configure_tm_env).
      The context is the one the fake orchestrator recorded (env.turns.contexts[turn_id]).
  B5  Store writes. Ingest, supersede and DT-produced events write only the new tables and the tm_turn_records
      columns, with one exception: a freshly ingested turn_focus event projects onto
      mastery_paths.state_json (the course cursor and the taught marks, deeptutor.learning.turn_focus) in the
      same transaction. mastery_learning_evidence is never written by ingest, and no other state_json field
      (quiz_attempts, mastery_theta, ...) is touched.
  B6  Supersede. CourseStore(...).commit_turn(superseded_turn_id=...) runs inside TurnRuntimeManager.regenerate_last_turn.
     The cascade runs in that same transaction.
  B7  Projection. The mastery projection is read from mastery_paths.state_json (the keys listed in
      PROJECTION_FIELDS) and from the rows of mastery_learning_evidence for the path. updated_at and version are
      dropped at every level.
  B8  Historical answers and evidence are seeded through LearningStore.save(progress).
      These fixtures represent already stored data, not a live grading entry point.
  B9  Edit branch. A turn payload that carries edited_message_id replaces that message: the new one takes its parent
      and creates a new branch. parent_message_id alone is an ordinary send and abandons nothing. The turns on the abandoned branch keep their turn records.
  B10 Views of the wire. build_turn_request(context, attachments) returns metadata.deeptutor with keys course, course_id,
      superseded_turn_id, and learning_ingest.
  B11 Callback channel. No route under /internal/tm/learning/ingest is registered.
  B12 Errors. A protocol error from the stream surfaces as an exception from run() or as an error event. The gates
      accept either, and assert on the tm_events row counts, not on the exception type.
  B13 Locks. Two conversations of the same course can run turns concurrently. The lease is per session.
  B14 Archive and delete. CourseStore archive uses tm_courses.status = 'archived'. Deletion goes through
      LearningStore.detach_session(session_id, user_id=..., workspace_id=...).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable
import copy
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any

import pytest

from tests.acceptance.course_identity.harness import (  # the course world (A1-A12)
    CourseEnv,
    _TmStream,
    configure_tm_env,
    current_user,
    one,
    rows,
)
from tests.acceptance.course_identity.harness import (
    build_env as build_env,
)
from tests.acceptance.course_identity.harness import (
    table_names as table_names,
)
from tests.contracts.helpers import example

DT_ROOT = Path(__file__).resolve().parents[3]
GATE_DIR = Path(__file__).resolve().parent
FIXTURES = GATE_DIR / "fixtures"

NEW_TABLES = (
    "tm_events",
    "tm_attempt_meta",
    "tm_misconceptions",
    "tm_misconception_evidence",
    "tm_error_tags",
    "tm_kp_facets",
    "tm_notation",
)
VIEW = "tm_events_effective"
TM_TABLES = NEW_TABLES + ("tm_turn_records", "tm_session_courses", "tm_course_proposals", "tm_courses")
TURN_RECORD_NEW_COLUMNS = ("events_count", "rejected_count", "ingest_status", "ingest_error")
MARKER = "tm_learning_data_v1"
SEED_MARKER = "tm_error_tags_seed_v1"

ENVELOPE_SCHEMA = "tm.learning_event.v6"
CAPABILITY_KEY = "learning_ingest"
TM_EVENT_TYPES = (
    "move_executed",
    "validator_result",
    "hint_given",
    "notation_introduced",
    "turn_focus",
)
DT_EVENT_TYPES = ("practice_requested", "practice_unavailable", "attempt_graded", "card_skipped")
MAX_EVENTS_PER_TURN = 64
MAX_PAYLOAD_BYTES = 8 * 1024
MAX_STRING_CHARS = 2000
SEED_TOTAL = 15  # L1 3 + monitoring 5 + mechanism 7
SEED_L1 = 3
SEED_MONITOR = 5

# Keys of mastery_paths.state_json and the mastery_learning_evidence table.
PROJECTION_FIELDS = (
    "quiz_attempts",
    "learning_evidence",
    "mastery_levels",
    "qualitative_mastery",
    "repetition_states",
    "review_queue",
    "error_records",
)
PROJECTION_TABLE = "mastery_learning_evidence"
PROJECTION_DROP_KEYS = ("updated_at", "version")

# Columns that may hold AI text on purpose.
CANARY_WHITELIST = {
    "tm_turn_records": ("gist", "verbatim_json"),
    "tm_notation": ("meaning",),
}
CANARY = "CANARY-ASSISTANT-TEXT-7f3a"
KP_NOT_IN_OUTLINE = "kp-not-in-outline"
MEDIUM_MOVE = "explain_concept"

def require(module: str, attr: str | None = None) -> Any:
    """Import a module (or attribute). A missing piece fails the gate with the assumption it belongs to."""
    import importlib

    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        raise AssertionError(f"not implemented yet: module {module} (B1-B6): {exc}") from exc
    if attr is None:
        return mod
    if not hasattr(mod, attr):
        raise AssertionError(f"not implemented yet: {module}.{attr}")
    return getattr(mod, attr)


def q(env: CourseEnv, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return rows(env.db_path, sql, params)


def q1(env: CourseEnv, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    return one(env.db_path, sql, params)


def view_names(db_path: Path) -> set[str]:
    con = sqlite3.connect(db_path)
    try:
        return {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'view'")}
    finally:
        con.close()


def columns(db_path: Path, table: str) -> dict[str, dict[str, Any]]:
    con = sqlite3.connect(db_path)
    try:
        return {r[1]: {"type": r[2], "notnull": r[3], "default": r[4]} for r in con.execute(f"PRAGMA table_info({table})")}
    finally:
        con.close()


def migration_count(db_path: Path, name: str) -> int:
    con = sqlite3.connect(db_path)
    try:
        return con.execute("SELECT COUNT(*) FROM mastery_schema_migrations WHERE name = ?", (name,)).fetchone()[0]
    finally:
        con.close()


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in PROJECTION_DROP_KEYS}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def projection_sha256(env: CourseEnv, path_id: str) -> str:
    """Byte-level digest of the mastery projection of one path."""
    con = sqlite3.connect(env.db_path)
    try:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT state_json FROM mastery_paths WHERE path_id = ?", (path_id,)).fetchone()
        assert row is not None, f"path {path_id} missing from mastery_paths"
        state = json.loads(row["state_json"] or "{}")
        picked = {key: _strip(state.get(key)) for key in PROJECTION_FIELDS}
        ev_rows = [
            _strip({k: r[k] for k in r.keys()})
            for r in con.execute(f"SELECT * FROM {PROJECTION_TABLE} WHERE path_id = ? ORDER BY rowid", (path_id,))
        ]
    finally:
        con.close()
    blob = json.dumps({"state": picked, "evidence": ev_rows}, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


# ---------------------------------------------------------------------------
# Scripted tm-service stub. Serves one NDJSON script per POST and records the request body.
# ---------------------------------------------------------------------------


class ScriptedTm:
    def __init__(self) -> None:
        self.script: list[dict[str, Any]] = []
        self.bodies: list[dict[str, Any]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return None

            def do_POST(self) -> None:  # noqa: N802
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size) if size else b""
                try:
                    outer.bodies.append(json.loads(raw.decode("utf-8") or "{}"))
                except json.JSONDecodeError:
                    outer.bodies.append({})
                payload = b"".join(json.dumps(line, ensure_ascii=False).encode("utf-8") + b"\n" for line in outer.script)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def stream_line(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"type": kind, "data": data}


def status_line() -> dict[str, Any]:
    return stream_line("status", {"stage": "planning", "description": "starting", "done": False})


def content_line(text: str) -> dict[str, Any]:
    return stream_line("content", {"content": text})


def done_line(session_id: str, turn_id: str) -> dict[str, Any]:
    return stream_line("done", {"session_id": session_id, "turn_id": turn_id})


def learning_envelope(
    session_id: str,
    turn_id: str,
    course_id: str,
    seq: int,
    event_type: str,
    **fields: Any,
) -> dict[str, Any]:
    """A tm.learning_event.v6 envelope with its published field names. Override any field through fields."""
    envelope: dict[str, Any] = {
        "schema": ENVELOPE_SCHEMA,
        "session_id": session_id,
        "turn_id": turn_id,
        "course_id": course_id,
        "seq": seq,
        "event_type": event_type,
        "phase": "performance",
        "move": MEDIUM_MOVE,
        "move_subtype": "",
        "move_vocab_version": "d44.v1",
        "kp_id": "",  # an empty kp is not a rejection; tests pass KP_NOT_IN_OUTLINE explicitly
        "payload": {},
        "created_at": 1.0,
    }
    envelope.update(fields)
    return envelope


def learning_line(session_id: str, turn_id: str, course_id: str, seq: int, event_type: str, **fields: Any) -> dict[str, Any]:
    return stream_line("learning_event", learning_envelope(session_id, turn_id, course_id, seq, event_type, **fields))


def published_learning_line(
    session_id: str,
    turn_id: str,
    course_id: str,
    seq: int,
    name: str,
    *,
    kp_ids: dict[str, str] | None = None,
) -> dict[str, Any]:
    event = example("tm.learning_event.v6", name)
    event.update(session_id=session_id, turn_id=turn_id, course_id=course_id, seq=seq)
    if kp_ids:
        kp_id = event.get("kp_id")
        if kp_id in kp_ids:
            event["kp_id"] = kp_ids[kp_id]
        for point in event["payload"].get("points", []):
            point["kp_id"] = kp_ids.get(point["kp_id"], point["kp_id"])
    return stream_line("learning_event", event)


@dataclass
class TurnOutcome:
    tm: ScriptedTm
    error: BaseException | None

    @property
    def request(self) -> dict[str, Any]:
        assert self.tm.bodies, "tm-service stub received no request"
        return self.tm.bodies[0]


async def run_tm_turn(monkeypatch: pytest.MonkeyPatch, env: CourseEnv, turn_id: str, script: list[dict[str, Any]]) -> TurnOutcome:
    """Run TmMasteryCapability.run for a turn the fake orchestrator recorded, against a scripted stream."""
    capability = require("deeptutor.adapters.tm_service.capability", "TmMasteryCapability")
    from deeptutor.access.account import (
        get_current_user_or_none,
        reset_current_user,
        set_current_user,
    )

    context = env.turns.contexts.get(turn_id)
    assert context is not None, "fake orchestrator did not record the turn context"
    tm = ScriptedTm()
    tm.script = script
    configure_tm_env(monkeypatch, tm.url)
    token = set_current_user(get_current_user_or_none() or current_user())
    error: BaseException | None = None
    try:
        await capability().run(context, _TmStream())
    except Exception as exc:  # Protocol errors may surface here or as error events
        error = exc
    finally:
        reset_current_user(token)
    return TurnOutcome(tm=tm, error=error)


async def bound_turn(env: CourseEnv, text: str = "线性代数的特征值", course: str = "线性代数") -> dict[str, Any]:
    """Create a course, bind a first conversation turn to it, and return ids and the course row."""
    created = await env.create_course(course, "math")
    env.jev.probs = {course: 0.95}
    first = await env.turns.send(None, text)
    binding = await env.binding(first.session_id)
    assert binding is not None and binding["state"] == "bound", binding
    record = env.turn_record(first.turn_id)
    assert record is not None and record["course_id"] == created["course_id"], record
    return {
        "session_id": first.session_id,
        "turn_id": first.turn_id,
        "course_id": created["course_id"],
        "path_id": created["path_id"],
        "text": text,
    }


def seed_historical_answer(
    env: CourseEnv,
    path_id: str,
    *,
    session_id: str,
    turn_id: str,
    is_correct: bool = True,
) -> None:
    """Persist synthetic pre-retirement history without invoking grading."""
    from deeptutor.learning.models import LearningEvidence, QuizAttempt
    from deeptutor.learning.storage import LearningStore

    store = LearningStore()
    progress = store.load(path_id)
    assert progress is not None, f"path {path_id} has no progress state"
    progress.quiz_attempts.append(
        QuizAttempt(
            question_id="historical-q",
            knowledge_point_id="kp-eigen",
            is_correct=is_correct,
            user_answer="B",
            timestamp=1.0,
        )
    )
    progress.mastery_levels["kp-eigen"] = 0.5
    progress.learning_evidence.append(
        LearningEvidence(
            evidence_id="historical-evidence",
            question_id="historical-q",
            knowledge_point_id="kp-eigen",
            result="correct" if is_correct else "incorrect",
            learner_answer="B",
            session_id=session_id,
            turn_id=turn_id,
            timestamp=1.0,
        )
    )
    store.save(progress)


def l1_code(env: CourseEnv) -> str:
    """The first L1 code of the seeded dictionary."""
    row = one(env.db_path, "SELECT code FROM tm_error_tags WHERE layer = 'L1' ORDER BY code LIMIT 1")
    assert row is not None, "L1 seed code missing"
    return row["code"]


def insert_fixture_misconception(env: CourseEnv, course_id: str, path_id: str, kp_id: str, error_code: str, event_id: str) -> int:
    """Fixture row for the misconception tables (ingest creates none itself). Returns the misconception id."""
    con = sqlite3.connect(env.db_path)
    try:
        cur = con.execute(
            """INSERT INTO tm_misconceptions
               (user_id, course_id, path_id, kp_id, error_code, statement, status, first_event_id,
                last_event_id, evidence_count, alternatives_json, valid_context, relapse_count,
                context_count, last_delayed_check_at, needs_recompute, updated_at)
               VALUES ('student-1', ?, ?, ?, ?, '混淆了特征值与特征向量', 'suspected', ?, ?, 1, '[]', '', 0, 0, NULL, 0, 1.0)""",
            (course_id, path_id, kp_id, error_code, event_id, event_id),
        )
        mid = int(cur.lastrowid)
        con.execute(
            "INSERT INTO tm_misconception_evidence (misconception_id, event_id, role, source, context_key, created_at) VALUES (?, ?, 'support', 'inference', 'q-1', 1.0)",
            (mid, event_id),
        )
        con.commit()
        return mid
    finally:
        con.close()


CALLBACK_PATH = "/internal/tm/learning/ingest"


def callback_route_registered() -> bool:
    """True if any manifest in deeptutor/modules/manifests mentions the callback path."""
    manifests = (DT_ROOT / "deeptutor" / "modules" / "manifests").glob("*.json")
    return any(CALLBACK_PATH in path.read_text(encoding="utf-8") for path in manifests)


_TM_EVENTS_WRITE = re.compile(r"^\s*(INSERT|REPLACE)\b.*?\bINTO\s+tm_events\b", re.IGNORECASE | re.DOTALL)


def inject_tm_events_insert_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every INSERT/REPLACE into tm_events raises sqlite3.OperationalError; all other SQL runs normally.

    Patched at the sqlite3 level (sqlite3.connect is wrapped so that connections opened afterwards use a Connection
    subclass whose cursors refuse the statement). No private function of the implementation is touched.
    """
    real_connect = sqlite3.connect

    def _refuse(sql: Any) -> None:
        if isinstance(sql, str) and _TM_EVENTS_WRITE.search(sql):
            raise sqlite3.OperationalError("injected tm_events write failure (G6)")

    class _Cursor(sqlite3.Cursor):
        def execute(self, sql: Any, *args: Any, **kwargs: Any) -> Any:
            _refuse(sql)
            return super().execute(sql, *args, **kwargs)

        def executemany(self, sql: Any, *args: Any, **kwargs: Any) -> Any:
            _refuse(sql)
            return super().executemany(sql, *args, **kwargs)

    class _Connection(sqlite3.Connection):
        # Connection.execute/executemany run through a C-level cursor, so they are refused here as well.
        def cursor(self, factory: Any = None) -> sqlite3.Cursor:
            return super().cursor(factory or _Cursor)

        def execute(self, sql: Any, *args: Any, **kwargs: Any) -> Any:
            _refuse(sql)
            return super().execute(sql, *args, **kwargs)

        def executemany(self, sql: Any, *args: Any, **kwargs: Any) -> Any:
            _refuse(sql)
            return super().executemany(sql, *args, **kwargs)

    def _connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        kwargs.setdefault("factory", _Connection)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _connect)


def copy_fixture_db(env: CourseEnv, fixture: Path) -> None:
    env.db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(env.db_path)
    try:
        con.executescript(fixture.read_text(encoding="utf-8"))
        con.commit()
    finally:
        con.close()


async def eventually_true(predicate: Callable[[], Any], timeout: float = 2.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        if predicate():
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0)


def deepcopy_json(value: Any) -> Any:
    return copy.deepcopy(value)
