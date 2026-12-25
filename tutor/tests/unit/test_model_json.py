"""The arguments of a tool call: what is read, and what the model is told of the rest."""

import asyncio
import json
from pathlib import Path

import pytest

from tm.infra.model_json import read_arguments
from tm.services import dialogue_planner as dp

#: What a model really sent to fill_plan, for questions made up for a test.
SENT = json.loads((Path(__file__).parents[1] / "fixtures/teaching_plans/fill-arguments.json").read_text("utf-8"))


@pytest.mark.parametrize("name, place, reason", [
    ("bracket_missing_inside", '["interval", "a", "oo", "(]">>>}}], "say"', "Expected there: , or ]."),
    ("quotation_marks_in_text", '除以 n 的版本也不是">>>错"的', 'belongs to the text, write it \\".'),
    ("interval_closed_by_a_parenthesis", '["interval", 0, 1>>>), "n": "intpos"}}]}]}', "Expected there: , or ]."),
    ("interval_closed_by_a_parenthesis_then_wrong_bracket", '["interval", 0, 1>>>), "n"', "Expected there: , or ]."),
])
def test_the_place_where_real_arguments_break_is_shown(name, place, reason):
    read = read_arguments(SENT[name])
    assert read.value is None and place in read.problem and read.problem.endswith(reason)
    assert len(read.problem) < 400


def test_brackets_missing_at_the_very_end_are_added():
    raw = SENT["closing_missing_at_the_end"]
    assert read_arguments(raw).value == json.loads(raw + "]}")


@pytest.mark.parametrize("raw, still_open", [
    ('{"items": [{"id": "1", "say": "cut o', ""),
    ('{"items": [{"id": "1", "say": "a"', "}]}"), ('{"items": [{"id": "1"},', "]}"),
    # The bracket is missing after the claim; at the end it would make item 2 one of the claims.
    ('{"items": [{"id": "1", "run": [{"lhs": "1", "rhs": "1"}, {"id": "2", "say": "b"}]}', "]}"),
])
def test_what_may_be_cut_off_or_missing_elsewhere_is_not_completed(raw, still_open):
    read = read_arguments(raw)
    assert read.value is None and (f"in this order: {still_open}." in read.problem if still_open
                                   else "Unterminated string." in read.problem)


def test_arguments_wrapped_once_more_are_unwrapped():
    assert read_arguments(SENT["wrapped_as_text"]).value == json.loads(json.loads(SENT["wrapped_as_text"])["arguments"])
    assert read_arguments(SENT["wrapped_as_object"]).value == json.loads(SENT["wrapped_as_object"])["arguments"]
    inside = read_arguments(json.dumps({"arguments": '{"x": [0, 1)}'}))
    assert inside.value is None and '{"x": [0, 1>>>)}' in inside.problem
    beside = {"arguments": "{}", "id": "1"}
    assert read_arguments(json.dumps(beside)).value == beside


def test_the_place_is_right_after_latex_with_single_backslashes():
    read = read_arguments(r'{"a": "$\sigma \omega \\ \int$", "b": [0, 1), "c": 1}')
    assert r'\sigma \omega \\ \int$", "b": [0, 1>>>), "c": 1}' in read.problem


@pytest.mark.parametrize("raw", ["", "no json", "[1, 2]", None])
def test_no_object_at_all_is_said(raw):
    assert read_arguments(raw).problem == "The arguments must be one JSON object, and there is none."


def test_every_other_tool_reads_its_arguments_the_same_way():
    def wrapped(args):
        return json.dumps({"arguments": json.dumps(args)})

    assert dp.parse_search_request(wrapped({"material": "reference", "content": "a theorem"}))[0].content == "a theorem"
    with pytest.raises(dp.UnusableSearch) as refused:
        dp.parse_search_request('{"material": "reference", "content": "a "b" c"}')
    assert '"a ">>>b" c"' in refused.value.advice and str(refused.value) == "arguments:not_json"
    claim = {"lhs": "1", "op": "=", "rhs": "1", "vars": {}}
    checker = dp.CalculationChecker(verify_fn=lambda *_args, **_limits: (_ for _ in ()).throw(TimeoutError()))
    broken = json.dumps({**claim, "vars": {"x": ["interval", 0, 1]}}).replace("1]", "1)")
    assert "1>>>)" in asyncio.run(checker.invoke(broken))["error"]
    assert checker.calls == 0 and "interval" not in json.dumps(checker.checks)
