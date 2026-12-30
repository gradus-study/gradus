"""A "continue" turn resumes at the current point of snapshot v3, while an explicit topic still wins. Fakes only, no network."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "plugin")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import snapshot_v4 as V3

from tm.services.contract import ContractBuilder  # noqa: E402
from tm.services.snapshot_view import MasterySnapshotView  # noqa: E402

CURRENT = V3.current(
    "kp15",
    "知识点15",
    state="in_progress",
    level=0.45,
    objective="合成学习目标。",
    recent_turns=[V3.turn(1, learner_said="合成：问了一句。", taught="合成：讲了一句。")],
)


def _snapshot(*, current: dict | None = CURRENT) -> dict:
    if current is None:
        return V3.snapshot(None)
    return V3.snapshot(
        current,
        [V3.prerequisite("kp3", "知识点03", level=0.9)],
        V3.previous("kp14", "知识点14", last_turn=V3.turn(0, coverage="complete")),
    )


def _meta(snap: dict) -> dict:
    return {"deeptutor": {"mastery_snapshot": snap}}


def _contract(user_text: str, **over) -> dict:
    return {
        "course": "复变函数",
        "topic": None,
        "step_anchor": None,
        "user_text": user_text,
        **over,
    }


class TestResumeRequest:
    @pytest.mark.parametrize(
        "text", ["继续学习复变函数", "接着学", "继续", "我们继续吧", "下一节", "continue"]
    )
    def test_continue_phrases_name_no_topic(self, text):
        assert MasterySnapshotView.is_resume_request(text, "复变函数")

    @pytest.mark.parametrize(
        "text",
        [
            "讲讲留数定理",
            "继续学习留数定理",
            "什么是极点",
            "",
            "   ",
            "复变函数",
            "我的学习进度呢",
            "？？？",
            "我们当前的学习进度怎么样?",
        ],
    )
    def test_anything_else_is_the_learners_topic(self, text):
        assert not MasterySnapshotView.is_resume_request(text, "复变函数")


class TestResumeNode:
    def test_a_continue_turn_resolves_to_the_current_point(self):
        contract = _contract("继续学习复变函数")
        assert ContractBuilder.attach_node_mode(contract, _meta(_snapshot())) is None
        assert contract["topic"] == "知识点15"
        assert contract["topic_source"] == "snapshot_current"
        assert "node_mode" not in contract  # snapshot v3 carries no outline node mode

    def test_an_explicit_topic_wins_over_the_cursor(self):
        contract = _contract("讲讲留数定理")
        assert ContractBuilder.attach_node_mode(contract, _meta(_snapshot())) is None
        assert (
            contract["topic"] is None
            and "topic_source" not in contract
            and "node_mode" not in contract
        )
        contract = _contract("继续学习复变函数", topic="知识点03")
        assert ContractBuilder.attach_node_mode(contract, _meta(_snapshot())) is None
        assert contract["topic"] == "知识点03" and "topic_source" not in contract

    def test_a_snapshot_off_the_cursor_names_no_topic(self):
        contract = _contract("继续学习复变函数")
        assert ContractBuilder.attach_node_mode(contract, _meta(_snapshot(current=None))) is None
        assert contract["topic"] is None and "node_mode" not in contract

    def test_no_ready_snapshot_is_reported(self):
        assert (
            ContractBuilder.attach_node_mode(_contract("接着学"), _meta(V3.unavailable()))
            == "no_ready_snapshot"
        )
