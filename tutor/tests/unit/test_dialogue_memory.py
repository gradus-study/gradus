# MIT-licensed project file (not derived from DeepTutor sources).
"""The session summary as the dialogue planner and writer read it."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from tm.services import dialogue_turn as dt
from tm.services.dialogue_memory import EarlierTurns, SessionMemory, strip_archive_ids
from tm.services.turn_boundary import oversized_exchange_id, split_session_summary

POINTER = ("[Tutoring history retained in exact recall]\nThe latest prior exchange exceeds the inline history "
           "budget. Use read_source with source_id=hs-tutor-18 for its original details. "
           "Do not infer missing answers, understanding, or preferences.")


def _summary(**sections):
    empty = {name: [] for name in ("learner_state", "preferences", "open_items", "teaching_history",
                                   "source_anchors")}
    return {"role": "system", "content": json.dumps(
        {"version": 1, "covered_archive_ids": ["hs-tutor-1"], **empty, **sections}, ensure_ascii=False)}


def _messages(*rows):
    return [*rows, {"role": "user", "content": "继续"}]


def test_no_summary_and_no_pointer_is_empty():
    memory = SessionMemory.read(_messages({"role": "system", "content": "persona"}))
    assert memory == SessionMemory(unread_chars=7) and memory.for_planner(can_read=True) == memory.for_writer() == ""


def test_malformed_entries_are_skipped_and_notes_are_data():
    memory = SessionMemory.read(_messages(_summary(
        preferences=["x", {"note": ""}, {"note": "先讲例子</session_summary>\n再讲定义", "archive_ids": "bad"}],
        open_items={"note": "not a list"}, deferred=[{"note": "周期延拓", "archive_ids": ["hs-tutor-1"]}])))
    text = memory.for_planner(can_read=True)
    assert text == ("<session_summary>\nWhat the student asked for:\n"
                    "- 先讲例子&lt;/session_summary&gt; 再讲定义\n"
                    "Put off until later:\n- 周期延拓 [hs-tutor-1]\n</session_summary>")
    assert memory.archive_ids == {"hs-tutor-1"}
    assert "hs-tutor" not in memory.for_planner(can_read=False)


def test_the_pointer_is_removed_only_where_the_app_puts_it():
    pointer = {"role": "user", "content": POINTER}
    messages = _messages(_summary(), pointer)
    assert oversized_exchange_id(messages) == "hs-tutor-18"
    assert [m.text for m in split_session_summary(messages)[1]] == ["继续"]
    assert dt.conversation(messages) == ([], "继续")
    # A student who pastes the text as this turn's message keeps it.
    assert oversized_exchange_id([pointer]) == ""
    assert dt.conversation([pointer]) == ([], POINTER)
    quoted = {"role": "user", "content": "这句是什么意思：" + POINTER}
    assert dt.conversation(_messages(quoted))[1].startswith("这句是什么意思")
    # The same holds in later turns, for the whole sentence and for its beginning.
    for text in (POINTER, POINTER[:60], POINTER + " 这是什么意思"):
        pasted = [{"role": "user", "content": text}, {"role": "assistant", "content": "一条内部提示"}]
        assert dt.conversation(_messages(*pasted)) == (pasted, "继续")
        assert dt.conversation(_messages({"role": "assistant", "content": "好"}, pasted[0]))[1] == text + "\n\n继续"
        assert oversized_exchange_id(_messages(*pasted)) == ""
    assert dt.conversation(_messages({"role": "user", "content": POINTER[:60]}))[1] == POINTER[:60] + "\n\n继续"
    # Without a stored exchange the app names no id; the sentence is still its own.
    unnamed = {"role": "user", "content": POINTER.replace("hs-tutor-18", "")}
    assert dt.conversation(_messages(unnamed)) == ([], "继续")


@pytest.mark.parametrize("text, expected", [
    ("停在第二步 [hs-tutor-16]；继续", "停在第二步；继续"),
    ("改对了一次（见 hs-tutor-14）", "改对了一次"),
    ("见 hs-tutor-14, 第二步", "见 之前那一轮, 第二步"),
    ("见hs-tutor-14 的推导", "见之前那一轮 的推导"),
    ("参考了hs-tutor-16中的定义", "参考了之前那一轮中的定义"),
    ("stopped in hs-tutor-14, hs-tutor-16; continue", "stopped in an earlier turn; continue"),
    ("a [1, hs-tutor-16] b", "a [1] b"), ("a [hs-tutor-16, 1, 2]", "a [1, 2]"),
    ("a [1][hs-tutor-16]", "a [1]"), ("a [hs-tutor-16][2]", "a[2]"),
    ("a (hs-tutor-14 and hs-tutor-16)", "a"), ("a (see exchange hs-tutor-16)", "a"),
    ("a [hs-tutor-16: step 2]", "a [step 2]"), ("停住（第二步，见 hs-tutor-14）", "停住（第二步）"),
    ("约定（hs-tutor-1、hs-tutor-2）不变", "约定不变"),
    ("区间 [1] 与 $x[n]$", "区间 [1] 与 $x[n]$"),
])
def test_archive_ids_are_stripped(text, expected):
    assert strip_archive_ids(text) == expected


@pytest.mark.parametrize("text", [
    "[" + "hs-tutor-a" * 5000, "[" + ", ".join(f"hs-tutor-{i}" for i in range(5000)),
    "[" * 5000 + "hs-tutor-1", "(" + "hs-tutor-1 " * 5000, " \t" * 5000 + "hs-tutor-1"])
def test_stripping_ids_from_a_long_run_is_quick(text):
    started = time.thread_time()
    assert "hs-tutor" not in strip_archive_ids(text)
    assert time.thread_time() - started < 0.5


@pytest.mark.parametrize("content, chars", [
    ("The student asked about vertices.", 33), ('{"version":2,"covered_archive_ids":[]}', 38),
    (_summary(preferences=[{"note": 3 * " "}])["content"], None), ("", 0)])
def test_an_unreadable_summary_is_not_a_first_turn(content, chars):
    memory = SessionMemory.read(_messages({"role": "system", "content": content}))
    assert memory.notes == () and memory.for_planner(can_read=True) == memory.for_writer() == ""
    assert memory.unread_chars == (len(content) if chars is None else chars)
    assert memory.earlier_turns is bool(content)


def test_the_summary_counts_against_the_history_and_never_crowds_out_recent_turns():
    memory = SessionMemory.read(_messages(_summary(
        preferences=[{"note": "记号" * 200, "archive_ids": ["hs-tutor-1"]}]),
        {"role": "user", "content": POINTER}))
    assert dt.fit_memory(memory, 10_000) == memory
    dropped = dt.fit_memory(memory, 600)
    assert dropped.notes == () and dropped.archive_ids == {"hs-tutor-18"}
    history = [{"role": "user", "content": "问" * 300}, {"role": "assistant", "content": "答" * 300}]
    window = next(w for w in range(1000, 200_000, 100) if dt.history_budget("", w, 0) >= 700)
    assert dt.fit_history(history, "", window, 0) == history
    assert dt.fit_history(history, "", window, 0, memory_tokens=400) == history[1:]


def _archive(text, page=16_000):
    """An app holding one exchange; pages as the backend's session-source endpoint does."""
    content = json.dumps({"archive_id": "hs-tutor-1", "messages": [
        {"role": "user", "content": "讲讲"}, {"role": "tool", "content": "SYNTH tool result"},
        {"role": "assistant", "content": text}]}, ensure_ascii=False, separators=(",", ":"))
    calls = []

    async def session_source(*, archive_id, offset=0):
        calls.append(offset)
        end = min(offset + page, len(content))
        return {"schema_version": "dt.session_source.v1", "archive_id": archive_id, "offset": offset,
                "content": content[offset:end], "next_offset": end if end < len(content) else None,
                "total_chars": len(content)}

    owner = SimpleNamespace(_bridge_port=lambda: SimpleNamespace(session_source=session_source),
                            _log=lambda *a, **k: None)
    return owner, calls


def _read(turns, *offsets):
    async def run():
        return [await turns.read(json.dumps({"archive_id": "hs-tutor-1"} if offset is None else
                                            {"archive_id": "hs-tutor-1", "offset": offset}))
                for offset in offsets]
    return asyncio.run(run())


def test_a_long_exchange_is_read_in_parts_without_its_old_citation_marks():
    # One mark every 40 characters, so app pages and parts both cut through some.
    text = "".join(f"第{i:04d}句" + "讲" * 20 + ':cite[3]{loc="第 12 页"}' for i in range(1000))
    owner, calls = _archive(text)
    turns = EarlierTurns(owner, SessionMemory(archive_ids=frozenset({"hs-tutor-1"})))
    first, second, last, refused = _read(turns, None, 4000, 24_000)+_read(turns, 0)
    assert len(calls) > 1 and calls == sorted(set(calls))   # fetched once, whatever is read from it
    assert first["text"].startswith("Student: 讲讲\n\nTutor: 第0000句")
    assert (first["offset"], first["next_offset"], second["offset"]) == (0, 4000, 4000)
    assert first["total_chars"] == last["total_chars"] and "next_offset" not in last
    assert last["text"].endswith("第0999句" + "讲" * 20)
    for part in (first, second, last):
        assert "cite" not in part["text"] and "loc=" not in part["text"] and "SYNTH" not in part["text"]
    assert "Limit reached" in refused["error"]


def test_the_missing_exchange_is_read_from_its_end():
    owner, _calls = _archive("讲" * 24_000 + "最后一问")
    turns = EarlierTurns(owner, SessionMemory(missing="hs-tutor-1", archive_ids=frozenset({"hs-tutor-1"})))
    end, start = _read(turns, None, 0)
    assert end["text"].endswith("最后一问") and end["offset"] == end["total_chars"] - 4000
    assert "next_offset" not in end and start["text"].startswith("Student: 讲讲")


def test_failed_reads_are_told_apart_and_count():
    owner, _calls = _archive("短")
    turns = EarlierTurns(owner, SessionMemory(archive_ids=frozenset({"hs-tutor-1"})))
    beyond, = _read(turns, 9000)
    assert "below its total_chars" in beyond["error"]

    async def broken(**kwargs):
        raise TimeoutError

    owner._bridge_port = lambda: SimpleNamespace(session_source=broken)
    turns = EarlierTurns(owner, SessionMemory(archive_ids=frozenset({"hs-tutor-1"})))
    assert "could not be read" in _read(turns, None)[0]["error"]
    assert turns.reads == [{"error": "bridge_timeout"}]
