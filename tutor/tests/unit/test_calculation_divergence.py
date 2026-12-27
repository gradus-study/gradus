"""Claims that a limit, an integral or a series is infinite, and ranges that reach infinity."""

import json
import os
import shutil

import pytest

from plugin.tm.services.calculation import (
    InvalidProblem,
    maxima,
    problem_from_claim,
    runner,
    sampling,
    verify,
)
from plugin.tm.services.calculation.sampling import MAX_END_CASES, end_cases, numeric
from plugin.tm.services.calculation.syntax import bounds, engine_order, validate
from plugin.tm.services.calculation.types import Evidence
from plugin.tm.services.calculation.worker import symbolic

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
    (eq("integrate(1/x**2,x,-1,1)", "-2"), FAILS),
    (eq("summ(n,n,1,oo)", "-Rational(1,12)"), FAILS),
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
    ("integrate(1/(x-a)**2,x,0,oo)", "oo", {"a": "positive"}, HOLDS),
    ("integrate(1/(x-a),x,0,1)", "oo", {"a": ["interval", 0, 1]}, OPEN),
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
    # An integral inside a limit that passes a singular point, moving or not.
    ("limit(integrate(1/(t-5)**2,t,0,T),T,oo)", "oo", {}, HOLDS),
    ("limit(integrate(1/(t-2)**2,t,0,T),T,oo)", "oo", {}, HOLDS),
    ("limit(integrate(1/(t-a)**2,t,0,T),T,oo)", "oo", {"a": ["interval", 5, "oo"]}, HOLDS),
    ("limit(integrate(1/(t+a)**2,t,0,T),T,oo)", "oo", {"a": ["interval", "-oo", -3]}, HOLDS),
    ("limit(integrate(1/(t+5)**2,t,T,0),T,-oo)", "oo", {}, HOLDS),
    ("limit(integrate(2*t/(t**2-9)**2,t,0,T),T,oo)", "oo", {}, HOLDS),
    ("limit(integrate(1/(t-3)**2,t,0,T)*T,T,oo)", "-oo", {}, OPEN),
    ("limit(-integrate(1/(t-3)**2,t,0,T)*T,T,oo)", "oo", {}, OPEN),
    ("limit(integrate(1/(t-5)**3+1,t,0,T),T,oo)", "oo", {}, OPEN),
    ("limit(integrate(t/(t-5)**3,t,0,T),T,oo)", "oo", {}, OPEN),
    ("limit(T*integrate(exp(-t),t,0,T),T,oo)", "oo", {}, HOLDS),
    # Variables named like the symbols used inside.
    ("limit(x-2*yEnd,x,oo)", "oo", {"yEnd": "positive"}, HOLDS),
    ("limit(x-2*yEnd,x,oo)", "oo", {"yEnd": "real"}, HOLDS),
    ("integrate(exp(-xBody*t),t,0,oo)", "oo", {"xBody": "positive"}, FAILS),
    ("limit(step*uRatio*far*x,x,oo)", "oo", dict.fromkeys(("step", "uRatio", "far"), "positive"), HOLDS),
    # Hyperbolic functions, whose limits SymPy gets wrong unless they are written with exponentials.
    ("limit(cosh(x)-sinh(x),x,oo)", "oo", {}, FAILS),
    ("limit(x*(cosh(x)**2-sinh(x)**2),x,oo)", "oo", {}, HOLDS),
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


def between(low, high, brackets="()"):
    return ["interval", low, high, brackets]


# Formulas that are right in part of the range only.
PART_OF_THE_RANGE = [
    ("limit(integrate(1/(t-5)**2,t,0,T),T,oo)", "=", "-Rational(1,5)", {}),
    ("integrate(1/(t-5)**2,t,0,a)", "=", "-1/(a-5)-1/5", {"a": "positive"}),
    ("integrate(1/(t-1)**2,t,0,a)", "=", "-1/(a-1)-1", {"a": between(1, "oo")}),
    ("diff(integrate(1/(t-3)**2,t,0,x),x)", "=", "1/(x-3)**2", {"x": "positive"}),
    ("integrate(exp((2-s)*t),t,0,oo)", "=", "1/(s-2)", {"s": between(0, "oo")}),
    ("integrate(exp(-a*t),t,0,oo)", "=", "1/a", {"a": between(-1, "oo")}),
    ("integrate(exp(-a*t),t,0,oo)", "=", "1/a", {"a": "real"}),
    ("integrate(exp(-s*t)*cos(t),t,0,oo)", "=", "s/(s**2+1)", {"s": between(-1, "oo")}),
    ("integrate(1/x**s,x,1,oo)", "=", "1/(s-1)", {"s": between(0, "oo")}),
    ("integrate(x**(p-1)*exp(-x),x,0,oo)", "=", "gamma(p)", {"p": between(-1, "oo")}),
    ("integrate(x**p,x,0,1)", "=", "1/(p+1)", {"p": between(-3, "oo")}),
    ("summ(x**n,n,0,oo)", "=", "1/(1-x)", {"x": between("-oo", 1)}),
    ("summ(x**n,n,0,oo)", "=", "1/(1-x)", {"x": between(-3, 1)}),
    ("summ(2**n,n,0,oo)", "=", "-1", {}),
    ("summ((-1)**n,n,0,oo)", "=", "1/2", {}),
    ("summ((-1)**n*x**(2*n),n,0,oo)", "=", "1/(1+x**2)", {"x": "real"}),
    # The part without a value is too narrow or too far away for sampling to meet it.
    ("integrate(exp(-(s-3)*t),t,0,oo)", "=", "1/(s-3)", {"s": between(2.999999, "oo")}),
    ("integrate(1/(x-50)**2,x,0,b)", "=", "-1/(b-50)-1/50", {"b": "positive"}),
    ("integrate(1/(x-1000)**2,x,0,b)", "=", "-1/(b-1000)-1/1000", {"b": "positive"}),
    ("summ(x**n,n,0,oo)", "=", "1/(1-x)", {"x": between(-1.001, 1)}),
    ("abs(x-1000)", "=", "1000-x", {"x": "positive"}),
    ("abs(x-1200)", "=", "x-1200", {"x": between(1000, "oo")}),
    ("abs(x-2.5)", "=", "x-2.5", {"x": ABOVE_2}),
    ("sqrt((x-1)**2)", "=", "x-1", {"x": between(0.999, "oo")}),
    ("abs(sin(x))", "=", "sin(x)", {"x": between(0, 3.2)}),
    ("abs(x-2)*abs(x-2.0001)", "=", "(x-2)*(x-2.0001)", {"x": "positive"}),
    # Past the place where abs or a root turns, the integral has another formula.
    ("integrate(abs(x-50),x,0,a)", "=", "50*a-a**2/2", {"a": "positive"}),
    ("integrate(sqrt((t-20)**2),t,0,T)", "=", "20*T-T**2/2", {"T": "positive"}),
    ("integrate(abs(t-a),t,0,1)", "=", "a-1/2", {"a": between(0.99, "oo")}),
    ("integrate(exp(-abs(t-9)),t,0,x)", "=", "exp(x-9)-exp(-9)", {"x": "positive"}),
    ("summ(abs(k-30),k,1,n)", "=", "30*n-n*(n+1)/2", {"n": "intpos"}),
    ("summ(abs(k-3000),k,1,n)", "=", "3000*n-n*(n+1)/2", {"n": "intpos"}),
    # The term for k = 20 does not exist.
    ("summ((k-20)**(-1),k,1,n)", "=", "-Rational(1,19)+summ((k-20)**(-1),k,2,n)", {"n": "intpos"}),
    ("summ(binomial(k,3)**(-1),k,1,n)", "=", "summ(binomial(k,3)**(-1),k,1,n)", {"n": "intpos"}),
    ("integrate(1/(t-700)**2,t,0,x)", ">", "0", {"x": "positive"}),
    ("integrate(sin(n*x)*sin(m*x),x,0,pi)", "=", "0", {"n": "intpos", "m": "intpos"}),
    ("integrate(sin(x)*sin(n*x),x,0,pi)", "=", "0", {"n": "intpos"}),
    ("abs(x-1)+abs(x-2)", "=", "1", {"x": between(1, 2.001)}),
    ("x**2", "<", "1000*x", {"x": "positive"}),
    ("log(x)", "<", "20", {"x": ABOVE_2}),
    ("atan(x)", "<", "1.57", {"x": "real"}),
    ("log(x)", "<", "x-1", {"x": "positive"}),
    ("x*(1-x)", "<", "1/4", {"x": between(0, 1)}),
    ("x*exp(-x)", "<", "exp(-1)", {"x": "positive"}),
    ("a**2+b**2", ">", "2*a*b", {"a": "real", "b": "real"}),
    ("(x-3)**2", ">", "0", {"x": "positive"}),
    ("n", "<", "50", {"n": "intpos"}),
]
# Inequalities that fail far out, where only one variable has to go.
FAR_OUT = [
    ("integrate(x,x,0,a)", "<", "1000", {"a": "positive"}),
    ("integrate(x**2,x,0,a)", "<", "100*a", {"a": "positive"}),
    ("integrate(exp(-t),t,0,x)", "<", "0.9999", {"x": "positive"}),
    ("integrate(1/t,t,1,x)", "<", "5", {"x": between(1, "oo")}),
    ("integrate(1/(1+t**2),t,0,x)", "<", "1.57", {"x": "positive"}),
    ("integrate(D/V*exp(-k*t),t,0,oo)", "<", "10000", {"D": "positive", "V": "positive", "k": "positive"}),
    ("summ(k,k,1,n)", "<", "1000", {"n": "intpos"}),
    ("summ(1/k**2,k,1,n)", "<", "1.6", {"n": "intpos"}),
    ("summ(1/k,k,1,n)", "<", "5", {"n": "intpos"}),
]
# Right, and every sampled point agrees, but no engine here proves them.
SAMPLED_ONLY = [
    ("summ(x**n,n,0,oo)", "=", "1/(1-x)", {"x": between(-1, 1)}),
    ("summ(1/2**k*cos(k*w),k,0,oo)", "=", "(1-cos(w)/2)/(5/4-cos(w))", {"w": "real"}),
    ("integrate(1/t,t,1,x)", "<", "x-1", {"x": between(1, "oo")}),
]
ORAL_DOSE = {"ka": between(2, 5), "k": between(0, 1), "D": "positive", "V": "positive"}
# The same kinds of claim where they are right: the checks above must not cost these.
WHOLE_RANGE = [
    ("integrate(exp((2-s)*t),t,0,oo)", "=", "1/(s-2)", {"s": ABOVE_2}),
    ("integrate(sin(x)/x,x,0,oo)", "=", "pi/2", {}),
    ("integrate(x**p,x,0,1)", "=", "1/(p+1)", {"p": between(-1, "oo")}),
    ("integrate(exp(-(x-a)**2),x,-oo,oo)", "=", "sqrt(pi)", {"a": "real"}),
    ("integrate(cos(n*t)**2,t,0,2*pi)", "=", "pi", {"n": "intpos"}),
    ("integrate(sin(n*x)*cos(m*x),x,-pi,pi)", "=", "0", {"n": "intpos", "m": "intpos"}),
    ("integrate(D/V*exp(-k*t),t,0,oo)", "=", "D/(V*k)", {"D": "positive", "V": "positive", "k": "positive"}),
    ("integrate(ka*D/(V*(ka-k))*(exp(-k*t)-exp(-ka*t)),t,0,oo)", "=", "D/(V*k)", ORAL_DOSE),
    ("integrate(exp(-a*abs(t)),t,-1,1)", "=", "2*(1-exp(-a))/a", {"a": "positive"}),
    ("integrate(x,x,0,a)", ">=", "0", {"a": "real"}),
    ("diff(integrate(sin(t),t,0,x),x)", "=", "sin(x)", {"x": "real"}),
    ("integrate(abs(t),t,-1,1)", "=", "1", {"t": "positive"}),
    ("summ(binomial(n,k),k,0,n)", "=", "2**n", {"n": "intpos"}),
    ("summ(x**n/factorial(n),n,0,oo)", "=", "exp(x)", {"x": "real"}),
    ("abs(x-2)", "=", "x-2", {"x": ABOVE_2}),
    ("sqrt(1-sin(x)**2)", "=", "cos(x)", {"x": between(-1.5, 1.5)}),
    ("(exp(x)+1)-exp(x)", "=", "1", {"x": "real"}),
    ("cosh(x)-sinh(x)", "=", "exp(-x)", {"x": "real"}),
    ("abs(z)**2", "=", "z*conjugate(z)", {"z": "complex"}),
    ("exp(x)", ">", "1+x", {"x": "positive"}),
    ("log(x)", "<=", "x-1", {"x": "positive"}),
    ("tanh(x)", "<", "1", {"x": "real"}),
    ("a+b", ">=", "2*sqrt(a*b)", {"a": "positive", "b": "positive"}),
    ("(x-3)**2+0.0000001", ">", "0", {"x": "positive"}),
]
NEED_MAXIMA = [
    ("integrate(exp(-a*t)*sin(b*t),t,0,oo)", "=", "b/(a**2+b**2)", {"a": "positive", "b": "real"}),
    ("integrate(abs(x-50),x,0,a)", "=", "50*a-a**2/2", {"a": between(0, 50)}),
]


def check(claim):
    lhs, op, rhs, variables = claim
    problem, _ = problem_from_claim({"lhs": lhs, "op": op, "rhs": rhs, "vars": variables})
    return verify(problem, timeout_seconds=15, symbolic_budget_seconds=20, maxima_command=MAXIMA)


@pytest.mark.parametrize("claim", PART_OF_THE_RANGE, ids=lambda c: f"{c[0]}{c[1]}{c[2]}")
def test_a_claim_that_fails_in_part_of_the_range_never_holds(claim):
    result = check(claim)
    assert result.verdict != HOLDS, result


# 0 in general, and not for one value or for two equal ones.
EXCEPTIONS = [
    ("integrate(cos(n*t)*cos(3*t),t,0,2*pi)", "=", "0", {"n": "intpos"}),
    ("integrate(sin(n*x)*sin(m*x),x,-pi,pi)", "=", "0", {"n": "intpos", "m": "intpos"}),
    ("integrate(cos((n-17)*x),x,0,2*pi)", "=", "0", {"n": "intpos"}),
    ("integrate(exp(2*pi*I*(n-17)*t),t,0,1)", "=", "0", {"n": "intpos"}),
    ("integrate(sin(n*x)*sin(40*x),x,0,pi)", "=", "0", {"n": "intpos"}),
    ("integrate(sin(n*x)*sin((m+25)*x),x,0,pi)", "=", "0", {"n": "intpos", "m": "intpos"}),
    ("integrate(cos(n*t)*cos(14*t),t,0,2*pi)", "=", "0", {"n": "intpos"}),
    ("integrate(sin(n*pi*x/L)*sin(12*pi*x/L),x,0,L)", "=", "0", {"n": "intpos", "L": "positive"}),
]


@pytest.mark.parametrize("seconds", [1.1, 1.5, 2.5, 5])
@pytest.mark.parametrize("claim", EXCEPTIONS, ids=lambda c: c[0])
def test_an_exception_at_one_whole_number_is_never_missed_for_lack_of_time(claim, seconds):
    lhs, op, rhs, variables = claim
    problem, _ = problem_from_claim({"lhs": lhs, "op": op, "rhs": rhs, "vars": variables})
    result = verify(problem, timeout_seconds=seconds, symbolic_budget_seconds=seconds, maxima_command=MAXIMA)
    assert result.verdict != HOLDS, result


@pytest.mark.parametrize("domain", ["complex", "real", ["interval", 1, "oo"]], ids=str)
@pytest.mark.parametrize(("expansion", "verdict"), [
    ("1/(1-z**(-1)) - 0.5/(1-0.5*z**(-1))", FAILS), ("2/(1-z**(-1)) - 1/(1-0.5*z**(-1))", HOLDS)])
def test_partial_fractions_in_powers_of_1_over_z_are_told_apart(expansion, verdict, domain):
    problem, _ = problem_from_claim({"lhs": "1/((1-z**(-1))*(1-0.5*z**(-1)))", "op": "=", "rhs": expansion,
                                     "vars": {"z": domain}})
    result = verify(problem, timeout_seconds=10, symbolic_budget_seconds=10, maxima_command=MAXIMA)
    assert result.verdict == verdict, result


@pytest.mark.parametrize("seconds", [0.5, 1.1, 2])
def test_a_limit_of_an_integral_that_is_right_is_not_refuted_for_lack_of_time(seconds):
    problem = eq("limit(integrate(exp(-a*t),t,0,T),T,oo)", "1/a", {"a": "positive"})
    result = verify(problem, timeout_seconds=seconds, symbolic_budget_seconds=seconds, maxima_command=MAXIMA)
    assert result.verdict != FAILS, result


def test_nothing_is_confirmed_when_the_time_ran_out_before_the_points_were_compared(monkeypatch):
    def late(*_args):
        raise sampling.Deadline

    monkeypatch.setattr(sampling, "_sampled", late)
    problem = eq("integrate(cos(n*t)*cos(3*t),t,0,2*pi)", "0", {"n": "intpos"})
    evidence = numeric(problem, validate(problem))
    assert (evidence.verdict, evidence.detail, evidence.defined) == (OPEN, "timeout", False)


@pytest.mark.parametrize("claim", FAR_OUT, ids=lambda c: f"{c[0]}{c[1]}{c[2]}")
def test_an_inequality_that_fails_far_out_is_refuted(claim):
    result = check(claim)
    assert result.verdict == FAILS, result


@pytest.mark.parametrize("claim", SAMPLED_ONLY, ids=lambda c: f"{c[0]}{c[1]}{c[2]}")
def test_sampling_alone_proves_nothing_about_integrals_and_series(claim):
    lhs, op, rhs, variables = claim
    problem, _ = problem_from_claim({"lhs": lhs, "op": op, "rhs": rhs, "vars": variables})
    evidence = numeric(problem, validate(problem))
    assert evidence.verdict == OPEN and evidence.detail.endswith("not a proof"), evidence


@pytest.mark.skipif(not shutil.which(MAXIMA), reason="Maxima absent; set CALC_TEST_MAXIMA for the external executable")
@pytest.mark.parametrize("claim", NEED_MAXIMA, ids=lambda c: f"{c[0]}{c[1]}{c[2]}")
def test_a_right_claim_that_only_maxima_proves(claim):
    result = check(claim)
    assert result.verdict == HOLDS, result


@pytest.mark.parametrize("claim", WHOLE_RANGE, ids=lambda c: f"{c[0]}{c[1]}{c[2]}")
def test_a_claim_that_is_right_everywhere_still_holds(claim):
    result = check(claim)
    assert result.verdict == HOLDS, result


def test_a_bound_name_does_not_take_over_what_is_assumed_of_a_variable():
    problem = eq("integrate(abs(t),t,-t,1)", "1", {"t": "positive"})
    text = maxima.script(problem, validate(problem))
    assert "assume(v_t>0)" in text
    assert "integrate(abs(b_t),b_t,(-v_t)," in text


@pytest.mark.parametrize(("numeric_evidence", "verdict"), [
    (Evidence("numeric", OPEN, "timeout", "sampling", defined=True), HOLDS),
    (Evidence("numeric", HOLDS, "12 points agree", "sampling"), HOLDS),
    (Evidence("numeric", OPEN, "timeout", "sampling"), OPEN),
])
def test_a_symbolic_integral_needs_convergence(monkeypatch, numeric_evidence, verdict):
    monkeypatch.setattr(runner, "run_engine", lambda engine, *_: numeric_evidence if engine == "numeric"
                        else Evidence(engine, HOLDS, "test"))
    assert verify(eq("integrate(1/x**2,x,1,a)", "1-1/a", {"a": "positive"})).verdict == verdict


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
    ("x-0.1", ">=", ["interval", 0.1, 1, "[]"], HOLDS),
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
