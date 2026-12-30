"""The dialogue planner's turn_focus declaration, offered only with a course and made into the event."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

from plans import item
import pytest
import snapshot_v4 as V3
from test_dialogue_planner import GOOD, PROMPTS, FakeGateway, chat_call, plan, responses_call, run

from tm.services import dialogue_planner as dp
from tm.services.dialogue_focus import FIELD, CoursePoints, FocusRejected
from tm.services.snapshot_view import MasterySnapshotView

LEFT = {"zh": "请求进入下一个知识点。", "en": "Asked to move on to the next point."}


def course(state="in_progress", **current):
    snap = V3.snapshot(
        V3.current("kp-b", "偏导数", state=state, **current),
        [V3.prerequisite("kp-a", "极限", objective="会求极限")],
        V3.previous("kp-p", "连续"),
    )
    return CoursePoints.from_view(MasterySnapshotView.from_metadata(V3.metadata(snap)))


def point(label="kp_2", **changes):
    return {
        "label": label,
        "relation": "teach",
        "coverage": "partial",
        "learner_said": "问偏导数是什么。",
        "taught": "偏导数的定义。",
        **changes,
    }


def declared(*points, navigation="stay"):
    return {"points": list(points), "navigation": navigation}


def event(report, *, on=None, english=False, **options):
    payload = (on or course()).event(report, english=english, **options)
    rows = [(p["kp_id"], p["relation"], p["coverage"]) for p in payload["payload"]["points"]]
    return payload["kp_id"], rows, payload["payload"]["navigation"]


A, P, B = "kp_0", "kp_1", "kp_2"


@pytest.mark.parametrize(
    "report,expected",
    [
        (declared(point()), ("kp-b", [("kp-b", "teach", "partial")], "continue")),
        (
            declared(point(coverage="complete")),
            ("kp-b", [("kp-b", "teach", "complete")], "continue"),
        ),
        (declared(point(relation="qa")), ("kp-b", [("kp-b", "qa", "partial")], "continue")),
        (
            declared(point(A, relation="qa", coverage="complete"), point()),
            ("kp-b", [("kp-b", "teach", "partial"), ("kp-a", "qa", "complete")], "continue"),
        ),
        (declared(), (None, [], "none")),
        # Back to an earlier point: the event names it, so the cursor goes there.
        (declared(point(A), navigation="back"), ("kp-a", [("kp-a", "teach", "partial")], "return")),
        # Filling in an earlier point does not move the student back to it.
        (
            declared(point(A, coverage="complete")),
            ("kp-a", [("kp-a", "qa", "complete")], "continue"),
        ),
        (
            declared(point(A, coverage="complete"), point()),
            ("kp-b", [("kp-b", "teach", "partial"), ("kp-a", "qa", "complete")], "continue"),
        ),
        (
            declared(point(A, relation="qa"), navigation="back"),
            ("kp-a", [("kp-a", "qa", "partial")], "continue"),
        ),
        # On to the next one: academic affairs counts from the current point, so it leads the event.
        (
            declared(point(relation="qa"), navigation="next"),
            ("kp-b", [("kp-b", "teach", "partial")], "next"),
        ),
        (declared(navigation="next"), ("kp-b", [("kp-b", "teach", "partial")], "next")),
        (
            declared(point(A), navigation="next"),
            ("kp-b", [("kp-b", "teach", "partial"), ("kp-a", "qa", "partial")], "next"),
        ),
    ],
)
def test_declaration_becomes_the_event(report, expected):
    assert event(report) == expected


STARTED = ["in_progress", "explained", "explained_qa_only"]


@pytest.mark.parametrize("navigation", ["next", "skip"])
@pytest.mark.parametrize("state", ["not_started", *STARTED])
@pytest.mark.parametrize("coverage", ["partial", "complete"])
def test_a_turn_that_teaches_the_current_point_does_not_leave_it(state, navigation, coverage):
    report = declared(point(coverage=coverage), navigation=navigation)
    assert event(report, on=course(state)) == ("kp-b", [("kp-b", "teach", coverage)], "continue")


@pytest.mark.parametrize(
    "points,rows",
    [
        ([], []),
        ([point(relation="qa")], [("kp-b", "qa", "partial")]),
        ([point(A)], [("kp-a", "qa", "partial")]),
    ],
)
def test_next_does_not_pass_a_point_nobody_has_explained(points, rows):
    kp, got, navigation = event(declared(*points, navigation="next"), on=course("not_started"))
    assert (kp, got, navigation) == (
        rows[0][0] if rows else None,
        rows,
        "continue" if rows else "none",
    )


@pytest.mark.parametrize("state", STARTED)
def test_next_leaves_a_point_that_has_been_started(state):
    assert event(declared(navigation="next"), on=course(state)) == (
        "kp-b",
        [("kp-b", "teach", "partial")],
        "next",
    )


@pytest.mark.parametrize("state", ["not_started", *STARTED])
@pytest.mark.parametrize("points", [[], [point(relation="qa")]])
def test_skipping_moves_on_and_says_the_point_was_skipped(state, points):
    data = course(state).event(declared(*points, navigation="skip"), english=False)
    (row,) = data["payload"]["points"]
    assert (row["kp_id"], row["relation"], row["coverage"]) == ("kp-b", "teach", "partial")
    assert row["learner_said"] == "要求跳过这个知识点。" and "跳过" in row["taught"]
    assert data["payload"]["navigation"] == "next"


class Course:
    """Academic affairs in miniature: the cursor rules of its ``TurnFocusProjection.derive_cursor``."""

    OUTLINE = ["kp-a", "kp-b", "kp-c", "kp-d"]

    def __init__(self):
        self.turns = {}

    @property
    def cursor(self):
        at = 0
        for data in self.turns.values():
            points, navigation = data["payload"]["points"], data["payload"]["navigation"]
            main = [p for p in points if p["relation"] == "teach"]
            if main and navigation in ("next", "return", "new_topic"):
                at = self.OUTLINE.index(main[0]["kp_id"]) + (navigation == "next")
            elif done := [
                self.OUTLINE.index(p["kp_id"]) for p in main if p["coverage"] == "complete"
            ]:
                at = max(done) + 1
            at = min(at, len(self.OUTLINE) - 1)
        return self.OUTLINE[at]

    def state(self, kp):
        rows = [
            p for data in self.turns.values() for p in data["payload"]["points"] if p["kp_id"] == kp
        ]
        main = [p for p in rows if p["relation"] == "teach"]
        if not main:
            return "explained_qa_only" if rows else "not_started"
        return "explained" if any(p["coverage"] == "complete" for p in main) else "in_progress"

    def turn(self, name, *points, navigation="stay"):
        """One delivered turn; ``points`` are ``(kp_id, relation, coverage)``. Returns the new cursor."""
        cursor = self.cursor
        earlier = self.OUTLINE[: self.OUTLINE.index(cursor)]
        snap = V3.snapshot(
            V3.current(cursor, cursor, state=self.state(cursor)),
            [V3.prerequisite(kp, kp, state=self.state(kp)) for kp in earlier],
        )
        on = CoursePoints.from_view(MasterySnapshotView.from_metadata(V3.metadata(snap)))
        labels = {row["id"]: label for label, row in on.rows.items()}
        self.turns[name] = on.event(
            declared(
                *[
                    point(labels[kp], relation=relation, coverage=coverage)
                    for kp, relation, coverage in points
                ],
                navigation=navigation,
            ),
            english=False,
        )
        return self.cursor


def test_finish_go_back_finish_then_next():
    c = Course()
    assert c.turn("1", ("kp-a", "teach", "complete")) == "kp-b"
    assert c.turn("2", ("kp-b", "teach", "partial")) == "kp-b"
    assert c.turn("3", ("kp-a", "teach", "partial"), navigation="back") == "kp-a"
    assert c.turn("4", ("kp-a", "teach", "complete")) == "kp-b"
    # Back on the half-explained point: "next" means going on with it.
    assert c.turn("5", ("kp-b", "teach", "partial"), navigation="next") == "kp-b"
    assert c.turn("6", ("kp-b", "teach", "complete")) == "kp-c"
    # The cursor is already on the next point, which nobody has explained.
    assert c.turn("7", navigation="next") == "kp-c"
    assert c.turn("8", ("kp-c", "teach", "partial"), navigation="next") == "kp-c"
    assert c.turn("9", navigation="next") == "kp-d"


def test_next_after_only_questions_about_the_point_takes_it_up():
    c = Course()
    assert c.turn("1", ("kp-a", "qa", "complete")) == "kp-a"
    assert c.turn("2", ("kp-a", "teach", "partial"), navigation="next") == "kp-a"


def test_a_question_about_an_earlier_point_keeps_the_place_and_skipping_moves_on():
    c = Course()
    c.turn("1", ("kp-a", "teach", "complete"))
    assert c.turn("2", ("kp-a", "teach", "complete")) == "kp-b"
    assert c.turn("3", navigation="skip") == "kp-c"


def test_a_regenerated_turn_counts_only_with_its_new_report():
    c = Course()
    assert c.turn("1", ("kp-a", "teach", "complete")) == "kp-b"
    del c.turns["1"]
    assert c.turn("1-again", ("kp-a", "teach", "partial")) == "kp-a"


@pytest.mark.parametrize("english,language", [(False, "zh"), (True, "en")])
def test_leaving_a_point_is_recorded_in_the_students_language(english, language):
    data = course().event(declared(navigation="next"), english=english)
    assert data["payload"]["points"][0]["learner_said"] == LEFT[language]


def test_a_reply_that_may_be_cut_off_completes_nothing():
    assert event(declared(point(coverage="complete")), cut_off=True)[1] == [
        ("kp-b", "teach", "partial")
    ]


@pytest.mark.parametrize(
    "report,code",
    [
        (None, "missing"),
        ("kp_2", "wrong_shape"),
        ({"navigation": "stay"}, "wrong_shape"),
        (declared("kp_2"), "wrong_shape"),
        (declared(point("kp_9")), "unknown_label"),
        (declared(point("kp-b")), "unknown_label"),
        (declared(point(), point("kp_9", relation="qa")), "unknown_label"),
        (declared(point(label=["kp_2"])), "unknown_label"),
        (declared(point(), point()), "duplicate_point"),
        (declared(point(coverage="mastered")), "unknown_value"),
        (declared(point(relation=None)), "unknown_value"),
        (declared(point(), navigation="jump"), "unknown_navigation"),
        (declared(*[point()] * 5), "too_many_points"),
        (declared(point(taught=" ")), "empty_sentence"),
        (declared(point(learner_said=3)), "empty_sentence"),
    ],
)
def test_an_unusable_declaration_is_rejected_whole_with_a_fixed_code(report, code):
    with pytest.raises(FocusRejected, match=f"^{code}$"):
        course().event(report, english=False)


def test_sentences_are_made_to_fit_what_academic_affairs_accepts():
    data = course().event(
        declared(point(learner_said="问 **为什么**\n$a<b$ `x`？", taught="讲" * 300)), english=False
    )
    (row,) = data["payload"]["points"]
    assert row["learner_said"] == "问 为什么 $a＜b$ x？"
    assert len(row["taught"]) == 200 and row["taught"].endswith("…")


@pytest.mark.parametrize(
    "written,kept",
    [
        ("`**`粗`**`体", "粗体"),
        ("*`*`粗*`*`", "粗"),
        ("*__*粗", "粗"),
        ("_**_粗", "粗"),
        ("x**2 的导数", "x^2 的导数"),
        ("`x**2` 与 (a+b)**(n)", "x^2 与 (a+b)^(n)"),
        ("x ** 2", "x ^ 2"),
        ("问**x**的意义", "问x的意义"),
        ("**平方** x**2", "平方 x^2"),
        ("a_1 与 __重点__", "a_1 与 重点"),
        ("见 [书]`(a)`", "见 [书] (a)"),
    ],
)
def test_cleaning_leaves_no_markup_and_keeps_powers(written, kept):
    (row,) = course().event(declared(point(taught=written)), english=False)["payload"]["points"]
    assert row["taught"] == kept
    # The pattern academic affairs refuses an event for.
    assert not re.search(r"[<>`]|\*\*|__|!?\[[^\]]*\]\(", row["taught"])


# ── what the planner is asked ─────────────────────────────────────────────────────


def _sent(gateway):
    _name, args, kwargs = gateway.calls[0]
    return json.dumps(
        [args[3], kwargs.get("tools"), kwargs.get("instructions")], ensure_ascii=False
    )


@pytest.mark.parametrize("snapshot", [None, V3.unavailable()])
def test_without_a_course_the_planner_request_does_not_change(snapshot):
    none = CoursePoints.from_view(MasterySnapshotView.from_metadata(V3.metadata(snapshot)))
    assert none is None
    gateway = FakeGateway([responses_call(GOOD)])
    result = run(gateway, course=none)
    assert result.attempts == 1 and result.turn_focus is None
    assert FIELD not in _sent(gateway) and "course_points" not in _sent(gateway)
    assert dp.outline_tool_definition("chat", None, may_hand_off=True)["function"][
        "parameters"
    ] == dp.schema_to_write(dp.OUTLINE_SCHEMA)


def test_the_planner_sees_each_point_and_what_was_explained_before():
    points = course(recent_turns=[V3.turn(1, taught="偏导数的 <定义>。")])
    text = points.prompt(PROMPTS)
    assert "kp_0: 极限 | objective: 会求极限 | explained\n" in text
    assert "kp_2 (current point): 偏导数 | partly explained\n" in text
    assert "  explained before (partial): 偏导数的 &lt;定义&gt;。\n" in text
    assert "kp-b" not in text and "Synthetic learner sentence" not in text and "<!--" not in text


def test_current_conditions_reach_real_candidates_and_planner_without_tier_conversion():
    snap = V3.example("mid_course")
    snap["current"]["conditions"][0]["text"] = "Synthetic <objective> condition"
    view = MasterySnapshotView(snap)
    points = CoursePoints.from_view(view)
    current = next(row for row in points.rows.values() if row["current"])
    assert current["conditions"] == snap["current"]["conditions"]
    gateway = FakeGateway([responses_call(plan(turn_focus=declared()))])
    run(gateway, course=points)
    assert "condition cond-1: Synthetic &lt;objective&gt; condition" in _sent(gateway)
    assert all(not row["conditions"] for row in points.rows.values() if not row["current"])


@pytest.mark.parametrize("model", ["resp", "chat", "json-chat"])
def test_declaration_travels_beside_the_plan_in_one_call(model):
    raw = plan(turn_focus=declared(point()))
    reply = {"resp": responses_call, "chat": chat_call}.get(
        model, lambda value: (json.dumps(value, ensure_ascii=False), None)
    )(raw)
    gateway = FakeGateway([reply])
    result = run(gateway, model=model, course=course())
    assert result.attempts == 1 and result.turn_focus == raw["turn_focus"]
    assert not hasattr(result.plan, FIELD)
    assert "<course_points>" in json.dumps([gateway.calls[0][1][3]], ensure_ascii=False)
    if model != "json-chat":
        tool = gateway.calls[0][2]["tools"][0]
        parameters = tool.get("function", tool)["parameters"]
        assert parameters["required"][-1] == FIELD
        label = parameters["properties"][FIELD]["properties"]["points"]["items"]["properties"][
            "label"
        ]
        assert label["enum"] == [A, P, B]
        assert parameters["properties"][FIELD]["properties"]["navigation"]["enum"] == [
            "stay",
            "next",
            "skip",
            "back",
        ]


@pytest.mark.parametrize("focus", [{}, {FIELD: "nonsense"}, {FIELD: declared(point("kp_9"))}])
def test_a_bad_declaration_never_costs_a_second_call(focus):
    gateway = FakeGateway([responses_call(plan(**focus))])
    result = run(gateway, course=course())
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1


def test_a_draft_taken_without_its_submission_keeps_its_own_declaration():
    raw = plan(points=[item("1", "a point", "[material 9]")], turn_focus=declared(point()))
    result = run(FakeGateway([responses_call(raw), responses_call(raw)]), course=course())
    assert result.completed_after == "same_draft" and result.turn_focus == raw["turn_focus"]


@pytest.mark.parametrize("edits", [[{"action": "delete", "id": "2"}], []])
def test_an_edit_can_change_the_declaration(edits):
    after = declared(point(coverage="partial"), navigation="next")
    calls = [
        {
            "output": [
                {
                    "type": "function_call",
                    "id": f"f{n}",
                    "call_id": f"c{n}",
                    "name": name,
                    "arguments": args,
                }
                for n, (name, args) in enumerate(rows)
            ],
            "tool_calls": [
                {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": args}}
                for n, (name, args) in enumerate(rows)
            ],
        }
        for rows in (
            [
                (
                    "write_outline",
                    json.dumps(
                        plan(points=[item("1", "a"), item("2", "b")], turn_focus=declared(point()))
                    ),
                )
            ],
            [
                ("fill_plan", json.dumps({"items": edits, "turn_focus": after})),
                ("submit_plan", "{}"),
            ],
        )
    ]
    gateway = FakeGateway([(call, None) for call in calls])
    result = run(gateway, course=course())
    assert result.completed_after == "" and result.turn_focus == after
    assert len(result.plan.points) == 2 - len(edits)
    edit = gateway.calls[0][2]["tools"][1]
    assert FIELD in edit["parameters"]["properties"] and FIELD not in edit["parameters"]["required"]
    assert FIELD in edit["description"]


def test_candidates_with_ambiguous_ids_offer_no_report():
    view = SimpleNamespace(
        active=True, points=lambda: [{"id": "kp"}, {"id": "kp"}], current=lambda: None
    )
    assert CoursePoints.from_view(view) is None
