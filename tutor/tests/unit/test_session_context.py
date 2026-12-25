"""Shared session inputs retain provenance and fit the existing context guard."""

import json
from pathlib import Path
from types import SimpleNamespace

from tm.services.conversation_context import attach_session_context, recent_pairs, summary_archive_ids
from tm.services.conversation_context import ContextBudget, TokenEstimate


RUNTIME = str(Path(__file__).resolve().parents[2] / "plugin" / "runtime")


class _Owner:
    def __init__(self):
        self.valves = SimpleNamespace(runtime_dir=RUNTIME)
        self.logs = []

    def _log(self, *args, **kwargs):
        self.logs.append((args, kwargs))


def messages(summary, *, question="now"):
    return [
        {"role": "system", "content": summary},
        {"role": "user", "content": "why a < b?"},
        {"role": "assistant", "content": "We reached step 2 & stopped."},
        {"role": "user", "content": question},
    ]


def summary_text(**extra):
    return json.dumps({"version": 1, "covered_archive_ids": ["hs-tutor-covered"],
                       "open_items": [{"text": "Question <3>", "archive_ids": ["hs-tutor-1"]}], **extra})


def test_the_summary_and_the_verbatim_turns_are_both_carried():
    summary = summary_text()
    contract = {"user_text": "now"}
    attach_session_context(_Owner(), contract, messages(summary), [])
    assert contract["_session_summary"] == summary
    assert recent_pairs(contract) == [("why a < b?", "We reached step 2 & stopped.")]
    assert contract["_session_archive_ids"] == {"hs-tutor-1"}


def test_a_leading_message_that_is_not_a_summary_is_not_carried():
    contract = {"user_text": "now"}
    attach_session_context(_Owner(), contract, messages("not a summary")[1:], [])
    assert not contract.get("_session_summary")


def test_recent_turns_skip_the_current_message_and_keep_the_latest_four():
    contract = {"user_text": "now"}
    history = [row for i in range(6) for row in (
        {"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"})]
    attach_session_context(_Owner(), contract, [*history, {"role": "user", "content": "now"}], [])
    assert recent_pairs(contract) == [(f"q{i}", f"a{i}") for i in range(2, 6)]


def test_summary_without_recent_turns_is_still_carried():
    summary = summary_text()
    contract = {"user_text": "now"}
    attach_session_context(_Owner(), contract, [
        {"role": "system", "content": summary}, {"role": "user", "content": "now"}], [])
    assert contract["_session_summary"] == summary
    assert not contract["_recent_turns"]


def test_large_json_summary_is_dropped_whole_after_the_cheaper_cuts_and_closes_read_source():
    contract = {"user_text": "now"}
    summary = summary_text(teaching_history=[{"text": "摘要" * 200_000, "archive_ids": ["hs-tutor-old"]}])
    owner = _Owner()
    kept = attach_session_context(owner, contract, messages(summary), ["s1", "s2"])
    assert "_session_summary" not in contract
    assert contract["_recent_turns"] and contract["_recent_turns"][0]["student"] == "why a < b?"
    assert owner.logs[-1][1]["reduced"].split(",")[-1] == "drop_summary"
    assert "drop_source" in owner.logs[-1][1]["reduced"] and kept == ["s1"]
    # No summary in the prompt means no visible archive id, so read_source is not offered.
    assert contract["_session_archive_ids"] == frozenset()
    assert "摘要" not in str(owner.logs)


def test_small_summary_counts_toward_the_guard_and_uses_the_smaller_writer_window(monkeypatch):
    from tm.services import conversation_context
    # Room for the fixed prompts and the turns, not for the summary as well.
    window = int((ContextBudget.PROMPT_RESERVE_TOKENS + 600) / ContextBudget.SHARE)
    monkeypatch.setattr(conversation_context, "context_window", lambda *a: window)
    summary = summary_text(teaching_history=[{"text": "x" * 10_000}])
    contract = {"user_text": "now"}
    attach_session_context(_Owner(), contract, messages(summary), [])
    assert TokenEstimate.of(summary) + ContextBudget.PROMPT_RESERVE_TOKENS > window * ContextBudget.SHARE
    assert "_session_summary" not in contract
    assert contract["_recent_turns"]


def test_only_archive_ids_arrays_authorize_reads():
    assert summary_archive_ids("not json") == set()
    assert summary_archive_ids(json.dumps({
        "covered_archive_ids": ["covered"], "text": "hs-tutor-free",
        "learner_state": [{"archive_ids": ["one", 2, None]}],
        "source_anchors": [{"nested": {"archive_ids": ["two"]}}],
        "open_items": [{"archive_ids": "three"}],
    })) == {"one", "two"}
