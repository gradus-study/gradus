"""The planner's run and its bounded tools (offline, fake gateway)."""

import asyncio
import json
import re
from types import SimpleNamespace

import httpx2
from plans import is_plan, item, teaching_plan
import pytest
from virtual_time import run_virtual

from tm.infra.model_gateway import ModelGateway
from tm.infra.model_json import parse_json_object
from tm.infra.prompt_registry import PromptRegistry
from tm.infra.registry import ModelRegistry
from tm.services import dialogue_planner as dp
from tm.services.calculation import InvalidProblem
from tm.services.calculation.syntax import BINDERS, FUNCTIONS
from tm.services.calculation.types import Evidence, Result
from tm.services.dialogue_arms import EffectiveArm
from tm.services.plan_drafting import OUTLINE, SUBMIT

PROMPTS = PromptRegistry()


def situation_ids(prompts=PROMPTS):
    return [page for page in dp.wiki_pages(prompts) if not page.startswith("T")]

GOOD = teaching_plan("Samples of f and f+fs coincide; fs: sampling frequency")


def plan(notes=GOOD["points"][0]["notes"][0]["note"], **fields):
    return teaching_plan(notes, **fields)


def _registry():
    provider = {"p": {"base_url": "http://stub/v1", "api_key_fallback": "k"}}
    return ModelRegistry({"providers": provider, "models": [
        {"id": "resp", "provider": "p", "model": "resp-wire"},
        {"id": "chat", "provider": "p", "model": "chat-wire", "protocol": "chat"},
        {"id": "json-chat", "provider": "p", "model": "jc", "protocol": "chat", "tools": False},
        {"id": "json-resp", "provider": "p", "model": "jr", "tools": False},
    ]})


HANG = "hang"  # a scripted reply that never arrives within the test budget


def names_search(choice):
    """Whether a ``tool_choice`` of either protocol names the search."""
    return isinstance(choice, dict) and dp.SEARCH_TOOL_NAME in (choice.get("name"), (choice.get("function") or {}).get("name"))


def answers_without_search(reply):
    """Whether a scripted reply comes back without a search; a failure or a hang would come whatever was asked."""
    return (isinstance(reply, tuple) and reply[1] is None and isinstance(reply[0], dict)
            and not any((c.get("function") or {}).get("name") == dp.SEARCH_TOOL_NAME
                        for c in reply[0].get("tool_calls") or []))


class FakeGateway:
    """Scripted gateway: each call pops the next reply; usage is one token pair per call.

    Like a provider, it answers a ``tool_choice`` that names the search with a search, before the scripted
    reply when that is something else; ``obeys_choice=False`` is a relay that passes the choice by.
    """

    def __init__(self, replies, delay=0.0, *, obeys_choice=True):
        self.registry = _registry()
        self.replies = list(replies)
        self.calls = []
        self.delay = delay
        self.obeys_choice = obeys_choice
        self._pending = None

    def take_usage(self):
        value, self._pending = self._pending, None
        return value

    async def _next(self, name, args, kwargs):
        self.calls.append((name, args, kwargs))
        self._pending = {"prompt_tokens": 10, "completion_tokens": 3}
        if self.delay:
            await asyncio.sleep(self.delay)  # noqa: TID251 -- run_virtual drives the page-call budget test.
        if (self.obeys_choice and names_search(kwargs.get("tool_choice"))
                and answers_without_search(self.replies[0] if self.replies else None)):
            return search_call(FORCED_REQUEST, "chat" if name == "chat_tools" else "responses", "forced_search")
        reply = self.replies.pop(0)
        if reply == HANG:
            await asyncio.Event().wait()
        return reply

    async def responses_tools(self, *args, **kwargs):
        return await self._next("responses_tools", args, kwargs)

    async def chat_tools(self, *args, **kwargs):
        return await self._next("chat_tools", args, kwargs)

    async def chat(self, *args, **kwargs):
        return await self._next("chat", args, kwargs)

    async def responses(self, *args, **kwargs):
        return await self._next("responses", args, kwargs)


def planned_calls(plan, call_id):
    """The calls that write ``plan`` and submit it, as ``(name, call id, arguments)``."""
    return [(OUTLINE, call_id, json.dumps(plan, ensure_ascii=False)), (SUBMIT, call_id + "_submit", "{}")]


def responses_call(arguments, call_id="call_1"):
    """One call with these arguments, or the two that hand in a plan."""
    if is_plan(arguments):
        calls = planned_calls(arguments, call_id)
        return ({"output": [{"type": "function_call", "id": "fc_" + ident, "call_id": ident, "name": name,
                             "arguments": args, "status": "completed"} for name, ident, args in calls],
                 "tool_calls": [{"id": ident, "type": "function", "function": {"name": name, "arguments": args}}
                                for name, ident, args in calls]}, None)
    args = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    item = {"type": "function_call", "id": "fc_1", "call_id": call_id, "name": "a_tool",
            "arguments": args, "status": "completed"}
    return ({"output": [{"type": "reasoning", "id": "rs_1", "summary": []}, item],
             "tool_calls": [{"id": call_id, "type": "function",
                             "function": {"name": "a_tool", "arguments": args}}]}, None)


def chat_call(arguments, call_id="call_1"):
    if is_plan(arguments):
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": ident, "type": "function", "function": {"name": name, "arguments": args}}
            for name, ident, args in planned_calls(arguments, call_id)]}, None
    args = json.dumps(arguments, ensure_ascii=False)
    function = {"name": "a_tool", "arguments": args}
    call = {"id": call_id, "type": "function", "function": function}
    return {"role": "assistant", "content": None, "tool_calls": [call]}, None


def arm(model="resp"):
    return EffectiveArm(arm="a", planner_model=model)


HISTORY = [{"role": "user", "content": "为什么采样前要抗混叠滤波？"},
           {"role": "assistant", "content": "你觉得信号进数字滤波器前经过了什么？"},
           {"role": "system", "content": "ignored"}]


def run_async(awaitable):
    return asyncio.run(awaitable)


def run(gateway, model="resp", *, runner=run_async, **context):
    ctx = dp.PlannerContext(gateway=gateway, prompts=PROMPTS, **context)
    return runner(dp.run_planner(arm(model), HISTORY, "经过了采样", ctx))


# ── schema ↔ prompt ───────────────────────────────────────────────────────────────


LATEX_CASES = [r"$\theta$", r"$a \times b$", r"$\nabla f$", r"$\underline{x}$", r"$\tau$",
               r"$\text{s}$", r"$\nu \neq \rho$", r"$\left( x \right)$", r"$\uparrow$",
               r"$\omega_0 = 2\pi f$, $\theta$"]


@pytest.mark.parametrize("latex", LATEX_CASES)
def test_parse_json_object_keeps_single_backslash_latex(latex):
    raw = '{"content_notes": "%s", "ahead": ["%s"]}' % (latex, latex)
    assert parse_json_object(raw) == {"content_notes": latex, "ahead": [latex]}


def test_parse_json_object_keeps_intended_escapes():
    parsed = parse_json_object('{"a": "第一\\n第二", "b": "a\\n1"}')
    assert parsed == {"a": "第一\n第二", "b": "a\n1"}
    # A real line break before CJK survives next to LaTeX that forces the repair.
    mixed = parse_json_object('{"a": "$\\theta$\\n第二", "b": "\\u4e2d \\"q\\""}')
    assert mixed == {"a": "$\\theta$\n第二", "b": '中 "q"'}
    # Correctly escaped LaTeX is untouched.
    assert parse_json_object('{"a": "$\\\\theta$"}') == {"a": "$\\theta$"}


def test_parse_json_object_handles_fences_prose_and_latex():
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('好的：{"a": "x"} 以上') == {"a": "x"}
    assert parse_json_object(r'{"a": "$\omega_0$"}') == {"a": r"$\omega_0$"}
    latex = r"$\frac{1}{2}$ and \beta"
    assert parse_json_object('{"a": "%s"}' % latex) == {"a": latex}
    assert parse_json_object("no json") is None
    assert parse_json_object("[1, 2]") is None


def page_call(page, protocol="responses", call_id="page_1"):
    reply, error = (chat_call({"id": page}, call_id) if protocol == "chat"
                    else responses_call({"id": page}, call_id))
    reply["tool_calls"][0]["function"]["name"] = dp.PAGE_TOOL_NAME
    if protocol != "chat":
        reply["output"][-1]["name"] = dp.PAGE_TOOL_NAME
    return reply, error


def test_page_budget_counts_each_call_and_strips_comments():
    reader = dp.WikiReader(PROMPTS)
    first = reader.invoke('{"id":"A1"}')
    assert first["id"] == "A1" and "<!--" not in first["text"]
    assert reader.invoke('{"id":"unknown"}')["available_ids"] == situation_ids()
    assert "limit" in reader.invoke('{"id":"T1"}')["error"]
    assert reader.opened == ["A1"] and reader.calls == 3


def test_page_ids_come_from_the_configured_wiki_directory(tmp_path):
    directory = tmp_path / "prompts/dialogue/planner/wiki"
    directory.mkdir(parents=True)
    for name in ("index", "Z42-a-new-situation", "T9-a-linked-technique"):
        (directory / (name + ".md")).write_text("<!-- version: 1 -->\nPage\n")
    prompts = PromptRegistry(tmp_path)
    assert dp.wiki_pages(prompts) == {
        "T9": "T9-a-linked-technique", "Z42": "Z42-a-new-situation"}
    assert dp.WikiReader(prompts).invoke('{"id":"Z42"}')["text"] == "Page\n"
    assert dp.WikiReader(prompts).invoke('{"id":"unknown"}')["available_ids"] == ["Z42"]


@pytest.mark.parametrize("page", ["T1", "T2", "T3", "T4"])
def test_linked_technique_pages_are_openable_but_absent_from_index(page):
    assert not re.search(r"\b" + page + r"\b", PROMPTS.get(dp.INDEX_ASSET))
    result = dp.WikiReader(PROMPTS).invoke(json.dumps({"id": page}))
    assert result["id"] == page and result["text"].strip()
    assert "<!--" not in result["text"]


@pytest.mark.parametrize("page", [f"N{i}" for i in range(1, 9)]
                         + [f"S{i}" for i in range(1, 11)])
def test_retired_page_ids_return_only_situation_ids(page):
    result = dp.WikiReader(PROMPTS).invoke(json.dumps({"id": page}))
    assert "Unknown page id" in result["error"]
    assert set(result["available_ids"]) == {
        "A1", "A2", "A3", "A4", "A5", "A6", "A8", "B1", "B2", "B3",
        "C1", "C2", "C3", "C4", "D1", "D2", "D3", "D4", "D5", "E1"}


@pytest.mark.parametrize("arguments", ['{}', '{"id":[]}', '{"id":"A1","extra":1}', 'oops'])
def test_bad_page_arguments_return_available_ids(arguments):
    assert dp.WikiReader(PROMPTS).invoke(arguments)["available_ids"] == situation_ids()


@pytest.mark.parametrize("model", ["resp", "chat", "json-chat", "json-resp"])
def test_index_is_resident_and_reading_pages_is_optional(model):
    submit = chat_call if model == "chat" else responses_call
    gateway = FakeGateway([(json.dumps(GOOD), None)] if model.startswith("json")
                          else [submit(GOOD)])
    result = run(gateway, model=model, reply_language="zh-TW")
    assert isinstance(result, dp.PlannerResult) and result.attempts == 1
    assert result.wiki_opened == ()
    _, args, kwargs = gateway.calls[0]
    system = kwargs["instructions"] if model == "resp" else args[3][0]["content"]
    assert PROMPTS.get(dp.INDEX_ASSET) in system and "{{wiki_index}}" not in system
    assert PROMPTS.get("dialogue/planner/wiki/A1-first-contact").strip() not in system
    assert "<reply_language>zh-TW</reply_language>" in str(args[3])
    assert ("open_page, search_material, check_calculation, read_earlier_turn, read_learner_record and turn_picture are unavailable" in system) == model.startswith("json")
    assert "<!--" not in system


def test_empty_reply_language_omits_the_runtime_tag():
    gateway = FakeGateway([responses_call(GOOD)])
    run(gateway, reply_language="")
    assert "<reply_language>" not in gateway.calls[0][1][3][0]["content"]


@pytest.mark.parametrize("may_hand_off", [False, True])
def test_json_mode_prompt_has_the_handoff_field_only_when_allowed(may_hand_off):
    gateway = FakeGateway([(json.dumps(GOOD), None)])
    assert isinstance(run(gateway, model="json-chat", may_hand_off=may_hand_off), dp.PlannerResult)
    system = gateway.calls[0][1][3][0]["content"]
    assert "{{" not in system
    for words in ("<handoff>", "- `handoff`:", "academic_affairs", "handoff_request"):
        assert (words in system) is may_hand_off, words


def test_disallowed_handoff_is_absent_from_tools_and_schema():
    outline = dp.outline_tool_definition("responses", may_hand_off=False)
    fill = dp.fill_tool_definition("responses", may_hand_off=False)
    outline_schema = outline["parameters"]
    fill_schema = fill["parameters"]
    assert outline_schema["properties"]["handoff"] == {
        "type": "string", "enum": ["none"], "description": "none: this turn is taught here."
    }
    assert "handoff_request" not in outline_schema["properties"]
    assert "handoff_request" not in fill_schema["properties"]
    text = json.dumps([outline, fill], ensure_ascii=False)
    assert all(word not in text for word in ("<handoff>", "academic_affairs", "handoff_request"))


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_third_page_is_refused_without_interrupting_submission(protocol, caplog):
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([page_call(page, protocol, f"p{i}") for i, page in
                           enumerate(["A1", "D2", "T1"])] + [submit(GOOD)])
    with caplog.at_level("INFO", logger=dp.__name__):
        result = run(gateway, model="chat" if protocol == "chat" else "resp")
    assert isinstance(result, dp.PlannerResult) and result.attempts == 4
    assert result.wiki_opened == ("A1", "D2")
    assert "Wiki page limit" in str(gateway.calls[-1])
    assert "planner_wiki_opened ids=A1,D2" in caplog.text
    for _, args, kwargs in gateway.calls:
        system = kwargs.get("instructions", args[3][0].get("content", ""))
        assert PROMPTS.get(dp.INDEX_ASSET) in system


def test_budget_is_not_reset_by_a_refused_plan_or_a_new_run():
    reader = dp.WikiReader(PROMPTS)
    bad = plan(points=[item("1", "a point", "[wiki A3]")])
    result = run(FakeGateway([page_call("A1"), responses_call(bad),
                              page_call("T1"), page_call("A3"), responses_call(GOOD)]),
                 wiki=reader)
    assert isinstance(result, dp.PlannerResult) and result.wiki_opened == ("A1", "T1")
    second = FakeGateway([page_call("E1"), responses_call(GOOD)])
    assert isinstance(run(second, wiki=reader), dp.PlannerResult)
    assert reader.opened == ["A1", "T1"] and "Wiki page limit" in str(second.calls[-1])


def test_repeated_calls_are_bounded_even_without_a_deadline():
    # Seventeen tool exchanges, then two replies that call none of the tools left.
    result = run(FakeGateway([page_call("A1")] * 20))
    assert isinstance(result, dp.PlannerFailure) and result.attempts == 19
    assert result.detail == "no_plan_call"


@pytest.mark.parametrize("reply,reason", [(({}, "upstream"), "call_failed"), (HANG, "timeout")])
def test_gateway_failures_keep_fallback(reply, reason, monkeypatch):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    result = run(FakeGateway([reply] * 3), call_timeout=0.01)
    assert isinstance(result, dp.PlannerFailure) and result.reason == reason


def test_unknown_model_never_calls_gateway():
    gateway = FakeGateway([])
    result = run(gateway, model="unknown")
    assert isinstance(result, dp.PlannerFailure) and result.reason == "model_unavailable"
    assert gateway.calls == []


def test_total_budget_includes_page_calls():
    result = run(FakeGateway([page_call("A1"), responses_call(GOOD)], delay=0.02),
                 budget_seconds=0.03, runner=run_virtual)
    assert isinstance(result, dp.PlannerFailure) and result.reason == "timeout"


@pytest.mark.parametrize("protocol", ["chat", "responses"])
def test_calculation_tool_definition_has_protocol_shape_and_one_claim_form(protocol):
    tool = dp.calculation_tool_definition(protocol)
    assert tool["function"]["name"] == dp.CALCULATION_TOOL_NAME if protocol == "chat" else (
        tool["name"] == dp.CALCULATION_TOOL_NAME)
    schema = tool["function"]["parameters"] if protocol == "chat" else tool["parameters"]
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"] == list(schema["properties"]) == ["lhs", "op", "rhs", "vars"]
    serialized = json.dumps(schema)
    assert not any(token in serialized for token in ('"oneOf"', '"prefixItems"', '"const"'))
    domain = schema["properties"]["vars"]["additionalProperties"]
    assert domain["type"] == ["string", "array"]
    assert domain["items"] == {"type": ["string", "number"]}
    assert "numeric a<b" in domain["description"]
    assert (domain["minItems"], domain["maxItems"]) == (3, 4)
    assert all(ending in domain["description"] for ending in ('"-oo"', '"oo"', '"(]"', '"[)"', '"[]"'))


def test_calculation_tool_description_functions_match_syntax_whitelist():
    description = dp.calculation_tool_definition("responses")["description"]
    named = {
        "mat", "mmul", "mpow", "det", "inv", "integrate", "summ", "limit",
        "diff", "taylor", "residue",
    }
    assert named <= FUNCTIONS.keys() | BINDERS
    assert all(name in description for name in named)
    assert len(description.split()) <= 120


def test_calculation_checker_reports_a_format_error_from_the_verifier_without_a_slot():
    checker = dp.CalculationChecker(verify_fn=lambda *args, **kwargs:
                                    (_ for _ in ()).throw(InvalidProblem("syntax")))
    result = run_async(checker.invoke('{"lhs":"1","op":"=","rhs":"1","vars":{}}'))
    assert "reason_code: syntax" in result["error"]
    assert checker.calls == 0 and checker.format_errors == 1


def test_calculation_checker_maps_verdict_and_marks_sampling():
    checker = dp.CalculationChecker(verify_fn=lambda *args, **kwargs: Result(
        "成立", (Evidence("numeric", "成立", "3 points agree", "sampling"),)))
    result = run_async(checker.invoke(
        '{"kind":"eq","lhs":"x","rhs":"x","vars":{"x":"real"}}'))
    assert result["verdict"] == "holds"
    assert result["evidence"][0]["method"] == "sampling"
    assert "sampling, not a proof" in result["evidence"][0]["detail"]


def test_calculation_checker_failure_evidence_contains_difference():
    checker = dp.CalculationChecker(verify_fn=lambda *args, **kwargs: Result(
        "不成立", (Evidence("sympy", "不成立", "identity: difference = 3"),)))
    result = run_async(checker.invoke(
        '{"kind":"eq","lhs":"x","rhs":"x+3","vars":{"x":"real"}}'))
    assert result["verdict"] == "fails"
    assert "difference = 3" in result["evidence"][0]["detail"]


def test_calculation_checker_budget_maps_to_cannot_tell():
    checker = dp.CalculationChecker(verify_fn=lambda *args, **kwargs:
                                    (_ for _ in ()).throw(AssertionError("not called")))
    result = run_async(checker.invoke(
        '{"kind":"eq","lhs":"x","rhs":"x","vars":{"x":"real"}}',
        deadline=-1.0))
    assert result["verdict"] == "cannot tell"
    assert checker.calls == 1


def test_calculation_tool_can_be_called_before_plan_in_responses():
    problem = {"kind": "eq", "lhs": "x", "rhs": "x", "vars": {"x": "real"}}
    calculation, _ = responses_call(problem, "calc_1")
    calculation["tool_calls"][0]["function"]["name"] = dp.CALCULATION_TOOL_NAME
    calculation["output"][-1]["name"] = dp.CALCULATION_TOOL_NAME
    gateway = FakeGateway([(calculation, None), responses_call(GOOD)])
    checker = dp.CalculationChecker(verify_fn=lambda *args, **kwargs:
                                    Result("成立", (Evidence("sympy", "成立", "identity"),)))
    result = run(gateway, calculation=checker)
    assert isinstance(result, dp.PlannerResult)
    assert result.plan.said() == GOOD["points"][0]["notes"][0]["note"]
    assert result.calculation_checks[0]["verdict"] == "holds"
    replay = gateway.calls[1][1][3]
    assert any(item.get("type") == "function_call_output"
               and '"holds"' in item.get("output", "") for item in replay)


def test_calculation_tool_is_omitted_when_disabled():
    gateway = FakeGateway([responses_call(GOOD)])
    result = run(gateway, calculation_enabled=False)
    assert isinstance(result, dp.PlannerResult)
    tools = gateway.calls[0][2]["tools"]
    assert dp.CALCULATION_TOOL_NAME not in {
        (tool.get("function") or {}).get("name", tool.get("name")) for tool in tools}


def calculation_call(problem, protocol="responses", call_id="calc_1"):
    reply, error = (chat_call(problem, call_id) if protocol == "chat"
                    else responses_call(problem, call_id))
    reply["tool_calls"][0]["function"]["name"] = dp.CALCULATION_TOOL_NAME
    if protocol != "chat":
        reply["output"][-1]["name"] = dp.CALCULATION_TOOL_NAME
    return reply, error


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_disabled_calculation_is_an_auxiliary_exchange(protocol):
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([calculation_call({}, protocol, f"calc_{i}") for i in range(3)]
                          + [submit(plan(points=[item("1", "")])), submit(GOOD)])
    checker = dp.CalculationChecker(verify_fn=lambda *a, **kw: pytest.fail("disabled"))
    result = run(gateway, model="chat" if protocol == "chat" else "resp",
                 calculation=checker, calculation_enabled=False)
    assert isinstance(result, dp.PlannerResult) and result.attempts == 5
    assert checker.calls == 0 and result.calculation_checks == ()
    assert ("Calculation checks are unavailable this turn; continue from your derivation."
            in str(gateway.calls[-1]))


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_auxiliary_budget_leaves_two_submissions_after_calculation_refusal(protocol):
    problem = {"kind": "eq", "lhs": "x+1", "rhs": "1+x", "vars": {"x": "real"}}
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([
        page_call("A1", protocol, "page_1"),
        calculation_call(problem, protocol, "calc_1"),
        page_call("T1", protocol, "page_2"),
        calculation_call(problem, protocol, "calc_2"),
        calculation_call(problem, protocol, "calc_3"),
        calculation_call(problem, protocol, "calc_4"),
        submit(plan(points=[item("1", "")]), "submit_1"), submit(GOOD, "submit_2"),
    ])
    verified = []

    def verify_stub(problem, **kwargs):
        verified.append(problem)
        return Result("成立", (Evidence("sympy", "成立", "difference = 0"),))

    checker = dp.CalculationChecker(verify_fn=verify_stub)
    result = run(gateway, model="chat" if protocol == "chat" else "resp", calculation=checker)
    assert isinstance(result, dp.PlannerResult) and result.attempts == 8
    assert result.wiki_opened == ("A1", "T1")
    assert len(verified) == 3 and checker.calls == 4
    assert result.calculation_checks[-1]["reason_code"] == "call_limit"
    assert "Calculation check limit" in str(gateway.calls[-2])
    assert [row["outcome"] for row in result.revisions] == ["changed", "refused", "changed", "submitted"]


@pytest.mark.parametrize("remaining", [0, 5, 10, 10.25, 16, 30, None])
def test_calculation_reserves_planner_budget_and_keeps_cascade_cap(monkeypatch, remaining):
    monkeypatch.setattr(dp, "time", SimpleNamespace(monotonic=lambda: 100.0))
    observed = []

    def verify_stub(problem, **kwargs):
        observed.append(kwargs)
        return Result("成立", ())

    checker = dp.CalculationChecker(verify_fn=verify_stub)
    result = run_async(checker.invoke(
        '{"kind":"eq","lhs":"1","rhs":"1","vars":{}}',
        deadline=100 + remaining if remaining is not None else None))
    if remaining is not None and remaining <= 10:
        assert observed == [] and result["verdict"] == "cannot tell"
        assert result["evidence"][0]["detail"] == "planner budget reserved"
    else:
        available = remaining - 10 if remaining is not None else float("inf")
        assert observed == [{"timeout_seconds": min(5, available),
                             "symbolic_budget_seconds": min(8, available)}]


def test_calculation_outer_timeout_preserves_reserved_time(monkeypatch):
    monkeypatch.setattr(dp, "time", SimpleNamespace(monotonic=lambda: 100.0))
    timeouts = []

    class Timeout:
        async def __aenter__(self):
            raise TimeoutError

        async def __aexit__(self, *args):
            pass

    def timeout(seconds):
        timeouts.append(seconds)
        return Timeout()

    monkeypatch.setattr(dp.asyncio, "timeout", timeout)
    result = run_async(dp.CalculationChecker(verify_fn=lambda *a, **kw: pytest.fail("timed out")).invoke(
        '{"lhs":"1","op":"=","rhs":"1","vars":{}}', deadline=112.0))
    assert timeouts == [2.0] and result["verdict"] == "cannot tell"
    assert result["evidence"][0]["detail"] == "calculation timed out"


@pytest.mark.parametrize("error", [None, InvalidProblem("EXPRESSIONSECRET"),
                                  ValueError("EXPRESSIONSECRET")])
def test_calculation_logs_and_turn_records_only_metadata(caplog, error):
    from unittest.mock import Mock

    from tm.services import dialogue_turn as dt

    secret = "EXPRESSIONSECRET"
    problem = {"kind": "eq", "lhs": secret + "+1", "rhs": "1+" + secret,
               "vars": {secret: "real"}, "category": "RAW_PROBLEM_SECRET"}

    def verify_stub(*args, **kwargs):
        if error:
            raise error
        return Result("成立", (Evidence("sympy", "成立", secret),))

    checker = dp.CalculationChecker(verify_fn=verify_stub)
    gateway = FakeGateway([calculation_call(problem, call_id=f"calc_{i}") for i in range(4)]
                          + [responses_call(GOOD)])
    with caplog.at_level("INFO", logger=dp.__name__):
        result = run(gateway, calculation=checker)
    assert isinstance(result, dp.PlannerResult)
    turn = dt._Turn(SimpleNamespace(valves=SimpleNamespace(), _log=Mock()),
                    None, arm(), None)
    turn._log_plan("plan", result)
    records = json.dumps([checker.checks, result.calculation_checks, turn.record])
    assert secret not in records + caplog.text
    assert "RAW_PROBLEM_SECRET" not in records + caplog.text
    assert len(checker.checks) == 4
    for check in checker.checks:
        assert set(check) == {"kind", "verdict", "reason_code", "seconds",
                              "variable_count", "expression_chars"}
        assert check["kind"] == "eq" and check["variable_count"] == 1
        assert check["expression_chars"] == len(problem["lhs"]) + len(problem["rhs"])
    assert checker.checks[-1]["reason_code"] == (
        "format_limit" if isinstance(error, InvalidProblem) else "call_limit")


def test_malformed_calculation_metadata_never_copies_invalid_kind():
    checker = dp.CalculationChecker(verify_fn=lambda *a, **kw:
                                    (_ for _ in ()).throw(InvalidProblem("kind")))
    run_async(checker.invoke('{"kind":"PRIVATE_KIND","lhs":"SECRET"}'))
    run_async(checker.invoke("SECRET"))
    assert checker.checks[0]["kind"] == "unknown"
    assert checker.checks[0]["reason_code"] == "missing_op"
    assert checker.checks[1]["reason_code"] == "problem_type"
    assert "SECRET" not in repr(checker.checks) and "PRIVATE_KIND" not in repr(checker.checks)


def test_real_determinant_counterexample_has_signed_difference_without_proof_warning():
    problem = {"kind": "eq", "lhs": "det(mat([[a,b,c],[b,c,a],[c,a,b]]))",
               "rhs": "a**3+b**3+c**3-3*a*b*c", "vars": dict.fromkeys("abc", "real")}
    result = run_async(dp.CalculationChecker().invoke(json.dumps(problem)))
    assert result["verdict"] == "fails"
    numeric = next(row for row in result["evidence"] if row["engine"] == "numeric")
    assert "counterexample" in numeric["detail"] and "difference=" in numeric["detail"]
    assert float(numeric["detail"].split("difference=")[1]) > 0
    assert "not a proof" not in json.dumps(result)


#: What a planner searches for when it is made to search first and the script has no search of its own.
FORCED_REQUEST = {"material": "reference", "content": "A textbook definition of aliasing"}
SEARCH_REQUEST = {"material": "reference", "content": "Find an independent reference for the derivation", "criteria": {
    "content_types": ["证明"], "discipline": None}}


def search_call(request=SEARCH_REQUEST, protocol="responses", call_id="search_1"):
    reply, error = (chat_call(request, call_id) if protocol == "chat"
                    else responses_call(request, call_id))
    reply["tool_calls"][0]["function"]["name"] = dp.SEARCH_TOOL_NAME
    if protocol != "chat":
        reply["output"][-1]["name"] = dp.SEARCH_TOOL_NAME
    return reply, error


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_search_tool_passes_request_and_material_to_planner(protocol):
    seen = []

    async def search(request):
        seen.append(request)
        return {"sources": '<sources><source id="1">[学生课程用的·答案] fact</source></sources>'}

    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([search_call(protocol=protocol), submit(plan(points=[item("1", "fact [1]", "[material 1]")]))])
    result = run(gateway, model="chat" if protocol == "chat" else "resp", search=search)
    assert isinstance(result, dp.PlannerResult)
    assert seen[0].content == SEARCH_REQUEST["content"]
    assert seen[0].criteria.content_types == ("证明",)
    assert "[学生课程用的·答案] fact" in str(gateway.calls[-1])
    tools = gateway.calls[0][2]["tools"]
    tool = next(t.get("function", t) for t in tools
                if t.get("function", t)["name"] == dp.SEARCH_TOOL_NAME)
    assert "include_answer" not in str(tool)
    assert result.plan.said() == "fact [1]"


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_fourth_search_is_refused_and_still_allows_submission(protocol):
    from unittest.mock import AsyncMock

    search = AsyncMock(return_value={"sources": "none"})
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([search_call(protocol=protocol, call_id=f"s{i}") for i in range(4)]
                          + [submit(GOOD)])
    assert isinstance(run(gateway, model="chat" if protocol == "chat" else "resp", search=search),
                      dp.PlannerResult)
    assert search.await_count == 3
    assert "search limit reached" in str(gateway.calls[-1])
    assert "Submit the plan now" in str(gateway.calls[-1])


@pytest.mark.parametrize("exception", [RuntimeError, TimeoutError])
def test_failed_search_does_not_prevent_plan(exception):
    async def search(request):
        raise exception("synthetic")

    gateway = FakeGateway([search_call(), responses_call(GOOD)])
    assert isinstance(run(gateway, search=search), dp.PlannerResult)
    assert dp.SEARCH_FAILED in str(gateway.calls[-1])


def test_search_timeout_reserves_submission_time_before_the_limit(monkeypatch):
    # Without time for waiting on tools, the run's limit is its budget.
    monkeypatch.setattr(dp, "TOOL_WAIT_SECONDS", 0.0)

    async def search(request):
        await asyncio.Event().wait()

    gateway = FakeGateway([search_call(), responses_call(GOOD)])
    result = run(gateway, search=search, budget_seconds=10.05, runner=run_virtual)
    assert isinstance(result, dp.PlannerResult)
    assert result.latency_seconds < 1
    assert dp.SEARCH_FAILED in str(gateway.calls[-1])


@pytest.mark.parametrize("model", ["json-chat", "json-resp"])
def test_json_mode_does_not_search(model):
    from unittest.mock import AsyncMock

    search = AsyncMock()
    gateway = FakeGateway([(json.dumps(GOOD), None)])
    assert isinstance(run(gateway, model=model, search=search), dp.PlannerResult)
    search.assert_not_awaited()
    user = gateway.calls[0][1][3][1]["content"]
    assert dp.SEARCH_UNAVAILABLE in user and "search_material" not in user


def tool_names(gateway):
    return [t.get("function", t)["name"] for t in gateway.calls[0][2]["tools"]]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_the_first_message_says_whether_search_is_possible(protocol):
    async def search(request):
        raise AssertionError("not called")

    submit = chat_call if protocol == "chat" else responses_call
    model = "chat" if protocol == "chat" else "resp"
    able, unable = FakeGateway([submit(GOOD)]), FakeGateway([submit(GOOD)])
    run(able, model=model, search=search)
    run(unable, model=model)
    assert dp.NOT_SEARCHED in able.calls[0][1][3][-1]["content"]
    assert dp.SEARCH_TOOL_NAME in tool_names(able)
    assert dp.SEARCH_UNAVAILABLE in unable.calls[0][1][3][-1]["content"]
    assert dp.SEARCH_TOOL_NAME not in tool_names(unable)


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_a_contract_mismatch_is_not_a_failed_search(protocol):
    from tm.host.ports import BridgeFatalError

    async def search(request):
        raise BridgeFatalError("unsupported_schema_version")

    gateway = FakeGateway([search_call(protocol=protocol)])
    with pytest.raises(BridgeFatalError):
        run(gateway, model="chat" if protocol == "chat" else "resp", search=search)


def test_every_search_request_example_on_the_wiki_page_is_accepted():
    page = PROMPTS.get("dialogue/planner/wiki/T6-using-retrieved-material")
    contents = re.findall(r'^- `content`: "(.+)"$', page, re.M)
    criteria = re.findall(r"^- `criteria`: `(.+)`$", page, re.M)
    kinds = re.findall(r"^- `material`: `(\w+)`$", page, re.M)
    assert len(contents) == len(kinds) == 9 and kinds.count("from_student") == 2
    # Criteria describe a reference only; a request for the student's own material has none.
    assert len(criteria) == 7
    for kind, content in zip(kinds, contents):
        raw = {"material": kind, "content": content}
        if kind == "reference":
            raw["criteria"] = json.loads(criteria.pop(0))
        request, repairs = dp.parse_search_request(json.dumps(raw))
        assert repairs == ()
        assert request.material_kind == kind
        assert request.content == content and request.criteria.preferred_books == ()


def parsed(**changes):
    raw = {key: value for key, value in {**SEARCH_REQUEST, **changes}.items() if value is not Ellipsis}
    return dp.parse_search_request(json.dumps(raw, ensure_ascii=False))


@pytest.mark.parametrize("material", ["from_student", "reference"])
@pytest.mark.parametrize("criteria, types, reasons", [
    (..., (), []),
    (None, (), ["criteria:empty"]),
    ({}, (), []),
    ("证明", (), ["criteria:not_an_object"]),
    ({"content_types": []}, (), ["criteria.content_types:empty"]),
    ({"content_types": None, "discipline": None}, (), ["criteria.content_types:empty"]),
    ({"content_types": "证明"}, (), ["criteria.content_types:not_a_list"]),
    # What is left of the types would narrow the search more than was meant.
    ({"content_types": ["证明", "SECRET", ["x"]]}, (), ["criteria.content_types:not_in_vocabulary"]),
    ({"content_types": ["证明", "例题", "证明"]}, ("证明", "例题"), ["criteria.content_types:repeated"]),
    ({"content_types": ["证明"], "SECRET 词": 1}, ("证明",), ["criteria.(other):unknown_field"]),
    ({"content_types": ["证明"], "discipline": "math"}, ("证明",), ["criteria.discipline:not_an_object"]),
    ({"content_types": ["证明"], "discipline": {"main": "geology", "sub": None}}, ("证明",),
     ["criteria.discipline.main:not_in_vocabulary"]),
])
def test_a_criterion_that_cannot_be_used_is_dropped_and_the_search_kept(material, criteria, types, reasons):
    request, repairs = parsed(material=material, criteria=criteria)
    assert (request.content, request.material_kind) == (SEARCH_REQUEST["content"], material)
    assert request.criteria.content_types == types and request.criteria.discipline is None
    assert list(repairs) == reasons


@pytest.mark.parametrize("discipline, main, sub, reasons", [
    ({"main": "physics"}, "physics", None, []),
    ({"main": "medical", "sub": "clinical"}, "medical", "clinical", []),
    ({"main": "physics", "sub": "clinical"}, "physics", None, ["criteria.discipline.sub:not_in_vocabulary"]),
    ({"main": "medical", "sub": ["x"], "level": 1}, "medical", None,
     ["criteria.discipline.(other):unknown_field", "criteria.discipline.sub:not_in_vocabulary"]),
])
def test_the_usable_part_of_a_discipline_is_kept(discipline, main, sub, reasons):
    request, repairs = parsed(criteria={"content_types": ["证明"], "discipline": discipline})
    assert (request.criteria.discipline.main, request.criteria.discipline.sub) == (main, sub)
    assert list(repairs) == reasons


def test_a_long_description_is_cut_and_a_padded_one_stripped():
    request, repairs = parsed(content="  重结晶 " + "x" * 900)
    assert len(request.content) == 800 and request.content.startswith("重结晶 x")
    assert repairs == ("content:cut",)
    assert parsed(content=" 重结晶\n")[0].content == "重结晶" and parsed(include_answer=True)[1] == (
        "(other):unknown_field",)


@pytest.mark.parametrize("changes, reason, told", [
    ({"content": ""}, "content:missing", "content"), ({"content": " \n"}, "content:missing", "content"),
    ({"content": ["SECRET"]}, "content:not_a_string", "content"),
    ({"material": "SECRET"}, "material:not_in_vocabulary", "from_student or reference"),
    ({"material": ["SECRET"]}, "material:not_in_vocabulary", "from_student or reference"),
    ({"material": ...}, "material:missing", "from_student or reference"),
])
@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_an_unusable_request_says_what_is_wrong_and_takes_no_search(protocol, changes, reason, told):
    from unittest.mock import AsyncMock

    search = AsyncMock(return_value={"sources": "none"})
    raw = {key: value for key, value in {**SEARCH_REQUEST, **changes}.items() if value is not ...}
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([search_call(raw, protocol, call_id=f"bad{i}") for i in range(3)]
                          + [search_call(protocol=protocol, call_id=f"s{i}") for i in range(3)] + [submit(GOOD)])
    result = run(gateway, model="chat" if protocol == "chat" else "resp", search=search)
    assert isinstance(result, dp.PlannerResult) and search.await_count == 3
    transcript = str(gateway.calls[-1])
    assert "does not count" in transcript and told in transcript and "limit reached" not in transcript
    refused = [note for note in result.search_notes if note["outcome"] == "refused"]
    assert [note["reasons"] for note in refused] == [[reason]] * 3
    assert "SECRET" not in json.dumps(result.search_notes)


def test_requests_that_are_never_usable_have_their_own_limit():
    from unittest.mock import AsyncMock

    search = AsyncMock()
    gateway = FakeGateway([search_call({**SEARCH_REQUEST, "material": "library"}, call_id=f"s{i}")
                           for i in range(4)] + [responses_call(GOOD)])
    result = run(gateway, search=search)
    assert isinstance(result, dp.PlannerResult)
    search.assert_not_awaited()
    assert "Submit the plan now" in str(gateway.calls[-1])
    assert result.search_notes[-1]["reasons"] == ["material:not_in_vocabulary", "format_limit"]


def test_the_model_is_told_which_criteria_were_ignored():
    from unittest.mock import AsyncMock

    search = AsyncMock(return_value={"sources": "none"})
    asked = [{**SEARCH_REQUEST, "criteria": {"content_types": ["证明", "x"], "discipline": {"main": "law"}}},
             {**SEARCH_REQUEST, "content": "y" * 900, "criteria": {"content_types": []}}]
    gateway = FakeGateway([search_call(raw, call_id=f"s{i}") for i, raw in enumerate(asked)] + [responses_call(GOOD)])
    run(gateway, search=search)
    results = [json.loads(item["output"]) for item in gateway.calls[-1][1][3]
               if item.get("type") == "function_call_output"]
    assert results[0].pop("wiki_page")
    assert results == [{"sources": "none", "ignored": ["criteria.content_types", "criteria.discipline.main"]},
                       {"sources": "none"}]
    assert search.return_value == {"sources": "none"}


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_a_search_dropped_unread_is_noted(protocol, monkeypatch):
    from unittest.mock import AsyncMock

    model = "chat" if protocol == "chat" else "resp"
    submit = chat_call if protocol == "chat" else responses_call
    asked = {**SEARCH_REQUEST, "content": "SECRET"}

    def reasons(gateway, **context):
        result = run(gateway, model=model, **context)
        assert isinstance(result, dp.PlannerResult) and "SECRET" not in json.dumps(result.search_notes)
        assert all((note["outcome"], note["material"]) == ("not_run", "reference") for note in result.search_notes)
        return [note["reasons"] for note in result.search_notes]

    call, plan_call = search_call(asked, protocol), submit(GOOD)
    assert reasons(FakeGateway([call, plan_call])) == [["search_unavailable"]]
    search = AsyncMock(return_value={"sources": "none"})
    monkeypatch.setattr(dp._Caller, "short_of_time", lambda self: True)
    assert reasons(FakeGateway([call, plan_call]), search=search) == [["short_of_time"]]
    monkeypatch.undo()
    pages = [page_call("A1", protocol, call_id=f"p{i}") for i in range(17)]
    assert reasons(FakeGateway([*pages, call, plan_call]), search=search) == [["tool_limit"]]
    # One reply may ask for more than what is left.
    many = search_call(asked, protocol)
    first = many[0]["tool_calls"][0]
    many[0]["tool_calls"] = [{**first, "id": f"m{i}"} for i in range(2)]
    assert reasons(FakeGateway([*pages, many, plan_call]), search=search) == [["tool_limit"]] * 2
    assert search.await_count == 2


def test_the_search_notes_are_bounded():
    searcher = dp.MaterialSearch(dp.PlannerContext(gateway=None, prompts=PROMPTS))
    for _ in range(40):
        searcher.skip("{}", "tool_limit")
    assert len(searcher.notes) == 32


def test_every_request_that_did_not_run_as_written_is_in_the_turn_record():
    from unittest.mock import AsyncMock, Mock

    from tm.services import dialogue_turn as dt

    def known(request):
        return ("nothing_sent", {"sources": "Not searched"}) if request.material_kind == "from_student" else None

    broken = search_call(call_id="s2")
    broken[0]["tool_calls"][0]["function"]["arguments"] = "SECRET"
    calls = [search_call({"material": "from_student", "content": "SECRET"}, call_id="s0"),
             search_call({**SEARCH_REQUEST, "criteria": {"content_types": ["SECRET"]}}, call_id="s1"), broken,
             *(search_call(call_id=f"s{i}") for i in range(3, 6))]
    gateway = FakeGateway([*calls, responses_call(GOOD)])
    result = run(gateway, search=AsyncMock(return_value={"sources": "none"}), known_answer=known)
    turn = dt._Turn(SimpleNamespace(valves=SimpleNamespace(), _log=Mock()), None, arm(), None)
    turn._log_plan("plan", result)
    assert turn.record["plan"]["search_notes"] == [
        {"outcome": "answered_without_search", "material": "from_student", "reasons": ["nothing_sent"]},
        {"outcome": "repaired", "material": "reference", "reasons": ["criteria.content_types:not_in_vocabulary"]},
        {"outcome": "refused", "material": "", "reasons": ["arguments:not_json"]},
        {"outcome": "refused", "material": "reference", "reasons": ["call_limit"]}]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_only_what_a_search_needs_is_required(protocol):
    tool = dp.search_tool_definition(protocol)
    schema = tool.get("function", tool)["parameters"]
    assert schema["required"] == ["material", "content"]
    assert "required" not in schema["properties"]["criteria"]
    assert "leave it out for from_student" in schema["properties"]["criteria"]["description"].lower()


# ── the page on using material comes with the first search ────────────────────────

T6_TEXT = PROMPTS.get("dialogue/planner/wiki/" + dp.wiki_pages(PROMPTS)["T6"])


async def found_nothing(request):
    return {"sources": '<sources status="empty"/>', "omitted": 0}


def tool_results(gateway, protocol="responses"):
    """What each tool call returned, by call id, as the last request carries it."""
    rows = gateway.calls[-1][1][3]
    return ({row["tool_call_id"]: json.loads(row["content"]) for row in rows if row.get("role") == "tool"}
            if protocol == "chat" else
            {row["call_id"]: json.loads(row["output"]) for row in rows if row.get("type") == "function_call_output"})


def together(*calls):
    """Several tool calls in one reply."""
    first = {**calls[0][0], "output": [], "tool_calls": []}
    for reply, _error in calls:
        first["output"] += reply.get("output") or []
        first["tool_calls"] += reply["tool_calls"]
    return first, None


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_the_first_search_brings_the_page_on_using_material_once(protocol):
    submit = chat_call if protocol == "chat" else responses_call
    gateway = FakeGateway([search_call(protocol=protocol, call_id=f"s{i}") for i in range(2)] + [submit(GOOD)])
    result = run(gateway, model="chat" if protocol == "chat" else "resp", search=found_nothing)
    first, second = tool_results(gateway, protocol).values()
    assert first.pop("wiki_page") == {"id": "T6", "about": dp.ATTACHED_PAGE_LABEL, "text": T6_TEXT}
    assert "<!--" not in T6_TEXT and first == second == run_async(found_nothing(None))
    assert result.wiki_opened == () and result.t6 == "attached"


def test_an_attached_page_leaves_both_page_calls_and_all_searches():
    """Search first, then two other pages open and only the third is refused."""
    gateway = FakeGateway([search_call(call_id="s0"), page_call("A1", call_id="p1"), search_call(call_id="s1"),
                           page_call("D2", call_id="p2"), page_call("T1", call_id="p3"), search_call(call_id="s2"),
                           search_call(call_id="s3"), responses_call(GOOD)])
    result = run(gateway, search=found_nothing)
    results = tool_results(gateway)
    assert results["s0"]["wiki_page"]["id"] == "T6"
    assert results["p1"]["id"] == "A1" and results["p2"]["id"] == "D2" and "limit" in results["p3"]["error"]
    assert "sources" in results["s2"] and "limit" in results["s3"]["error"]
    assert result.wiki_opened == ("A1", "D2") and result.t6 == "attached"


def test_the_page_comes_with_a_search_after_both_page_calls_are_used():
    gateway = FakeGateway([search_call(call_id="initial"), page_call("A1", call_id="p1"),
                           page_call("D2", call_id="p2"), search_call(), responses_call(GOOD)])
    result = run(gateway, search=found_nothing)
    results = tool_results(gateway)
    assert results["initial"]["wiki_page"]["text"] == T6_TEXT
    assert "wiki_page" not in results["search_1"]
    assert result.wiki_opened == ("A1", "D2") and result.t6 == "attached"


def test_a_page_attached_by_the_first_search_is_not_attached_again():
    gateway = FakeGateway([search_call(call_id="initial"), page_call("T6", call_id="p1"),
                           search_call(), page_call("A1", call_id="p2"), page_call("D2", call_id="p3"),
                           page_call("T1", call_id="p4"),
                           responses_call(GOOD)])
    result = run(gateway, search=found_nothing)
    results = tool_results(gateway)
    assert results["initial"]["wiki_page"]["text"] == T6_TEXT
    assert "wiki_page" not in results["search_1"] and "limit" in results["p4"]["error"]
    assert result.wiki_opened == ("A1", "D2") and result.t6 == "attached"


def test_opening_the_attached_page_again_says_so_and_takes_no_call():
    gateway = FakeGateway([search_call(), page_call("T6", call_id="again"), page_call("A1", call_id="p1"),
                           page_call("D2", call_id="p2"), responses_call(GOOD)])
    result = run(gateway, search=found_nothing)
    results = tool_results(gateway)
    assert results["again"] == {"id": "T6", "note": dp.ALREADY_GIVEN_PAGE}
    assert results["p2"]["id"] == "D2" and result.wiki_opened == ("A1", "D2")


@pytest.mark.parametrize("calls, given", [
    ((search_call(call_id="s1"), search_call(call_id="s2")), ["s1"]),
    ((search_call(call_id="s1"), page_call("T6", call_id="p1")), []),
])
def test_calls_made_together_bring_the_page_once(calls, given):
    gateway = FakeGateway([together(*calls), responses_call(GOOD)])
    run(gateway, search=found_nothing)
    results = tool_results(gateway)
    assert len(results) == 2 and [k for k, v in results.items() if "wiki_page" in v] == given
    assert json.dumps(results, ensure_ascii=False).count("# T6 ") == 1


@pytest.mark.parametrize("failure", [RuntimeError, TimeoutError, "no_time", "unusable", "known"])
def test_the_page_also_comes_with_a_search_that_brings_nothing(failure, monkeypatch):
    monkeypatch.setattr(dp, "TOOL_WAIT_SECONDS", 0.0)

    async def search(request):
        if isinstance(failure, type):
            raise failure("synthetic")
        await asyncio.Event().wait()

    context = {"budget_seconds": 10.05} if failure == "no_time" else {}
    if failure == "known":
        context["known_answer"] = lambda request: ("nothing_sent", {"sources": "Not searched."})
    request = {"material": "library"} if failure == "unusable" else SEARCH_REQUEST
    gateway = FakeGateway([search_call(request), responses_call(GOOD)])
    result = run(gateway, search=search, runner=run_virtual, **context)
    (answer,) = tool_results(gateway).values()
    assert answer["wiki_page"]["text"] == T6_TEXT and ("error" in answer or "sources" in answer)
    assert result.t6 == "attached"


def test_a_turn_without_the_page_records_none():
    assert run(FakeGateway([page_call("A1"), responses_call(GOOD)]), search=None).t6 == ""


def test_the_fixed_part_of_a_planner_request_fits_its_reserve():
    """The conversation is cut to leave this reserve. It holds the attached page and two others."""
    from tm.services.conversation_context import ContextBudget, TokenEstimate

    pages = {page: TokenEstimate.of(PROMPTS.get("dialogue/planner/wiki/" + name))
             for page, name in dp.wiki_pages(PROMPTS).items()}
    tools = [dp.outline_tool_definition("responses", may_hand_off=True), dp.fill_tool_definition("responses", may_hand_off=True),
             dp.submit_tool_definition("responses"), dp.wiki_tool_definition("responses"),
             dp.search_tool_definition("responses"), dp.calculation_tool_definition("responses"),
             dp.earlier_turn_tool_definition("responses")]
    fixed = (TokenEstimate.of(PROMPTS.get(dp.SYSTEM_ASSET)) + TokenEstimate.of(PROMPTS.get(dp.INDEX_ASSET))
             + TokenEstimate.of(json.dumps(tools)) + pages.pop("T6") + sum(sorted(pages.values())[-2:]))
    assert fixed <= ContextBudget.PROMPT_RESERVE_TOKENS


# ── time: the budget is the models', tools wait beside it ─────────────────────────────


def searched(name):
    return {"sources": f'<sources><source id="1">[公共参考书，不是学生的课本] {name}</source></sources>'}


def output_order(gateway):
    """The call ids of the tool results in the last request, in the order they are given."""
    return [row["call_id"] for row in gateway.calls[-1][1][3] if row.get("type") == "function_call_output"]


def test_waiting_for_a_search_does_not_spend_the_planner_budget(monkeypatch):
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 0.0)

    async def search(request):
        await asyncio.sleep(0.8)  # noqa: TID251 -- virtual elapsed time proves tool waits do not spend model budget.
        return searched("slow fact")

    gateway = FakeGateway([search_call(), responses_call(GOOD)])
    result = run(gateway, search=search, budget_seconds=0.5, runner=run_virtual)
    assert isinstance(result, dp.PlannerResult) and result.completed_after == ""
    assert "slow fact" in tool_results(gateway)["search_1"]["sources"]
    assert (result.latency_seconds, result.tool_wait_seconds) == (0.8, 0.8)


def test_the_searches_of_one_reply_wait_together():
    started = []
    both = asyncio.Event()

    async def search(request):
        started.append(request.content)
        if len(started) == 2:
            both.set()
        # Run one after another, the first would wait here for the second until its time ran out.
        await asyncio.wait_for(both.wait(), 2)
        return searched(request.content)

    other = {**SEARCH_REQUEST, "content": "another passage"}
    gateway = FakeGateway([together(search_call(call_id="s1"), search_call(other, call_id="s2")),
                           responses_call(GOOD)])
    assert isinstance(run(gateway, search=search), dp.PlannerResult)
    results = tool_results(gateway)
    assert SEARCH_REQUEST["content"] in results["s1"]["sources"]
    assert "another passage" in results["s2"]["sources"]


def test_results_come_back_in_the_order_of_the_calls_whichever_ends_first():
    fast_finished = asyncio.Event()

    async def search(request):
        if request.content.startswith("slow"):
            await asyncio.wait_for(fast_finished.wait(), 2)
        else:
            fast_finished.set()
        return searched(request.content)

    slow = {**SEARCH_REQUEST, "content": "slow passage"}
    fast = {**SEARCH_REQUEST, "content": "fast passage"}
    gateway = FakeGateway([together(search_call(slow, call_id="s1"), search_call(fast, call_id="s2")),
                           responses_call(GOOD)])
    run(gateway, search=search)
    results = tool_results(gateway)
    assert output_order(gateway) == ["s1", "s2"]
    assert "slow passage" in results["s1"]["sources"] and "fast passage" in results["s2"]["sources"]
    # The page goes with the first search called, not the first to end.
    assert results["s1"]["wiki_page"]["id"] == "T6" and "wiki_page" not in results["s2"]


def test_a_failed_search_leaves_the_other_of_its_reply_its_result():
    async def search(request):
        if request.content.startswith("broken"):
            raise RuntimeError("synthetic")
        await asyncio.sleep(0)
        return searched(request.content)

    broken = {**SEARCH_REQUEST, "content": "broken passage"}
    gateway = FakeGateway([together(search_call(broken, call_id="s1"), search_call(call_id="s2")),
                           responses_call(GOOD)])
    assert isinstance(run(gateway, search=search), dp.PlannerResult)
    results = tool_results(gateway)
    assert results["s1"]["error"] == dp.SEARCH_FAILED
    assert SEARCH_REQUEST["content"] in results["s2"]["sources"]


def test_a_contract_mismatch_in_one_search_stops_the_other():
    from tm.host.ports import BridgeFatalError

    stopped = []

    async def search(request):
        if request.content.startswith("broken"):
            raise BridgeFatalError("unsupported_schema_version")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(request.content)
            raise

    broken = {**SEARCH_REQUEST, "content": "broken passage"}
    gateway = FakeGateway([together(search_call(call_id="s1"), search_call(broken, call_id="s2"))])
    with pytest.raises(BridgeFatalError, match="unsupported_schema_version"):
        run(gateway, search=search)
    assert stopped == [SEARCH_REQUEST["content"]]


def test_tools_that_wait_past_their_allowance_still_end_the_run_on_time(monkeypatch):
    monkeypatch.setattr(dp, "PLANNER_BUDGET_RESERVE_SECONDS", 0.0)
    monkeypatch.setattr(dp, "TOOL_WAIT_SECONDS", 0.2)

    async def search(request):
        await asyncio.Event().wait()

    gateway = FakeGateway([search_call(), responses_call(GOOD)])
    result = run(gateway, search=search, budget_seconds=0.3, runner=run_virtual)
    assert isinstance(result, dp.PlannerFailure)
    assert (result.reason, result.detail) == ("timeout", "out_of_time")
    assert result.latency_seconds < 1.0 and result.tool_wait_seconds == 0.2
    assert len(gateway.calls) == 1
