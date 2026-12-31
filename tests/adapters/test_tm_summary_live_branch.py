"""Summary sources require a current answer and unrevoked owner identities."""

from collections import Counter
from dataclasses import replace

import pytest

from deeptutor.adapters.tm_service.capability import TmMasteryCapability, build_turn_request
from deeptutor.learning.condition_store import SelfReport
from deeptutor.learning.learner_record_sources import LearnerRecordSources
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.trait_store import TraitStore
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.sqlite_store import get_sqlite_session_store
from deeptutor.services.session.turn_changes import TranscriptMutation, voided_event
from tests.adapters.test_tm_learner_record import add_trait, seed_source
from tests.adapters.test_tm_learner_record import learning as learning
from tests.adapters.test_tm_mastery_adapter import _configure_env, _context
from tests.adapters.test_tm_related_summary import build, seed_related
from tests.adapters.tm_service_stub import TmServiceStub
from tests.learning.test_condition_pair_repository import seed_evidence
from tests.learning.test_condition_records import record
from tests.learning.test_trait_store import draft, observation


@pytest.mark.asyncio
@pytest.mark.parametrize("unrelated_turns", [0, 300])
async def test_summary_reader_turn_status_queries_and_revocation_checks_ignore_unrelated_history(
    learning, monkeypatch, unrelated_turns
):
    store, service = learning
    snapshot, _, _ = seed_related(store, service, count=2)
    service.condition_records.add_self_report(
        SelfReport("kp-synthetic", None, "Needed claim", "chat", "ref-turn-0", 1)
    )
    sessions = get_sqlite_session_store()
    seed_source("chat", *(f"unrelated-{index}" for index in range(unrelated_turns)))
    # Identity-free history must not add legacy receipt checks to a targeted summary.
    await sessions.add_message("chat", "user", "Legacy unrelated question")
    await sessions.add_message("chat", "assistant", "Legacy unrelated answer")
    calls = Counter()
    turns = []
    receipts = []
    checked_groups = []
    for method in ("get_messages_for_context", "get_messages", "get_turn"):
        original = getattr(SQLiteSessionReader, method)

        def read(reader, *args, _method=method, _original=original, **kwargs):
            if reader._source_verification:
                calls[_method] += 1
                if _method == "get_turn":
                    turns.append(args[0])
            return _original(reader, *args, **kwargs)

        monkeypatch.setattr(SQLiteSessionReader, method, read)
    application_type = type(store._application)
    live_turns = application_type.record_detail_live_turns

    def check(application, session_id, messages_by_turn):
        checked_groups.append((session_id, dict(messages_by_turn)))
        return live_turns(application, session_id, messages_by_turn)

    monkeypatch.setattr(application_type, "record_detail_live_turns", check)
    point_revoked = TeachingRepository.point_revoked

    def revoked(repository, user_id, workspace_id, session_id, turn_id, message_id):
        receipts.append((session_id, turn_id, message_id))
        return point_revoked(repository, user_id, workspace_id, session_id, turn_id, message_id)

    monkeypatch.setattr(TeachingRepository, "point_revoked", revoked)
    built = await build(service, snapshot)
    assert [row["text"] for row in built.summary["self_reports"]] == ["Needed claim"]
    assert [
        row["course_name"] for row in built.summary["mastery"] if row["scope"] == "related"
    ] == ["Course reference-1", "Course reference-0"]
    assert {row.kp_id for row in built.entries if row.condition_id} == {"related-0", "related-1"}
    assert calls == {"get_messages_for_context": 1, "get_messages": 1, "get_turn": 2}
    assert Counter(turns) == {"ref-turn-0": 1, "ref-turn-1": 1}
    assert len(checked_groups) == 2
    assert {turn for _, groups in checked_groups for turn in groups} == {
        "ref-turn-0",
        "ref-turn-1",
    }
    assert Counter((session, turn) for session, turn, _ in receipts) == {
        ("chat", "ref-turn-0"): 2,
        ("chat", "ref-turn-1"): 2,
    }


@pytest.mark.asyncio
async def test_targeted_sources_cache_keeps_original_ordinals_and_default_legacy_sources(learning):
    from deeptutor.services.session.ports import session_source_reader

    store, _ = learning
    seed_source("chat", "first", "second")
    sessions = get_sqlite_session_store()
    await sessions.add_message("chat", "user", "Legacy question")
    await sessions.add_message("chat", "assistant", "Legacy answer")
    reader = session_source_reader()
    check = store._application.record_detail_live_turns
    targeted = LearnerRecordSources(reader, check, target_turn_ids={"chat": {"second", "absent"}})
    source = await targeted.session("chat")
    assert source is not None
    assert [(row["turn"], row["turn_ids"]) for row in source[1]] == [(2, {"second"})]
    assert await targeted.session("chat") is source
    assert await targeted.turn("chat", "first") is None
    assert (await targeted.turn("chat", "second")).tutor_reply == "Synthetic answer"
    empty = LearnerRecordSources(reader, check, target_turn_ids={})
    assert (await empty.session("chat"))[1] == []
    default = await LearnerRecordSources(reader, check).session("chat")
    assert [(row["turn"], row["turn_ids"], row["legacy_live"]) for row in default[1]] == [
        (1, {"first"}, False),
        (2, {"second"}, False),
        (3, set(), True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    [
        "pending",
        "answered",
        "parked",
        "deleted",
        "failed",
        "cancelled",
        "turn_receipt",
        "answer_receipt",
        "question_receipt",
    ],
)
async def test_summary_rejects_old_branch_before_academic_cleanup_and_keeps_other_sources(
    learning,
    state,
):
    store, service = learning
    snapshot, _, (reference,) = seed_related(store, service)
    add_trait(store, situation="Surviving trait", n=7)
    records = service.condition_records
    traits = TraitStore(store._db, scope=store.scope)
    for label, session, turn, at in (
        ("Old", "chat", "ref-turn-0", 1),
        ("New", "chat", "replacement", 2),
        ("Surviving", "support-7", "support-7-a", 3),
    ):
        records.add_self_report(
            SelfReport("kp-synthetic", None, f"{label} claim", session, turn, at)
        )
        records.replace_turn(
            [
                replace(
                    record("1", session=session, turn=turn, date="2026-01-01", assessed_at=at),
                    result="not_met",
                    independent=None,
                    misconception=f"{label} mistake",
                )
            ],
            conditions=("1", "2"),
        )
        if label != "Surviving":
            traits.create(
                draft(
                    observation(session, turn_ids=[turn], quote_turn_id=turn),
                    situation=f"{label} trait",
                ),
                now=at,
            )
    seed_evidence(
        store._db,
        reference,
        user=store.scope.user_id,
        turn="replacement",
        at=2,
        date="2026-02-02",
    )
    sessions = get_sqlite_session_store()
    question, answer = await sessions.get_messages("chat")
    assert question["metadata"]["turn_id"] == "ref-turn-0"
    await sessions.begin_turn("chat", "tm_mastery", turn_id="replacement")
    if state in {"pending", "answered", "deleted"}:
        change = voided_event(
            sessions.deletions.scope,
            "chat",
            turn_ids=("ref-turn-0",),
            message_ids=(str(answer["id"]),),
            replacement_turn_id="replacement",
        )
        sessions.apply_turn_void(
            change,
            TranscriptMutation(
                "replace_answer", str(answer["id"]), (str(answer["id"]),), str(question["id"])
            ),
        )
        # The owner mutation is committed, but academic outbox delivery has not happened.
        assert (await sessions.get_turn("ref-turn-0"))["status"] == "completed"
        with store._db.connect(read_only=True) as conn:
            assert not TeachingRepository(conn).point_revoked(
                store.scope.user_id, "", "chat", "ref-turn-0", str(answer["id"])
            )
        if state == "deleted":
            with sessions._connect() as conn:
                conn.execute("DELETE FROM turns WHERE id='replacement'")
    elif state.endswith("_receipt"):
        with store._db.transaction() as conn:
            TeachingRepository(conn).revoke_points(
                user_id=store.scope.user_id,
                workspace_id="",
                session_id="chat",
                turn_ids=["ref-turn-0"] if state == "turn_receipt" else [],
                message_ids=(
                    [str(answer["id"] if state == "answer_receipt" else question["id"])]
                    if state != "turn_receipt"
                    else []
                ),
                now=10,
            )
    if state in {"answered", "parked", "failed", "cancelled"}:
        await sessions.add_message(
            "chat",
            "assistant",
            "Replacement answer",
            metadata={"turn_id": "replacement"},
            parent_message_id=question["id"],
        )
        assert await sessions.transition_turn(
            "replacement", state if state in {"failed", "cancelled"} else "completed"
        )
    messages = await sessions.get_messages("chat")
    assert any(
        row["role"] == "user" and row["metadata"]["turn_id"] == "ref-turn-0" for row in messages
    )
    assert any(row["id"] == answer["id"] for row in messages) == (
        state not in {"pending", "answered", "deleted"}
    )

    built = await build(service, snapshot)
    new_is_live = state in {"answered", "parked"}
    assert [row["text"] for row in built.summary["self_reports"]] == (
        ["Surviving claim", "New claim"] if new_is_live else ["Surviving claim"]
    )
    assert {row["situation"] for row in built.summary["traits"]} == (
        {"Surviving trait", "New trait"} if new_is_live else {"Surviving trait"}
    )
    assert [row["text"] for row in built.summary["mastery"][0]["unresolved_misconceptions"]] == (
        ["Surviving mistake", "New mistake"] if new_is_live else ["Surviving mistake"]
    )
    related = [row for row in built.summary["mastery"] if row["scope"] == "related"]
    assert len(related) == int(new_is_live)
    if new_is_live:
        assert related[0]["conditions"][0]["evidence_count"] == 1
        assert related[0]["conditions"][0]["last_date"] == "2026-02-02"
    assert len([row for row in built.entries if row.condition_id]) == int(new_is_live)
    assert len([row for row in built.entries if row.kind == "trait"]) == 1 + int(new_is_live)


@pytest.mark.asyncio
async def test_one_revoked_support_turn_does_not_keep_multiturn_trait_evidence(learning):
    store, service = learning
    trait = add_trait(store, situation="Multiturn trait")
    add_trait(store, situation="Independent trait", n=2)
    with store._db.transaction() as conn:
        TeachingRepository(conn).revoke_points(
            user_id=store.scope.user_id,
            workspace_id="",
            session_id="support-1",
            turn_ids=["support-1-b"],
            now=10,
        )
    built = await build(service, None)
    assert [row["situation"] for row in built.summary["traits"]] == ["Independent trait"]
    assert trait["id"] not in {row.trait_id for row in built.entries}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase",
    ["initial", "get_session_summaries", "get_messages_for_context", "get_messages", "get_turn"],
)
async def test_missing_source_library_omits_summary_without_recreating_it(
    learning,
    monkeypatch,
    phase,
):
    store, service = learning
    snapshot, _, _ = seed_related(store, service)
    sessions = get_sqlite_session_store()
    path = sessions.db_path
    saved = path.with_suffix(".temporarily-offline")
    moved = False

    def take_offline():
        nonlocal moved
        path.rename(saved)
        moved = True

    if phase != "initial":
        original = getattr(SQLiteSessionReader, phase)

        def read(reader, *args, **kwargs):
            if reader._source_verification and not moved:
                take_offline()
            return original(reader, *args, **kwargs)

        monkeypatch.setattr(SQLiteSessionReader, phase, read)
    with TmServiceStub() as stub:
        _configure_env(
            monkeypatch,
            stub,
            TM_RETRIEVAL_SECRET="synthetic-secret-for-summary",
            TM_RETRIEVAL_TOKEN="synthetic-reverse-token",
        )
        payload = build_turn_request(_context(), [])
        metadata = payload["metadata"]["deeptutor"]
        metadata["mastery_snapshot"] = snapshot
        metadata["learner_record"] = {"stale": "must not survive"}
        try:
            if phase == "initial":
                take_offline()
            await TmMasteryCapability._attach_learner_record(payload)
            assert moved
            assert "learner_record" not in metadata
            assert not path.exists()
            with store._db.connect(read_only=True) as conn:
                assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 0
        finally:
            if moved:
                saved.rename(path)
        await TmMasteryCapability._attach_learner_record(payload)
        assert any(row["scope"] == "related" for row in metadata["learner_record"]["mastery"])
