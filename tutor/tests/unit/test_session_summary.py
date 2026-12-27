"""How the app's session summary is told apart from the conversation it opens."""

from __future__ import annotations

import json

import pytest

from tm.services.turn_boundary import split_session_summary

SUMMARY = json.dumps({"version": 1, "covered_archive_ids": ["hs-tutor-1"], "learner_state": [
    {"note": "学完行列式", "archive_ids": ["hs-tutor-1"]}], "preferences": [], "open_items": [],
    "teaching_history": [], "source_anchors": []}, ensure_ascii=False)


def test_leading_system_row_is_read_as_the_session_summary_and_not_dropped():
    messages = [
        {"role": "system", "content": SUMMARY},
        {"role": "user", "content": "什么是行列式"},
        {"role": "assistant", "content": "行列式是……"},
        {"role": "user", "content": "那里为什么要换行"},
    ]
    summary, rest = split_session_summary(messages)
    assert summary == SUMMARY
    assert [m.role for m in rest] == ["user", "assistant", "user"]


@pytest.mark.parametrize("messages", [
    [{"role": "user", "content": "你好"}],
    [{"role": "user", "content": "你好"}, {"role": "system", "content": SUMMARY}],   # after the conversation began
    [{"role": "system", "content": "你是一位老师。"}, {"role": "user", "content": "你好"}],   # a persona row
])
def test_no_leading_system_row_means_no_summary(messages):
    summary, rest = split_session_summary(messages)
    assert summary == "" and len(rest) == len(messages)


def test_list_content_summary_is_read_as_text():
    summary, _ = split_session_summary([{"role": "system", "content": [{"type": "text", "text": SUMMARY}]},
                                        {"role": "user", "content": "x"}])
    assert summary == SUMMARY


def test_persona_row_before_the_summary_does_not_hide_it_and_stays_out_of_the_summary():
    summary, rest = split_session_summary([
        {"role": "system", "content": "你是一位老师。"}, {"role": "system", "content": SUMMARY},
        {"role": "user", "content": "继续"}])
    assert summary == SUMMARY
    assert [(m.role, m.text) for m in rest] == [("system", "你是一位老师。"), ("user", "继续")]


def test_summary_only_and_none_content_rows_do_not_crash():
    assert split_session_summary([{"role": "system", "content": SUMMARY}]) == (SUMMARY, ())
    summary, rest = split_session_summary([{"role": "system", "content": None}, {"role": "user", "content": "x"}])
    assert summary == "" and [m.role for m in rest] == ["system", "user"]
    assert split_session_summary([{"role": "system"}, {"role": "user", "content": None}])[0] == ""


def test_plain_text_or_wrong_shape_json_system_rows_are_not_summaries():
    for text in ("plain notes", '{"goal": "x"}', '{"version": 2, "covered_archive_ids": []}', "{broken"):
        assert split_session_summary([{"role": "system", "content": text}, {"role": "user", "content": "x"}])[0] == ""
