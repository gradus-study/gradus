"""One-shot worker. Launched by runner; imports engines only in the child."""

import ast
import itertools
import json
import random
import sys
from dataclasses import asdict
from pathlib import Path

if __package__ in (None, ""):
    # Direct isolated launch avoids importing the teaching pipeline in a worker.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    if sys.argv[1:2] == ["--import-paths"]:
        sys.path.extend(json.loads(sys.argv[2]))
        del sys.argv[1:3]
    __package__ = "calculation"

from .divergence import Unknown, judge, settles
from .evaluate import numeric_eval, symbolic_eval, symbols
from .syntax import BINDERS, bounds, closed_ends, infinite_claim, validate
from .types import Evidence

#: Closed ends are checked one by one, in every combination of the variables that have them.
MAX_END_CASES = 9


def end_cases(variables):
    """Every way to put variables at closed ends of their ranges, ``{}`` (none of them) first."""
    choices = [[None, *closed_ends(domain)] for domain in variables.values()]
    return [{name: end for name, end in zip(variables, picked, strict=True) if end is not None}
            for picked in itertools.islice(itertools.product(*choices), MAX_END_CASES + 1)]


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


def sample(domain, rng, mp):
    if domain == "real":
        return mp.mpf(rng.uniform(-5, 5))
    if domain == "positive":
        return mp.exp(rng.uniform(-3, 2))
    if domain == "complex":
        return mp.mpc(rng.uniform(-5, 5), rng.uniform(-5, 5))
    if domain == "intpos":
        return rng.randint(1, 10)
    a, b, _, _ = bounds(domain)
    if a is None and b is None:
        return sample("real", rng, mp)
    if a is None or b is None:
        end = mp.mpf(b if a is None else a)
        # Not very close to the end: exp(-(s-2)*t) then decays too slowly to integrate in time.
        distance = mp.exp(rng.uniform(-1, 3)) * max(1, abs(end))
        return end - distance if a is None else end + distance
    return mp.mpf(a) + (mp.mpf(b) - a) * mp.mpf(rng.uniform(.0001, .9999))


#: Below this size a difference may be two values that both lost a term to rounding.
_SMALL = "1e-20"


def _settled(low, high, mp):
    """What a second look at higher precision says: "zero", "real" or None when neither is clear.

    Rounding noise shrinks as digits are added; a difference between the two sides does not. The
    size of the difference says nothing: 1e-33 is noise next to 1 and an error next to 1e-34.
    """
    if high == 0 or abs(high) <= mp.mpf("1e-10") * abs(low):
        return "zero"
    return "real" if abs(high - low) <= mp.mpf("1e-3") * abs(high) else None


def numeric_infinite(claim, variables):
    """Look for a value that settles. Growth that goes on proves nothing, however long it is watched."""
    import mpmath as mp

    rng = random.Random(12345)
    for _ in range(3 if variables else 1):
        env = {name: sample(domain, rng, mp) for name, domain in variables.items()}
        try:
            settled = settles(claim[0], env, mp)
        except Exception:  # noqa: BLE001, S112 -- singular/unsupported sample is discarded
            continue
        if settled:
            point = {k: mp.nstr(v, 9) for k, v in env.items()}
            return Evidence("numeric", "不成立", f"counterexample point={point}; the value settles", "sampling")
    return Evidence("numeric", "无法判断", "sampling_cannot_prove_divergence", "sampling")


def numeric(problem, trees):
    import mpmath as mp

    claim = infinite_claim(problem, trees)
    if claim:
        return numeric_infinite(claim, problem["vars"])
    rng = random.Random(12345)
    variables = problem["vars"]
    relation = problem["kind"] == "rel"
    target = (300 if relation else 12) if variables else 1
    passed = 0
    ambiguous = False
    worst = []
    # Limits, sums and integrals are slow with many digits; plain arithmetic is not.
    slow = any(isinstance(node, ast.Call) and node.func.id in BINDERS
               for tree in trees for node in ast.walk(tree))

    def entries(env, digits):
        """((row, column) or None, left, right) for each compared number; a relation has right 0."""
        with mp.workdps(digits):
            values = [numeric_eval(tree, env, mp) for tree in trees]
            if relation:
                value = values[0]
                if abs(mp.im(value)) > mp.mpf("1e-20") or not mp.isfinite(value):
                    raise ValueError("nonreal")
                return [(None, mp.re(value) * (1 if problem["op"] in (">", ">=") else -1), mp.mpf(0))]
            left, right = values
            if isinstance(left, mp.matrix) != isinstance(right, mp.matrix):
                raise ValueError("shape")
            if not isinstance(left, mp.matrix):
                rows = [(None, left, right)]
            elif (left.rows, left.cols) != (right.rows, right.cols):
                raise ValueError("shape")
            else:
                rows = [((r, c), left[r, c], right[r, c])
                        for r in range(left.rows) for c in range(left.cols)]
            if not all(mp.isfinite(abs(x)) and mp.isfinite(abs(y)) for _, x, y in rows):
                raise ValueError("nonfinite")
            return rows

    def settle(env, index, low, high):
        """:func:`_settled`, looking again with more digits when the first two looks may both have
        lost a term: (1 + 1e-60) - 1 is 0 with 30 digits and with 50."""
        kind = _settled(low, high, mp)
        if kind == "zero" or (kind == "real" and slow and abs(high) >= mp.mpf(_SMALL)):
            return kind
        digits = (100 if slow else 250) + max(0, -mp.mag(high) // 3)
        for more in (0,) if slow else (0, 100):
            _, left, right = entries(env, int(min(digits, 1000)) + more)[index]
            with mp.workdps(50):
                low, high = high, left - right
                kind = _settled(low, high, mp)
            if kind:
                break
        return kind

    def compare(env):
        """"agree", "differ", "ambiguous" or None for an unusable point, with the difference."""
        rough, fine = entries(env, 30), entries(env, 50)
        verdict, differing = "agree", []
        for index, ((_, x, y), (place, left, right)) in enumerate(zip(rough, fine, strict=True)):
            with mp.workdps(50):
                low, high = x - y, left - right
                scale = max(abs(left), abs(right))
                error = abs(high) / scale if scale else mp.mpf(0)
                close = error < mp.mpf("1e-12")
                if close and (high == 0 or (slow and _settled(low, high, mp) != "real")):
                    continue
                kind = settle(env, index, low, high)
                if kind is None and not close:
                    return None, high, place
                if kind == "real":
                    if error > mp.mpf("1e-6"):
                        differing.append((abs(high), high, place))
                    else:
                        verdict = "ambiguous"
        if differing:
            _, high, place = max(differing, key=lambda item: item[0])
            return "differ", high, place
        return verdict, None, None

    def compare_sign(env):
        (_, low, _), (_, high, _) = entries(env, 30)[0], entries(env, 50)[0]
        with mp.workdps(50):
            if abs(low - high) > mp.mpf("1e-10") * max(1, abs(high)):
                return None, high
            if high < -mp.mpf("1e-12") or (high < 0 and settle(env, 0, low, high) == "real"):
                return "differ", high
            # A strict relation may fail where the value only touches 0, so a small one is open.
            good = high >= 0 if problem["op"] in (">=", "<=") else high > mp.mpf("1e-12")
            return "agree" if good else "ambiguous", high

    def check(env):
        nonlocal passed, ambiguous
        try:
            place = None
            if relation:
                verdict, observed = compare_sign(env)
            else:
                verdict, observed, place = compare(env)
        except Exception:  # noqa: BLE001 -- singular/unsupported sample is discarded
            return None
        if verdict is None:
            return None
        if verdict == "differ":
            point = {k: mp.nstr(v, 9) for k, v in env.items()}
            with mp.workdps(50):
                if relation:
                    signed = observed if problem["op"] in (">", ">=") else -observed
                    detail = f"value={mp.nstr(signed, 8)}"
                else:
                    detail = f"difference={mp.nstr(observed, 8)}"
                    if place:
                        detail += f" at index=({place[0]},{place[1]}) (zero-based)"
            return Evidence("numeric", "不成立", f"counterexample point={point}; {detail}", "sampling")
        if verdict == "agree":
            passed += 1
        else:
            ambiguous = True
        return observed

    cases = end_cases(variables)
    ambiguous = len(cases) > MAX_END_CASES
    for ends in cases[1:]:
        # Exact to more digits than any comparison below uses, or 0.1 would lie outside its own range.
        with mp.workdps(1200):
            fixed = {name: mp.mpf(str(end)) for name, end in ends.items()}
        env = {name: fixed[name] if name in fixed else sample(domain, rng, mp)
               for name, domain in variables.items()}
        agreed = passed
        outcome = check(env)
        if isinstance(outcome, Evidence):
            return outcome
        # An end inside the range where nothing can be computed leaves the claim open there.
        ambiguous |= passed == agreed
    for _ in range(target):
        env = {name: sample(domain, rng, mp) for name, domain in variables.items()}
        outcome = check(env)
        if isinstance(outcome, Evidence):
            return outcome
        if relation and outcome is not None:
            worst.append((outcome, env))
    if relation and variables:
        for margin, env in sorted(worst, key=lambda item: item[0])[:3]:
            step = .5
            for _ in range(120):
                candidate = {}
                for name, domain in variables.items():
                    value = env[name]
                    if domain == "intpos":
                        value = max(1, value + rng.choice((-1, 0, 1)))
                    elif domain == "complex":
                        continue
                    else:
                        value += rng.gauss(0, step) * (abs(value) + .1)
                        if domain == "positive":
                            value = max(mp.mpf("1e-10"), value)
                        elif isinstance(domain, (list, tuple)):
                            low, high, _, _ = bounds(domain)
                            if (low is not None and value <= low) or (high is not None and value >= high):
                                value = sample(domain, rng, mp)
                    candidate[name] = value
                outcome = check(candidate)
                if isinstance(outcome, Evidence):
                    return outcome
                if outcome is not None and outcome < margin:
                    margin, env = outcome, candidate
                else:
                    step *= .93
    required = (30 if relation else 3) if variables else 1
    if passed >= required and not ambiguous:
        return Evidence("numeric", "成立", f"{passed} points agree at 30/50 digits; not a proof", "sampling")
    return Evidence("numeric", "无法判断", f"{passed} valid agreeing points; ambiguous={ambiguous}", "sampling")


def main():
    engine = sys.argv[1]
    try:
        problem = json.load(sys.stdin)
        trees = validate(problem)
        result = (symbolic if engine == "sympy" else numeric)(problem, trees)
    except Exception as exc:  # noqa: BLE001 -- worker boundary must return unknown
        result = Evidence(engine, "无法判断", f"worker_error:{type(exc).__name__}")
    print(json.dumps(asdict(result), ensure_ascii=False))


if __name__ == "__main__":
    main()
