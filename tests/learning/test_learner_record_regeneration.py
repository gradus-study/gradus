"""Real regeneration revokes trait sources and pointers held by another live turn."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.access.account import account_context
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef
from deeptutor.services.session.events import SessionScope, TurnVoided
from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes
from tests.acceptance.course_identity.harness import build_env
from tests.acceptance.learning_data.harness import bound_turn
from tests.learning.test_trait_store import draft, observation


@pytest_asyncio.fixture(params=[True, False], ids=["enabled", "disabled"])
async def regenerated(request, explicit_account, make_user, monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    env = build_env(monkeypatch, tmp_path)
    source = await bound_turn(
        env, text="Synthetic original question", course="Synthetic counting course"
    )
    sessions = env.turns.store
    store = LearningStore()
    learning = LearningService(store)
    traits = TraitStore(store._db, scope=store.scope)
    await sessions.create_session(session_id="kept-source")
    await sessions.begin_turn("kept-source", "chat", turn_id="kept-turn")
    await sessions.add_message(
        "kept-source", "user", "Synthetic surviving question", metadata={"turn_id": "kept-turn"}
    )
    answer = await sessions.add_message(
        "kept-source",
        "assistant",
        "Synthetic surviving reply",
        metadata={"turn_id": "kept-turn"},
    )
    await sessions.link_turn_message("kept-turn", answer)
    assert await sessions.transition_turn("kept-turn", "completed")
    old_evidence = observation(
        source["session_id"],
        turn_ids=[source["turn_id"]],
        quote_turn_id=source["turn_id"],
        learner_quote="Synthetic original question",
    )
    kept_evidence = observation(
        "kept-source",
        "support_worked",
        turn_ids=["kept-turn"],
        quote_turn_id="kept-turn",
        learner_quote="Synthetic surviving question",
    )
    removed = traits.create(draft(old_evidence), now=20)
    mixed = traits.create(draft(old_evidence, kept_evidence), now=21)
    untouched = traits.create(draft(kept_evidence), now=22)
    assert mixed["confidence"] == "confirmed"
    foreign_user = make_user("synthetic-other-student", role="admin")
    with monkeypatch.context() as foreign_patch, account_context(foreign_user.id):
        foreign_env = build_env(foreign_patch, tmp_path)
        foreign_source = await bound_turn(
            foreign_env,
            text="Synthetic other student's question",
            course="Synthetic other student's course",
        )
        foreign = TraitStore(store._db, scope=SessionScope(foreign_user.id, ""))
        foreign_evidence = observation(
            foreign_source["session_id"],
            turn_ids=[foreign_source["turn_id"]],
            quote_turn_id=foreign_source["turn_id"],
            learner_quote="Synthetic other student's question",
        )
        foreign_trait = foreign.create(draft(foreign_evidence), now=23)
        assert foreign_env.turn_record(foreign_source["turn_id"])["status"] == "active"
    assert foreign_source["session_id"] != source["session_id"]
    assert foreign_source["turn_id"] != source["turn_id"]
    assert traits.read(foreign_trait["id"]) is None
    assert foreign.read(removed["id"]) is None
    reader_session, reader_turn = "reader-session", "reader-turn"
    await sessions.create_session(session_id=reader_session)
    await sessions.begin_turn(reader_session, "chat", turn_id=reader_turn)
    await sessions.add_message(
        reader_session,
        "user",
        "Read synthetic learner records",
        metadata={"turn_id": reader_turn},
    )
    assert await sessions.transition_turn(reader_turn, "running")
    pointers = [
        TurnRecordRef(ref=f"t{index}", kind="trait", trait_id=trait["id"])
        for index, trait in enumerate((removed, mixed, untouched), 1)
    ]
    assert learning.register_turn_record_refs(
        user_id=store.scope.user_id,
        session_id=reader_session,
        turn_id=reader_turn,
        entries=pointers,
        now=30,
        expires_at=100,
    )

    def resolve(ref):
        return learning.resolve_record_detail_ref(reader_session, reader_turn, ref, now=31)[0]

    assert [resolve(pointer.ref) for pointer in pointers] == pointers
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", str(request.param).lower())
    try:
        _, replacement = await env.turns.runtime.regenerate_last_turn(source["session_id"])
        await env.turns.drain(replacement["id"])
        old_record = env.turn_record(source["turn_id"])
        assert old_record["status"] == "superseded"
        assert old_record["superseded_by_turn_id"] == replacement["id"]
        assert (await sessions.get_turn(source["turn_id"]))["status"] == "completed"
        assert (
            env.turns.contexts[replacement["id"]].metadata["superseded_turn_id"]
            == source["turn_id"]
        )
        lifecycle = compose_turn_changes(sessions)
        assert sessions.turn_voids.pending(immediate=True) == ()
        with sessions._connect() as conn:
            payloads = conn.execute(
                "SELECT payload FROM session_turn_void_outbox WHERE session_id=?",
                (source["session_id"],),
            ).fetchall()
        assert len(payloads) == 1
        payload = json.loads(payloads[0][0])
        event = TurnVoided(
            **{
                **payload,
                "turn_ids": tuple(payload["turn_ids"]),
                "message_ids": tuple(payload["message_ids"]),
            }
        )
        assert event.replacement_turn_id == replacement["id"]
        assert source["turn_id"] in event.turn_ids
        before_replay = traits.list_traits(), [resolve(pointer.ref) for pointer in pointers]
        for _ in range(2):
            lifecycle.hooks.void_turn(event)
            assert (traits.list_traits(), [resolve(pointer.ref) for pointer in pointers]) == (
                before_replay
            )
        assert traits.read(untouched["id"]) == untouched
        assert resolve("t3") == pointers[2]
        assert foreign.read(foreign_trait["id"]) == foreign_trait
        assert (await sessions.get_active_turn(reader_session))["id"] == reader_turn
        assert (await sessions.get_turn(replacement["id"]))["status"] == "completed"
        yield SimpleNamespace(
            traits=traits, removed=removed, mixed=mixed, resolve=resolve, pointers=pointers
        )
    finally:
        await sessions.transition_turn(reader_turn, "cancelled")


def test_regeneration_removes_trait_after_its_last_source_disappears(regenerated):
    assert regenerated.traits.read(regenerated.removed["id"]) is None


def test_regeneration_revokes_t1_held_by_another_active_turn(regenerated):
    assert regenerated.resolve("t1") is None


def test_regeneration_keeps_mixed_trait_and_pointer_but_not_abandoned_evidence(regenerated):
    trait = regenerated.traits.read(regenerated.mixed["id"])
    assert trait is not None
    assert [row["session_id"] for row in trait["evidence"]] == ["kept-source"]
    assert trait["evidence"][0]["turn_ids"] == ["kept-turn"]
    assert trait["confidence"] == "weak"
    assert regenerated.resolve("t2") == regenerated.pointers[1]
