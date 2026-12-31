"""Offline learner summaries over real academic and conversation stores."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json

import pytest

from deeptutor.adapters.tm_service.capability import TmMasteryCapability, build_turn_request
from deeptutor.adapters.tm_service.learner_record import (
    SUMMARY_BUDGET_BYTES,
    build_learner_record,
)
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.condition_store import SelfReport
from deeptutor.learning.learner_record import BuiltLearnerRecord
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef, TurnRecordRepository
from deeptutor.multi_user.paths import user_context
from deeptutor.services.session.sqlite_store import get_sqlite_session_store
from tests.adapters.test_tm_mastery_adapter import (
    RecordingStream,
    _configure_env,
    _context,
)
from tests.adapters.test_tm_outline_snapshot import _kp, _progress, _turn
from tests.adapters.tm_service_stub import TmServiceStub
from tests.learning.test_condition_records import record
from tests.learning.test_recent_conversations import seed_conversation
from tests.learning.test_trait_store import draft, observation

pytestmark = pytest.mark.usefixtures("no_turn_attachments")


@pytest.fixture
def learning(make_user, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    with user_context(make_user("summary-student")):
        store = LearningStore()
        yield store, LearningService(store)


def add_trait(store, *, situation="Synthetic situation", how="Try a small case", n=1):
    session = f"support-{n}"
    turns = [f"{session}-a", f"{session}-b"]
    seed_source(session, *turns)
    traits = TraitStore(store._db, scope=store.scope)
    return traits.create(
        draft(
            observation(session, turn_ids=turns, quote_turn_id=turns[0]),
            situation=situation,
            tutor_use=how,
        ),
        now=float(n),
    )


def seed_source(session_id, *turn_ids):
    """Persist real owner-side source turns without delivering academic cleanup."""
    sessions = get_sqlite_session_store()
    if sessions._get_session_sync(session_id) is None:
        seed_conversation(sessions, session_id, at=0, turns=0)
    for turn_id in turn_ids:
        with sessions._connect() as conn:
            conn.execute(
                """INSERT INTO turns(id,session_id,status,created_at,updated_at)
                   VALUES (?,?,'completed',0,0)""", (turn_id, session_id),
            )
        sessions._add_message_sync(
            session_id, "user", "Synthetic source", metadata={"turn_id": turn_id}
        )
        sessions._add_message_sync(
            session_id, "assistant", "Synthetic answer", metadata={"turn_id": turn_id}
        )
    with sessions._connect() as conn:
        conn.execute("UPDATE sessions SET updated_at=0 WHERE id=?", (session_id,))


def seed_points(store):
    current = _kp("kp-synthetic", "pre")
    current.objective_conditions = ["Synthetic condition 1", "Synthetic condition 2"]
    current.objective_conditions_version = "v1"
    current.objective_conditions_status = "ok"
    pre = _kp("pre")
    pre.objective_conditions_version = "pre-version"
    pre.objective_conditions_status = "ok"
    progress = _progress(current, pre)
    store.save(progress)
    loaded = store.load("p1")
    # Use the real producer's current/prerequisite/previous projections, not renamed fixtures.
    loaded._point_records = [_turn("pre", 1, relation="qa")]
    snapshot = MasterySnapshotBuilder(store).from_progress(loaded)
    assert snapshot["current"]["kp_id"] == "kp-synthetic"
    assert snapshot["prerequisites"][0]["kp_id"] == "pre"
    assert snapshot["previous"]["kp_id"] == "pre"
    return snapshot


@pytest.mark.asyncio
async def test_real_course_build_conditions_claims_traits_and_all_snapshot_keys(learning):
    store, service = learning
    snapshot = seed_points(store)
    conditions = service.condition_records
    conditions.replace_turn(
        [
            replace(
                record("1", session="evidence", turn="e1", date="2026-01-02", assessed_at=10),
                result="not_met",
                independent=None,
                misconception="Synthetic mistaken claim",
            )
        ],
        conditions=("1", "2"),
    )
    conditions.add_self_report(
        SelfReport("kp-synthetic", None, "I can do it", "claim", "claim-turn", 1.0)
    )
    seed_source("evidence", "e1")
    seed_source("claim", "claim-turn")
    trait = add_trait(store)
    # Freeze the same actual v4 projection that the capability attaches before summary reads.
    loaded = store.load("p1")
    loaded._point_records = [_turn("pre", 1, relation="qa")]
    snapshot = MasterySnapshotBuilder(store).from_progress(loaded)
    sessions = get_sqlite_session_store()
    seed_conversation(sessions, "current", at=100)
    seed_conversation(sessions, "deleted", at=99, deleted_at=99)
    for i in range(7):
        seed_conversation(sessions, f"old-{i}", title=f"Old chat {i}", at=90 - i)
    built = await build_learner_record(
        service, snapshot=snapshot, course_name="Synthetic course", session_id="current"
    )
    value = built.summary
    assert [(row["scope"], row["knowledge_point_name"]) for row in value["mastery"]] == [
        ("current", "Point kp-synthetic"), ("prerequisite", "Point pre"), ("previous", "Point pre")
    ]
    current = value["mastery"][0]
    assert current["status"] == "not_mastered"
    assert current["conditions"] == [
        {
            "condition_id": "1", "text": "Synthetic condition 1",
            "attainment": "not_met", "evidence_count": 1, "last_date": "2026-01-02",
        },
        {
            "condition_id": "2", "text": "Synthetic condition 2",
            "attainment": "no_evidence", "evidence_count": 0, "last_date": None,
        },
    ]
    assert current["unresolved_misconceptions"] == [
        {"text": "Synthetic mistaken claim", "date": "2026-01-02"}
    ]
    assert all(row["conditions"] == [] for row in value["mastery"][1:])
    assert value["self_reports"] == [
        {
            "ref": "s1", "text": "I can do it", "source": "Point kp-synthetic",
            "date": "1970-01-01", "provenance": "learner_self_report", "is_evidence": False,
        }
    ]
    assert value["traits"][0]["confidence"] == "weak"
    assert [row["title"] for row in value["conversations"]] == [f"Old chat {i}" for i in range(5)]
    assert [row.ref for row in built.entries] == ["t1", "m1", "m2", "m3", "c1", "c2", "c3", "c4", "c5"]
    assert built.entries[0].trait_id == trait["id"]
    assert built.entries[1].conditions_version == "v1"
    assert built.entries[2].kp_id == built.entries[3].kp_id == "pre"
    assert built.entries[4].source_session_id == "old-0"
    assert value["truncated"] is False


@pytest.mark.asyncio
async def test_unbound_and_unavailable_include_all_traits_without_mastery(learning):
    store, service = learning
    for i in range(21):
        add_trait(store, n=i + 1)
    for snapshot in (None, MasterySnapshotBuilder(store).unavailable("missing")):
        built = await build_learner_record(
            service, snapshot=snapshot, course_name=None, session_id="current"
        )
        assert len(built.summary["traits"]) == 21
        assert built.summary["mastery"] == built.summary["self_reports"] == []
        assert len([row for row in built.entries if row.kind == "trait"]) == 21


@pytest.mark.asyncio
async def test_long_trait_text_is_clipped_in_the_summary_not_dropped(learning, caplog):
    """A trait is never cut from the summary; only an over-long line is clipped for the wire."""
    store, service = learning
    add_trait(store, situation="情" * 1200, how="用" * 1001, n=1)
    add_trait(store, situation="Short situation", how="Short use", n=2)
    built = await build_learner_record(
        service, snapshot=None, course_name=None, session_id="current"
    )
    traits = built.summary["traits"]
    assert [row["ref"] for row in traits] == ["t1", "t2"]
    assert len(traits[0]["situation"]) == 1000 and traits[0]["situation"].endswith("…")
    assert traits[0]["situation"].startswith("情" * 999)
    assert len(traits[0]["how_to_use"]) == 1000 and traits[0]["how_to_use"].endswith("…")
    assert traits[1]["situation"] == "Short situation"
    assert {row.ref for row in built.entries if row.kind == "trait"} == {"t1", "t2"}
    assert "learner summary clipped a long trait line" in caplog.text
    assert built.summary["truncated"] is True
    assert "情" not in caplog.text


@pytest.mark.asyncio
async def test_a_clipped_trait_line_marks_a_small_summary_truncated(learning):
    """Clipping loses text even when the summary is far under budget, so it must say so."""
    store, service = learning
    add_trait(store, situation="s" * 1200, how="Short use", n=1)
    built = await build_learner_record(
        service, snapshot=None, course_name=None, session_id="current"
    )
    assert len(built.summary["traits"][0]["situation"]) == 1000
    assert built.summary["truncated"] is True


@pytest.mark.asyncio
async def test_trait_text_at_the_wire_limit_is_sent_unchanged(learning):
    store, service = learning
    add_trait(store, situation="情" * 1000, how="用" * 1000, n=1)
    built = await build_learner_record(
        service, snapshot=None, course_name=None, session_id="current"
    )
    assert built.summary["traits"][0]["situation"] == "情" * 1000
    assert built.summary["traits"][0]["how_to_use"] == "用" * 1000


def size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


class FixedFacts:
    def __init__(self, value, entries):
        self.value, self.entries = value, entries

    async def build_learner_record(self, **_kwargs):
        return BuiltLearnerRecord(deepcopy(self.value), tuple(self.entries))


def budget_facts():
    value = {
        "schema": "deeptutor.learner_record.v1", "mastery": [], "self_reports": [],
        "traits": [], "conversations": [], "truncated": False,
    }
    entries = []
    for i, scope in enumerate(["current", "prerequisite", "prerequisite", "previous"], 1):
        value["mastery"].append({
            "ref": f"m{i}", "scope": scope, "course_name": "课" * 100,
            "knowledge_point_name": "点" * 100, "status": "unassessed",
            "conditions": [], "unresolved_misconceptions": [], "is_reference_only": None,
        })
        entries.append(TurnRecordRef(
            ref=f"m{i}", kind="mastery", path_id="p", kp_id=f"k{i}", conditions_version="v",
        ))
    for i in range(1, 6):
        value["conversations"].append({
            "ref": f"c{i}", "date": "2026-01-01", "course_name": "课" * 100,
            "title": "话" * 180, "turn_count": 1,
        })
        entries.append(TurnRecordRef(ref=f"c{i}", kind="conversation", source_session_id=f"s{i}"))
    return value, entries


@pytest.mark.asyncio
async def test_utf8_budget_removes_oldest_conversations_then_prerequisites():
    value, entries = budget_facts()
    assert size(value) > SUMMARY_BUDGET_BYTES
    built = await build_learner_record(
        FixedFacts(value, entries), snapshot=None, course_name=None, session_id="current"
    )
    assert built.summary["truncated"] is True
    assert size(built.summary) <= SUMMARY_BUDGET_BYTES
    assert [row["ref"] for row in built.summary["conversations"]] == ["c1", "c2", "c3"]
    assert [row["ref"] for row in built.summary["mastery"]] == ["m1", "m2", "m3", "m4"]
    # Mandatory facts alone force removal of every conversation before either prerequisite.
    value["traits"] = [
        {"ref": "t1", "situation": "情" * 500, "how_to_use": "用" * 500, "confidence": "weak"}
    ]
    entries.append(TurnRecordRef(ref="t1", kind="trait", trait_id="trait"))
    built = await build_learner_record(
        FixedFacts(value, entries), snapshot=None, course_name=None, session_id="current"
    )
    assert built.summary["conversations"] == []
    assert [row["ref"] for row in built.summary["mastery"]] == ["m1", "m2", "m4"]
    assert {row.ref for row in built.entries} == {"m1", "m2", "m4", "t1"}
    assert size(built.summary) <= SUMMARY_BUDGET_BYTES


@pytest.mark.asyncio
async def test_mandatory_overflow_is_sent_whole_with_safe_warning(caplog):
    value, entries = budget_facts()
    value["mastery"][0]["conditions"] = [
        {
            "condition_id": str(i), "text": "秘" * 1000, "attainment": "no_evidence",
            "evidence_count": 0, "last_date": None,
        } for i in range(3)
    ]
    value["traits"] = [
        {"ref": f"t{i}", "situation": "情", "how_to_use": "用", "confidence": "weak"}
        for i in range(1, 21)
    ]
    built = await build_learner_record(
        FixedFacts(value, entries), snapshot=None, course_name=None, session_id="current"
    )
    assert built.summary["mastery"][0]["conditions"] == value["mastery"][0]["conditions"]
    assert built.summary["traits"] == value["traits"]
    assert [row["scope"] for row in built.summary["mastery"]] == ["current", "previous"]
    assert built.summary["conversations"] == []
    assert size(built.summary) > SUMMARY_BUDGET_BYTES
    assert "retained facts exceed budget: bytes=" in caplog.text
    assert "秘" not in caplog.text


@pytest.mark.asyncio
async def test_real_capability_unbound_sends_each_turn_registers_exact_grant_and_purges(
    learning, monkeypatch,
):
    store, _service = learning
    add_trait(store)
    seed_conversation(get_sqlite_session_store(), "old", title="Synthetic old", at=10)
    with store._db.transaction() as conn:
        TurnRecordRepository(conn).replace(
            user_id=store.scope.user_id, session_id="expired", turn_id="old",
            entries=[TurnRecordRef(ref="t1", kind="trait", trait_id="gone")],
            expires_at=2, now=1,
        )
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        for turn_id in ("turn-one", "turn-two"):
            context = _context(turn_id=turn_id)
            context.metadata["course"] = {"status": "none"}
            await TmMasteryCapability().run(context, RecordingStream())
        requests = stub.snapshot()
    assert len(requests) == 2
    for request in requests:
        payload = request.body
        value = payload["metadata"]["deeptutor"]["learner_record"]
        assert len(value["traits"]) == 1
        assert len(value["conversations"]) == 2
        assert value["mastery"] == []
        grant = RetrievalGrantVerifier("synthetic-secret-for-summary").verify(payload["retrieval_grant"])
        with store._db.connect(read_only=True) as conn:
            refs = [dict(row) for row in conn.execute(
                "SELECT * FROM turn_record_refs WHERE turn_id=? ORDER BY ref", (payload["turn_id"],)
            )]
        assert [row["ref"] for row in refs] == ["c1", "c2", "t1"]
        assert all(row["expires_at"] == grant.exp for row in refs)
        assert all(row["user_id"] == grant.user_id for row in refs)
        with store._db.connect(read_only=True) as conn:
            repo = TurnRecordRepository(conn)
            owner = dict(user_id=grant.user_id, session_id=grant.session_id, turn_id=grant.turn_id)
            assert repo.lookup(**owner, ref="t1", now=grant.exp - 0.1) is not None
            assert repo.lookup(**owner, ref="t1", now=grant.exp) is None
            assert repo.lookup(**owner, ref="s1", now=grant.exp - 1) is None
    with store._db.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs WHERE session_id='expired'").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disabled", "read", "invalid", "register", "missing_grant"])
async def test_optional_failures_continue_real_http_without_summary(learning, monkeypatch, failure):
    store, service = learning
    add_trait(store)
    if failure == "disabled":
        monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    elif failure == "read":
        def broken(_self, **_kwargs):
            raise OSError("private learner text")
        monkeypatch.setattr(LearningService, "build_learner_record", broken)
    elif failure == "invalid":
        async def invalid(_self, **_kwargs):
            return BuiltLearnerRecord({"schema": "bad"}, ())
        monkeypatch.setattr(LearningService, "build_learner_record", invalid)
    elif failure == "register":
        def broken_register(_self, **_kwargs):
            raise OSError("database unavailable")
        monkeypatch.setattr(LearningService, "register_turn_record_refs", broken_register)
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        if failure == "missing_grant":
            monkeypatch.delenv("TM_RETRIEVAL_SECRET")
            monkeypatch.delenv("TM_RETRIEVAL_TOKEN")
        context = _context()
        context.metadata["course"] = {"status": "none"}
        stream = RecordingStream()
        await TmMasteryCapability().run(context, stream)
        assert "learner_record" not in stub.snapshot()[0].body["metadata"]["deeptutor"]
        assert any(event.type.value == "content" for event in stream.events)
    with store._db.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_snapshot_gate_stops_before_optional_summary_or_network(learning, monkeypatch):
    store, _service = learning
    store.save(_progress(_kp("broken", complete=False), path_id="path-1"))
    def forbidden(_self, **_kwargs):
        pytest.fail("Optional summary must not run after a failed snapshot gate")
    monkeypatch.setattr(LearningService, "build_learner_record", forbidden)
    with TmServiceStub() as stub:
        _configure_env(monkeypatch, stub)
        await TmMasteryCapability().run(_context(), RecordingStream())
        assert stub.snapshot() == []


@pytest.mark.asyncio
async def test_outline_change_fails_summary_without_returning_stale_pointers(learning):
    store, service = learning
    snapshot = seed_points(store)
    snapshot["path_revision"] += 1
    with pytest.raises(ValueError, match="outline changed"):
        await build_learner_record(
            service, snapshot=snapshot, course_name=None, session_id="current"
        )


@pytest.mark.asyncio
async def test_real_bound_capability_sends_same_active_conditions_as_v4_snapshot(learning, monkeypatch):
    store, service = learning
    seed_points(store)
    service.condition_records.replace_turn(
        [record("1", session="evidence", turn="e1", date="2026-01-02", assessed_at=10)],
        conditions=("1", "2"),
    )
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["mastery_path_id"] = "p1"
        await TmMasteryCapability().run(context, RecordingStream())
        metadata = stub.snapshot()[0].body["metadata"]["deeptutor"]
    snapshot = metadata["mastery_snapshot"]
    summary = metadata["learner_record"]["mastery"]
    assert summary[0]["status"] == snapshot["current"]["mastery"]["status"] == "partial"
    assert summary[0]["conditions"] == snapshot["current"]["conditions"]
    assert summary[1]["status"] == snapshot["prerequisites"][0]["mastery"]["status"]
    assert [row["ref"] for row in summary] == ["m1", "m2"]


@pytest.mark.asyncio
async def test_new_unbound_account_can_send_conversations_and_register_without_prior_learning_db(
    make_user, monkeypatch,
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    with user_context(make_user("new-unbound")):
        service = LearningService.for_point_learning_reads()
        assert not service._store.db_path.exists()
        seed_conversation(get_sqlite_session_store(), "old", at=20)
        with TmServiceStub() as stub:
            _configure_env(
                monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
                TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
            )
            context = _context()
            context.metadata["course"] = {"status": "none"}
            await TmMasteryCapability().run(context, RecordingStream())
            value = stub.snapshot()[0].body["metadata"]["deeptutor"]["learner_record"]
        assert value["mastery"] == value["traits"] == []
        assert len(value["conversations"]) == 1
        with service._store._db.connect(read_only=True) as conn:
            assert conn.execute("SELECT ref FROM turn_record_refs").fetchone()[0] == "c1"


def test_registration_disabled_foreign_and_rollback_preserve_existing_rows(learning, monkeypatch):
    store, service = learning
    owner = dict(user_id=store.scope.user_id, session_id="current", turn_id="turn")
    entry = TurnRecordRef(ref="t1", kind="trait", trait_id="trait")
    service.register_turn_record_refs(**owner, entries=[entry], expires_at=20, now=10)
    with pytest.raises(ValueError, match="Foreign learner"):
        service.register_turn_record_refs(
            **{**owner, "user_id": "foreign"}, entries=[entry], expires_at=20, now=10
        )
    # Purge occurs first, but replacement failure must roll it back as well.
    with pytest.raises(ValueError):
        service.register_turn_record_refs(**owner, entries=[entry], expires_at=20, now=30)
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    service.register_turn_record_refs(**owner, entries=[], expires_at=40, now=30)
    with store._db.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status,version", [
    ("needs_rewrite", "v1"), (None, "v1"), ("ok", None),
])
async def test_unready_conditions_never_leak_or_register_even_with_stale_snapshot(
    learning, status, version,
):
    store, service = learning
    snapshot = seed_points(store)
    progress = store.load("p1")
    point = progress.modules[0].knowledge_points[0]
    point.objective_conditions_status = status
    point.objective_conditions_version = version
    store.save(progress)
    snapshot["path_revision"] = store.load("p1").version
    snapshot["current"]["mastery"] = {"status": "mastered"}
    snapshot["current"]["conditions"] = [{
        "condition_id": "1", "text": "Unready private condition",
        "attainment": "met_independently", "evidence_count": 3, "last_date": "2026-01-02",
    }]
    built = await build_learner_record(
        service, snapshot=snapshot, course_name=None, session_id="current",
    )
    current = built.summary["mastery"][0]
    assert current["status"] == "unassessed"
    assert current["conditions"] == current["unresolved_misconceptions"] == []
    assert "Unready private condition" not in json.dumps(built.summary)
    assert all(row.kp_id != "kp-synthetic" for row in built.entries)


@pytest.mark.asyncio
async def test_real_bound_budget_registers_only_the_refs_on_the_wire(learning, monkeypatch):
    store, _service = learning
    prerequisites = [_kp(f"pre-{i}", name="前" * 100) for i in range(8)]
    current = _kp("current", *(point.id for point in prerequisites))
    for point in [current, *prerequisites]:
        point.objective_conditions_status = "ok"
        point.objective_conditions_version = "active"
    store.save(_progress(current, *prerequisites))
    for i in range(4):
        add_trait(store, situation="情" * 500, how="用" * 500, n=i + 1)
    sessions = get_sqlite_session_store()
    for i in range(5):
        seed_conversation(sessions, f"old-{i}", title="话" * 190, at=i + 1)
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["mastery_path_id"] = "p1"
        await TmMasteryCapability().run(context, RecordingStream())
        value = stub.snapshot()[0].body["metadata"]["deeptutor"]["learner_record"]
    assert value["conversations"] == []
    assert [row["scope"] for row in value["mastery"]] == ["current"]
    assert len(value["traits"]) == 4
    assert value["truncated"] is True
    with store._db.connect(read_only=True) as conn:
        refs = {row[0] for row in conn.execute("SELECT ref FROM turn_record_refs")}
    assert refs == {"m1", "t1", "t2", "t3", "t4"}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["user", "session_id", "turn_id", "workspace"])
async def test_grant_identity_mismatch_omits_summary_without_writes(learning, monkeypatch, field):
    store, _service = learning
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["course"] = {"status": "none"}
        payload = build_turn_request(context, [])
        payload[field] = {"id": "foreign", "role": "student"} if field == "user" else "foreign"
        await TmMasteryCapability._attach_learner_record(payload)
    assert "learner_record" not in payload["metadata"]["deeptutor"]
    with store._db.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 0
