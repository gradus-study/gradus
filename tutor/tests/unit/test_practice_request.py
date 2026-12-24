"""practice_request planning, snapshot view and service relay."""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
for _path in (ROOT, PLUGIN):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import snapshot_v3 as V3
from tm.services.practice import MasterySnapshotView, PracticeCardPlanner

from service.tm_service.host import ServiceHost
from service.tm_service.practice import PracticeEventRelay, PracticeRelayError

SNAPSHOT = V3.snapshot(
    V3.current("kp-b", "二次函数的定义", state="in_progress", level=0.25),
    [V3.prerequisite("kp-a", "一次函数的斜率", level=0.9)],
    review_due=[{"knowledge_point_id": "kp-a", "due_at": 1.0, "priority": 1, "reason": ""}],
    last_attempt={"knowledge_point_id": "kp-b", "result": "incorrect"},
)
ANSWER_KEYS = ("expected_answer", "answer", "explanation", "correct_label", "correct_body")


class _Owner:
    def __init__(self, *, enabled: bool = True, focus_point=None) -> None:
        self._host = ServiceHost.__new__(ServiceHost)
        self.valves = SimpleNamespace(enable_practice_cards=enabled)
        self.logs = []
        # Practice attaches to the turn's JEV-chosen focus point (stubbed here; the real
        # closed-set decider is gated in tests/unit/test_turn_focus.py). No name matching, no fallback.
        self._turn_focus = SimpleNamespace(point=lambda: focus_point)

    def _log(self, level, code, **kv):
        self.logs.append((level, code, kv))


def _metadata(snapshot=SNAPSHOT):
    return {"deeptutor": {"mastery_snapshot": snapshot}}


def _point_by_id(snapshot, kp_id):
    return MasterySnapshotView(snapshot).point_by_id(kp_id)


#: The focus the JEV decider picked for the standard synthetic turn (kp-b).
_FOCUS_B = _point_by_id(SNAPSHOT, "kp-b")


class SnapshotViewTests(unittest.TestCase):
    def test_unavailable_snapshot_is_inactive(self):
        view = MasterySnapshotView.from_metadata(_metadata({"status": "unavailable"}))
        self.assertFalse(view.active)
        self.assertFalse(MasterySnapshotView.from_metadata({}).active)

    def test_the_view_no_longer_matches_names_or_falls_back(self):
        # There is no substring matcher and no lowest-mastery fallback: the view only
        # resolves a point by its real id; naming the focus is the JEV decider's job.
        view = MasterySnapshotView(SNAPSHOT)
        self.assertFalse(hasattr(view, "focus_point"))
        self.assertFalse(hasattr(view, "matched_point"))
        self.assertEqual(view.point_by_id("kp-b")["id"], "kp-b")
        self.assertIsNone(view.point_by_id("不存在的名字"))


class PracticeCardPlannerTests(unittest.TestCase):
    def test_service_recall_check_becomes_one_answer_free_request(self):
        owner = _Owner(focus_point=_FOCUS_B)
        planner = PracticeCardPlanner(owner)
        planner.begin_turn(_metadata())
        contract = {"topic": "二次函数"}
        request = planner.plan("practice", contract)
        self.assertIsNotNone(request)
        self.assertEqual(request["question_type"], "choice")
        self.assertEqual(request["knowledge_point_id"], "kp-b")
        self.assertEqual(request["source_policy"], {"allow_exam_questions": False})
        self.assertFalse(request["practice_only"])
        self.assertEqual(request["difficulty"], "easy")
        for key in ANSWER_KEYS:
            self.assertNotIn(key, request)
        self.assertIn("单项选择题", request["requirements"])
        self.assertTrue(contract["practice_card"])
        self.assertIn("不要写练习题", contract["practice_card_note"])

        sent = []

        async def emitter(event):
            sent.append(event)

        self.assertTrue(asyncio.run(planner.emit(emitter)))
        self.assertFalse(asyncio.run(planner.emit(emitter)))
        self.assertEqual([e["type"] for e in sent], ["practice_request"])

    def test_exercise_recommend_requests_a_choice_card(self):
        planner = PracticeCardPlanner(_Owner(focus_point=_FOCUS_B))
        planner.begin_turn(_metadata())
        self.assertEqual(planner.plan("practice", {"topic": "二次函数"})["question_type"], "choice")

    def test_practice_follows_the_jev_focus_not_the_topic_name(self):
        # The topic text name-matches kp-b, but JEV chose kp-a; the card attaches to kp-a.
        planner = PracticeCardPlanner(_Owner(focus_point=_point_by_id(SNAPSHOT, "kp-a")))
        planner.begin_turn(_metadata())
        request = planner.plan("practice", {"topic": "二次函数的定义"})
        self.assertEqual(request["knowledge_point_id"], "kp-a")

    def test_no_focus_means_no_practice_request(self):
        # Off-syllabus or an unavailable judgment leaves no focus point: no card is served.
        planner = PracticeCardPlanner(_Owner(focus_point=None))
        planner.begin_turn(_metadata())
        self.assertIsNone(planner.plan("practice", {"topic": "二次函数"}))


    def test_other_actions_do_not_trigger(self):
        planner = PracticeCardPlanner(_Owner(focus_point=_FOCUS_B))
        planner.begin_turn(_metadata())
        self.assertIsNone(planner.plan("none", {"topic": "二次函数"}))
    def test_inline_questions_are_forbidden_with_any_valve_but_only_for_practice_actions(self):
        for enabled in (True, False):
            planner = PracticeCardPlanner(_Owner(enabled=enabled, focus_point=_FOCUS_B))
            planner.begin_turn(_metadata())
            for action in ("practice", "practice"):
                contract = {"topic": "二次函数"}
                planner.plan(action, contract)
                self.assertEqual(contract["practice_card_note"], PracticeCardPlanner.WRITER_NOTE)
            other = {"topic": "二次函数"}
            planner.plan("none", other)
            self.assertNotIn("practice_card_note", other)
        self.assertNotIn("下方题卡完成", PracticeCardPlanner.WRITER_NOTE)

    def test_valve_off_disables_cards(self):
        planner = PracticeCardPlanner(_Owner(enabled=False, focus_point=_FOCUS_B))
        planner.begin_turn(_metadata())
        self.assertIsNone(planner.plan("practice", {"topic": "二次函数"}))

    def test_proof_points_are_practice_only(self):
        snapshot = V3.snapshot(V3.current("kp-e", "Improved Euler method"),
                               [V3.prerequisite("kp-p", "证明拉格朗日中值定理"),
                                V3.prerequisite("kp-q", "Prove the mean value theorem")])
        # The focus point is the JEV choice; practice_only follows that point's own name.
        flags = {}
        for kp_id in ("kp-p", "kp-q", "kp-e"):
            point = _point_by_id(snapshot, kp_id)
            planner = PracticeCardPlanner(_Owner(focus_point=point))
            planner.begin_turn(_metadata(snapshot))
            flags[point["name"]] = planner.plan("practice", {"topic": "x"})["practice_only"]
        self.assertEqual(flags, {
            "证明拉格朗日中值定理": True,
            "Prove the mean value theorem": True,
            "Improved Euler method": False,
        })

    def test_without_ready_snapshot_writer_still_may_not_invent_questions(self):
        planner = PracticeCardPlanner(_Owner())
        planner.begin_turn(_metadata({"status": "unavailable"}))
        contract = {"topic": "二次函数"}
        self.assertIsNone(planner.plan("practice", contract))
        self.assertIn("不要写练习题", contract["practice_card_note"])
        planner.begin_turn({})
        self.assertIsNone(planner.plan("practice", contract))

    def test_open_question_blocks_a_new_practice_request(self):
        snapshot = dict(SNAPSHOT, open_question={"question_id": "q", "knowledge_point_id": "kp-b",
                                                 "question_type": "short"})
        planner = PracticeCardPlanner(_Owner(focus_point=_FOCUS_B))
        planner.begin_turn(_metadata(snapshot))
        self.assertIsNone(planner.plan("practice", {"topic": "二次函数"}))

    def test_point_without_id_does_not_trigger(self):
        planner = PracticeCardPlanner(_Owner(focus_point={"name": "二次函数的定义"}))
        planner.begin_turn(_metadata())
        self.assertIsNone(planner.plan("practice", {"topic": "二次函数"}))


class PracticeEventRelayTests(unittest.TestCase):
    def test_relays_one_request_and_ignores_other_events(self):
        relay = PracticeEventRelay()
        self.assertIsNone(relay.map({"type": "status", "data": {}}))
        event = relay.map({"type": "practice_request", "data": {"knowledge_point": "x"}})
        self.assertEqual(event.type, "practice_request")
        with self.assertRaises(PracticeRelayError):
            relay.map({"type": "practice_request", "data": {"knowledge_point": "y"}})

    def test_answer_keys_never_leave_the_service(self):
        for key in ANSWER_KEYS:
            with self.assertRaises(PracticeRelayError):
                PracticeEventRelay().map({"type": "practice_request", "data": {key: "A"}})
        with self.assertRaises(PracticeRelayError):
            PracticeEventRelay().map(
                {"type": "practice_request", "data": {"source_refs": [{"Answer": "A"}]}}
            )


if __name__ == "__main__":
    unittest.main()
