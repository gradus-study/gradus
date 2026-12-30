"""Saved cross-course conditions reach the real per-turn summary without model work."""

from dataclasses import replace
import json

import pytest

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.learner_record import build_learner_record
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.learning.condition_pair_repository import ConditionRef
from deeptutor.learning.condition_store import ConditionRecordStore, SelfReport
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRepository
from deeptutor.services.session.sqlite_store import get_sqlite_session_store
from tests.adapters.test_tm_learner_record import (
    add_trait,
    seed_points,
    seed_source,
)
from tests.adapters.test_tm_learner_record import (
    learning as learning,
)
from tests.adapters.test_tm_mastery_adapter import RecordingStream, _configure_env, _context
from tests.adapters.tm_service_stub import TmServiceStub
from tests.learning.test_condition_pair_repository import (
    change_point,
    endpoint,
    save,
    seed_course,
    seed_evidence,
)
from tests.learning.test_condition_records import record
from tests.learning.test_recent_conversations import seed_conversation
from tests.learning.test_trait_store import draft, observation

pytestmark = pytest.mark.usefixtures("no_turn_attachments")


def seed_related(store, service, *, count=1):
    snapshot = seed_points(store)
    user = store.scope.user_id
    target = ConditionRef(
        course_id="target", path_id="p1", kp_id="kp-synthetic",
        conditions_version="v1", condition_id="1",
    )
    with store._db.transaction() as conn:
        conn.execute(
            """INSERT INTO tm_courses
               (course_id,user_id,discipline,canonical_name,name_key,path_id,created_at,updated_at)
               VALUES ('target',?,'synthetic','Target course','target','p1',1,1)""",
            (user,),
        )
    references = []
    for i in range(count):
        reference = endpoint(f"reference-{i}", point=f"related-{i}")
        seed_source("chat", f"ref-turn-{i}")
        seed_course(store._db, reference, user=user)
        seed_evidence(store._db, reference, user=user, turn=f"ref-turn-{i}")
        # Persist the reference point's own tier, independently of its one displayed condition.
        evidence = replace(
            record("1", session="chat", turn=f"ref-turn-{i}", date="2026-01-01",
                   assessed_at=1),
            knowledge_point_id=reference.kp_id,
        )
        service.condition_records.replace_turn([evidence], conditions=("1", "2"))
        assert save(
            store._db, user=user, target=target, reference=reference, now=float(i + 1)
        )
        references.append(reference)
    return snapshot, target, references


async def build(service, snapshot):
    return await build_learner_record(
        service, snapshot=snapshot, course_name="Target course", session_id="current"
    )


@pytest.mark.asyncio
async def test_real_summary_reads_only_three_saved_references_without_model_or_writes(
    learning, monkeypatch,
):
    store, service = learning
    snapshot, _, references = seed_related(store, service, count=4)
    # A saved reference need not have an assessed point tier; its live condition still counts.
    with store._db.transaction() as conn:
        conn.execute(
            "DELETE FROM condition_mastery_states WHERE knowledge_point_id=?",
            (references[2].kp_id,),
        )
    with store._db.connect(read_only=True) as conn:
        before = list(conn.iterdump())

    def forbidden(*_args, **_kwargs):
        pytest.fail("Summary reads must not invoke a model")

    import deeptutor.services.llm as llm
    from deeptutor.services.llm import provider_factory
    monkeypatch.setattr(llm, "complete", forbidden)
    monkeypatch.setattr(llm, "stream", forbidden)
    monkeypatch.setattr(provider_factory, "get_runtime_provider", forbidden)
    built = await build(service, snapshot)
    related = [row for row in built.summary["mastery"] if row["scope"] == "related"]
    assert related == [
        {
            "ref": f"m{4 + i}", "scope": "related", "course_name": f"Course reference-{n}",
            "knowledge_point_name": f"Synthetic reference-{n}",
            "status": "unassessed" if n == 2 else "partial",
            "conditions": [{
                "condition_id": "1", "text": "Explain a synthetic rule",
                "attainment": "met_independently", "evidence_count": 1,
                "last_date": "2026-01-01",
            }],
            "unresolved_misconceptions": [], "is_reference_only": True,
        }
        for i, n in enumerate((3, 2, 1))
    ]
    assert built.summary["mastery"][0]["status"] == snapshot["current"]["mastery"]["status"]
    assert built.summary["mastery"][0]["conditions"] == snapshot["current"]["conditions"]
    pointers = [row for row in built.entries if row.condition_id]
    assert [(row.ref, row.path_id, row.kp_id, row.conditions_version, row.condition_id)
            for row in pointers] == [
        (f"m{4 + i}", f"path-reference-{n}", f"related-{n}", "v1", "1")
        for i, n in enumerate((3, 2, 1))
    ]
    with store._db.connect(read_only=True) as conn:
        assert list(conn.iterdump()) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    "deleted_evidence", "deleted_turn", "deleted_point", "reference_version",
    "reference_unready", "target_version", "target_unready", "foreign_reference",
    "foreign_target",
])
async def test_real_summary_omits_dead_or_foreign_pairs_and_their_pointers(learning, invalid):
    store, service = learning
    snapshot, target, (reference,) = seed_related(store, service)
    if invalid == "reference_version":
        change_point(store._db, reference, objective_conditions_version="new")
    elif invalid == "target_version":
        change_point(store._db, target, objective_conditions_version="new")
    elif invalid in {"target_unready", "reference_unready"}:
        change_point(
            store._db, target if invalid == "target_unready" else reference,
            objective_conditions_status="needs_rewrite",
        )
    elif invalid == "deleted_point":
        change_point(store._db, reference, id="removed")
    else:
        with store._db.transaction() as conn:
            if invalid == "deleted_evidence":
                conn.execute("DELETE FROM condition_records")
            elif invalid == "deleted_turn":
                conn.execute("DELETE FROM point_learning_records")
            else:
                conn.execute(
                    "UPDATE tm_courses SET user_id='foreign' WHERE course_id=?",
                    (target.course_id if invalid == "foreign_target" else reference.course_id,),
                )
    built = await build(service, snapshot)
    assert not any(row["scope"] == "related" for row in built.summary["mastery"])
    assert all(row.condition_id is None for row in built.entries)
    assert "Explain a synthetic rule" not in json.dumps(built.summary)


@pytest.mark.asyncio
async def test_invalid_newest_pair_is_filtered_before_limit_and_next_live_pair_fills_slot(learning):
    store, service = learning
    snapshot, _, references = seed_related(store, service, count=4)
    change_point(store._db, references[3], objective_conditions_version="expired")
    built = await build(service, snapshot)
    assert [row["course_name"] for row in built.summary["mastery"] if row["scope"] == "related"] == [
        "Course reference-2", "Course reference-1", "Course reference-0",
    ]
    assert [row.kp_id for row in built.entries if row.condition_id] == [
        "related-2", "related-1", "related-0",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("deletion", ["recycle", "permanent", "turn", "message"])
async def test_dead_newest_source_is_replaced_before_summary_cap_and_registration(
    learning, monkeypatch, deletion,
):
    store, service = learning
    _, target, references = seed_related(store, service, count=5)
    # Two target conditions can refer to the same complete reference.
    assert save(
        store._db, user=store.scope.user_id,
        target=target.model_copy(update={"condition_id": "2"}),
        reference=references[3], now=10,
    )
    sessions = get_sqlite_session_store()
    with sessions._connect() as conn:
        if deletion == "recycle":
            conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='chat'")
        elif deletion == "permanent":
            conn.execute("DELETE FROM sessions WHERE id='chat'")
        elif deletion == "turn":
            conn.execute("DELETE FROM turns WHERE id='ref-turn-4'")
        else:
            conn.execute(
                """DELETE FROM messages WHERE session_id='chat'
                   AND json_extract(metadata_json,'$.turn_id')='ref-turn-4'"""
            )
    # The older four references remain backed by another live owner conversation.
    seed_source("surviving", *(f"live-{n}" for n in range(4)))
    with store._db.transaction() as conn:
        for n in range(4):
            conn.execute(
                """UPDATE point_learning_records SET session_id='surviving',turn_id=?
                   WHERE path_id=?""",
                (f"live-{n}", references[n].path_id),
            )
            conn.execute(
                """UPDATE condition_records SET session_id='surviving',turn_id=?
                   WHERE knowledge_point_id=?""",
                (f"live-{n}", references[n].kp_id),
            )
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["mastery_path_id"] = "p1"
        await TmMasteryCapability().run(context, RecordingStream())
        payload = stub.snapshot()[0].body
    summary = payload["metadata"]["deeptutor"]["learner_record"]
    related = [row for row in summary["mastery"] if row["scope"] == "related"]
    assert [row["course_name"] for row in related] == [
        "Course reference-3", "Course reference-2", "Course reference-1",
    ]
    grant = RetrievalGrantVerifier("synthetic-secret-for-summary").verify(payload["retrieval_grant"])
    with store._db.connect(read_only=True) as conn:
        rows = conn.execute(
            """SELECT ref,path_id,kp_id,conditions_version,condition_id
               FROM turn_record_refs
               WHERE user_id=? AND session_id=? AND turn_id=? AND condition_id IS NOT NULL
               ORDER BY ref""",
            (grant.user_id, grant.session_id, grant.turn_id),
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        (item["ref"], f"path-reference-{n}", f"related-{n}", "v1", "1")
        for item, n in zip(related, (3, 2, 1), strict=True)
    ]


@pytest.mark.asyncio
async def test_large_candidate_pool_numbers_only_selected_live_references(
    learning,
    monkeypatch,
):
    store, service = learning
    _, _, references = seed_related(store, service, count=4)
    seed_source("doomed", "doomed-turn")
    with store._db.transaction() as conn:
        templates = {
            table: dict(conn.execute(f"SELECT * FROM {table} WHERE {where}", (key,)).fetchone())
            for table, where, key in (
                ("mastery_paths", "path_id=?", references[0].path_id),
                ("tm_courses", "course_id=?", references[0].course_id),
                ("condition_records", "knowledge_point_id=?", references[0].kp_id),
                ("point_learning_records", "kp_id=?", references[0].kp_id),
                ("condition_pairs", "reference_kp_id=?", references[0].kp_id),
            )
        }
        templates["tm_courses"].pop("name")  # Generated from canonical_name.

        def clone(table, **changes):
            row = {**templates[table], **changes}
            row.pop("id", None)
            conn.execute(
                f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                tuple(row.values()),
            )

        for n in range(4, 1001):
            candidate = endpoint(f"reference-{n}", point=f"related-{n}")
            state = json.loads(templates["mastery_paths"]["state_json"])
            state["book_id"] = candidate.path_id
            point = state["modules"][0]["knowledge_points"][0]
            point.update(id=candidate.kp_id, name=f"Synthetic reference-{n}")
            clone("mastery_paths", path_id=candidate.path_id, state_json=json.dumps(state))
            clone(
                "tm_courses",
                course_id=candidate.course_id,
                path_id=candidate.path_id,
                canonical_name=f"Course reference-{n}",
                name_key=candidate.course_id,
            )
            clone(
                "point_learning_records",
                entry_key=f"bulk-{n}",
                course_id=candidate.course_id,
                path_id=candidate.path_id,
                kp_id=candidate.kp_id,
                session_id="doomed",
                turn_id="doomed-turn",
                source_ref="doomed-turn",
            )
            clone(
                "condition_records",
                knowledge_point_id=candidate.kp_id,
                session_id="doomed",
                turn_id="doomed-turn",
            )
            clone(
                "condition_pairs",
                reference_course_id=candidate.course_id,
                reference_path_id=candidate.path_id,
                reference_kp_id=candidate.kp_id,
                decided_at=float(n + 1),
            )
    # Leave four live references behind a large, newer pool awaiting academic cleanup.
    with get_sqlite_session_store()._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='doomed'")
    reads = []
    read_mastery = ConditionRecordStore.read_mastery

    def tracked_read(self, point, version, **kwargs):
        if point.startswith("related-"):
            reads.append((point, version))
        return read_mastery(self, point, version, **kwargs)

    monkeypatch.setattr(ConditionRecordStore, "read_mastery", tracked_read)
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch,
            stub,
            TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["mastery_path_id"] = "p1"
        await TmMasteryCapability().run(context, RecordingStream())
        payload = stub.snapshot()[0].body
    summary = payload["metadata"]["deeptutor"]["learner_record"]
    related = [row for row in summary["mastery"] if row["scope"] == "related"]
    assert [
        (row["ref"], row["scope"]) for row in summary["mastery"] if row["scope"] != "related"
    ] == [("m1", "current"), ("m2", "prerequisite")]
    assert [(row["ref"], row["course_name"]) for row in related] == [
        ("m3", "Course reference-3"),
        ("m4", "Course reference-2"),
        ("m5", "Course reference-1"),
    ]
    assert reads == [("related-3", "v1"), ("related-2", "v1"), ("related-1", "v1")]
    grant = RetrievalGrantVerifier("synthetic-secret-for-summary").verify(
        payload["retrieval_grant"]
    )
    with store._db.connect(read_only=True) as conn:
        pointers = conn.execute(
            """SELECT ref,kp_id FROM turn_record_refs
               WHERE user_id=? AND session_id=? AND turn_id=? AND condition_id IS NOT NULL
               ORDER BY ref""",
            (grant.user_id, grant.session_id, grant.turn_id),
        ).fetchall()
    assert [tuple(row) for row in pointers] == [
        ("m3", "related-3"),
        ("m4", "related-2"),
        ("m5", "related-1"),
    ]


@pytest.mark.asyncio
async def test_related_cap_deduplicates_complete_references_not_knowledge_points(learning):
    store, service = learning
    snapshot, target, references = seed_related(store, service, count=4)
    second = references[3].model_copy(update={"condition_id": "2"})
    seed_source("chat", "second-condition")
    seed_evidence(store._db, second, user=store.scope.user_id, turn="second-condition")
    for condition, at in (("1", 10), ("2", 11)):
        assert save(
            store._db,
            user=store.scope.user_id,
            target=target.model_copy(update={"condition_id": condition}),
            reference=second,
            now=at,
        )
    built = await build(service, snapshot)
    related = [row for row in built.summary["mastery"] if row["scope"] == "related"]
    assert [
        (row["course_name"], row["conditions"][0]["condition_id"]) for row in related
    ] == [
        ("Course reference-3", "2"),
        ("Course reference-3", "1"),
        ("Course reference-2", "1"),
    ]
    assert [
        (row.ref, row.path_id, row.kp_id, row.conditions_version, row.condition_id)
        for row in built.entries if row.condition_id
    ] == [
        (row["ref"], f"path-reference-{n}", f"related-{n}", "v1", condition)
        for row, n, condition in zip(related, (3, 3, 2), ("2", "1", "1"), strict=True)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("unbound", ["no_snapshot", "unavailable", "no_course", "workspace"])
async def test_unbound_or_nondefault_scope_never_exposes_saved_references(learning, unbound):
    store, service = learning
    snapshot, _, _ = seed_related(store, service)
    if unbound == "no_snapshot":
        snapshot = None
    elif unbound == "unavailable":
        snapshot = MasterySnapshotBuilder(store).unavailable("unbound")
    elif unbound == "no_course":
        with store._db.transaction() as conn:
            conn.execute("DELETE FROM tm_courses WHERE course_id='target'")
    else:
        service = LearningService(
            LearningStore(store.db_path.parent, scope=replace(store.scope, workspace_id="other"))
        )
    built = await build(service, snapshot)
    assert not any(row["scope"] == "related" for row in built.summary["mastery"])
    assert all(row.condition_id is None for row in built.entries)


@pytest.mark.asyncio
async def test_real_turn_sends_related_after_trimming_and_registers_exact_condition_until_grant_expiry(
    learning, monkeypatch,
):
    store, service = learning
    _, _, (reference,) = seed_related(store, service)
    # Mandatory traits force all old conversations and prerequisites out, not the reference.
    for n in range(4):
        add_trait(store, situation="情" * 500, how="用" * 500, n=n + 1)
    for n in range(5):
        seed_conversation(get_sqlite_session_store(), f"old-{n}", title="话" * 190, at=n + 1)
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["mastery_path_id"] = "p1"
        await TmMasteryCapability().run(context, RecordingStream())
        payload = stub.snapshot()[0].body
    summary = payload["metadata"]["deeptutor"]["learner_record"]
    assert summary["truncated"] is True
    assert summary["conversations"] == []
    assert [row["scope"] for row in summary["mastery"]] == ["current", "related"]
    related = summary["mastery"][1]
    assert related["is_reference_only"] is True
    assert related["conditions"][0]["condition_id"] == "1"
    assert summary["mastery"][0]["status"] == "unassessed"
    grant = RetrievalGrantVerifier("synthetic-secret-for-summary").verify(payload["retrieval_grant"])
    owner = dict(user_id=grant.user_id, session_id=grant.session_id, turn_id=grant.turn_id)
    with store._db.connect(read_only=True) as conn:
        refs = [dict(row) for row in conn.execute("SELECT * FROM turn_record_refs")]
        assert {row["ref"] for row in refs} == {"m1", related["ref"], "t1", "t2", "t3", "t4"}
        assert all(row["expires_at"] == grant.exp for row in refs)
        repository = TurnRecordRepository(conn)
        pointer = repository.lookup(**owner, ref=related["ref"], now=grant.exp - 0.1)
        assert pointer.path_id == reference.path_id
        assert pointer.kp_id == reference.kp_id
        assert pointer.conditions_version == "v1"
        assert pointer.condition_id == "1"
        assert repository.lookup(**owner, ref=related["ref"], now=grant.exp) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("deletion", ["recycle", "permanent", "turn", "message"])
async def test_owner_deletion_filters_all_sources_despite_lagging_academic_cleanup(learning, deletion):
    store, service = learning
    snapshot, _, (reference,) = seed_related(store, service)
    seed_source("live", "live-turn")
    seed_source("doomed", "doomed-turn")
    # Keep more than five newer conversations so source checks cannot reuse the recent index.
    for n in range(7):
        seed_conversation(get_sqlite_session_store(), f"new-{n}", at=100 + n)
    records = service.condition_records
    for session, turn in (("live", "live-turn"), ("doomed", "doomed-turn")):
        records.add_self_report(
            SelfReport("kp-synthetic", None, f"Claim {session}", session, turn, 1.0)
        )
        records.replace_turn(
            [record("1", session=session, turn=turn, date="2026-01-01", assessed_at=1)],
            conditions=("1", "2"),
        )
        records.record_misconception(
            knowledge_point_id="kp-synthetic", conditions_version="v1",
            text=f"Mistake {session}", session_id=session, turn_id=turn,
        )
    traits = TraitStore(store._db, scope=store.scope)
    traits.create(draft(observation(
        "doomed", turn_ids=["doomed-turn"], quote_turn_id="doomed-turn",
    )), now=1)
    shared = traits.create(draft(
        observation("live", turn_ids=["live-turn"], quote_turn_id="live-turn"),
        observation("doomed", "support_worked", turn_ids=["doomed-turn"],
                    quote_turn_id="doomed-turn"),
    ), now=2)
    assert shared["confidence"] == "confirmed"
    # Re-point the saved reference's source to a doomed owner conversation.
    with store._db.transaction() as conn:
        conn.execute("UPDATE point_learning_records SET session_id='doomed',turn_id='doomed-turn'")
        conn.execute(
            """UPDATE condition_records SET session_id='doomed',turn_id='doomed-turn'
               WHERE knowledge_point_id=?""", (reference.kp_id,),
        )
    sessions = get_sqlite_session_store()
    with sessions._connect() as conn:
        if deletion == "recycle":
            conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='doomed'")
        elif deletion == "permanent":
            conn.execute("DELETE FROM sessions WHERE id='doomed'")
        elif deletion == "turn":
            conn.execute("DELETE FROM turns WHERE id='doomed-turn'")
        else:
            conn.execute("DELETE FROM messages WHERE session_id='doomed'")
    with store._db.connect(read_only=True) as conn:
        before = list(conn.iterdump())
    built = await build(service, snapshot)
    assert [row["text"] for row in built.summary["self_reports"]] == ["Claim live"]
    assert built.summary["mastery"][0]["unresolved_misconceptions"] == [
        {"text": "Mistake live", "date": "2026-01-01"},
    ]
    assert [(row["confidence"], row["ref"]) for row in built.summary["traits"]] == [("weak", "t2")]
    assert [(row.ref, row.trait_id) for row in built.entries if row.kind == "trait"] == [
        ("t2", shared["id"]),
    ]
    assert not any(row["scope"] == "related" for row in built.summary["mastery"])
    assert not any(row.condition_id for row in built.entries)
    assert "doomed" not in json.dumps(built.summary)
    assert len(built.summary["conversations"]) == 5
    with store._db.connect(read_only=True) as conn:
        assert list(conn.iterdump()) == before


@pytest.mark.asyncio
async def test_related_condition_retains_other_live_support_and_recomputes_counts_and_date(learning):
    store, service = learning
    snapshot, _, (reference,) = seed_related(store, service)
    seed_source("old-live", "still-live")
    seed_evidence(
        store._db, reference, user=store.scope.user_id, turn="still-live",
        result="not_met", independent=None, at=2, date="2026-02-02",
    )
    with store._db.transaction() as conn:
        conn.execute(
            """UPDATE condition_records SET turn_at=10,turn_date='2026-03-03'
               WHERE session_id='chat' AND turn_id='ref-turn-0'"""
        )
        conn.execute(
            "UPDATE point_learning_records SET session_id='old-live' WHERE turn_id='still-live'"
        )
        conn.execute(
            "UPDATE condition_records SET session_id='old-live' WHERE turn_id='still-live'"
        )
    with get_sqlite_session_store()._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='chat'")
    built = await build(service, snapshot)
    related = next(row for row in built.summary["mastery"] if row["scope"] == "related")
    assert related["conditions"] == [{
        "condition_id": "1", "text": "Explain a synthetic rule", "attainment": "not_met",
        "evidence_count": 1, "last_date": "2026-02-02",
    }]
    assert any(row.condition_id == "1" for row in built.entries)


@pytest.mark.asyncio
@pytest.mark.parametrize("report_count,mistake_count", [(30, 20), (31, 20), (30, 21)])
async def test_recent_claims_and_mistakes_obey_contract_caps_without_losing_whole_summary(
    learning, report_count, mistake_count,
):
    store, service = learning
    snapshot = seed_points(store)
    snapshot["prerequisites"] = []
    snapshot["previous"] = None
    add_trait(store)
    records = service.condition_records
    for n in range(max(report_count, mistake_count)):
        turn = f"source-{n}"
        seed_source("claims", turn)
        if n < report_count:
            records.add_self_report(
                SelfReport("kp-synthetic", None, f"Claim {n}", "claims", turn, float(n))
            )
        records.replace_turn(
            [record("1", session="claims", turn=turn, date="2026-01-01", assessed_at=n)],
            conditions=("1", "2"),
        )
        if n < mistake_count:
            records.record_misconception(
                knowledge_point_id="kp-synthetic", conditions_version="v1",
                text=f"Mistake {n}", session_id="claims", turn_id=turn,
            )
    facts = await service.build_learner_record(
        snapshot=snapshot, course_name="Target course", session_id="current"
    )
    assert facts.summary["truncated"] is (report_count > 30 or mistake_count > 20)
    built = await build(service, snapshot)
    assert [row["text"] for row in built.summary["self_reports"]] == [
        f"Claim {n}" for n in range(report_count - 1, max(-1, report_count - 31), -1)
    ]
    assert [row["text"] for row in built.summary["mastery"][0]["unresolved_misconceptions"]] == [
        f"Mistake {n}" for n in range(mistake_count - 1, mistake_count - 21, -1)
    ]
    if report_count > 30 or mistake_count > 20:
        assert built.summary["truncated"] is True
    assert len(built.summary["traits"]) == 1
    assert built.summary["mastery"][0]["conditions"] == snapshot["current"]["conditions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["switch_error", "disabled_during_build", "reopened_after_skip"])
async def test_switch_errors_or_mid_build_disable_omit_summary_without_registration(
    learning, monkeypatch, failure,
):
    store, service = learning
    if failure == "disabled_during_build":
        original = LearningService.build_learner_record

        async def disable(self, **kwargs):
            result = await original(self, **kwargs)
            monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
            return result

        monkeypatch.setattr(LearningService, "build_learner_record", disable)
    elif failure == "reopened_after_skip":
        register = LearningService.register_turn_record_refs

        def skip_then_reopen(self, **kwargs):
            monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
            result = register(self, **kwargs)
            monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
            return result

        monkeypatch.setattr(LearningService, "register_turn_record_refs", skip_then_reopen)
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch, stub, TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        context = _context()
        context.metadata["course"] = {"status": "none"}
        if failure == "switch_error":
            def broken():
                raise OSError("Synthetic settings failure")
            monkeypatch.setattr(ObjectiveConditions, "enabled", broken)
        # Exercise the optional boundary directly: snapshot policy is independently frozen.
        from deeptutor.adapters.tm_service.capability import build_turn_request
        payload = build_turn_request(context, [])
        await TmMasteryCapability._attach_learner_record(payload)
    assert "learner_record" not in payload["metadata"]["deeptutor"]
    with store._db.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unknown_deletion", "read_error"])
async def test_unconfirmed_source_visibility_fails_closed(learning, monkeypatch, state):
    store, service = learning
    add_trait(store)
    import deeptutor.learning.learner_record as builder_module
    from deeptutor.services.session.ports import session_reader

    delegate = session_reader()

    class UnconfirmedReader:
        async def get_session_summaries(self, ids):
            if state == "read_error":
                raise OSError("Synthetic owner read failure")
            return tuple(
                {key: value for key, value in row.items() if key != "deleted_at"}
                for row in await delegate.get_session_summaries(ids)
            )

    monkeypatch.setattr(builder_module, "session_reader", lambda: UnconfirmedReader())
    if state == "read_error":
        with pytest.raises(OSError, match="Synthetic owner read failure"):
            await build(service, None)
    else:
        built = await build(service, None)
        assert built.summary["traits"] == []
        assert not any(row.kind == "trait" for row in built.entries)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_question", [True, False])
async def test_regenerated_source_requires_a_live_question_on_its_own_branch(learning, has_question):
    store, service = learning
    snapshot = seed_points(store)
    seed_source("regenerated", "original")
    sessions = get_sqlite_session_store()
    with sessions._connect() as conn:
        conn.execute(
            """INSERT INTO turns(id,session_id,status,created_at,updated_at)
               VALUES ('regeneration','regenerated','completed',1,1)"""
        )
    kwargs = {} if has_question else {"parent_message_id": None}
    sessions._add_message_sync(
        "regenerated", "assistant", "Synthetic regenerated reply",
        metadata={"turn_id": "regeneration"}, **kwargs,
    )
    service.condition_records.add_self_report(
        SelfReport("kp-synthetic", None, "Regenerated claim", "regenerated", "regeneration", 1)
    )
    built = await build(service, snapshot)
    assert [row["text"] for row in built.summary["self_reports"]] == (
        ["Regenerated claim"] if has_question else []
    )
