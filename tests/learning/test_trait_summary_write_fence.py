"""Fence context-only sources revoked after model rechecks but before trait writes."""

import pytest

from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.trait_store import TraitEvidenceInput, TraitStore, TraitSummaryBatch
from deeptutor.learning.trait_summary import TraitSummarizer
from tests.learning.test_trait_summary_turns import (
    stored_traits,
    summary_answer,
    summary_evidence,
    summary_trait,
    ten_turn_summary,
)
from tests.learning.test_trait_summary_turns import summary_model as summary_model
from tests.learning.test_trait_summary_turns import summary_turns as summary_turns


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "store_method"),
    [
        ("new_traits", "create"),
        ("supporting_evidence", "add_support"),
        ("counterexamples", "submit_counterexample"),
        ("confirmed_alternatives", "confirm_alternative"),
    ],
    ids=["create", "support", "counterexample", "alternative"],
)
async def test_context_only_revocation_before_write_rejects_every_action(
    summary_model, monkeypatch, action, store_method
):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    before = stored_traits(world)
    assert len(before) == 1
    context_session = "context-only-session"
    context_turn = world.send(context_session)
    batch_session = "batch-session"
    batch_turn = world.send(batch_session)
    batch = TraitSummaryBatch(
        batch_session, tuple(row for row in world.rows() if row["session_id"] == batch_session)
    )
    assert [(row["turn_id"], row["status"]) for row in batch.turns] == [(batch_turn, "pending")]
    evidence = summary_evidence(batch_session, batch_turn, role="support_worked")
    item = {"trait_id": before[0]["id"], "evidence": [evidence]}
    if action == "new_traits":
        answer = summary_answer(summary_trait(evidence))
    elif action == "confirmed_alternatives":
        answer = summary_answer(
            confirmed_alternatives=[{"trait_id": before[0]["id"], "alternative_index": 0}]
        )
    else:
        answer = summary_answer(**{action: [item]})
    world.script.append(answer)
    model_calls_before = len(world.calls)
    original = getattr(TraitStore, store_method)
    revoked = []

    def revoke_context_before_store(self, *args, **kwargs):
        # The summarizer has completed its source rechecks; the real store has
        # not opened its write transaction yet. Do not stub its source fence.
        world.store._application.delete_turns(session_id=context_session, turn_ids=[context_turn])
        with world.store._database.connect() as conn:
            repository = TeachingRepository(conn)
            assert repository.trait_source_revoked(
                world.store.scope.user_id, context_session, context_turn
            )
            assert not repository.trait_source_revoked(
                world.store.scope.user_id, batch_session, batch_turn
            )
        # Revoking an unrelated context entry must not itself change this trait.
        assert stored_traits(world) == before
        revoked.append((context_session, context_turn))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TraitStore, store_method, revoke_context_before_store)
    assert await TraitSummarizer(
        world.store._database, user_id=world.store.scope.user_id
    ).summarize(batch)
    assert revoked == [(context_session, context_turn)]
    calls = world.calls[model_calls_before:]
    assert len(calls) == 1
    messages = calls[0]["messages"]
    assert all(message["role"] != "tool" for message in messages)
    prompt = messages[1]["content"]
    entry = next(
        row
        for row in prompt.split("<entry>")[1:]
        if f"<session_id>{context_session}</session_id>" in row.split("</entry>")[0]
    ).split("</entry>")[0]
    assert f"<turn_id>{context_turn}</turn_id>" in entry
    assert stored_traits(world) == before
    assert world.traits.summary_context(record_limit=80)["removals"] == []


@pytest.mark.asyncio
async def test_student_deletion_after_model_read_blocks_alternative_with_other_support_alive(
    summary_model, monkeypatch
):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    saved = stored_traits(world)[0]
    other_turn = world.send("other-source")
    other = summary_evidence("other-source", other_turn, role="support_worked")
    world.traits.add_support(
        saved["id"],
        [
            TraitEvidenceInput.model_validate(
                {**other, "source": "conversation", "occurred_at": 111}
            )
        ],
        now=111,
    )
    batch_turn = world.send("batch")
    batch = TraitSummaryBatch(
        "batch", tuple(row for row in world.rows() if row["session_id"] == "batch")
    )
    world.script.append(
        summary_answer(confirmed_alternatives=[{"trait_id": saved["id"], "alternative_index": 0}])
    )
    original = TraitStore.confirm_alternative

    def delete_before_write(self, *args, **kwargs):
        assert self.delete_evidence_by_student(saved["evidence"][0]["id"], now=112)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TraitStore, "confirm_alternative", delete_before_write)
    assert await TraitSummarizer(
        world.store._database, user_id=world.store.scope.user_id
    ).summarize(batch)
    remaining = world.traits.read(saved["id"])
    assert remaining is not None
    assert [e["session_id"] for e in remaining["evidence"]] == ["other-source"]
    assert remaining["confidence"] == "weak"
    assert world.traits.list_removals() == []
    assert batch_turn
