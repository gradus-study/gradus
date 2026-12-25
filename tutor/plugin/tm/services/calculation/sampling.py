"""The numeric engine: evaluate a claim at many points with mpmath.

A counterexample refutes a claim. Agreement only supports it, and only where the points could have
shown a failure: ranges are sampled from very near their ends to very far away, a point where an
integral or series has no value counts against the claim, and a claim with abs or roots needs
points on both sides of every place where such a term turns. A claim about integrals or series with
variables is only ever refuted here.
"""

import ast
import itertools
import random

from .divergence import Unknown, convergence, settles, turning_arguments, turning_points
from .evaluate import numeric_eval
from .syntax import BINDERS, bounds, closed_ends, free_names, infinite_claim
from .types import Evidence

#: Closed ends are checked one by one, in every combination of the variables that have them.
MAX_END_CASES = 9
#: Where ordinary functions are also tried, as distances from the end of an endless range.
_REMOTE = ("1e9", "1e12", "1e30", "1e100")
_ELEMENTARY = {"sin", "cos", "tan", "cot", "sinh", "cosh", "tanh", "asin", "acos", "atan", "exp", "log", "sqrt",
               "abs", "re", "im", "conjugate", "Rational", "Integer"}
#: Below this size a difference may be two values that both lost a term to rounding.
_SMALL = "1e-20"


class Deadline(BaseException):
    """Raised by the worker's timer; not an Exception, so that a discarded sample does not swallow it."""


def end_cases(variables):
    """Every way to put variables at closed ends of their ranges, ``{}`` (none of them) first."""
    choices = [[None, *closed_ends(domain)] for domain in variables.values()]
    return [{name: end for name, end in zip(variables, picked, strict=True) if end is not None}
            for picked in itertools.islice(itertools.product(*choices), MAX_END_CASES + 1)]


def _ends(domain):
    """The open range of a real variable as (low, high), None for an endless side."""
    if isinstance(domain, str):
        return (0 if domain in ("positive", "intpos") else None), None
    return bounds(domain)[:2]


def _inside(domain, value):
    low, high = _ends(domain)
    if domain == "intpos" and (value != int(value) or value < 1):
        return False
    return (low is None or value > low) and (high is None or value < high)


def sample(domain, rng, mp, wide=False):
    """A point of the range. ``wide`` also goes from 1e-6 to 1e6 away from its ends; integrals and
    series are too slow for that and stay in the middle."""
    far = wide and rng.random() < .6
    if domain == "intpos":
        return round(10**rng.uniform(0, 3)) if far else rng.randint(1, 10)
    if domain == "complex":
        size = mp.mpf(10)**rng.uniform(-6, 6) if far else 1
        return size * mp.mpc(rng.uniform(-5, 5), rng.uniform(-5, 5))
    low, high = _ends(domain)
    if low is not None and high is not None:
        low, high = mp.mpf(low), mp.mpf(high)
        if far:
            step = (high - low) * mp.mpf(10)**rng.uniform(-6, -.3)
            return low + step if rng.random() < .5 else high - step
        return low + (high - low) * mp.mpf(rng.uniform(.0001, .9999))
    if low is None and high is None:
        return rng.choice((-1, 1)) * mp.mpf(10)**rng.uniform(-6, 6) if far else mp.mpf(rng.uniform(-5, 5))
    end = mp.mpf(high if low is None else low)
    if far:
        distance = mp.mpf(10)**rng.uniform(-6, 6) * (max(1, abs(end)) if rng.random() < .5 else 1)
    elif domain == "positive":
        distance = mp.exp(rng.uniform(-3, 2))
    else:
        # Not very close to the end: exp(-(s-2)*t) then decays too slowly to integrate in time.
        distance = mp.exp(rng.uniform(-1, 3)) * max(1, abs(end))
    return end - distance if low is None else end + distance


def _constants(trees, mp):
    """The size of every number written in the claim, also as an expression such as 2*pi."""
    found = set()
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.expr) and not any(
                    isinstance(n, ast.Name) and n.id in ("oo", "I") or isinstance(n, (ast.List, ast.Call))
                    or isinstance(n, ast.Name) and n.id not in ("pi", "E", "EulerGamma") for n in ast.walk(node)):
                try:
                    found.add(abs(numeric_eval(node, {}, mp)))
                except Exception:  # noqa: BLE001, S112 -- an exponent such as "+" or 1/0 is no landmark
                    continue
    return found


def _landmarks(trees, mp):
    """Numbers written in the claim: abs(x - 1000) is worth a look on both sides of 1000."""
    return sorted(_constants(trees, mp) | {mp.mpf(1), mp.mpf(2), mp.mpf(".5")})[:15]


def _whole_points(trees, names, mp):
    """``[{name: whole number}, ...]`` where a formula for all n and m may have an exception.

    An algebra system gives 0 for sin(n*x)*sin(m*x) from 0 to pi, which is wrong for n = m, and for
    cos((n-17)*x), which is wrong for n = 17. So: small values in every combination, the whole numbers
    written in the claim, their neighbours, sums, differences and quotients, and two variables that are
    equal or that far apart. None when there are too many variables to do that.
    """
    if not names:
        return []
    if len(names) > 3:
        return None
    written = sorted(int(v) for v in _constants(trees, mp) if v == int(v) and 1 <= v <= 10**4)
    marks = [v for v in written if v > 1]
    small = sorted(itertools.product((1, 2, 3) if len(names) < 3 else (1, 2), repeat=len(names)), key=lambda v: len(set(v)))
    if len(names) == 1:
        near = [v + step for v in marks for step in (0, -1, 1)]
        derived = [v for a, b in itertools.combinations(marks, 2)
                   for v in (a + b, b - a, *([b // a] if b % a == 0 else []))]
        found = [(v,) for v in near] + small + [(v,) for v in derived[:40]]
    elif len(names) == 2:
        found = small + [pair for v in marks for a, b in ((v, v), (v, 1), (v + 1, 1), (v + 2, 2), (v - 1, 1))
                         for pair in ((a, b), (b, a))]
    else:
        found = small + [tuple(v if place == i else 1 for i in range(3)) for v in marks for place in range(3)]
    return [dict(zip(names, values, strict=True)) for values in dict.fromkeys(found) if min(values) >= 1]


def _settled(low, high, mp):
    """What a second look at higher precision says: "zero", "real" or None when neither is clear.

    Rounding noise shrinks as digits are added; a difference between the two sides does not. The
    size of the difference says nothing: 1e-33 is noise next to 1 and an error next to 1e-34.
    """
    if high == 0 or abs(high) <= mp.mpf("1e-10") * abs(low):
        return "zero"
    return "real" if abs(high - low) <= mp.mpf("1e-3") * abs(high) else None


class _Claim:
    """The two sides of a claim at one point, and what their difference is worth."""

    def __init__(self, problem, trees, mp):
        self.problem, self.trees, self.mp = problem, trees, mp
        self.relation = problem["kind"] == "rel"
        # Limits, sums and integrals are slow with many digits; plain arithmetic is not.
        self.slow = any(isinstance(node, ast.Call) and node.func.id in BINDERS
                        for tree in trees for node in ast.walk(tree))
        self.sign = 1 if problem.get("op") in (">", ">=", None) else -1

    def entries(self, env, digits, size=None):
        """((row, column) or None, left, right) for each compared number; a relation has right 0."""
        mp = self.mp
        with mp.workdps(digits):
            values = [numeric_eval(tree, env, mp, size) for tree in self.trees]
            if self.relation:
                value = values[0]
                if abs(mp.im(value)) > mp.mpf("1e-20") or not mp.isfinite(value):
                    raise ValueError("nonreal")
                return [(None, mp.re(value) * self.sign, mp.mpf(0))]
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

    def settle(self, env, index, low, high, size):
        """:func:`_settled`, looking again with more digits when the first two looks may both have
        lost a term: (1 + 1e-60) - 1 is 0 with 30 digits and with 50, and so is (exp(x)+1) - exp(x)
        for a large x. ``size`` is the binary magnitude met on the way; without digits to hold it,
        the answer is None."""
        mp = self.mp
        kind = _settled(low, high, mp)
        held = size[0] < 80
        if held and (kind == "zero" or (kind == "real" and self.slow and abs(high) >= mp.mpf(_SMALL))):
            return kind
        digits = max((100 if self.slow else 250) + max(0, -mp.mag(high) // 3 if high else 0), size[0] * 2 // 3 + 40)
        if size[0] * 2 // 3 + 40 > 1000:
            return None
        for more in (0,) if self.slow else (0, 100):
            _, left, right = self.entries(env, int(min(digits, 1000)) + more)[index]
            with mp.workdps(50):
                low, high = high, left - right
                kind = _settled(low, high, mp)
            if kind:
                break
        return kind

    def compare(self, env):
        """"agree", "differ", "ambiguous" or None for an unusable point, with the difference and its place."""
        mp = self.mp
        size = [0]
        rough, fine = self.entries(env, 30), self.entries(env, 50, size)
        if self.relation:
            return (*self._compare_sign(env, rough[0][1], fine[0][1], size), None)
        verdict, differing = "agree", []
        for index, ((_, x, y), (place, left, right)) in enumerate(zip(rough, fine, strict=True)):
            with mp.workdps(50):
                low, high = x - y, left - right
                scale = max(abs(left), abs(right))
                error = abs(high) / scale if scale else mp.mpf(0)
                close = error < mp.mpf("1e-12")
                # A difference of exactly 0 is only worth something when no digits were lost: 9**9**9 + 1
                # is 9**9**9 with 50 digits.
                if close and size[0] < 80 and (high == 0 or (self.slow and _settled(low, high, mp) != "real")):
                    continue
                kind = self.settle(env, index, low, high, size)
                if kind is None:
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

    def _compare_sign(self, env, low, high, size):
        mp = self.mp
        with mp.workdps(50):
            if self.slow and abs(low - high) > mp.mpf("1e-10") * max(1, abs(high)):
                return None, high
            kind = self.settle(env, 0, low, high, size)
            if kind is None:
                return None, high
            if kind == "zero":
                if self.problem["op"] in (">=", "<="):
                    return "agree", high
                # Exactly 0 with nothing lost on the way: the two sides are equal here.
                return ("differ" if high == 0 and size[0] < 80 and not self.slow else "ambiguous"), high
            return ("differ" if high < 0 else "agree"), high

    def margin(self, env):
        """The left side of a relation relative to its terms: 0 where the relation is an equality."""
        mp, tree = self.mp, self.trees[0]
        with mp.workdps(50):
            value = mp.re(numeric_eval(tree, env, mp)) * self.sign
            if isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.Sub):
                scale = abs(numeric_eval(tree.left, env, mp)) + abs(numeric_eval(tree.right, env, mp))
                return value / scale if scale else value
            return value


def _touches(claim, env, variables, mp):
    """Follow a strict relation downhill, one variable at a time: whether it seems to reach equality.

    Returns (touches, the lowest point). Sampling cannot hit the one point x = 1 where log(x) < x - 1 fails.
    """
    names = [name for name, domain in variables.items() if domain not in ("complex", "intpos")]
    point, start = dict(env), claim.margin(env)
    low = start
    for _ in range(1 if len(names) == 1 else 8):
        for name in names:
            ends = [e for e in _ends(variables[name]) if e is not None]
            reach = min([abs(point[name] - e) for e in ends] or [abs(point[name]) + mp.mpf(".1")]) * mp.mpf(".6")
            a, b = point[name] - reach, point[name] + reach
            for _ in range(80 if len(names) == 1 else 40):
                left, right = a + (b - a) / 3, b - (b - a) / 3
                if claim.margin({**point, name: left}) <= claim.margin({**point, name: right}):
                    b = right
                else:
                    a = left
            middle = (a + b) / 2
            value = claim.margin({**point, name: middle})
            if value < low:
                low, point = value, {**point, name: middle}
    return bool(low < mp.mpf("1e-10") * start), point


def _turns_seen(claim, problem, trees, signs, look, mp):
    """Whether the sampled points lie on every side of every turning place.

    With one variable the places are computed and a point is taken between each two of them: having seen
    both signs of x - 2 and of x - 2.0001 says nothing about the values between. Otherwise both signs
    of every argument must have been met.
    """
    both = all(signs["seen"].get(key) == {1, -1} for key in signs["parts"])
    open_arguments = list(signs["parts"].values())
    if both and (len(open_arguments) == 1 or len(set().union(*map(free_names, open_arguments))) > 1):
        return True
    try:
        import sympy as sp

        places = turning_points(open_arguments, problem["vars"], sp)
    except Unknown:
        return False
    except Exception:  # noqa: BLE001 -- a failure inside SymPy leaves the question open
        return False
    if not places:
        return True
    (name, zeros), = places.items()
    low, high = _ends(problem["vars"][name])
    edges = [mp.mpf(low) if low is not None else zeros[0] - 1, *zeros, mp.mpf(high) if high is not None else zeros[-1] + 1]
    return all(look({name: (a + b) / 2}) == "agree" for a, b in itertools.pairwise(edges))


def _infinite(claim, variables):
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
    """Evidence from sampling. ``Evidence.defined`` tells whether a symbolic "holds" about the integrals and
    series of the claim can be relied on: they converge over the whole range and keep one formula there."""
    infinite = infinite_claim(problem, trees)
    if infinite:
        return _infinite(infinite, problem["vars"])
    calls = {n.func.id for tree in trees for n in ast.walk(tree) if isinstance(n, ast.Call)}
    cases = end_cases(problem["vars"])
    outcome = "open"
    if calls & {"integrate", "summ"} and len(cases) <= MAX_END_CASES:
        import sympy as sp

        outcome = convergence(problem, trees, cases, sp)
        if isinstance(outcome, dict):
            return Evidence("numeric", "不成立", f"counterexample point={outcome}; one side has no finite value",
                            "convergence")
    counts = {"agree": 0, "ambiguous": 0, None: 0, "compared": False}
    try:
        verdict, detail = _sampled(problem, trees, calls, cases, counts)
    except Deadline:
        verdict, detail = "无法判断", "timeout"
    if set().union(*(free_names(tree) for tree in trees)):
        # A formula with an exception, or with a lost branch of an abs(t) that turns at the same place
        # whatever the parameters are, shows at these points. Out of time means nobody has looked.
        defined = counts["compared"] and counts["agree"] >= 3 and (
            outcome == "converges" or outcome == "turns" and not counts["ambiguous"])
    else:
        defined = outcome == "converges"
    return Evidence("numeric", verdict, detail, "sampling", defined)


def _far_points(variables, relation, draw, mp):
    """Points for claims too slow to sample widely: one variable at a time goes far out or close to its end."""
    away = ("1e2", "1e4", "1e1", "1e3", "1e6", "1e-2", "1e-4") if relation else ("1e2", "1e4")
    points = []
    for distance in map(mp.mpf, away):
        for name, domain in variables.items():
            low, high = _ends(domain)
            if domain == "complex":
                continue
            values = ([low + distance] if low is not None else [-distance, distance] if high is None
                      else [high - distance])
            if domain == "intpos":
                values = [int(distance)]
            points += [{**draw(), name: value} for value in values if _inside(domain, value)]
    return points


def _sampled(problem, trees, calls, cases, counts):
    import mpmath as mp

    rng = random.Random(12345)
    variables = problem["vars"]
    claim = _Claim(problem, trees, mp)
    relation = claim.relation
    wide = not calls & BINDERS or calls & BINDERS <= {"diff"}
    target = ((200 if relation else 40) if wide else 30 if relation else 12) if variables else 1
    parts = {ast.dump(part): part for part, _ in turning_arguments(trees, variables)} if wide and not relation else {}
    signs = {"parts": parts, "seen": {}}
    refutation = None

    def look(env):
        """"agree", "ambiguous" or None; a counterexample ends the search through ``refutation``."""
        nonlocal refutation
        try:
            verdict, observed, place = claim.compare(env)
        except Exception:  # noqa: BLE001 -- singular/unsupported sample
            verdict = None
        if verdict == "differ":
            point = {k: mp.nstr(v, 9) for k, v in env.items()}
            with mp.workdps(50):
                if relation:
                    detail = f"value={mp.nstr(observed * claim.sign, 8)}"
                else:
                    detail = f"difference={mp.nstr(observed, 8)}"
                    if place:
                        detail += f" at index=({place[0]},{place[1]}) (zero-based)"
            refutation = "不成立", f"counterexample point={point}; {detail}"
            return verdict
        counts[verdict] += 1
        if verdict == "agree":
            for key, part in parts.items():
                try:
                    value = numeric_eval(part, env, mp)
                    if not mp.im(value) and value:
                        signs["seen"].setdefault(key, set()).add(1 if mp.re(value) > 0 else -1)
                except Exception:  # noqa: BLE001, S112 -- its sign stays unseen here
                    continue
        return verdict

    def draw():
        return {name: sample(domain, rng, mp, wide) for name, domain in variables.items()}

    if not wide:
        free = set().union(*(free_names(tree) for tree in trees))
        whole = _whole_points(trees, [n for n, domain in variables.items() if domain == "intpos" and n in free], mp)
        verdicts = []
        for values in whole or ():
            verdicts.append(look({**draw(), **values}))
            if refutation:
                return refutation
        counts["compared"] = whole is not None and all(verdict == "agree" for verdict in verdicts)
    if len(cases) > MAX_END_CASES:
        counts["ambiguous"] += 1
    for ends in cases[1:]:
        # Exact to more digits than any comparison uses, or 0.1 would lie outside its own range.
        with mp.workdps(1200):
            fixed = {name: mp.mpf(str(end)) for name, end in ends.items()}
        # An end inside the range where nothing can be computed leaves the claim open there.
        verdict = look({**draw(), **fixed})
        if refutation:
            return refutation
        if verdict is None:
            counts["ambiguous"] += 1
    points = [draw() for _ in range(target)]
    if calls & {"integrate", "summ"} and variables:
        far = _far_points(variables, relation, draw, mp)
        points = far + points if relation else points + far
    if wide and variables:
        marks = _landmarks(trees, mp)
        for name, domain in variables.items():
            if domain == "complex":
                continue
            whole = domain == "intpos"
            nearby = [s * m * f for m in marks for s in (1, -1) for f in (mp.mpf(1), mp.mpf("0.999"), mp.mpf("1.001"))]
            low, high = _ends(domain)
            if not whole and not (calls - _ELEMENTARY):
                remote = [mp.mpf(r) for r in _REMOTE]
                nearby += ([] if high is not None else remote) + ([] if low is not None else [-r for r in remote])
            values = {int(mp.nint(v)) for v in nearby if v < 10**4} | set(range(1, 21)) if whole else nearby
            points += [{**draw(), name: v} for v in values if _inside(domain, v)]
        if len(variables) > 1:
            # Many inequalities are equalities where the variables are equal.
            points += [dict.fromkeys(variables, v) for v in (*marks, *(-m for m in marks), 3)
                       if all(d != "complex" and _inside(d, v) for d in variables.values())]
    usable = []
    for env in points:
        verdict = look(env)
        if refutation:
            return refutation
        if verdict and relation and variables:
            try:
                usable.append((claim.margin(env), env))
            except Exception:  # noqa: BLE001, S112 -- only used to choose where to search
                continue
    if relation and usable:
        touched = False
        for margin, env in sorted(usable, key=lambda item: item[0])[:3 if wide else 1]:
            step = .5
            for _ in range(80 if wide else 25):
                candidate = {}
                for name, domain in variables.items():
                    value = env[name]
                    if domain == "intpos":
                        value = max(1, value + rng.choice((-1, 0, 1)))
                    elif domain != "complex":
                        value += rng.gauss(0, step) * (abs(value) + .1)
                        if not _inside(domain, value):
                            value = sample(domain, rng, mp)
                    candidate[name] = value
                verdict = look(candidate)
                if refutation:
                    return refutation
                lower = claim.margin(candidate) if verdict else None
                if lower is not None and lower < margin:
                    margin, env = lower, candidate
                else:
                    step *= .93
            if not wide:
                continue
            try:
                reached, lowest = _touches(claim, env, variables, mp)
            except Exception:  # noqa: BLE001, S112 -- the search left the region where values exist
                continue
            touched |= reached
            look(lowest)
            if refutation:
                return refutation
        if touched and problem["op"] in ("<", ">"):
            counts["ambiguous"] += 1
    passed, unusable = counts["agree"], counts[None]
    if calls & {"integrate", "summ"} and set().union(*(free_names(tree) for tree in trees)):
        # What fails may be narrow or far away, and these claims are too slow to look everywhere.
        return "无法判断", f"{passed} points agree, {unusable} have no computable value; not a proof"
    if passed < ((30 if relation and wide else 3) if variables else 1) or counts["ambiguous"]:
        return "无法判断", f"{passed} valid agreeing points; ambiguous={bool(counts['ambiguous'])}"
    if parts and not _turns_seen(claim, problem, trees, signs, look, mp):
        return refutation or ("无法判断", f"{passed} points agree; abs, a root or a logarithm may turn elsewhere")
    return "成立", f"{passed} points agree at 30/50 digits; not a proof"
