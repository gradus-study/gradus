"""Arguments as the planner model really wrote them, and what may be read into them."""

import asyncio
import json

import pytest

from tm.services import dialogue_planner as dp
from tm.services.calculation import (
    CLAIM_CODES,
    REASON_CODES,
    InvalidClaim,
    problem_from_claim,
    verify,
)
from tm.services.calculation.types import Evidence, Result

INTEGRAL = "integrate(x*exp(-a*x), x, 0, oo)"
VANDERMONDE = "det(mat([[1,a,a**2],[1,b,b**2],[1,c,c**2]]))"
FACTORS = "(a-b)*(b-c)*(c-a)"
ABC = dict.fromkeys("abc", "real")


def code_of(claim):
    with pytest.raises(InvalidClaim) as caught:
        problem_from_claim(claim)
    assert caught.value.code in CLAIM_CODES | REASON_CODES and caught.value.advice
    return caught.value.code


def test_equation_and_inequality_share_one_shape():
    assert problem_from_claim({"lhs": INTEGRAL, "op": "=", "rhs": "1/a**2", "vars": {"a": "positive"}}) == (
        {"kind": "eq", "lhs": INTEGRAL, "rhs": "1/a**2", "vars": {"a": "positive"}}, "")
    problem, rewritten = problem_from_claim(
        {"lhs": "log(1+x)", "op": ">=", "rhs": "x - x**2/2", "vars": {"x": "positive"}})
    assert problem == {"kind": "rel", "expr": "log(1 + x) - (x - x ** 2 / 2)", "op": ">=",
                       "vars": {"x": "positive"}} and rewritten == ""


@pytest.mark.parametrize("extra", [
    {"expr": INTEGRAL}, {"expr": INTEGRAL + " - 1/a**2"}, {"expr": INTEGRAL + " == 1/a**2"},
    {"expr": INTEGRAL + " = 1/a**2"}, {"expr": "", "op": ""},
])
def test_captured_equations_with_a_redundant_expr_are_read(extra):
    claim = {"category": "improper_integral", "kind": "eq", "lhs": INTEGRAL, "rhs": "1/a**2",
             "vars": {"a": "positive"}, **extra}
    assert problem_from_claim(claim)[0]["kind"] == "eq"


@pytest.mark.parametrize("claim,expr,op", [
    ({"kind": "rel", "op": ">", "lhs": "E**(-0.3)", "rhs": "0.7405", "vars": {}}, "E ** (-0.3) - 0.7405", ">"),
    ({"kind": "rel", "expr": "abs(exp(-0.3) - 0.7408182207) < 5e-11", "vars": {}},
     "abs(exp(-0.3) - 0.7408182207) - 5e-11", "<"),
    ({"kind": "rel", "expr": "log(1+x)", "op": ">=", "rhs": "x", "vars": {"x": "positive"}}, "log(1 + x) - x", ">="),
    ({"expr": "x**2", "op": "≥", "rhs": "0", "vars": {"x": "real"}}, "x ** 2", ">="),
])
def test_captured_inequalities_are_read_and_echoed(claim, expr, op):
    problem, rewritten = problem_from_claim(claim)
    assert (problem["kind"], problem["expr"], problem["op"]) == ("rel", expr, op)
    assert bool(rewritten) == ("expr" in claim)


def test_right_side_of_an_inequality_is_subtracted_as_a_whole():
    problem, _ = problem_from_claim({"lhs": "x", "op": ">", "rhs": "x - 1", "vars": {"x": "real"}})
    assert problem["expr"] == "x - (x - 1)"
    assert verify(problem).verdict == "成立"
    problem, _ = problem_from_claim({"lhs": "x", "op": "<", "rhs": "x - 1", "vars": {"x": "real"}})
    assert verify(problem).verdict == "不成立"


@pytest.mark.parametrize("written,plain", [
    ("ln(x)", "log(x)"), ("x^2+1", "x**2+1"), ("arctan(x)", "atan(x)"), ("π·x", "pi *x"), ("−x", "-x"),
])
def test_spellings_with_one_reading_are_normalised(written, plain):
    problem, _ = problem_from_claim({"lhs": written, "op": "==", "rhs": "x", "vars": {"x": "real"}})
    assert problem["lhs"] == plain and problem["kind"] == "eq"


@pytest.mark.parametrize("claim,code", [
    # expr says something else than lhs/rhs: a verdict on either could be read as one on the other.
    ({"lhs": "log(1/2)", "op": ">=", "rhs": "-1/2-1/8", "expr": "log(0.5) - (-0.5-0.125)", "vars": {}}, "field_conflict"),
    ({"kind": "eq", "lhs": "1", "rhs": "1", "expr": "general solution with A,B", "vars": {}}, "field_conflict"),
    ({"lhs": "x", "op": ">", "rhs": "0", "expr": "x < 0", "vars": {"x": "real"}}, "field_conflict"),
    ({"lhs": "x < 1", "op": "<", "rhs": "2", "vars": {"x": "real"}}, "field_conflict"),
    ({"kind": "eq", "lhs": "x", "op": "<=", "rhs": "x", "vars": {"x": "real"}}, "field_conflict"),
    ({"lhs": "0 < x < 1", "vars": {"x": "real"}}, "several_relations"),
    ({"lhs": "x > 0 and x < 1", "vars": {"x": "real"}}, "several_relations"),
    ({"lhs": "x != 1", "vars": {"x": "real"}}, "operator"),
    ({"lhs": "x", "op": "≈", "rhs": "1", "vars": {"x": "real"}}, "operator"),
    ({"lhs": "x", "rhs": "1", "vars": {"x": "real"}}, "missing_op"),
    ({"lhs": "x", "op": ">", "vars": {"x": "real"}}, "missing_rhs"),
    ({"op": ">", "rhs": "1", "vars": {}}, "missing_lhs"),
    ({"lhs": "x", "op": "=", "rhs": "x", "vars": {"x": "real"}, "assume": "x>0"}, "unknown_field"),
    ({"lhs": 1, "op": "=", "rhs": "1", "vars": {}}, "field_type"),
    ({"lhs": "f(x)", "op": "=", "rhs": "x", "vars": {"x": "real"}}, "function"),
    ({"lhs": "2x", "op": "=", "rhs": "x", "vars": {"x": "real"}}, "syntax"),
    ({"lhs": "2π", "op": "=", "rhs": "6", "vars": {}}, "syntax"),
    ({"lhs": "x) + (1", "op": ">", "rhs": "0", "vars": {"x": "real"}}, "syntax"),
    ({"lhs": "x", "op": "=", "rhs": "x", "vars": {"x": ["interval", "oo", -1]}}, "domain"),
    ({"lhs": "x*y", "op": "=", "rhs": "x"}, "undeclared_variable"),
    ([], "problem_type"),
])
def test_ambiguous_or_incomplete_claims_are_refused(claim, code):
    assert code_of(claim) == code


def test_an_html_escaped_operator_is_read():
    problem, _ = problem_from_claim({"lhs": "exp(-1)", "op": "&lt;", "rhs": "1/2", "vars": {}})
    assert problem["op"] == "<"


def test_quotation_marks_around_a_whole_value_are_dropped():
    """Captured: op arrived as the three characters "<"."""
    problem, _ = problem_from_claim({"lhs": "'x-y'", "op": '"<"', "rhs": '"1"', "vars": {
        "x": '"real"', "y": '["interval", 0, 1]'}})
    assert problem == {"kind": "rel", "expr": "x - y - 1", "op": "<",
                       "vars": {"x": "real", "y": ["interval", 0, 1]}}
    assert code_of({"lhs": "x", "op": "=", "rhs": "x", "vars": {"x": "[interval, 0, 1]"}}) == "domain"


@pytest.mark.parametrize(("written", "read"), [
    (["interval", 2, "oo"], ["interval", 2, "oo"]),
    (["interval", "-∞", 2, "(]"], ["interval", "-oo", 2, "(]"]),
    ('["interval", 2, "+oo", "[)"]', ["interval", 2, "oo", "[)"]),
])
def test_half_infinite_ranges_are_read(written, read):
    problem, _ = problem_from_claim({"lhs": "s", "op": "=", "rhs": "s", "vars": {"s": written}})
    assert problem["vars"] == {"s": read}


@pytest.mark.parametrize(("claim", "verdict"), [
    ({"lhs": "integrate(exp(2*t), t, 0, ∞)", "op": "=", "rhs": "∞", "vars": {}}, "holds"),
    ({"lhs": "integrate(exp(-2*t), t, 0, oo) = oo", "vars": {}}, "fails"),
    ({"lhs": "limit(-x, x, oo)", "op": "=", "rhs": "−∞", "vars": {}}, "holds"),
])
def test_an_infinite_right_side_is_a_claim_like_any_other(claim, verdict):
    assert asyncio.run(dp.CalculationChecker().invoke(json.dumps(claim)))["verdict"] == verdict


@pytest.mark.parametrize("name", ["zeta", "gamma", "lambda", "x_1", "σ", "re"])
def test_a_variable_named_like_a_reserved_word_is_still_a_variable(name):
    """Captured: zeta as a damping ratio, refused because zeta is also a function here."""
    good = {"lhs": f"({name}+1)**2", "op": "=", "rhs": f"{name}**2 + 2*{name} + 1", "vars": {name: "real"}}
    assert verify(problem_from_claim(good)[0]).verdict == "成立"
    bad = {**good, "rhs": f"{name}**2 + 1"}
    assert verify(problem_from_claim(bad)[0]).verdict == "不成立"


def test_renaming_keeps_variables_apart_and_functions_alone():
    problem, _ = problem_from_claim({"lhs": "x_1 - x1 + lambda", "op": "=", "rhs": "gamma(3)",
                                     "vars": {"x_1": "real", "x1": "real", "lambda": "real"}})
    assert problem["rhs"] == "gamma(3)" and len(problem["vars"]) == 3
    claim = {"lhs": "gamma(x+1)", "op": "=", "rhs": "gamma*x + gamma", "vars": {"x": "real", "gamma": "real"}}
    assert code_of(claim) == "name_clash"
    assert code_of({"lhs": "E", "op": "=", "rhs": "E", "vars": {"E": "real"}}) == "variable_name"
    with pytest.raises(InvalidClaim) as caught:
        problem_from_claim({"lhs": "x_1", "op": "=", "rhs": "1", "vars": {}})
    assert "Give x_1 a range" in caught.value.advice


def test_advice_names_the_field_and_the_missing_variables():
    with pytest.raises(InvalidClaim) as caught:
        problem_from_claim({"lhs": "x*y", "op": "=", "rhs": "2x", "vars": {"x": "real"}})
    assert caught.value.advice.startswith("rhs: ")
    with pytest.raises(InvalidClaim) as caught:
        problem_from_claim({"lhs": "x*y", "op": "=", "rhs": "n", "vars": {"x": "real"}})
    assert "Give n, y a range" in caught.value.advice


@pytest.mark.parametrize("claim,verdict", [
    ({"kind": "eq", "expr": VANDERMONDE, "lhs": VANDERMONDE, "rhs": FACTORS, "vars": ABC}, "holds"),
    ({"kind": "eq", "expr": VANDERMONDE, "lhs": VANDERMONDE, "rhs": "-" + FACTORS, "vars": ABC}, "fails"),
    ({"expr": "exp(-0.3) < 0.7405", "vars": {}}, "fails"),
    ({"expr": "exp(-0.3) > 0.7405", "vars": {}}, "holds"),
    ({"lhs": "ln(1+x)", "op": ">=", "rhs": "x - x^2/2", "vars": {"x": ["interval", -0.9, -0.1]}}, "fails"),
    ({"lhs": "sqrt(x^2)", "op": "=", "rhs": "x", "vars": {"x": "real"}}, "fails"),
])
def test_loosened_shapes_keep_the_real_verdict(claim, verdict):
    result = asyncio.run(dp.CalculationChecker().invoke(json.dumps(claim)))
    assert result["verdict"] == verdict
    assert ("checked" in result) == ("lhs" not in claim)


def _checker(seen):
    def verify_stub(problem, **kwargs):
        seen.append(problem)
        return Result("成立", (Evidence("sympy", "成立", "identity"),))
    return dp.CalculationChecker(verify_fn=verify_stub)


def test_malformed_claims_take_no_check_and_have_their_own_cap():
    seen = []
    checker = _checker(seen)
    good = json.dumps({"lhs": "1", "op": "=", "rhs": "1", "vars": {}})
    for _ in range(3):
        error = asyncio.run(checker.invoke('{"lhs":"1","op":"=","vars":{}}'))["error"]
        assert "does not count" in error and "rhs is missing" in error
    assert checker.calls == 0
    assert "Submit the plan now" in asyncio.run(checker.invoke("not json"))["error"]
    for _ in range(3):
        assert asyncio.run(checker.invoke(good))["verdict"] == "holds"
    assert "limit reached" in asyncio.run(checker.invoke(good))["error"]
    assert "limit reached" in asyncio.run(checker.invoke("{}"))["error"]
    assert len(seen) == 3
    assert [row["reason_code"] for row in checker.checks] == [
        "missing_rhs"] * 3 + ["format_limit", "", "", "", "call_limit", "call_limit"]


def test_a_format_code_in_the_log_carries_nothing_the_student_wrote():
    checker = _checker([])
    for claim in ({"lhs": "SECRET(x)", "op": "=", "rhs": "1", "vars": {"x": "real"}},
                  {"lhs": "SECRET", "op": "=", "rhs": "1", "vars": {}},
                  {"lhs": "1", "op": "SECRET", "rhs": "1", "vars": {}, "SECRET": "SECRET"}):
        asyncio.run(checker.invoke(json.dumps(claim)))
    assert "SECRET" not in json.dumps(checker.checks)
    assert [row["reason_code"] for row in checker.checks] == ["function", "undeclared_variable", "unknown_field"]


@pytest.mark.parametrize(("lhs", "op", "rhs", "verdict"), [
    ("6.626e-34*f", "=", "6.626e-33*f", "不成立"),
    ("6.626 × 10^(-34) * f", "=", "6.626e-34*f", "成立"),
    ("6.626e-34*f = 6.626e-33*f", "", "", "不成立"),
    ("6.626e-34*f", "≥", "6.626e-33*f", "不成立"),
    ("6.626e-33*f", ">", "6.626e-34*f", "成立"),
])
def test_tiny_quantities_are_compared_by_their_ratio(lhs, op, rhs, verdict):
    problem, _ = problem_from_claim({"lhs": lhs, "op": op, "rhs": rhs, "vars": {"f": "positive"}})
    assert verify(problem, timeout_seconds=8, maxima_command="/nonexistent/maxima").verdict == verdict
