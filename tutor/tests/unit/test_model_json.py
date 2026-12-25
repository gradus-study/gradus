"""The arguments of a tool call: what is read, and what the model is told of the rest."""

import asyncio
import json
from pathlib import Path

import pytest

from tm.infra.model_json import parse_json_object, read_arguments
from tm.services import dialogue_planner as dp
from tm.services.teaching_plan import FILL_SCHEMA, OUTLINE_SCHEMA

#: What a model really sent to fill_plan, for questions made up for a test.
SENT = json.loads((Path(__file__).parents[1] / "fixtures/teaching_plans/fill-arguments.json").read_text("utf-8"))


@pytest.mark.parametrize("name, place, reason", [
    ("bracket_missing_inside", '["interval", "a", "oo", "(]">>>}}], "notes"', "Expected there: , or ]."),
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
    assert read_arguments(raw, FILL_SCHEMA).value == json.loads(raw + "]}")
    # Without knowing what belongs where nothing is added.
    assert read_arguments(raw).value is None


@pytest.mark.parametrize("raw, still_open", [
    ('{"items": [{"id": "1", "notes": "cut o', ""),
    ('{"items": [{"id": "1", "notes": "a"', "}]}"), ('{"items": [{"id": "1"},', "]}"),
])
def test_what_may_be_cut_off_or_missing_elsewhere_is_not_completed(raw, still_open):
    read = read_arguments(raw, FILL_SCHEMA)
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


_STUDENT = '{"student": [], "points": [{"id": "1", "gist": "a", "from": []}, {"id": "2", "gist": "b", "from": ["1"]'


@pytest.mark.parametrize("raw, schema, place", [
    # What stands after point 2 would become part of it, the handoff among it.
    (_STUDENT + ', "question": null, "shape": null, "handoff": "academic_affairs", "x": {}}', OUTLINE_SCHEMA, '>>>"question"'),
    ('{"student": [], "points": [], "question": {"id": "q1", "gist": "a", "from": [], "handoff": "none", "shape": []}',
     OUTLINE_SCHEMA, '>>>"handoff"'),
    ('{"items": [{"id": "1", "notes": [{"note": "a", "run": []}], "submit": true}]', FILL_SCHEMA, '>>>"submit"'),
    ('{"items": [{"id": "1", "notes": [{"note": "a", "run": [{"lhs": "1", "op": "=", "rhs": "1", "vars": {}, "basis": "made up"}]}]}', FILL_SCHEMA,
     '>>>"basis"'),
    ('{"items": [{"id": "1", "notes": [{"note": "a", "run": [{"lhs": "1", "op": "=", "rhs": "1", "vars": {"x": "real", "basis": ""}}]}]}',
     FILL_SCHEMA, '>>>"basis"'),
    ('{"items": [{"id": "1", "notes": [{"note": "a", "run": [{"lhs": "1", "op": "=", "rhs": "1", "vars": {}}, {"note": "b"}]}]}',
     FILL_SCHEMA, '>>>"note": "b"'),
    ('{"items": [{"id": "1", "from": ["s1", {"id": "2", "notes": "b"}]}', FILL_SCHEMA, '>>>"id": "2"'),
])
def test_nothing_is_completed_when_a_field_would_end_up_in_the_wrong_place(raw, schema, place):
    # As they stand they lack only brackets, and with these at the end they are JSON.
    read = read_arguments(raw, schema)
    assert read.value is None and place in read.problem and "missing bracket before it" in read.problem


def test_an_outline_that_stops_before_its_required_fields_is_not_completed():
    read = read_arguments(_STUDENT + "}", OUTLINE_SCHEMA)
    assert read.value is None and "They end too early" in read.problem


@pytest.mark.parametrize("text", ["one.\nBut two", "a\nThese", "a\nnow", "a\nnumber", "a\ne.g. b", "a\ni = 1", "a\nu[n] = 1",
                                  "a\n\nnotes", "name\tvalue", "a\r\nThen", "$a$\nexists", "$x = 1$\nThe rest"])
def test_a_line_break_before_a_word_stays_one(text):
    raw = json.dumps({"notes": text})
    assert parse_json_object(raw) == {"notes": text}
    # Also beside LaTeX that has to be mended: only that place changes.
    assert parse_json_object(raw[:-2] + r' $\sigma \theta \nu$"}') == {"notes": text + r" $\sigma \theta \nu$"}


@pytest.mark.parametrize("latex", [
    r"\nu", r"$\nu = 3$", r"\(\nu\)", r"a \neq b", r"$a \ne b$", r"\nabla f", r"\text{s}", r"\theta", r"a \times b",
    r"\rho", r"\right)", r"\beta", r"\bar x", r"\frac{1}{2}", r"\forall x", r"$x \notin A$", r"$\neg p$", r"\tan x"])
def test_a_single_backslash_before_a_command_is_latex(latex):
    assert parse_json_object('{"notes": "%s"}' % latex) == {"notes": latex}
    assert parse_json_object('{"notes": "one.\\nBut %s"}' % ("$" + latex.strip("$") + "$")) == {
        "notes": "one.\nBut $" + latex.strip("$") + "$"}
    assert parse_json_object(json.dumps({"notes": latex})) == {"notes": latex}


@pytest.mark.parametrize("text", [
    "$$\ne^{x}$$", "$$\nu(t)=1$$", "\\[\ni\\hbar\\]", "$$\n  \ne^{x} = 1$$", "It costs $5.\ni = 1", "$5\ne.g. $6",
    "$\\sigma$ costs $5\nu[n]", "$$a = \\sigma\ne^{x}$$", "$\\alpha$\nu = 1", "\\text{a}\n\nu(t)",
    "$x$ and $\nu$ \\beta"])
def test_valid_json_with_formulas_keeps_its_line_breaks(text):
    assert parse_json_object(json.dumps({"notes": text})) == {"notes": text}


def test_all_arguments_together_show_how_backslashes_are_written():
    # The other field doubles its backslash, so this one does too.
    raw = r'{"a": "$x \\neq 0$", "b": "$x \ni 1$"}'
    assert parse_json_object(raw) == {"a": r"$x \neq 0$", "b": "$x \ni 1$"}
    raw = r'{"a": "$x \neq 0$", "b": "$x \ni 1$", "c": "$\\sigma$"}'
    assert parse_json_object(raw) == {"a": r"$x \neq 0$", "b": r"$x \ni 1$", "c": r"$\sigma$"}


@pytest.mark.parametrize("latex", [r"\textup{d}x", r"\textnormal{a}", r"\textquoteleft", r"\rlap{x}", r"\rarr", r"\rbrace",
                                   r"$$x \ne 0$$", r"\[x \ni 1\]", r"$2\nu$", r"$a \neq b$ and $c \ne d$"])
def test_more_commands_with_a_single_backslash(latex):
    assert parse_json_object('{"notes": "%s"}' % latex) == {"notes": latex}


@pytest.mark.parametrize("raw", ['{"arguments":[{}]', '{"arguments": [{"id": "1"}]', '{"arguments": [[]]'])
def test_a_list_under_arguments_is_no_call(raw):
    assert read_arguments(raw, FILL_SCHEMA).value is None
