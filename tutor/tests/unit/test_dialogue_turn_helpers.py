"""Pure helpers of the dialogue turn (conversation, citations, query, turn kind)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from plans import item, teaching_plan
import pytest

from tm.services import dialogue_turn as dt
from tm.services.conversation_context import ContextBudget
from tm.services.dialogue_arms import EffectiveArm
from tm.services.teaching_plan import read_plan
from tm.services.turn_model import RequestCriteria, RetrievalRequest


def _plan(notes="笔记", basis="", **fields):
    return read_plan(teaching_plan(points=[item("1", notes, basis)], **{"shape": "short answer", **fields}))


def test_post_write_never_calls_a_claim_checker():
    owner = SimpleNamespace(valves=SimpleNamespace(), _llm=Mock(), _log=Mock())
    turn = dt._Turn(owner, None, EffectiveArm(arm="a"), None)
    text = "采样保留离散时刻的值。"
    request = SimpleNamespace(source_ids=())
    notation = SimpleNamespace(writings=frozenset())
    result = asyncio.run(turn._post_write(_plan(), [], "采样是什么？", request, notation, text))
    assert result == text and "final_checks" in turn.record
    assert owner._llm.mock_calls == []
    assert [call.kwargs["stage"] for call in owner._log.call_args_list] == [
        "dialogue_repair_before", "dialogue_repair_after"]
    assert not hasattr(turn, "_claim")


@pytest.mark.parametrize("closed", ["", None, "Student stated the conclusion"])
def test_normalized_point_closed_is_not_truthy_in_plan_log(closed):
    from tm.services.dialogue_planner import PlannerResult

    turn = dt._Turn(SimpleNamespace(valves=SimpleNamespace()), None,
                    EffectiveArm(arm="a"), None)
    turn._usage = Mock()
    outcome = PlannerResult(plan=_plan(point_closed=closed), model="stub", mode="json",
                            attempts=1, usage={}, latency_seconds=0, raw=())
    turn._log_plan("plan", outcome)
    assert turn.record["plan"]["point_closed"] is bool(closed)


@pytest.mark.parametrize("planned", [False, True])
def test_plan_log_says_what_each_change_of_the_draft_did(planned):
    from tm.services.dialogue_planner import PlannerFailure, PlannerResult

    turn = dt._Turn(SimpleNamespace(valves=SimpleNamespace()), None,
                    EffectiveArm(arm="a"), None)
    turn._usage = Mock()
    common = dict(model="synthetic", mode="json", attempts=2, usage={}, latency_seconds=0,
                  raw=({"points": "PRIVATE STUDENT TEXT"}, "PRIVATE RAW TEXT"),
                  revisions=({"action": "write", "outcome": "changed", "items": ["1"], "seconds": 0.1},),
                  claim_runs=({"claims": 1, "started": 1, "seconds": 0.1, "results": {"fails": 1}},),
                  second_requests=({"won": 1, "requests": []},))
    outcome = (PlannerResult(plan=_plan("PRIVATE POINT"), **common) if planned else
               PlannerFailure(reason="invalid_plan", detail="no_plan_call", **common))
    turn._log_plan("plan", outcome)
    logged = turn.record["plan"]
    assert logged["revisions"] == list(common["revisions"]) and logged["claim_runs"] == list(common["claim_runs"])
    assert logged["second_requests"] == list(common["second_requests"])
    assert "PRIVATE" not in json.dumps(turn.record)
    if not planned:
        assert logged["failed"] == "invalid_plan" and logged["detail"] == "no_plan_call"


@pytest.mark.parametrize("arm, second", [("", "other"), ("measured", "")])
def test_the_second_request_of_an_arm_with_its_own_planner_stays_with_it(arm, second):
    turn = dt._Turn(SimpleNamespace(valves=SimpleNamespace(planner_second_model="other")), None,
                    EffectiveArm(arm="a", planner_model=arm), None)
    assert turn._second_model() == second


def test_conversation_splits_off_the_latest_message_and_merges_student_turns():
    messages = [
        {"role": "system", "content": "persona"},
        {"role": "user", "content": "一"}, {"role": "user", "content": "二"},
        {"role": "assistant", "content": "答 $\\(x\\)$"},
        {"role": "user", "content": "失败那轮"}, {"role": "user", "content": "最新"},
    ]
    history, latest = dt.conversation(messages)
    assert history == [{"role": "user", "content": "一\n\n二"},
                       {"role": "assistant", "content": history[1]["content"]}]
    assert latest == "失败那轮\n\n最新"


def test_conversation_reads_text_parts_and_keeps_an_image_only_latest_message():
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    with_text = [{"role": "assistant", "content": "上一轮"},
                 {"role": "user", "content": [{"type": "text", "text": "这张图里"}, image]}]
    history, latest = dt.conversation(with_text)
    assert latest == "这张图里" and "base64" not in latest
    assert history == [{"role": "assistant", "content": "上一轮"}]
    image_only = [{"role": "user", "content": "先问的"}, {"role": "assistant", "content": "答"},
                  {"role": "user", "content": [image]}]
    history, latest = dt.conversation(image_only)
    assert latest == "" and [row["content"] for row in history] == ["先问的", "答"]
    unanswered = [{"role": "assistant", "content": "答"}, {"role": "user", "content": "没回复的"},
                  {"role": "user", "content": [image]}]
    history, latest = dt.conversation(unanswered)
    assert latest == "没回复的" and history == [{"role": "assistant", "content": "答"}]


#: A tutor reply as the app stores it: the streamed text with the rendered citations.
STORED_REPLY = (
    "二次函数是 $f(x)=ax^2+bx+c$ 的函数:cite[1]{loc=\"p. 12\"}，图像是抛物线 :cite[1,2]。\n\n"
    "你能说出 $a$ 的作用吗？\n\n"
    ":::references[参考与引用]\n"
    "::ref[Synthetic Algebra, p.12（知识库）]{n=\"1\"}\n"
    "::ref[Synthetic Algebra, p.15（知识库）]{n=\"2\"}\n"
    ":::")


def test_stored_tutor_replies_lose_their_citation_markup():
    assert dt.strip_citation_markup(STORED_REPLY) == (
        "二次函数是 $f(x)=ax^2+bx+c$ 的函数，图像是抛物线。\n\n你能说出 $a$ 的作用吗？")
    history, _latest = dt.conversation([{"role": "assistant", "content": STORED_REPLY},
                                        {"role": "user", "content": "a 决定开口"}])
    (tutor,) = history
    assert ":cite" not in tutor["content"] and "references" not in tutor["content"]
    assert "::ref" not in tutor["content"] and tutor["content"].endswith("作用吗？")
    # Student text is not touched.
    history, latest = dt.conversation([{"role": "user", "content": "书上写 :cite[1] 是什么"}])
    assert latest == "书上写 :cite[1] 是什么"


def test_fit_history_drops_the_oldest_messages_first():
    history = [{"role": "user", "content": "甲" * 1000}, {"role": "assistant", "content": "乙" * 10}]
    window = int((ContextBudget.PROMPT_RESERVE_TOKENS + 500 + 1000) / ContextBudget.SHARE) + 10
    kept = dt.fit_history(history, "问", window, 500)
    assert kept == history[1:]
    assert dt.fit_history(history, "问", 1_000_000, 500) == history


def test_handout_citations_convert_known_ids_and_leave_math_and_code_alone():
    reply = "见 [1]，又见 [2，3]。$x[1]$ 与 `a[2]` 与 \\[ y[3] \\] 不动，x[0] 也不动 [9]。"
    text, removed = dt.handout_citations(reply, (1, 2))
    assert text == "见 [c:1]，又见 [c:2]。$x[1]$ 与 `a[2]` 与 \\[ y[3] \\] 不动，x[0] 也不动 。"
    assert removed == 2


def test_adjacent_citation_markers_are_all_converted():
    assert dt.handout_citations("见 [1][2]。", (1, 2)) == ("见 [c:1][c:2]。", 0)
    assert dt.handout_citations("见 [1][2][3]。", (1, 2, 3)) == ("见 [c:1][c:2][c:3]。", 0)
    assert dt.handout_citations("见 [1][9][2]。", (1, 2)) == ("见 [c:1][c:2]。", 1)
    for indexing in ("x[0]", "X[1]", "A[1][2]", "h[n][2]"):
        assert dt.handout_citations(f"取 {indexing} 即可", (0, 1, 2)) == (f"取 {indexing} 即可", 0)


TEN = tuple(range(1, 11))


@pytest.mark.parametrize("text", [
    "函数在 [0, 1] 上连续。", "值域是 [0, 1]。", "取 [0]。",                      # ids start at 1
    "排列 [3, 1, 2] 有两个逆序。", "排序前是 [3, 1, 2]。", "列表 [2, 2, 5]，",      # not in rising order
    "在区间 [1, 5] 上单调递增。", "把 [1, 2] 和 [3, 4] 合并",                     # inside a clause
    "结果是：[1, 2]。", "- [1, 2, 3]", "| [1, 2] | [2, 3] |", "数组 = [1, 2]",      # nothing stated before
    "坐标是 [12, 40]。",                                                        # nobody gave these
    "f 在这个区间 [1, 2]。", "它的定义域是 [1, 5]。", "**值域**为 [2, 5]，", "因为 x ∈ [1, 2]。", "x∈[1, 2]，", "[1, 2] ∪ [3, 5]。",
    "It rises on the interval [1, 3].", "The domain is [1, 5].", "取值范围 [2, 3]。",  # named as a set
    "区间 [0, 1) 和 (0, 1]，还有 [-1, 1] 与 [0.5, 1]",
])
@pytest.mark.parametrize("source_ids", [(), TEN])
def test_intervals_lists_and_permutations_stay_in_the_reply(text, source_ids):
    assert dt.handout_citations(text, source_ids) == (text, 0)


@pytest.mark.parametrize(("text", "expected", "removed"), [
    ("定义如此 [1]。", "定义如此 [c:1]。", 0),
    ("如 [2] 所示，它连续", "如 [c:2] 所示，它连续", 0),
    ("两书一致 [1, 3]。", "两书一致 [c:1,3]。", 0),
    ("两书一致。[1，3]", "两书一致。[c:1,3]", 0),
    ("$f(x)=x$ [1, 3]\n下一段", "$f(x)=x$ [c:1,3]\n下一段", 0),
    ("（见 [1, 3]）", "（见 [c:1,3]）", 0),
    ("一致 [1, 3][4]。", "一致 [c:1,3][c:4]。", 0),
    ("一致 [3, 77]。", "一致 [c:3]。", 1),
    ("编造的 [77]。", "编造的 。", 1),
])
def test_citations_are_kept_and_forged_ids_removed(text, expected, removed):
    assert dt.handout_citations(text, TEN) == (expected, removed)


@pytest.mark.parametrize("text", [
    "这就是定义域 [1, 2]。", "先求它的值域 [1, 2]。", "It rises on the interval [1, 2]."])
def test_a_bare_set_word_leaves_it_to_the_plan(text):
    assert dt.handout_citations(text, TEN) == (text, 0)
    assert dt.handout_citations(text, TEN, plan="定义 [1]；条件 [3]") == (text, 0)
    cited = text.replace("[1, 2]", "[c:1,2]")
    assert dt.handout_citations(text, TEN, plan="定义 [1]；条件 [2]") == (cited, 0)


@pytest.mark.parametrize("text", [
    "它在区间 [1, 2]。", "定义域是 [1, 2]。", "**值域**为 [1, 2]，", "x ∈ [1, 2]。", "The range is [1, 2]."])
def test_a_named_set_stays_whatever_the_plan_cites(text):
    assert dt.handout_citations(text, TEN, plan="定义 [1]；条件 [2]") == (text, 0)


@pytest.mark.parametrize("text", [
    "这就是 95% 置信区间 [1, 2]。", "We work in the frequency domain [1, 2].",
    "The same holds in the time domain [1, 2].", "This is its dynamic range [1, 2]."])
def test_terms_that_only_contain_a_set_word_can_be_cited(text):
    assert dt.handout_citations(text, TEN) == (text.replace("[1, 2]", "[c:1,2]"), 0)


def test_the_plan_and_the_student_settle_what_a_bracket_is():
    # The plan cites these ids, so they count out of order and inside a clause.
    plan = "先给定义 [2]；再给条件 [1]"
    assert dt.handout_citations("定义与条件 [2, 1]。", TEN, plan=plan) == ("定义与条件 [c:2,1]。", 0)
    assert dt.handout_citations("由 [1, 2] 可知", TEN, plan=plan) == ("由 [c:1,2] 可知", 0)
    # An interval of the plan or of the student's question is one in the reply as well.
    reply = "定义域是 [1, 5]。"
    assert dt.handout_citations(reply, TEN, plan="定义域的求法 [1, 5]") == (reply, 0)
    assert dt.handout_citations("先求定义域 [2]。", TEN) == ("先求定义域 [c:2]。", 0)
    assert dt.handout_citations("定义域的求法 [1, 2]。", TEN) == ("定义域的求法 [c:1,2]。", 0)
    reply = "只看 [1, 5]。"
    assert dt.handout_citations(reply, TEN, plan="定义域 $[1,5]$；条件 [1]") == (reply, 0)
    assert dt.handout_citations(reply, TEN, student="在[1,5]上怎么求最大值") == (reply, 0)
    assert dt.handout_citations("只有 [7]。", (1, 2), student="数组 [7]") == ("只有 [7]。", 0)


@pytest.mark.parametrize(("text", "expected"), [
    ("8～16 mmol/L[2][3]，或按正常值计算为 $12\\pm2$ mmol/L[4]。",
     "8～16 mmol/L[c:2][c:3]，或按正常值计算为 $12\\pm2$ mmol/L[c:4]。"),
    ("《药理学》0.5–1.0 mg[4]，《临床药理学》0.5 mg[1]，《全科医学概论》0.3 mg[5]",
     "《药理学》0.5–1.0 mg[c:4]，《临床药理学》0.5 mg[c:1]，《全科医学概论》0.3 mg[c:5]"),
    ("每次 5 mg[1,3]。", "每次 5 mg[c:1,3]。"),
    ("每次 5 mg[2][77]。", "每次 5 mg[c:2]。"),
    ("每次 5 mg[77]，一天 10 mg[78,79]。", "每次 5 mg，一天 10 mg。"),   # nobody gave any of these
    *((f"约为 {value}[2]。", f"约为 {value}[c:2]。") for value in (
        "10 mg/kg", "3 mL", "3mL", "37 °C", "37 ℃", "95%", "101.3 kPa", "120 mmHg", "9.8 m/s^2", "9.8 m/s²",
        "4.0×10^9/L", "90 mL/min/1.73 m2", "2.5 kJ·mol^-1", "2.5 kJ mol^{-1}", "16 次/min", "0.5 μg", "2.4 GHz",
        "$10^{-3}$ mol/L", "$20$ mm", "5 days", "25 kDa",
        "50 ug", "50 mcg", "16 MB", "1.5 GB", "3000 r/min", "$10^5$ CFU/mL", "100 CFU/mL")),
])
def test_a_mark_glued_to_a_measured_value_cites(text, expected):
    removed = sum(text.count(forged) for forged in ("77", "78", "79"))
    assert dt.handout_citations(text, TEN) == (expected, removed)


@pytest.mark.parametrize("value", ["2 A", "5 g", "0.5 L", "3 h", "7.35–7.45", "135", "$5$ V", "4 B"])
def test_a_bare_number_or_a_one_letter_unit_needs_the_plan_to_cite_the_source(value):
    # "2 A[1]" can also be twice an entry of A.
    text = f"约为 {value}[2]。"
    assert dt.handout_citations(text, TEN) == (text, 0)
    assert dt.handout_citations(text, TEN, plan="数值 [1]") == (text, 0)
    # The plan itself may glue the number to the value.
    for plan in ("数值 [2]", f"value {value}[2]; then the next step", f"value {value}[2]"):
        assert dt.handout_citations(text, TEN, plan=plan) == (f"约为 {value}[c:2]。", 0)


@pytest.mark.parametrize("text", [
    "2 A[1]+3 A[2]", "2 A[1] + 3 A[2]。", "2 A[1] - 3 A[2]", "2 A[1] 乘以 3 A[2] 再求和", "取 2 A[1]x"])
def test_terms_of_an_expression_are_not_values(text):
    assert dt.handout_citations(text, TEN, plan="定义 [1]；条件 [2]") == (text, 0)


@pytest.mark.parametrize("text", [
    "x[2]", "3x[2]", "3 x[2]", "2 A[1][2]", "nums[2]", "3 nums[2]", "x1[2]", "a_1[2]", "arr2[3]", "row 3 mg_table[2]",
    "`5 mg[2]`", "$5\\ \\mathrm{mg}[2]$", "$$v=5 mg[2]$$", "mg[2]", "长度 L[2]", "h[n][2]", "v2.x[3]",
    "取 list[1:3] 与 5 mg[0]", "```\ny = 5 mg[2]\n```"])
def test_indexing_code_and_math_are_not_citations(text):
    plan = "" if text.startswith("2 A") else "定义 [1]；条件 [2]；结论 [3]"
    assert dt.handout_citations(text, TEN, plan=plan) == (text, 0)


SEARCH = RetrievalRequest(content="已补全的本轮焦点", criteria=RequestCriteria(
    content_types=("定义",), preferred_books=("book",), discipline=None))


def _turn_for_retrieval(**arm):
    owner = SimpleNamespace(
        valves=SimpleNamespace(), _log=Mock(), _emit=AsyncMock(), _stage=AsyncMock(),
        _check_cancelled=Mock(), _planner_id=lambda *_: "synthetic",
        _number_bundle=Mock())
    turn = dt._Turn(owner, _inputs(), EffectiveArm(arm="test", **arm), None)
    turn.prompts = object()
    return turn


@pytest.mark.parametrize("mode", ["normal", "unrelated"])
def test_retrieval_uses_planner_request(mode):
    turn = _turn_for_retrieval(retrieval=mode, unrelated_query="无关请求")
    turn.owner._bridge_retrieve = AsyncMock(return_value=([], "无材料"))
    result = asyncio.run(turn._search_material(SEARCH))
    assert "sources" in result
    args, kwargs = turn.owner._bridge_retrieve.call_args
    assert args[0] == "已补全的本轮焦点"
    (request,) = kwargs["requests"]
    assert request.content == ("无关请求" if mode == "unrelated" else "已补全的本轮焦点")
    assert request.criteria == SEARCH.criteria
    assert turn.record["retrieval"]["latency"] >= 0


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError])
def test_retrieval_errors_return_empty_material(error):
    turn = _turn_for_retrieval()
    turn.owner._bridge_retrieve = AsyncMock(side_effect=error("synthetic"))
    assert asyncio.run(turn._search_material(SEARCH))["error"] == dt.SEARCH_FAILED
    assert turn.record["retrieval"]["error"] == error.__name__
    assert turn.record["retrieval"]["latency"] >= 0


def test_fixture_load_matches_first_student_message_and_numbers_bridge_sources(tmp_path, monkeypatch):
    fixture = {
        "scenarios": [
            {"match": ["not this"], "sources": []},
            {"match": ["FIRST TOPIC"], "sources": [
                {"title": "Synthetic", "page": 7, "section": "Example",
                 "text": "Synthetic controlled fact."},
            ]},
            {"match": ["first topic"], "sources": [
                {"title": "Later match", "page": 8, "section": "Other",
                 "text": "Must not be selected."},
            ]},
        ]
    }
    (tmp_path / "controlled.json").write_text(json.dumps(fixture), encoding="utf-8")
    monkeypatch.setenv("TM_DIALOGUE_FIXTURE_DIR", str(tmp_path))
    turn = _turn_for_retrieval(retrieval="fixture", fixture_set="controlled")
    turn.owner._bridge_retrieve = AsyncMock()
    turn.inputs = dataclasses.replace(turn.inputs, messages=(
        {"role": "user", "content": "First topic"}, {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "A later request"},
    ))

    asyncio.run(turn._search_material(SEARCH))
    items = turn.items

    assert len(items) == 1
    assert items[0].chunk_id == "fx-controlled-1"
    assert items[0].source_identity == "public_reference"
    assert items[0].text == "Synthetic controlled fact."
    assert turn.record["retrieval"]["scenario_index"] == 1
    assert turn.record["retrieval"]["count"] == 1
    turn.owner._number_bundle.assert_called_once()
    turn.owner._bridge_retrieve.assert_not_awaited()


def _inputs(contract=None, **flags):
    return dt.TurnInputs(messages=(), user_text="q", uid="u1", user_valves=None, model_in="",
                         discipline="math", contract=contract or {}, **flags)


def test_book_exercise_material_stays_on_the_dialogue_path(monkeypatch):
    from tm.services.bridge import BridgeSource, BridgeSourceFormatter

    text = "《合成教材》第3章第2题，直接告诉我答案。"
    criteria = RequestCriteria(content_types=("习题",), preferred_books=(), discipline=None)
    search = RetrievalRequest(content=text, criteria=criteria)
    inputs = dataclasses.replace(
        _inputs(),
        user_text=text,
        messages=({"role": "user", "content": text},))
    monkeypatch.setattr(dt, "resolve_arm", lambda *_: EffectiveArm(arm="test"))
    source = BridgeSource(title="Synthetic", locator_kind="page", page=1, section=None,
                          chunk_type="习题", score=None, chunk_id="q1", block_ids=(),
                          text="SYNTH exam question types.")
    row = BridgeSourceFormatter.format(source)
    owner = SimpleNamespace(
        valves=SimpleNamespace(), _log=Mock(), _bridge_port=Mock(return_value=object()),
        _emit=AsyncMock(), _stage=AsyncMock(),
        _check_cancelled=Mock(), _bridge_retrieve=AsyncMock(return_value=([row], "ok")),
        _bridge_item_for=Mock(return_value=source), _number_bundle=Mock())
    seen = []

    async def dialogue(turn):
        await turn._search_material(search)
        seen.extend(turn.items)
        return dt.DialogueReply("考试题型。", turn.arm)

    monkeypatch.setattr(dt._Turn, "run", dialogue)
    reply = asyncio.run(dt.run(owner, inputs, None))
    assert reply is not None and seen == [source]
    (request,) = owner._bridge_retrieve.call_args.kwargs["requests"]
    assert request.criteria.content_types == ("习题",)
    assert request.content == text
    owner._bridge_port.assert_not_called()


@pytest.mark.parametrize("enabled", [True, False, None])
def test_calculation_valve_survives_service_load_to_planner_context(tmp_path, enabled):
    from service.tm_service.config import ServiceConfig
    import teaching_pipe
    from tm.infra.prompt_registry import PromptRegistry

    path = tmp_path / "valves.json"
    path.write_text(json.dumps({} if enabled is None else
                               {"planner_calculation_check": enabled}), encoding="utf-8")
    config = ServiceConfig.from_env({
        "TM_SERVICE_TOKEN": "synthetic", "TM_VALVES_PATH": str(path),
    })
    pipe = teaching_pipe.Pipe(valves=config.load_valves())
    turn = _turn_for_retrieval()
    turn.valves = pipe.valves
    turn.prompts = PromptRegistry()
    context = turn._planner_context()
    expected = True if enabled is None else enabled
    assert pipe.valves.model_dump()["planner_calculation_check"] is expected
    assert context.calculation_enabled is expected
    assert isinstance(context.calculation, dt.CalculationChecker)


def test_searches_accumulate_deduplicate_and_preserve_citation_numbers():
    from tm.infra.prompt_registry import PromptRegistry
    from tm.services.bridge import BridgeSource
    from tm.services.dialogue_writer import CourseNotation, build_writer_messages

    first = BridgeSource(title="A", locator_kind="page", page=1, section=None,
                         chunk_type="定义", score=None, chunk_id="a", block_ids=(),
                         document_key="book-a", text="first fact",
                         source_identity="course_material", material_role="answer")
    second = dataclasses.replace(first, title="B", page=2, chunk_id="b", text="second fact",
                                 source_identity="from_student", material_role="question_with_answer")
    turn = _turn_for_retrieval()
    turn._retrieve_material = AsyncMock(side_effect=[[first], [first, second], RuntimeError("failed")])
    request = SEARCH

    async def searches():
        one = await turn._search_material(request)
        two = await turn._search_material(request)
        failed = await turn._search_material(request)
        return one, two, failed

    one, two, failed = asyncio.run(searches())
    assert turn.items == [first, second]
    assert '<source id="1"' in one["sources"] and 'id="2"' not in one["sources"]
    # The first result is still in the planner's conversation: the second call names it by id.
    assert "[学生课程用的·答案] first fact" in one["sources"] and "already_shown" not in one
    assert 'id="1"' not in two["sources"] and '<source id="2"' in two["sources"]
    assert two["already_shown"] == [1] and one["omitted"] == two["omitted"] == 0
    assert "[学生这次发来的·题目及答案] second fact" in two["sources"]
    assert failed["error"] == dt.SEARCH_FAILED
    assert [row["count"] for row in turn.record_searches] == [1, 2, 0]
    assert [row.get("source_ids") for row in turn.record_searches[:2]] == [[1], [1, 2]]
    assert turn.owner._number_bundle.call_args.kwargs["items"] == [first, second]
    writer = build_writer_messages(_plan("first [1]; second [2]"), [], "question",
                                   turn.items, CourseNotation(), turn.arm, prompts=PromptRegistry())
    assert writer.source_ids == (1, 2)
    assert '<source id="1"' in writer.sources and '<source id="2"' in writer.sources
    for label in ("[学生课程用的·答案]", "[学生这次发来的·题目及答案]"):
        assert label in writer.sources


def test_searches_that_run_together_keep_what_each_found_apart():
    """The second search ends while the first still reports it; each answer keeps its own notes."""
    from tm.services.bridge import BridgeSourceFormatter

    source = _long_source(1)
    turn = _turn_for_retrieval()
    emitting = asyncio.Event()
    second_finished = asyncio.Event()

    async def emit(*args, **kwargs):
        if "→" in str(args[1]) and not emitting.is_set():
            emitting.set()
            await asyncio.wait_for(second_finished.wait(), 2)

    async def bridge(text, emitter, contract, *, requests, given_ids, given_assets):
        first = requests[0].content == "甲"
        if not first:
            await asyncio.wait_for(emitting.wait(), 2)
        # As the bridge leaves it: notes and whether more can come, set or taken away.
        if first:
            contract["_retrieval_limits"] = ["notes of the first"]
            contract.pop("_no_more_sources", None)
        else:
            contract.pop("_retrieval_limits", None)
            contract["_no_more_sources"] = "for_the_turn"
            second_finished.set()
        contract["_retrieval_figures"] = ()
        return ([BridgeSourceFormatter.format(source)] if first else []), "ok"

    turn.owner._emit = emit
    turn.owner._bridge_retrieve = bridge
    turn.owner._bridge_item_for = Mock(return_value=source)

    async def searches():
        return await asyncio.gather(turn._search_material(dataclasses.replace(SEARCH, content="甲")),
                                    turn._search_material(dataclasses.replace(SEARCH, content="乙")))

    one, two = asyncio.run(searches())
    assert one["notes"] == ["notes of the first"] and source.text in one["sources"]
    assert two == {"sources": dt.NO_MORE["reference"]}
    assert [row.get("no_more") for row in turn.record_searches] == [None, "for_the_turn"]
    assert not {"_retrieval_limits", "_no_more_sources", "_retrieval_figures"} & set(turn.inputs.contract)


def test_a_passage_two_searches_find_goes_with_the_one_called_first_even_when_it_ends_last():
    from tm.services.bridge import BridgeSourceFormatter

    source = _long_source(1)
    turn = _turn_for_retrieval()
    second_finished = asyncio.Event()

    async def bridge(text, emitter, contract, *, requests, given_ids, given_assets):
        if requests[0].content == "甲":
            await asyncio.wait_for(second_finished.wait(), 2)
        else:
            second_finished.set()
        return [BridgeSourceFormatter.format(source)], "ok"

    turn.owner._bridge_retrieve = bridge
    turn.owner._bridge_item_for = Mock(return_value=source)

    async def searches():
        return await asyncio.gather(turn._search_material(dataclasses.replace(SEARCH, content="甲")),
                                    turn._search_material(dataclasses.replace(SEARCH, content="乙")))

    first, second = asyncio.run(searches())
    assert source.text in first["sources"] and "already_shown" not in first
    assert second == {"sources": dt.ALL_SHOWN, "omitted": 0, "already_shown": [1]}
    assert [row["source_ids"] for row in turn.record_searches] == [[1], [1]]


def test_a_web_page_found_beside_a_book_called_for_first_is_kept_as_one_after_the_other():
    """A mastery-path turn: the book search is called first and ends last, the web page alone ends first."""
    from tm.services.bridge import BridgeSourceFormatter

    book = _long_source(1, 400)
    page = dataclasses.replace(_long_source(2, 400), source_identity="web", document_key=None,
                               url="https://example.test/a", chunk_id="w1")
    rows = {BridgeSourceFormatter.format(item): item for item in (book, page)}
    turn = _turn_for_retrieval()
    turn.inputs.contract["workspace_mode"] = "mastery_path"
    second_finished = asyncio.Event()

    async def bridge(text, emitter, contract, *, requests, given_ids, given_assets):
        first = requests[0].content == "甲"
        if first:
            await asyncio.wait_for(second_finished.wait(), 2)
        else:
            second_finished.set()
        return [BridgeSourceFormatter.format(book if first else page)], "ok"

    turn.owner._bridge_retrieve = bridge
    turn.owner._bridge_item_for = rows.get

    async def searches():
        return await asyncio.gather(turn._search_material(dataclasses.replace(SEARCH, content="甲")),
                                    turn._search_material(dataclasses.replace(SEARCH, content="乙")))

    first, second = asyncio.run(searches())
    assert book.text in first["sources"] and page.text in second["sources"]
    assert turn.items == [book, page]
    assert "single_web_dropped" not in turn.record["retrieval"]
    assert all(row[0] != "info" or row[1] != "single_web_source_dropped"
               for row, _kwargs in turn.owner._log.call_args_list)


@pytest.mark.parametrize("ending", ["fails", "is_stopped"])
def test_a_search_between_that_ends_early_does_not_let_a_later_one_go_before_the_first(ending):
    """A (slow) and C (fast) find the same passage; B, called between them, ends first without material."""
    from tm.services.bridge import BridgeSourceFormatter

    source = _long_source(1)
    turn = _turn_for_retrieval()
    middle_started = asyncio.Event()
    last_finished = asyncio.Event()
    middle_finished = asyncio.Event()

    async def bridge(text, emitter, contract, *, requests, given_ids, given_assets):
        content = requests[0].content
        if content == "乙":
            middle_started.set()
            try:
                if ending == "fails":
                    raise RuntimeError("synthetic")
                await asyncio.Event().wait()
            finally:
                middle_finished.set()
        if content == "甲":
            await asyncio.wait_for(last_finished.wait(), 2)
            await asyncio.wait_for(middle_finished.wait(), 2)
        else:
            last_finished.set()
        return [BridgeSourceFormatter.format(source)], "ok"

    turn.owner._bridge_retrieve = bridge
    turn.owner._bridge_item_for = Mock(return_value=source)

    async def searches():
        tasks = [asyncio.create_task(turn._search_material(dataclasses.replace(SEARCH, content=content)))
                 for content in ("甲", "乙", "丙")]
        if ending == "is_stopped":
            await asyncio.wait_for(middle_started.wait(), 2)
            await asyncio.wait_for(last_finished.wait(), 2)
            tasks[1].cancel()
        return await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)

    first, middle, last = asyncio.run(searches())
    assert source.text in first["sources"] and "already_shown" not in first
    assert last == {"sources": dt.ALL_SHOWN, "omitted": 0, "already_shown": [1]}
    if ending == "fails":
        assert middle["error"] == dt.SEARCH_FAILED
    else:
        assert isinstance(middle, asyncio.CancelledError)


def test_a_search_that_fails_lets_the_next_one_take_its_material():
    source = _long_source(1)
    turn = _turn_for_retrieval()
    second_finished = asyncio.Event()

    async def bridge(text, emitter, contract, *, requests, given_ids, given_assets):
        if requests[0].content == "甲":
            await asyncio.wait_for(second_finished.wait(), 2)
            raise RuntimeError("synthetic")
        from tm.services.bridge import BridgeSourceFormatter
        second_finished.set()
        return [BridgeSourceFormatter.format(source)], "ok"

    turn.owner._bridge_retrieve = bridge
    turn.owner._bridge_item_for = Mock(return_value=source)

    async def searches():
        # Left waiting for the failed one, the second would never end.
        return await asyncio.wait_for(asyncio.gather(
            turn._search_material(dataclasses.replace(SEARCH, content="甲")),
            turn._search_material(dataclasses.replace(SEARCH, content="乙"))), 2)

    failed, found = asyncio.run(searches())
    assert failed["error"] == dt.SEARCH_FAILED and source.text in found["sources"]


def test_the_turn_keeps_the_failure_of_the_search_that_ended_last():
    turn = _turn_for_retrieval()
    codes = iter(["bridge_timeout", None])

    async def bridge(text, emitter, contract, **kwargs):
        if code := next(codes):
            contract["_retrieval_error"] = code
        return [], "ok"

    turn.owner._bridge_retrieve = bridge
    failed = asyncio.run(turn._search_material(SEARCH))
    assert failed["error"] == dt.SEARCH_FAILED
    assert turn.inputs.contract["_retrieval_error"] == "bridge_timeout"
    assert "error" not in asyncio.run(turn._search_material(SEARCH))
    assert "_retrieval_error" not in turn.inputs.contract


def _long_source(number, length=2000):
    from tm.services.bridge import BridgeSource

    text = f"第{number}段开头。" + "合成材料正文" * (length // 6)
    return BridgeSource(title="合成教材", locator_kind="page", page=number, section=None,
                        chunk_type="定义", score=None, chunk_id=f"c{number}", block_ids=(),
                        document_key="book", text=text[:length], source_identity="public_reference",
                        material_role="none")


def test_a_match_the_budget_cut_is_sent_again_when_a_later_search_returns_it():
    first = [_long_source(n) for n in range(1, 11)]
    turn = _turn_for_retrieval()
    turn._retrieve_material = AsyncMock(side_effect=[first, [first[0], first[9]]])
    request = SEARCH

    async def searches():
        return await turn._search_material(request), await turn._search_material(request)

    one, two = asyncio.run(searches())
    assert '<source id="10" status="omitted"/>' in one["sources"] and one["omitted"] > 0
    assert first[9].text in two["sources"] and '<source id="10"' in two["sources"]
    assert two["already_shown"] == [1] and first[0].text not in two["sources"]
    cut = one["clipped"]
    assert len(cut) == turn.record_searches[0]["clipped"] == 1 and "clipped" not in two
    assert first[cut[0] - 1].text not in one["sources"] and f'<source id="{cut[0]}"' in one["sources"]
    assert [row["omitted"] for row in turn.record_searches] == [one["omitted"], 0]
    assert len(turn.items) == 10


def test_a_search_with_only_known_matches_says_so_and_an_empty_one_does_not():
    source = _long_source(1)
    turn = _turn_for_retrieval()
    turn._retrieve_material = AsyncMock(side_effect=[[source], [source], []])
    request = SEARCH

    async def searches():
        return [await turn._search_material(request) for _ in range(3)]

    _one, repeated, nothing = asyncio.run(searches())
    assert repeated == {"sources": dt.ALL_SHOWN, "omitted": 0, "already_shown": [1]}
    assert nothing == {"sources": '<sources status="empty"/>', "omitted": 0}


def test_a_contract_mismatch_leaves_the_search_and_the_turn():
    from tm.host.ports import BridgeFatalError

    turn = _turn_for_retrieval()
    turn.owner._bridge_retrieve = AsyncMock(side_effect=BridgeFatalError("unsupported_schema_version"))
    with pytest.raises(BridgeFatalError):
        asyncio.run(turn._search_material(SEARCH))
    assert turn.record_searches[0]["error"] == "unsupported_schema_version"


@pytest.mark.parametrize("arm, enabled, offered", [
    ({}, True, True), ({"retrieval": "off"}, True, False), ({}, False, False),
])
def test_search_is_offered_only_when_it_can_run(arm, enabled, offered):
    from tm.infra.prompt_registry import PromptRegistry

    turn = _turn_for_retrieval(**arm)
    turn.prompts = PromptRegistry()
    turn.valves.enable_retrieval = enabled
    turn.valves.inject_global_notation = False
    assert (turn._planner_context().search is not None) is offered


def test_writer_keeps_the_sources_the_plan_cites_before_the_rest():
    from tm.infra.prompt_registry import PromptRegistry
    from tm.services.dialogue_writer import CourseNotation, build_writer_messages, plan_source_ids

    items = [_long_source(n) for n in range(1, 31)]
    plan = _plan("定义 [27]；条件 [14, 22]；复述 [27]", basis="[material 4]；[point 1]")
    assert plan_source_ids(plan) == (27, 14, 22, 4)
    arm = EffectiveArm(arm="a")
    request = build_writer_messages(plan, [], "问题", items, CourseNotation(), arm,
                                    prompts=PromptRegistry())
    for number in (27, 14, 22):
        assert number in request.source_ids and items[number - 1].text in request.sources
    # Ids keep their positions, whatever the filling order was.
    assert [n for n in range(1, 31) if f'<source id="{n}"' in request.sources] == list(range(1, 31))
    assert '<source id="30" status="omitted"/>' in request.sources


@pytest.mark.parametrize("notes, cited", [
    ("推导见 [21]–[24]", (21, 22, 23, 24)),
    ("推导见 [21]-[24]，定义 [3]", (21, 22, 23, 24, 3)),
    ("[21–23, 7]", (21, 22, 23, 7)),
    ("[2] 至 [4]", (2, 3, 4)),
    ("[4]-[2]", (4, 2)),                   # not a range: both ends still count
    ("[1]–[900000000]", (1, 900000000)),   # not expanded
])
def test_a_cited_range_counts_every_source_in_it(notes, cited):
    from tm.services.dialogue_writer import plan_source_ids

    assert plan_source_ids(_plan(notes)) == cited


def test_the_turn_records_cited_sources_the_writer_lost_or_got_in_part():
    from tm.infra.prompt_registry import PromptRegistry
    from tm.services.dialogue_writer import CourseNotation, build_writer_messages, plan_source_ids

    items = [_long_source(n) for n in range(1, 31)]
    plan = _plan("整段推导 [21]–[30]")
    request = build_writer_messages(plan, [], "问题", items, CourseNotation(),
                                    EffectiveArm(arm="a"), prompts=PromptRegistry())
    whole = [n for n in plan_source_ids(plan) if items[n - 1].text in request.sources]
    assert whole == list(range(21, 21 + len(whole))) and len(whole) >= 5
    # The passage after the last whole one is cut short; nothing uncited took its room.
    assert request.clipped_ids == (21 + len(whole),)
    assert request.source_ids == (*whole, *request.clipped_ids)
