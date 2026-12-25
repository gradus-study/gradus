"""Whether one limit, integral or series is infinite, by comparison tests.

SymPy's own ``integrate`` and ``summation`` are not asked: an infinite answer from them does not
say whether the pieces cancel or oscillate. Instead the integrand is split where it is
singular, and each open end is compared with a function whose integral is known. SymPy only
supplies one-sided limits and signs, and it refuses when a parameter leaves a sign open.
Everything not covered raises :class:`Unknown`; nothing here guesses.
"""

import ast
import itertools

from .evaluate import numeric_eval, symbolic_eval
from .syntax import BINDERS, CONSTANTS, bounds, free_names


class Unknown(Exception):
    """The tests here do not decide this case."""


def _sign(value):
    if value.is_positive or value.is_infinite and value.is_extended_positive:
        return 1
    if value.is_negative or value.is_infinite and value.is_extended_negative:
        return -1
    if value.is_zero:
        return 0
    raise Unknown("sign")


def _infinite(value):
    return value.is_infinite is True


class Growth:
    """Behaviour of expressions in the positive symbol ``y``, as ``y`` goes to 0 or to oo."""

    def __init__(self, sp, series=False):
        self.sp = sp
        self.series = series
        self.y = sp.Symbol("yEnd", positive=True)

    def limit(self, expression, point):
        """A finite number or a signed infinity; anything else is Unknown."""
        sp = self.sp
        try:
            value = sp.limit(expression, self.y, point, "+")
        except Exception as exc:
            raise Unknown("limit") from exc
        if value.has(sp.AccumBounds, sp.Limit, sp.nan, sp.zoo, sp.sign, self.y):
            raise Unknown("limit")
        if value in (sp.oo, -sp.oo) or value.is_real:
            return value
        raise Unknown("limit")

    def split(self, h, point):
        """``h`` as a part that does not oscillate and ``[(coefficient, factor), ...]``, |factor| <= 1."""
        from sympy.simplify.fu import TR8

        sp, waves = self.sp, []
        for atom in h.atoms(sp.sin, sp.cos, sp.besselj, sp.airyai):
            if self.y in atom.free_symbols and _infinite(self.limit(sp.Abs(atom.args[-1]), point)):
                waves.append(atom)
        if not waves:
            return h, []
        steady, moving = [], []
        # One pass turns sin(y)**4 into squares of cos(2*y); repeat until only single waves are left.
        previous, h = None, sp.expand(h)
        for _ in range(5):
            if h == previous:
                break
            previous, h = h, sp.expand(TR8(h))
        for term in sp.Add.make_args(h):
            coefficient, wave = sp.Integer(1), sp.Integer(1)
            for factor in sp.Mul.make_args(term):
                base, power = factor.as_base_exp()
                if isinstance(base, (sp.sin, sp.cos, sp.besselj, sp.airyai)) and self.y in base.free_symbols:
                    if not (power.is_integer and power.is_positive):
                        raise Unknown("wave")
                    wave *= factor
                else:
                    coefficient *= factor
            if wave == 1:
                steady.append(term)
            else:
                moving.append((coefficient, wave))
        rest = sp.Add(*steady)
        if any(x.has(sp.sin, sp.cos, sp.besselj, sp.airyai) and self._waves(x, point)
               for x in (rest, *(c for c, _ in moving))):
            raise Unknown("wave")
        return rest, moving

    def _waves(self, expression, point):
        sp = self.sp
        return any(self.y in a.free_symbols and _infinite(self.limit(sp.Abs(a.args[-1]), point))
                   for a in expression.atoms(sp.sin, sp.cos, sp.besselj, sp.airyai))

    def _dominated(self, steady, moving, point):
        """The waves stay below a fixed fraction of the steady part."""
        sp = self.sp
        if steady == 0:
            return False
        ratio = sum((sp.Abs(c) for c, _ in moving), sp.Integer(0)) / sp.Abs(steady)
        return bool((1 - self.limit(ratio, point)).is_positive)

    def tends(self, h, point):
        """0 for a finite limit, 1 or -1 for oo or -oo."""
        steady, moving = self.split(h, point)
        value = self.limit(steady, point)
        if moving:
            if _infinite(value):
                if not self._dominated(steady, moving, point):
                    raise Unknown("wave")
            elif any(self.limit(self.sp.Abs(c), point) != 0 for c, _ in moving):
                raise Unknown("wave")
        return _sign(value) if _infinite(value) else 0

    def accumulates(self, h, point):
        """The same for the integral of ``h`` (or the sum of its values) up to ``point``."""
        steady, moving = self.split(h, point)
        undecided = [term for term in moving if not self._absolutely(term[0], point)]
        bounded = all(self._bounded(c, wave, point) for c, wave in undecided)
        if not bounded:
            if self._dominated(steady, moving, point):
                side = self._compare(steady, point)
                if side:
                    return side
            raise Unknown("wave")
        side = self._compare(steady, point)
        if side == 0 and any(self.limit(c, point) != 0 for c, _ in undecided):
            raise Unknown("wave")
        return side

    def _scales(self, point):
        sp, y = self.sp, self.y
        r = sp.Rational
        if point == 0:
            log = sp.log(1 / y)
            return (y, y * log), (sp.Integer(1), y**r(1, 2), y**r(9, 10), y**r(99, 100), y * log**2)
        return (y, y * sp.log(y)), (y**2, y**r(3, 2), y**r(11, 10), y**r(101, 100), y * sp.log(y)**2)

    def _compare(self, h, point):
        """Limit comparison with functions whose integral up to ``point`` diverges or converges."""
        if h == 0:
            return 0
        diverging, converging = self._scales(point)
        for scale in diverging:
            try:
                side = _sign(self.limit(h * scale, point))
            except Unknown:
                continue
            if side:
                return side
        if self._absolutely(h, point, converging):
            return 0
        raise Unknown("comparison")

    def _absolutely(self, h, point, scales=None):
        for scale in scales or self._scales(point)[1]:
            try:
                if not _infinite(self.limit(h * scale, point)):
                    return True
            except Unknown:
                continue
        return False

    def _bounded(self, coefficient, wave, point):
        """Dirichlet's test. A rational coefficient with a finite limit is monotone in the end."""
        sp, y = self.sp, self.y
        if point == 0 or not isinstance(wave, (sp.sin, sp.cos)) or not wave.args[0].is_polynomial(y):
            return False
        phase = sp.Poly(wave.args[0], y)
        if phase.degree() != 1 or not coefficient.is_rational_function(y):
            return False
        speed = phase.LC()
        # A sum over integers sees a wave of whole turns per step as a constant.
        turns = (speed / (2 * sp.pi)).is_integer is False if self.series else speed.is_nonzero
        return bool(turns) and not _infinite(self.limit(coefficient, point))


def _critical(expression, x, sp):
    """Expressions that must not be 0 (False) or must be positive (True) for continuity in ``x``."""
    found = []

    def visit(e):
        if x not in e.free_symbols:
            if e.is_real is not True:
                raise Unknown("constant")
        elif e == x:
            return
        elif isinstance(e, (sp.Add, sp.Mul)):
            for part in e.args:
                visit(part)
        elif isinstance(e, sp.Pow):
            visit(e.base)
            visit(e.exp)
            if not e.exp.is_integer:
                found.append((e.base, True))
            elif not e.exp.is_nonnegative:
                found.append((e.base, False))
        elif isinstance(e, (sp.exp, sp.sin, sp.cos, sp.sinh, sp.cosh, sp.tanh, sp.atan, sp.erf, sp.erfc,
                            sp.airyai, sp.Abs)):
            visit(e.args[0])
        elif isinstance(e, sp.besselj) and e.args[0].is_integer and e.args[0].is_nonnegative:
            visit(e.args[1])
        elif isinstance(e, (sp.log, sp.gamma, sp.factorial)):
            visit(e.args[0])
            found.append((e.args[0] + (1 if isinstance(e, sp.factorial) else 0), True))
        else:
            raise Unknown("function")

    visit(expression)
    return found


def _fixed_sign(g, y, sp):
    """1 or -1 when ``g`` provably keeps that sign for every ``y``; otherwise None."""
    for form in (g, sp.factor(g)):
        if form.is_positive:
            return 1
        if form.is_negative:
            return -1
    slope = sp.factor(sp.diff(g, y))
    try:
        start = sp.limit(g, y, 0, "+")
    except Exception:  # noqa: BLE001 -- no limit means no proof
        return None
    if slope.is_positive and start.is_nonnegative:
        return 1
    if slope.is_negative and start.is_nonpositive:
        return -1
    return None


def _zeros(g, x, low, high, sp):
    """All zeros of a parameter-free ``g`` in the open interval, exactly."""
    if x not in g.free_symbols:
        if g.is_zero is False:
            return set()
        raise Unknown("zeros")
    if isinstance(g, sp.Mul):
        return set().union(*(_zeros(part, x, low, high, sp) for part in g.args))
    if isinstance(g, sp.Pow) and x not in g.exp.free_symbols:
        return _zeros(g.base, x, low, high, sp) if g.exp.is_positive else set()
    if isinstance(g, sp.exp):
        return set()
    if isinstance(g, sp.Abs):
        return _zeros(g.args[0], x, low, high, sp)
    if isinstance(g, sp.log):
        return _zeros(g.args[0] - 1, x, low, high, sp)
    if g.is_polynomial(x):
        polynomial = sp.Poly(g, x)
        if polynomial.degree() == 1:
            roots = [-polynomial.nth(0) / polynomial.LC()]
        else:
            roots = sp.real_roots(polynomial)
    elif isinstance(g, (sp.sin, sp.cos)) and g.args[0].is_polynomial(x) and low.is_finite and high.is_finite:
        phase = sp.Poly(g.args[0], x)
        if phase.degree() != 1:
            raise Unknown("zeros")
        shift = sp.Integer(0) if isinstance(g, sp.sin) else sp.pi / 2
        ends = sorted(float((g.args[0].subs(x, end) - shift) / sp.pi) for end in (low, high))
        if ends[1] - ends[0] > 40:
            raise Unknown("zeros")
        roots = [(k * sp.pi + shift - phase.nth(0)) / phase.LC()
                 for k in range(int(ends[0]) - 2, int(ends[1]) + 3)]
    else:
        factored = sp.factor(g)
        if isinstance(factored, sp.Mul):
            return _zeros(factored, x, low, high, sp)
        raise Unknown("zeros")
    inside = set()
    for root in roots:
        root = sp.simplify(root)
        if root.has(sp.CRootOf) or not root.is_real:
            raise Unknown("zeros")
        if _sign(root - low) > 0 and _sign(high - root) > 0:
            inside.add(root)
    return inside


def _ordered(points, sp):
    points = sorted(points, key=lambda p: p.evalf(30))
    if any(b.evalf(30) - a.evalf(30) < sp.Float("1e-15") for a, b in itertools.pairwise(points)):
        raise Unknown("zeros")
    return points


class Judge:
    """One ``limit``, ``integrate`` or ``summ`` call under fixed meanings of the parameters."""

    def __init__(self, call, env, sp):
        self.call, self.env, self.sp = call, env, sp
        self.x = sp.Symbol("xBody", real=True)
        self.growth = Growth(sp, series=call.func.id == "summ")

    def body(self, x):
        sp = self.sp
        value = symbolic_eval(self.call.args[0], {**self.env, self.call.args[1].id: x}, sp)
        if not isinstance(value, sp.Expr) or value.has(
                sp.Integral, sp.Sum, sp.Limit, sp.Derivative, sp.Piecewise, sp.nan, sp.zoo, sp.oo, -sp.oo, sp.I):
            raise Unknown("body")
        value = value.replace(sp.tan, lambda a: sp.sin(a) / sp.cos(a)).replace(
            sp.cot, lambda a: sp.cos(a) / sp.sin(a))
        if any(symbol.name.startswith("uRatio") for symbol in value.free_symbols):
            value = sp.bottom_up(value, lambda e: sp.factor(e) if e.is_Add else e)
        return value

    def end(self, position):
        value = symbolic_eval(position, self.env, self.sp)
        if value in (self.sp.oo, -self.sp.oo) or value.is_real:
            return value
        raise Unknown("bound")

    def side(self):
        """1 for oo, -1 for -oo, 0 for a finite value; otherwise Unknown."""
        nested = any(isinstance(n, ast.Call) and n.func.id in BINDERS for n in ast.walk(self.call.args[0]))
        if self.call.func.id == "limit":
            return self._limit(nested)
        if nested:
            raise Unknown("nested")
        return self._integral() if self.call.func.id == "integrate" else self._series()

    def _limit(self, nested):
        sp, y = self.sp, self.growth.y
        a = self.end(self.call.args[2])
        if a in (sp.oo, -sp.oo):
            directions = [(y if a == sp.oo else -y, sp.oo)]
        else:
            wanted = self.call.args[3].value if len(self.call.args) == 4 else "+-"
            directions = [(a + y if one == "+" else a - y, 0) for one in wanted]
        sides = set()
        for x, point in directions:
            h = self.body(x)
            self._require_real(h, point)
            if nested:
                self._confirm(h, x)
            sides.add(self.growth.tends(h, point))
        if sides == {1, -1}:
            # Many textbooks write an unsigned infinity here, so neither reading is judged.
            raise Unknown("opposite")
        return sides.pop() if len(sides) == 1 else 0

    def _require_real(self, h, point):
        if h.is_extended_real:
            return
        if h.free_symbols - {self.growth.y}:
            raise Unknown("real")
        for power in (1, 2, 3):
            probe = self.sp.Integer(10)**(power if point else -3 * power)
            if not h.subs(self.growth.y, probe).evalf(20).is_real:
                raise Unknown("real")

    def _confirm(self, h, x):
        """SymPy may close an inner integral under a condition it does not state; try two points."""
        import mpmath as mp

        sp, y = self.sp, self.growth.y
        others = sorted((h.free_symbols | x.free_symbols
                         | {s for e in self.env.values() for s in e.free_symbols}) - {y}, key=str)
        point = {symbol: sp.Integer(index + 1) for index, symbol in enumerate(others)}
        for value in (sp.Rational(1, 3), sp.Rational(3, 2)):
            at = {**point, y: value}
            env = {name: mp.mpmathify(e.subs(at).evalf(30)) for name, e in self.env.items()}
            env[self.call.args[1].id] = mp.mpmathify(x.subs(at).evalf(30))
            with mp.workdps(20):
                try:
                    direct = numeric_eval(self.call.args[0], env, mp)
                    closed = mp.mpmathify(h.subs(at).evalf(20))
                    agree = abs(direct - closed) <= mp.mpf("1e-9") * max(1, abs(direct))
                except Exception as exc:
                    raise Unknown("nested") from exc
            if not agree:
                raise Unknown("nested")

    def _integral(self):
        sp = self.sp
        low, high = self.end(self.call.args[2]), self.end(self.call.args[3])
        width = _sign(high - low) if low != high else 0
        if width == 0:
            return 0
        if width < 0:
            low, high = high, low
        pieces = self._pieces(low, high)
        sides = set()
        for a, b in pieces:
            for end, inward in ((a, 1), (b, -1)):
                y = self.growth.y
                if end.is_finite:
                    sides.add(self.growth.accumulates(self.body(end + inward * y), 0))
                else:
                    sides.add(self.growth.accumulates(self.body(-inward * y), sp.oo))
        sides.discard(0)
        if len(sides) > 1:
            raise Unknown("opposite")
        return width * sides.pop() if sides else 0

    def _pieces(self, low, high):
        """Open intervals on which the integrand is real and continuous."""
        sp, x, y = self.sp, self.x, self.growth.y
        critical = _critical(self.body(x), x, sp)
        whole = low == -sp.oo and high == sp.oo
        if low.is_finite and high.is_finite:
            covers = [(low + high * y) / (1 + y)]
        elif whole:
            covers = [y, -y]
        else:
            covers = [low + y if low.is_finite else high - y]
        open_questions = []
        for g, positive in critical:
            signs = [_fixed_sign(g.subs(x, cover), y, sp) for cover in covers]
            # At 0, where the whole line is cut, both halves are examined as open ends.
            if None in signs or (positive and -1 in signs):
                open_questions.append((g, positive))
        cuts = {sp.Integer(0)} if whole else set()
        if open_questions:
            if (low.free_symbols | high.free_symbols) or any(g.free_symbols - {x} for g, _ in open_questions):
                raise Unknown("parameter")
            for g, _ in open_questions:
                cuts |= _zeros(g, x, low, high, sp)
        edges = [low, *_ordered(cuts, sp), high]
        pieces = list(itertools.pairwise(edges))
        for a, b in pieces:
            inner = (a + b) / 2 if a.is_finite and b.is_finite else a + 1 if a.is_finite else b - 1
            if any(positive and not g.subs(x, inner).evalf(30).is_positive for g, positive in open_questions):
                raise Unknown("real")
        return pieces

    def _series(self):
        sp, x = self.sp, self.x
        first, last = self.end(self.call.args[2]), self.end(self.call.args[3])
        if last != sp.oo or not first.is_integer:
            raise Unknown("bound")

        def terms(at):
            def alternate(base, power):
                """(-r)**k is r**k * cos(pi*k) at integers."""
                if base.is_negative and power.subs(x, sp.Symbol("k", integer=True)).is_integer:
                    return (-base)**power * sp.cos(sp.pi * power)
                return base**power
            return self.body(x).replace(sp.Pow, alternate).subs(x, at)

        step = sp.Symbol("step", integer=True, nonnegative=True)
        for g, positive in _critical(terms(x), x, sp):
            sign = _fixed_sign(g.subs(x, first + step), step, sp)
            # The slope test speaks of steps above 0 only; the first term is looked at by itself.
            start = g.subs(x, first)
            if sign is not None and start.is_nonzero and not (positive and sign < 0):
                continue
            if first.free_symbols or g.free_symbols - {x}:
                raise Unknown("parameter")
            before = first - sp.Rational(1, 1000)
            if _zeros(g, x, before, last, sp) or (positive and not start.evalf(30).is_positive):
                raise Unknown("term")
        return self.growth.accumulates(terms(self.growth.y), sp.oo)


def _call(tree):
    sign = 1
    while isinstance(tree, ast.UnaryOp):
        sign, tree = -sign if isinstance(tree.op, ast.USub) else sign, tree.operand
    if isinstance(tree, ast.Call) and tree.func.id in ("limit", "integrate", "summ"):
        return tree, sign
    raise Unknown("form")


def _env(tree, meanings, sp):
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} - CONSTANTS
    return {name: meanings.get(name, sp.Symbol(name, real=True)) for name in names}


def _general(name, domain, sp):
    """The variable written with symbols that may take every positive value, so signs are known."""
    if domain in ("real", "complex"):
        return sp.Symbol(name, real=True) if domain == "real" else sp.Symbol(name)
    if domain in ("positive", "intpos"):
        return sp.Symbol(name, positive=True, **({"integer": True} if domain == "intpos" else {}))
    low, high, _, _ = bounds(domain)
    if low is None and high is None:
        return sp.Symbol(name, real=True)
    if low is None or high is None:
        distance = sp.Symbol("uHalf" + name, positive=True)
        return sp.Rational(str(low)) + distance if high is None else sp.Rational(str(high)) - distance
    ratio = sp.Symbol("uRatio" + name, positive=True)
    return (sp.Rational(str(low)) + sp.Rational(str(high)) * ratio) / (1 + ratio)


def _points(domain, sp):
    r = sp.Rational
    steps = (r(1), r(1, 100), r(7, 2), r(12))
    if domain == "real":
        return (r(0), r(1), r(-3, 2), r(7, 2))
    if domain == "complex":
        return (1 + sp.I, -1 - sp.I, r(0), r(2))
    if domain == "positive":
        return steps
    if domain == "intpos":
        return (r(1), r(2), r(3), r(7))
    low, high, _, _ = bounds(domain)
    if low is None and high is None:
        return _points("real", sp)
    if low is None:
        return tuple(r(str(high)) - step for step in steps)
    if high is None:
        return tuple(r(str(low)) + step for step in steps)
    low, high = r(str(low)), r(str(high))
    return tuple(low + (high - low) * part for part in (r(1, 2), r(1, 100), r(99, 100), r(1, 3)))


def judge(tree, claimed, variables, fixed, sp):
    """``(True, reason)`` when ``tree`` is the claimed infinity (1 or -1) for every value of
    ``variables``, ``(False, reason)`` when some value contradicts it; raises Unknown.

    ``fixed`` gives some variables one exact value instead of their range.
    """
    call, outer = _call(tree)

    def side(meanings):
        try:
            return outer * Judge(call, _env(call, {**fixed, **meanings}, sp), sp).side()
        except Unknown:
            raise
        except Exception as exc:
            raise Unknown("engine") from exc

    names = sorted(free_names(call) - fixed.keys())
    # Exact values first: they refute a claim that is only true for part of the range, and they
    # would expose a limit SymPy took under an assumption on a parameter.
    for index in range(4 if names else 0):
        point = {name: _points(variables[name], sp)[(index * (place + 1)) % 4]
                 for place, name in enumerate(names)}
        try:
            found = side(point)
        except Unknown:
            continue
        if found != claimed:
            return False, f"counterexample point={ {k: str(v) for k, v in point.items()} }; {_WORDS[found]}"
    found = side({name: _general(name, variables[name], sp) for name in names})
    if found != claimed:
        return False, f"{_WORDS[found]}, so the difference is not zero"
    return True, f"{_WORDS[found]}: limits and comparison tests"


_WORDS = {1: "the value is oo", -1: "the value is -oo", 0: "the value is finite"}


def settles(tree, env, mp):
    """Whether the value stops changing as the open end is approached: a sign that it is finite.

    Nothing is extrapolated. Extrapolation gives divergent series finite values.
    """
    call, _ = _call(tree)
    name = call.args[1].id

    def f(value):
        return numeric_eval(call.args[0], {**env, name: value}, mp)

    a = numeric_eval(call.args[2], env, mp)
    if call.func.id == "limit":
        away = -1 if len(call.args) == 4 and call.args[3].value == "-" else 1
        points = [mp.sign(a) * mp.mpf(10)**k if mp.isinf(a) else a + away * mp.mpf(10)**-k for k in (2, 3, 4)]
        values = [f(point) for point in points]
    elif call.func.id == "summ":
        values = [mp.fsum(f(a + k) for k in range(count)) for count in (100, 200, 400)]
    else:
        b = numeric_eval(call.args[3], env, mp)

        def cut(radius):
            low, high = max(a, -radius), min(b, radius)
            inner = [s * mp.mpf(10)**k for s in (-1, 1) for k in range(9)]
            value, error = mp.quad(f, [low, *sorted(p for p in inner if low < p < high), high], error=True)
            return value if error <= mp.mpf("1e-10") * max(1, abs(value)) else mp.inf
        if not (mp.isinf(a) or mp.isinf(b)):
            return False
        values = [cut(mp.mpf(10)**k) for k in (2, 4, 8)]
        # Next to a singularity inside the range the value depends on how closely it is approached.
        with mp.workdps(mp.mp.dps + 15):
            values.append(cut(mp.mpf(10)**8))
    if not values or not all(mp.isfinite(v) for v in values):
        return False
    return all(abs(v - values[-1]) <= mp.mpf("1e-15") * max(1, abs(values[-1])) for v in values)
