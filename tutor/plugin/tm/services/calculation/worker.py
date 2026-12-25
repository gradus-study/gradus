"""One-shot worker. Launched by runner; imports engines only in the child."""

from dataclasses import asdict
import json
from pathlib import Path
import signal
import sys
import time

if __package__ in (None, ""):
    # Direct isolated launch avoids importing the teaching pipeline in a worker.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    if sys.argv[1:2] == ["--import-paths"]:
        sys.path.extend(json.loads(sys.argv[2]))
        del sys.argv[1:3]
    __package__ = "calculation"

from .divergence import Unknown, contradicted_at_an_end, judge
from .evaluate import symbolic_eval, symbols
from .sampling import MAX_END_CASES, Deadline, end_cases, numeric
from .syntax import infinite_claim, validate
from .types import Evidence


def symbolic(problem, trees):
    """The claim inside the ranges and at each closed end: it holds only if it holds in all of them."""
    import sympy as sp

    cases = end_cases(problem["vars"])
    if len(cases) > MAX_END_CASES:
        return Evidence("sympy", "无法判断", "too_many_closed_ends")
    claim = infinite_claim(problem, trees)
    found = []
    for ends in cases:
        try:
            fixed = {name: sp.Rational(str(end)) for name, end in ends.items()}
            if claim:
                evidence = infinite(claim, problem["vars"], fixed, sp)
            else:
                evidence = symbolic_case(problem, trees, {**symbols(problem, trees, sp), **fixed}, sp)
        except Exception as exc:  # noqa: BLE001 -- another end may still refute the claim
            evidence = Evidence("sympy", "无法判断", f"worker_error:{type(exc).__name__}")
        if ends and evidence.verdict != "无法判断":
            evidence = Evidence("sympy", evidence.verdict, f"{evidence.detail}; at end {ends}")
        if evidence.verdict == "不成立":
            return evidence
        found.append(evidence)
    return next((e for e in found if e.verdict == "无法判断"), found[0])


def symbolic_case(problem, trees, env, sp):
    values = [symbolic_eval(t, env, sp) for t in trees]
    difference = values[0] - values[1] if problem["kind"] == "eq" else values[0]
    entries = list(difference) if isinstance(difference, sp.MatrixBase) else [difference]
    unevaluated = (sp.Integral, sp.Sum, sp.Limit, sp.Derivative, sp.Piecewise)
    chain = (
        ("identity", lambda x: x), ("cancel", sp.cancel), ("expand", sp.expand),
        ("simplify", sp.simplify), ("trigsimp", sp.trigsimp),
        ("expand_trig", lambda x: sp.simplify(sp.expand_trig(x))),
        ("gammasimp", sp.gammasimp), ("besselsimp", sp.besselsimp),
        ("expand_func", lambda x: sp.simplify(sp.expand_func(x))),
    )
    if problem["kind"] == "rel":
        end = contradicted_at_an_end(problem, trees, sp)
        if end:
            return Evidence("sympy", "不成立", f"counterexample near {end}")
    for name, simplify in chain:
        try:
            candidates = [simplify(entry) for entry in entries]
            if any(x.has(*unevaluated, sp.nan, sp.zoo, sp.oo, -sp.oo) for x in candidates):
                continue
            if problem["kind"] == "eq":
                if all(x == 0 for x in candidates):
                    return Evidence("sympy", "成立", f"{name}: difference = 0")
                for x in candidates:
                    if not x.free_symbols and x.is_zero is False and x.is_finite is True:
                        return Evidence("sympy", "不成立", f"{name}: difference = {str(x)[:160]}")
            else:
                x = candidates[0]
                prop = {">=": x.is_nonnegative, ">": x.is_positive,
                        "<": x.is_negative, "<=": x.is_nonpositive}[problem["op"]]
                # False positivity of a variable expression is not a
                # counterexample: the property may describe non-universal sign.
                if prop is True:
                    return Evidence("sympy", "成立", f"{name}: sign verified")
                if not x.free_symbols and prop is False:
                    return Evidence("sympy", "不成立", f"{name}: difference = {str(x)[:160]}")
        except Exception:  # noqa: BLE001, S112 -- one failed simplifier is not a verdict
            continue
    return Evidence("sympy", "无法判断", "no symbolic conclusion")


def infinite(claim, variables, fixed, sp):
    tree, sign = claim
    try:
        holds, detail = judge(tree, sign, variables, fixed, sp)
    except Unknown as exc:
        return Evidence("sympy", "无法判断", f"no comparison test applies: {exc}")
    return Evidence("sympy", "成立" if holds else "不成立", detail[:400])


def _stop(*_):
    raise Deadline


def main():
    engine = sys.argv[1]
    if len(sys.argv) > 2 and engine == "numeric":
        # Stop before the runner does, so that what was found out about convergence is not lost.
        signal.signal(signal.SIGALRM, _stop)
        # Again every tenth of a second: a library may swallow the first one, as Python does in a callback.
        signal.setitimer(signal.ITIMER_REAL, max(.001, float(sys.argv[2]) - time.monotonic()), .1)
    try:
        problem = json.load(sys.stdin)
        trees = validate(problem)
        result = (symbolic if engine == "sympy" else numeric)(problem, trees)
    except Deadline:
        result = Evidence(engine, "无法判断", "timeout")
    except Exception as exc:  # noqa: BLE001 -- worker boundary must return unknown
        result = Evidence(engine, "无法判断", f"worker_error:{type(exc).__name__}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    print(json.dumps(asdict(result), ensure_ascii=False))


if __name__ == "__main__":
    main()
