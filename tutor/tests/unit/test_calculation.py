"""The calculation tool, including sixteen replayed problems."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from plugin.tm.services.calculation import InvalidProblem, maxima, runner, verify
from plugin.tm.services.calculation.sampling import numeric
from plugin.tm.services.calculation.syntax import engine_order, validate
from plugin.tm.services.calculation.types import Evidence

MAXIMA = os.environ.get("CALC_TEST_MAXIMA", shutil.which("maxima") or "")


def eq(lhs, rhs, variables=None):
    return {"kind": "eq", "lhs": lhs, "rhs": rhs, "vars": variables or {}}


def rel(expr, op, variables=None):
    return {"kind": "rel", "expr": expr, "op": op, "vars": variables or {}}


@pytest.mark.parametrize(("problem", "detail"), [
    (eq("1", "4"), "difference=-3.0"),
    (eq("mat([[1,2],[3,4]])", "mat([[2,9],[1,4]])"),
     "difference=-7.0 at index=(0,1) (zero-based)"),
    (rel("3", "<="), "value=3.0"),
    (rel("-3", ">="), "value=-3.0"),
])
def test_numeric_counterexample_reports_signed_value(problem, detail):
    result = verify(problem, maxima_command="/nonexistent/maxima")
    assert result.verdict == "不成立"
    numeric = next(item for item in result.evidence if item.engine == "numeric")
    assert detail in numeric.detail
    assert "relative error" not in numeric.detail and "not a proof" not in numeric.detail


PLANCK = {"f": "positive"}


@pytest.mark.parametrize(("problem", "truth"), [
    # Both sides far below 1: only their ratio tells whether they are equal.
    (eq("6.626e-34*f", "6.626e-33*f", PLANCK), False),
    (eq("6.626e-34*f", "6.626e-34*f*(1+1e-3)", PLANCK), False),
    (eq("6.626e-34*(f+1)", "6.626e-34*f+6.626e-34", PLANCK), True),
    (eq("1e-60*x", "2e-60*x", {"x": "real"}), False),
    (eq("6.626e-34*f", "0", PLANCK), False),
    (eq("mat([[1,6.626e-34*f]])", "mat([[1,6.626e-33*f]])", PLANCK), False),
    (eq("integrate(6.626e-34*x*f,x,0,1)", "3.313e-34*f", PLANCK), None),
    (eq("integrate(6.626e-34*x*f,x,0,1)", "3.313e-33*f", PLANCK), False),
    (rel("6.626e-34*f-6.626e-33*f", ">=", PLANCK), False),
    # Far above 1.
    (eq("6.022e23*n", "6.022e24*n", {"n": "positive"}), False),
    (eq("(1e40*n)**2", "1e80*n**2", {"n": "positive"}), True),
    # Near zero: rounding noise is not a difference, a lost term is not an equality.
    (eq("sin(pi)*x", "0", {"x": "real"}), True),
    (eq("0.1*x+0.2*x-0.3*x", "0", {"x": "real"}), True),
    (eq("(x+1)**2-x**2-2*x-1", "0", {"x": "real"}), True),
    (eq("(1+1e-60*f)-1", "1e-60*f", PLANCK), True),
    (eq("(1+1e-60*f)-1", "2e-60*f", PLANCK), False),
    (eq("(1e60+f)-1e60", "f", PLANCK), True),
    (rel("(x-1)**2", ">=", {"x": "real"}), True),
], ids=lambda value: str(value.get("lhs", value.get("expr"))) + "|" + str(value.get("rhs", value.get("op")))
    if isinstance(value, dict) else "")
def test_the_numeric_engine_judges_by_relative_size(problem, truth):
    """None: the values agree, but sampling is no proof for an integral with a variable."""
    evidence = runner.run_engine("numeric", problem, validate(problem), 8, "")
    assert evidence.verdict == {True: "成立", False: "不成立", None: "无法判断"}[truth], evidence.detail


def test_a_difference_too_small_to_matter_is_still_not_an_equality():
    problem = eq("1+6.626e-34*f", "1+6.626e-33*f", {"f": ["interval", 0, 1]})
    evidence = runner.run_engine("numeric", problem, validate(problem), 8, "")
    assert evidence.verdict == "无法判断", evidence.detail


B = "mat([[0,-2,0],[-2,-4,-2],[-2,-2,-2]])"
F = "x**2*(k*x)/(x**4+(k*x)**2)"
C = "mat([[a,b,c],[b,c,a],[c,a,b]])"
ABC = "a**3+b**3+c**3-3*a*b*c"
INTERVALS = {"p": ["interval", 0, 1], "q": ["interval", 0, 1]}

# Sixteen calculation problems; R01 … R16 are their ids. None: true, and no engine here proves it.
REPLAY = [
    (eq(f"mpow({B},3)", f"-4*mpow({B},2)"), False),
    (eq(f"mpow({B},3)", f"-6*mpow({B},2)"), True),
    (rel("(1+2*cos(3*pi/4))/8", ">="), False),
    (rel("(1+2*cos(3*pi/4))/8", "<"), True),
    (eq("(1+2*cos(6*pi/4))/8", "Rational(1,8)"), True),
    (eq(F, "0", {"x": "real", "k": "real"}), False),
    (eq(f"limit({F},x,0)", "0", {"k": "positive"}), True),
    (eq(f"det({C})", ABC, dict.fromkeys("abc", "real")), False),
    (eq(f"det({C})", f"-({ABC})", dict.fromkeys("abc", "real")), True),
    (eq("(p*q)/q", "p*q", INTERVALS), False),
    (eq("(p*q)/q", "p", INTERVALS), True),
    (eq("summ(-2**(-m)*z**m,m,1,oo)", "1/(1-2/z)", {"z": ["interval", 0, 2]}), None),
    (eq("summ(2**(-m)*z**m,m,1,oo)", "1/(1-2/z)", {"z": ["interval", 0, 2]}), False),
    (eq("(2+I)**3", "2+11*I"), True),
    (eq("taylor(sin(x),x,0,5)", "x-x**3/2+x**5/24", {"x": "real"}), False),
    (eq("100*pi", "2*pi*100"), False),
]

CATEGORIES = [
    (eq("(x**4-y**4)/(x-y)", "x**3+x**2*y+x*y**2+y**3", dict.fromkeys("xy", "real")), True),
    (eq("(x**2+x+1)*(x**2-x+1)", "x**4-x**2+1", {"x": "real"}), False),
    (eq("sin(3*x)", "3*sin(x)-4*sin(x)**3", {"x": "real"}), True),
    (eq("sqrt(x**2)", "x", {"x": "real"}), False),
    (eq("sqrt(x**2)", "x", {"x": "positive"}), True),
    (eq("inv(mat([[1,1,0],[0,1,1],[0,0,1]]))", "mat([[1,-1,1],[0,1,-1],[0,0,1]])"), True),
    (eq("mpow(mat([[1,1],[0,1]]),n)", "mat([[1,n**2],[0,1]])", {"n": "intpos"}), False),
    (eq("summ(k**3,k,1,n)", "(n*(n+1)/2)**2", {"n": "intpos"}), True),
    (eq("summ(1/k**4,k,1,oo)", "pi**4/96"), False),
    (eq("limit(sin(x)/x,x,0)", "1"), True),
    (eq("limit((tan(x)-sin(x))/x**3,x,0)", "Rational(1,6)"), False),
    (eq("integrate(exp(-x**2),x,-oo,oo)", "sqrt(pi)"), True),
    (eq("integrate(x**4*exp(-x),x,0,oo)", "120"), False),
    (eq("diff(x*besselj(1,x),x)", "x*besselj(0,x)", {"x": "positive"}), True),
    (eq("diff(airyai(x),x,2)", "x*airyai(x)", {"x": "real"}), True),
    (eq("diff(tan(x),x)", "1-tan(x)**2", {"x": "real"}), False),
    (rel("x**2-2*x+1", ">=", {"x": "real"}), True),
    (rel("x**4-4*x+Rational(29,10)", ">=", {"x": "real"}), False),
    (rel("(x**2+1)/(x+1)-Rational(83,100)", ">=", {"x": "positive"}), False),
    (eq("residue(1/(z**2+1),z,I)", "-I/2"), True),
    (eq("sqrt(z**2)", "z", {"z": "complex"}), False),
    (eq("log(exp(z))", "z", {"z": "complex"}), False),
]


@pytest.mark.parametrize(("problem", "truth"), REPLAY + CATEGORIES,
                         ids=[f"R{i:02}" for i in range(1, 17)] + [f"category{i}" for i in range(len(CATEGORIES))])
def test_replay_and_categories(problem, truth):
    result = verify(problem, maxima_command=MAXIMA or "/nonexistent/maxima")
    assert result.verdict == {True: "成立", False: "不成立", None: "无法判断"}[truth], result
    assert any(e.engine == "numeric" for e in result.evidence)


@pytest.mark.parametrize("source", [
    "__import__('os')", "x.__class__", "[x for x in [1]]", "(lambda:1)()",
    "sin(x=1)", "open(1)", "True", "'system(quit)'", "x[0]", "1 if x else 2",
    "sin(*[1])", "limit(x,x,0,'system(1)')", "mat([[1],[2,3]])",
    "1e999", "1%2", "x == 1", "x and 1", "2**" + "2**"*100 + "2",
])
def test_ast_rejects(source):
    with pytest.raises(InvalidProblem):
        verify(eq(source, "0", {"x": "real"}))


@pytest.mark.parametrize("variables", [
    {"x);system(1)": "real"}, {"sin": "real"}, {"x": "unknown"},
    {"x": ["interval", 1, 0]}, {"x": ["interval", 0, float("inf")]},
])
def test_invalid_domains(variables):
    with pytest.raises(InvalidProblem):
        verify(eq("0", "0", variables))


def test_undeclared_and_bound_scope():
    with pytest.raises(InvalidProblem):
        verify(eq("x", "1"))
    with pytest.raises(InvalidProblem):
        verify(eq("integrate(x,x,0,x)", "1"))
    validate(eq("integrate(x,x,0,1)", "Rational(1,2)"))


@pytest.mark.parametrize(("problem", "reason"), [
    ({"kind": "eq", "lhs": "1", "vars": {}}, "equation_fields"),
    ({"kind": "eq", "lhs": "1", "rhs": "1", "op": ">", "vars": {}}, "equation_fields"),
    ({"kind": "rel", "expr": "x", "vars": {"x": "real"}}, "relation_fields"),
    ({"kind": "rel", "expr": "x", "op": ">", "rhs": "0", "vars": {"x": "real"}},
     "relation_fields"),
])
def test_problem_kind_requires_its_matching_fields(problem, reason):
    with pytest.raises(InvalidProblem, match=reason):
        validate(problem)


@pytest.mark.parametrize(("problem", "order"), [
    (eq("integrate(log(sin(x)),x,0,pi/2)", "-pi*log(2)/2"), ("maxima", "sympy")),
    (eq("integrate(log(x),x,0,1)", "-1"), ("maxima", "sympy")),
    (eq("residue(exp(1/z),z,0)", "0"), ("sympy",)),
    (eq("log(exp(z))", "z", {"z": "complex"}), ("sympy",)),
    (eq("sqrt(x**2)", "x", {"x": "real"}), ("sympy",)),
    (eq("x+x", "2*x", {"x": "real"}), ("sympy", "maxima")),
])
def test_routing(problem, order):
    assert engine_order(problem, validate(problem)) == order
    problem["category"] = "poly"
    assert engine_order(problem, validate(problem)) == order


def test_maxima_chain_has_no_radcan():
    text = maxima.script(eq("x+x", "2*x", {"x": "real"}), validate(eq("x+x", "2*x", {"x": "real"})))
    assert "radcan" not in text
    assert "v_x" in text


def test_maxima_sum_package_is_optional_and_load_errors_are_caught(monkeypatch):
    simple = eq("x+x", "2*x", {"x": "real"})
    simple_script = maxima.script(simple, validate(simple))
    assert "load(" not in simple_script

    summed = eq("summ(k,k,1,1)+1", "2")
    monkeypatch.setattr(maxima, "SUM_PACKAGE", "no_such_pkg_xyz")
    sum_script = maxima.script(summed, validate(summed))
    assert "errcatch(load(no_such_pkg_xyz))" in sum_script
    assert "sum_simplify_" in sum_script


@pytest.mark.skipif(not MAXIMA, reason="Maxima absent; set CALC_TEST_MAXIMA for the external executable")
@pytest.mark.parametrize("problem", [
    eq("summ(k,k,1,1)+1", "2"),
    eq("x+x", "2*x", {"x": "real"}),
])
def test_maxima_missing_sum_package_does_not_abort_other_calculation(monkeypatch, problem):
    monkeypatch.setattr(maxima, "SUM_PACKAGE", "no_such_pkg_xyz")
    result = runner.run_engine("maxima", problem, validate(problem), 5, MAXIMA)
    assert result.verdict == "成立", result


@pytest.mark.skipif(not MAXIMA, reason="Maxima absent; set CALC_TEST_MAXIMA for the external executable")
@pytest.mark.parametrize("expression", [
    "inf", "minf", "infinity", "und", "ind",
    "'limit(sin(v_x),v_x,inf)", "'integrate(sin(v_x),v_x,0,1)",
    "'sum(sin(v_k),v_k,1,inf)",
])
def test_maxima_checks_evaluated_sides_before_subtraction(monkeypatch, expression):
    # Exercise Maxima's actual noun/sentinel representation, including
    # identical unevaluated sides which subtraction would cancel to zero.
    monkeypatch.setattr(maxima, "emit", lambda _: expression)
    problem = eq("1", "1")
    evidence = runner.run_engine("maxima", problem, validate(problem), 5, MAXIMA)
    assert evidence.verdict == "无法判断", evidence
    assert evidence.detail == "unsafe_expression", evidence


@pytest.mark.parametrize(("lhs", "rhs"), [
    ("limit(1/x,x,0)", "limit(-1/x,x,0)"),
    ("limit(sin(1/x),x,0)", "limit(cos(1/x),x,0)"),
    ("limit(x,x,oo)", "limit(x**2,x,oo)"),
    ("integrate(1/x,x,-1,1)", "0"),
])
def test_maxima_does_not_prove_unsafe_infinite_or_integral_results(lhs, rhs):
    result = verify(eq(lhs, rhs), maxima_command=MAXIMA or "/nonexistent/maxima")
    assert result.verdict != "成立", result


def test_maxima_principal_value_output_is_not_a_conclusion():
    evidence = maxima.decode("Principal Value\n@@ZERO identity\n@@DONE")
    assert evidence.verdict == "无法判断"
    assert evidence.detail == "principal_value"


def test_numeric_limit_cannot_support_true(monkeypatch):
    def fake(engine, *_):
        if engine == "numeric":
            return Evidence(engine, "成立", "sampled", "sampling")
        return Evidence(engine, "无法判断", "symbolic_unknown")

    monkeypatch.setattr(runner, "run_engine", fake)
    result = verify(eq("limit(sin(1/x),x,0)", "0"))
    numeric = next(item for item in result.evidence if item.engine == "numeric")
    assert result.verdict == "无法判断"
    assert numeric.verdict == "无法判断"
    assert numeric.detail == "limit_numeric_cannot_prove"


@pytest.mark.parametrize(("lhs", "rhs", "expected"), [
    ("limit(sin(1/x),x,0)", "0", "无法判断"),
    ("limit(x*sin(1/x),x,0)", "0", "成立"),
    ("limit(cos(1/x),x,0)", "1", "不成立"),
])
def test_oscillating_limit_regressions(lhs, rhs, expected):
    result = verify(eq(lhs, rhs), maxima_command=MAXIMA or "/nonexistent/maxima")
    assert result.verdict == expected, result


@pytest.mark.parametrize("problem", [None, 3, [], "invalid"])
def test_invalid_problem_type_raises_documented_exception(problem):
    with pytest.raises(InvalidProblem):
        verify(problem)


@pytest.mark.parametrize("value", [0, -1, True, "5", float("nan"), float("inf")])
@pytest.mark.parametrize("parameter", ["timeout_seconds", "symbolic_budget_seconds"])
def test_invalid_timeout_raises_value_error(parameter, value):
    with pytest.raises(ValueError):
        verify(eq("1", "1"), **{parameter: value})


@pytest.mark.parametrize("rhs", ["0", "2"])
def test_essential_residue_wrong_claim_never_true(rhs):
    result = verify(eq("residue(exp(1/z),z,0)", rhs))
    assert result.verdict != "成立", result
    assert all(e.engine != "maxima" for e in result.evidence)


def test_known_sympy_residue_bug_conflicts():
    # Both engines must finish for the conflict to show; sampling alone takes over 2 s on an idle host.
    result = verify(eq("residue(z**3*exp(1/z),z,0)", "Rational(1,24)"),
                    timeout_seconds=30, symbolic_budget_seconds=30)
    assert result.verdict == "无法判断", result
    assert {e.verdict for e in result.evidence if e.engine in ("sympy", "numeric")} == {"成立", "不成立"}


def test_complex_samples_cross_log_cut():
    import random

    import mpmath as mp

    from plugin.tm.services.calculation.sampling import sample

    rng = random.Random(12345)
    points = [sample("complex", rng, mp) for _ in range(100)]
    assert all(-5 <= p.real <= 5 and -5 <= p.imag <= 5 for p in points)
    assert any(p.imag > mp.pi for p in points)
    assert any(p.imag < -mp.pi for p in points)


def test_parallel_and_conflict(monkeypatch):
    barrier = threading.Barrier(2, timeout=2)

    def fake(engine, *_):
        barrier.wait()
        return Evidence(engine, "成立" if engine == "sympy" else "不成立", "test")
    monkeypatch.setattr(runner, "run_engine", fake)
    assert verify(eq("1", "1")).verdict == "无法判断"


def test_real_timeout():
    result = verify(eq("1", "1"), timeout_seconds=.001)
    assert result.verdict == "无法判断"
    assert all(e.verdict == "无法判断" for e in result.evidence)
    assert any(e.engine == "sympy" and e.detail == "timeout" for e in result.evidence)
    assert any(e.engine == "numeric" and e.detail == "timeout" for e in result.evidence)
    assert all(
        e.detail == "timeout" or (e.engine == "maxima" and e.detail == "engine_unavailable")
        for e in result.evidence
    )


def test_finished_process_result_is_rejected_after_deadline(monkeypatch):
    times = iter([0, 0, 2])
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(
        pid=123456, poll=lambda: 0, returncode=0,
    ))
    monkeypatch.setattr(runner.os, "killpg", lambda *_: None)
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run_process(["unused"], 1)


def test_rss_monitor_only_walks_own_process_tree(monkeypatch):
    original = Path.glob

    def scoped_glob(path, pattern):
        assert path != Path("/proc"), "must not enumerate the host's processes"
        assert pattern == "task/*/children"
        return original(path, pattern)

    monkeypatch.setattr(Path, "glob", scoped_glob)
    assert runner.group_rss(os.getpid()) > 0


def test_kills_descendant_process_group(tmp_path):
    pid_file = tmp_path / "pid"
    child = "import time; time.sleep(60)"
    program = ("import subprocess,sys,time; "
               f"p=subprocess.Popen([sys.executable,'-c',{child!r}]); "
               f"open({str(pid_file)!r},'w').write(str(p.pid)); time.sleep(60)")
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run_process([sys.executable, "-c", program], .7)
    pid = int(pid_file.read_text())
    stat = Path(f"/proc/{pid}/stat")

    def gone() -> bool:
        # A dead child can remain a zombie briefly until its new parent reaps it.
        try:
            return stat.read_text().split()[2] == "Z"
        except (FileNotFoundError, ProcessLookupError):
            return True

    # Kernel process exit is asynchronous and cannot advance with a fake clock.
    deadline = time.monotonic() + 5  # noqa: TID251 -- bound polling of real kernel process state after SIGKILL.
    while not gone() and time.monotonic() < deadline:  # noqa: TID251 -- observe actual descendant exit before the hang guard.
        time.sleep(.01)  # noqa: TID251 -- yield between bounded kernel-state polls; this Python build has no pidfd_open.
    assert gone()


def test_network_disabled():
    code, output = runner.run_process(
        [sys.executable, "-c", "import socket; socket.socket()"], 2,
    )
    assert code != 0
    assert "Operation not permitted" in output


def test_child_process_receives_only_minimal_environment(monkeypatch):
    monkeypatch.setenv("CALC_TEST_SECRET", "must-not-pass")
    code, output = runner.run_process([
        sys.executable, "-c",
        "import json,os; print(json.dumps({k:os.getenv(k) for k in ('PATH','LANG','HOME','CALC_TEST_SECRET')}))",
    ], 2)
    assert code == 0
    environment = json.loads(output)
    assert environment["PATH"]
    assert environment["LANG"] == "C.UTF-8"
    assert environment["HOME"]
    assert not Path(environment["HOME"]).exists()
    assert environment["CALC_TEST_SECRET"] is None


@pytest.mark.parametrize("engine", ["sympy", "numeric"])
def test_worker_imports_with_unusable_parent_pythonpath(monkeypatch, tmp_path, engine):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "does-not-exist"))
    original = runner.run_process

    def without_site_packages(command, *args, **kwargs):
        # Require explicit import roots, including dependencies normally made
        # available by site.py; -I alone already ignores parent PYTHONPATH.
        return original([*command[:2], "-S", *command[2:]], *args, **kwargs)

    monkeypatch.setattr(runner, "run_process", without_site_packages)
    problem = eq("1 + 1", "2")
    evidence = runner.run_engine(engine, problem, validate(problem), 5, "/nonexistent/maxima")
    assert evidence.verdict == "成立", evidence


def test_worker_stderr_detail_is_short_and_redacted():
    detail = runner._stderr_summary(
        "Traceback: PYTHONPATH=/secret/path HOME=/secret/home "
        "worker failed because seccomp_unavailable" + " secret" * 500
    )
    assert "secret" not in detail
    assert len(detail) <= 360
    assert "seccomp_unavailable" in detail


@pytest.mark.parametrize(("stderr", "detail"), [
    (("python: error while loading shared libraries: libpython3.15t.so.1.0: "
      "cannot open shared object file"), "loader_missing_library:libpython3.15t.so.1.0"),
    ("Traceback:\nModuleNotFoundError: No module named 'sympy'\n", "ModuleNotFoundError:sympy"),
    ("Traceback:\nOSError: [Errno 1] seccomp_unavailable", "sandbox_unavailable:seccomp_unavailable"),
    ("Traceback:\nRuntimeError: a-secret-environment-value\n", "RuntimeError"),
])
def test_failed_worker_reports_safe_stderr_summary(monkeypatch, stderr, detail):
    monkeypatch.setattr(runner, "run_process", lambda *a, **kw: (1, "", stderr))
    problem = eq("1", "1")
    evidence = runner.run_engine("numeric", problem, validate(problem), 5, "")
    assert evidence.verdict == "无法判断"
    assert evidence.detail == f"worker_exit:{detail}"


def test_memory_limit():
    with pytest.raises(MemoryError):
        runner.run_process([sys.executable, "-c", "import time; x=bytearray(64*1024**2); time.sleep(2)"], 3, memory_limit_mb=32)


@pytest.mark.skipif(not MAXIMA, reason="Maxima absent; set CALC_TEST_MAXIMA for the external executable")
@pytest.mark.parametrize(("problem", "truth"), [
    (eq("integrate(x**4*exp(-x),x,0,oo)", "24"), True),
    (eq("integrate(exp(-x**2),x,-oo,oo)", "sqrt(pi)"), True),
    (eq("integrate(x**4*exp(-x),x,0,oo)", "120"), False),
])
def test_real_maxima(problem, truth):
    trees = validate(problem)
    evidence = runner.run_engine("maxima", problem, trees, 5, MAXIMA)
    assert evidence.verdict == ("成立" if truth else "不成立"), evidence


@pytest.mark.skipif(not MAXIMA, reason="Maxima absent; set CALC_TEST_MAXIMA for the external executable")
@pytest.mark.parametrize(("problem", "details"), [
    (eq("integrate(log(sin(x)),x,0,pi/2)", "-pi*log(2)/2"), {"no symbolic conclusion"}),
    (eq("integrate(x**2/(exp(x)-1),x,0,oo)", "2*zeta(3)"), {"unsafe_expression"}),
])
def test_what_maxima_leaves_in_polylogarithms_is_settled_by_the_other_engines(problem, details):
    """Maxima 5.45 stops at li[2](%i) in one and at an unevaluated limit in the other; later versions may finish."""
    evidence = runner.run_engine("maxima", problem, validate(problem), 5, MAXIMA)
    assert evidence.verdict == "成立" or (evidence.verdict == "无法判断" and evidence.detail in details), evidence
    assert verify(problem, timeout_seconds=15, symbolic_budget_seconds=20, maxima_command=MAXIMA).verdict == "成立"


@pytest.mark.parametrize(("lhs", "op", "rhs"), [
    ("9**9**9", "=", "9**9**9+1"),
    ("9**9**9", ">", "9**9**9+1"),
    ("exp(5000)", "=", "exp(5000)+1"),
    ("exp(-5000)+1", "=", "1"),
    ("integrate(x,x,0,1)+9**9**9", "=", "9**9**9"),
])
def test_a_difference_lost_in_a_huge_number_is_no_agreement(lhs, op, rhs):
    problem = (eq(lhs, rhs) if op == "=" else
               {"kind": "rel", "expr": f"({lhs})-({rhs})", "op": op, "vars": {}, "category": ""})
    assert numeric(problem, validate(problem)).verdict != "成立"
    assert verify(problem, timeout_seconds=3, symbolic_budget_seconds=3).verdict != "成立"


def test_maxima_unavailable_falls_back():
    result = verify(eq("integrate(x,x,0,1)", "Rational(1,2)"), maxima_command="/nonexistent/maxima")
    assert result.verdict == "成立"
    assert result.evidence[0].engine == "maxima"
    assert result.evidence[0].verdict == "无法判断"
    assert result.evidence[0].detail == "engine_unavailable"
