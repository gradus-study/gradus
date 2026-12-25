"""Claims that a limit, an integral or a series is infinite, and ranges that reach infinity."""

import json
import os
import shutil

from plugin.tm.services.calculation import InvalidProblem, maxima, runner, verify
from plugin.tm.services.calculation.syntax import bounds, engine_order, validate
from plugin.tm.services.calculation.types import Evidence
from plugin.tm.services.calculation.worker import MAX_END_CASES, end_cases, numeric, symbolic
import pytest

MAXIMA = os.environ.get("CALC_TEST_MAXIMA", shutil.which("maxima") or "/nonexistent/maxima")
HOLDS, FAILS, OPEN = "成立", "不成立", "无法判断"
ABOVE_2, FROM_2 = ["interval", 2, "oo"], ["interval", 2, "oo", "[)"]
BELOW_2, UP_TO_2 = ["interval", "-oo", 2], ["interval", "-oo", 2, "(]"]


def eq(lhs, rhs="oo", variables=None):
    return {"kind": "eq", "lhs": lhs, "rhs": rhs, "vars": variables or {}}


@pytest.mark.parametrize(("problem", "verdict"), [
    (eq("integrate(exp(2*t),t,0,oo)"), HOLDS),
    (eq("integrate(exp(-2*t),t,0,oo)"), FAILS),
    (eq("limit((exp(a*T)-1)/a,T,oo)", "oo", {"a": "positive"}), HOLDS),
    (eq("limit((exp(a*T)-1)/a,T,oo)", "oo", {"a": ["interval", "-oo", 0]}), FAILS),
    (eq("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": UP_TO_2}), HOLDS),
    (eq("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": ABOVE_2}), FAILS),
    (eq("integrate(exp((2-s)*t),t,0,oo)", "1/(s-2)", {"s": ABOVE_2}), HOLDS),
    # At s = 2 the integral has no value and neither has the right side.
    (eq("integrate(exp((2-s)*t),t,0,oo)", "1/(s-2)", {"s": FROM_2}), OPEN),
    (eq("integrate(sin(t),t,0,oo)"), OPEN),
    (eq("integrate(1/x,x,-1,1)"), OPEN),
    (eq("integrate(x,x,-oo,oo)"), OPEN),
    (eq("integrate(1/(x**2-1)**2,x,0,oo)"), HOLDS),
    (eq("integrate(1/x**2,x,-1,1)", "-2"), OPEN),
    (eq("summ(n,n,1,oo)", "-Rational(1,12)"), OPEN),
    (eq("summ((-1)**k,k,0,oo)"), OPEN),
], ids=lambda value: value["lhs"] + "=" + value["rhs"] if isinstance(value, dict) else None)
def test_all_engines_together(problem, verdict):
    result = verify(problem, timeout_seconds=20, symbolic_budget_seconds=20, maxima_command=MAXIMA)
    assert result.verdict == verdict, result


INFINITE = [
    # Growth, decay and the sign of infinity.
    ("integrate(exp(2*t),t,0,oo)", "-oo", {}, FAILS),
    ("-integrate(exp(2*t),t,0,oo)", "-oo", {}, HOLDS),
    ("oo", "integrate(exp(2*t),t,0,oo)", {}, HOLDS),
    ("integrate(1/x,x,1,0)", "oo", {}, FAILS),
    ("integrate(1/x,x,1,0)", "-oo", {}, HOLDS),
    ("integrate(1/x,x,1,1)", "oo", {}, FAILS),
    ("integrate(1/(x*log(x)),x,2,oo)", "oo", {}, HOLDS),
    ("integrate(1/(x*log(x)**2),x,2,oo)", "oo", {}, FAILS),
    ("integrate(x**2,x,-oo,oo)", "oo", {}, HOLDS),
    ("integrate(x**2/(exp(x)-1),x,0,oo)", "oo", {}, FAILS),
    # Boundaries in a parameter: open, closed, just past.
    ("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": BELOW_2}, HOLDS),
    ("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": "real"}, FAILS),
    ("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": ["interval", 0, 2, "[]"]}, HOLDS),
    ("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": ["interval", 0, 2.1]}, FAILS),
    ("integrate(exp((2-s)*t),t,0,oo)", "oo", {"s": ["interval", 0, 2.0001]}, OPEN),
    ("integrate(exp((a-b)*t),t,0,oo)", "oo", {"a": FROM_2, "b": UP_TO_2}, HOLDS),
    ("integrate(exp((a-b)*t),t,0,oo)", "oo", {"a": FROM_2, "b": ["interval", "-oo", 3, "(]"]}, FAILS),
    ("integrate(x**(-p),x,1,oo)", "oo", {"p": ["interval", "-oo", 1, "(]"]}, HOLDS),
    ("integrate(x**(-p),x,1,oo)", "oo", {"p": "positive"}, FAILS),
    ("integrate(x**(-p),x,0,1)", "oo", {"p": ["interval", 1, "oo", "[)"]}, HOLDS),
    ("limit((s-2)*t,t,oo)", "oo", {"s": ABOVE_2}, HOLDS),
    ("limit((s-2)*t,t,oo)", "oo", {"s": FROM_2}, FAILS),
    ("integrate(sin(w*t)**2,t,0,oo)", "oo", {"w": "positive"}, HOLDS),
    ("integrate(sin(w*t)**2,t,0,oo)", "oo", {"w": "real"}, FAILS),  # w = 0
    # Oscillation, conditional convergence.
    ("integrate(sin(t),t,0,oo)", "-oo", {}, OPEN),
    ("integrate(t*sin(t),t,0,oo)", "oo", {}, OPEN),
    ("integrate(exp(t)*cos(t),t,0,oo)", "oo", {}, OPEN),
    ("integrate(cos(x**2),x,0,oo)", "oo", {}, OPEN),
    ("integrate(sin(1/x)/x**2,x,0,1)", "oo", {}, OPEN),
    ("integrate(sin(t)**3,t,0,oo)", "oo", {}, OPEN),
    ("integrate(sin(t)/t,t,0,oo)", "oo", {}, FAILS),
    ("integrate(sin(t)**2,t,0,oo)", "oo", {}, HOLDS),
    ("integrate(sin(t)**4,t,-oo,oo)", "oo", {}, HOLDS),
    ("integrate((1+cos(t))/t,t,1,oo)", "oo", {}, HOLDS),
    # Singular points, principal values, opposite ends.
    ("integrate(1/x,x,-1,1)", "-oo", {}, OPEN),
    ("integrate(tan(x),x,0,pi)", "oo", {}, OPEN),
    ("integrate(x/(1-x**2),x,-1,1)", "oo", {}, OPEN),
    ("integrate(x**3+x**2,x,-oo,oo)", "oo", {}, OPEN),
    ("integrate(1/(x**2-1),x,0,oo)", "oo", {}, OPEN),
    ("integrate(1/(x**2-1),x,2,oo)", "oo", {}, FAILS),
    ("integrate(1/x**2,x,-1,1)", "oo", {}, HOLDS),
    ("integrate(1/cos(x)**2,x,0,pi)", "oo", {}, HOLDS),
    ("integrate(tan(x),x,0,pi/2)", "oo", {}, HOLDS),
    ("integrate(1/sqrt(1-x**2),x,-1,1)", "oo", {}, FAILS),
    ("integrate(log(x),x,0,1)", "-oo", {}, FAILS),
    ("integrate(1/(x-a)**2,x,0,oo)", "oo", {"a": "positive"}, OPEN),
    # Complex values.
    ("integrate(log(x),x,-1,1)", "oo", {}, OPEN),
    ("integrate(sqrt(1-x)/x,x,0,2)", "oo", {}, OPEN),
    ("integrate(exp(z*t),t,0,oo)", "oo", {"z": "complex"}, OPEN),
    ("integrate(exp(-(s+I*w-2)*t),t,0,oo)", "oo", {"s": BELOW_2, "w": "real"}, OPEN),
    ("integrate(abs(exp(-(s+I*w-2)*t)),t,0,oo)", "oo", {"s": UP_TO_2, "w": "real"}, HOLDS),
    # Limits.
    ("limit(1/x,x,0)", "oo", {}, OPEN),
    ("limit(1/x,x,0,'+')", "oo", {}, HOLDS),
    ("limit(1/x,x,0,'-')", "oo", {}, FAILS),
    ("limit(1/x**2,x,0)", "oo", {}, HOLDS),
    ("limit(exp(1/x),x,0)", "oo", {}, FAILS),
    ("limit(log(x),x,0)", "-oo", {}, OPEN),
    ("limit(log(x),x,0,'+')", "-oo", {}, HOLDS),
    ("limit(x+sin(x),x,oo)", "oo", {}, HOLDS),
    ("limit(x+x*sin(x),x,oo)", "oo", {}, OPEN),
    ("limit(x*sin(x),x,oo)", "oo", {}, OPEN),
    ("limit(tan(x),x,oo)", "oo", {}, OPEN),
    ("limit(gamma(-x),x,oo)", "oo", {}, OPEN),
    ("limit(integrate(exp(a*t),t,0,T),T,oo)", "oo", {"a": "positive"}, HOLDS),
    ("limit(integrate(1,t,-T,T)/(2*T),T,oo)", "oo", {}, FAILS),
    ("limit(integrate(1/t,t,-1,T),T,oo)", "oo", {}, OPEN),
    # Series.
    ("summ(1/k,k,1,oo)", "oo", {}, HOLDS),
    ("summ(1/k**2,k,1,oo)", "oo", {}, FAILS),
    ("summ((-1)**k/k,k,1,oo)", "oo", {}, FAILS),
    ("summ((-2)**k,k,1,oo)", "oo", {}, OPEN),
    ("summ(sin(k)**2,k,0,oo)", "oo", {}, HOLDS),
    ("summ(cos(2*pi*n)/n,n,1,oo)", "oo", {}, OPEN),
    ("summ(1/(k-3),k,1,oo)", "oo", {}, OPEN),
    ("summ(1/log(n),n,1,oo)", "oo", {}, OPEN),
    ("summ(1/n**s,n,1,oo)", "oo", {"s": ["interval", "-oo", 1, "(]"]}, HOLDS),
    ("summ(1/n**s,n,1,oo)", "oo", {"s": ["interval", 1, "oo"]}, FAILS),
    ("summ(1/k,k,1,n)", "oo", {"n": "intpos"}, OPEN),
    # Nothing but one limit, integral or series is taken to be infinite.
    ("1/a", "oo", {"a": "positive"}, OPEN),
    ("oo", "oo", {}, OPEN),
]


@pytest.mark.parametrize(("lhs", "rhs", "variables", "verdict"), INFINITE,
                         ids=[f"{lhs}={rhs} {json.dumps(v)}" for lhs, rhs, v, _ in INFINITE])
def test_symbolic_verdict_on_an_infinite_value(lhs, rhs, variables, verdict):
    problem = eq(lhs, rhs, variables)
    evidence = symbolic(problem, validate(problem))
    assert evidence.verdict == verdict, evidence


@pytest.mark.parametrize("lhs", [
    "integrate(1/x,x,1,oo)", "integrate(exp(2*t),t,0,oo)", "integrate(1/(x*log(x)),x,2,oo)",
    "integrate(1/(x**2-1)**2,x,0,oo)", "summ(1/k,k,1,oo)", "summ(2**k,k,0,oo)", "limit(log(log(x)),x,oo)",
])
def test_sampling_neither_proves_nor_denies_divergence(lhs):
    problem = eq(lhs)
    evidence = numeric(problem, validate(problem))
    assert (evidence.verdict, evidence.detail) == (OPEN, "sampling_cannot_prove_divergence")


@pytest.mark.parametrize(("symbolic_verdict", "expected"), [(HOLDS, OPEN), (OPEN, OPEN), (FAILS, FAILS)])
def test_a_settling_sample_can_only_contradict(monkeypatch, symbolic_verdict, expected):
    monkeypatch.setattr(runner, "run_engine", lambda engine, *_: Evidence(
        engine, FAILS if engine == "numeric" else symbolic_verdict, "test"))
    assert verify(eq("integrate(exp(2*t),t,0,oo)")).verdict == expected


@pytest.mark.parametrize(("domain", "expected"), [
    (["interval", 0, 1], (0, 1, False, False)),
    (ABOVE_2, (2, None, False, False)),
    (UP_TO_2, (None, 2, False, True)),
    (["interval", 0, 1, "[]"], (0, 1, True, True)),
    (["interval", "-oo", "oo", "[]"], (None, None, False, False)),
])
def test_ranges(domain, expected):
    assert bounds(domain) == expected


@pytest.mark.parametrize("domain", [
    ["interval", "oo", 1], ["interval", 1, "-oo"], ["interval", 0, 1, "]["], ["interval", 0, 1, ["()"]],
    ["interval", 0, "1"], ["interval", 0], ["interval", 0, 1, "()", 1], ["interval", 1, 1, "[]"],
    ["interval", True, 2],
])
def test_ranges_that_are_refused(domain):
    with pytest.raises(InvalidProblem, match="domain"):
        validate(eq("x", "x", {"x": domain}))


@pytest.mark.parametrize(("lhs", "rhs", "variables", "verdict"), [
    ("sqrt(x**2)", "x", {"x": ["interval", 0, "oo", "[)"]}, HOLDS),
    ("sqrt(x**2)", "x", {"x": ["interval", -1, "oo"]}, FAILS),
    ("abs(x-2)", "2-x", {"x": UP_TO_2}, HOLDS),
    ("abs(x-2)", "x-2", {"x": UP_TO_2}, FAILS),
    ("diff(x**2,x)", "2*x", {"x": ABOVE_2}, HOLDS),
    ("10*x-1", "10*(x-0.1)", {"x": ["interval", 0.1, 1, "[]"]}, HOLDS),
    ("x/x", "1", {"x": ["interval", 0, 1]}, HOLDS),
    ("x/x", "1", {"x": ["interval", 0, 1, "[]"]}, OPEN),
])
def test_equations_over_the_new_ranges(lhs, rhs, variables, verdict):
    assert verify(eq(lhs, rhs, variables), timeout_seconds=20, maxima_command=MAXIMA).verdict == verdict


@pytest.mark.parametrize(("expression", "op", "domain", "verdict"), [
    ("x-2", ">", ABOVE_2, HOLDS),
    ("x-2", ">", FROM_2, FAILS),
    ("x-2", ">=", FROM_2, HOLDS),
    # 0.1 is not a binary fraction: at the end only rounding is left, which must not count against it.
    ("x-0.1", ">=", ["interval", 0.1, 1, "[]"], OPEN),
    ("x-1000", "<", ABOVE_2, FAILS),
    ("x+1000", ">", BELOW_2, FAILS),
    ("(x-2)*(x-Rational(21,10))", ">=", ABOVE_2, FAILS),
])
def test_inequalities_over_the_new_ranges(expression, op, domain, verdict):
    problem = {"kind": "rel", "expr": expression, "op": op, "vars": {"x": domain}}
    result = verify(problem, timeout_seconds=20, symbolic_budget_seconds=20)
    assert result.verdict == verdict, result


def test_too_many_closed_ends_are_not_checked_in_part():
    variables = {name: ["interval", 0, 1, "[]"] for name in "abc"}
    assert len(end_cases(variables)) == MAX_END_CASES + 1
    problem = eq("a+b+c", "c+b+a", variables)
    assert symbolic(problem, validate(problem)).verdict == OPEN
    assert numeric(problem, validate(problem)).verdict == OPEN


def test_routing_and_the_maxima_script():
    closed = eq("integrate(x*s,x,0,1)", "s/2", {"s": FROM_2})
    half = eq("integrate(x*s,x,0,1)", "s/2", {"s": ABOVE_2, "r": BELOW_2, "q": ["interval", "-oo", "oo"]})
    infinite = eq("integrate(exp(x),x,0,oo)")
    assert engine_order(closed, validate(closed)) == engine_order(infinite, validate(infinite)) == ("sympy",)
    assert engine_order(half, validate(half)) == ("maxima", "sympy")
    text = maxima.script(half, validate(half))
    assert "assume(v_s>(2/1))$" in text and "assume(v_r<(2/1))$" in text and "declare(v_q,real)$" in text


def test_an_engine_failure_is_no_verdict(monkeypatch):
    import sympy as sp

    def broken(*_args, **_kwargs):
        raise RuntimeError("secret expression")

    monkeypatch.setattr(sp, "limit", broken)
    problem = eq("integrate(exp(2*t),t,0,oo)")
    evidence = symbolic(problem, validate(problem))
    assert evidence.verdict == OPEN and "secret" not in evidence.detail
