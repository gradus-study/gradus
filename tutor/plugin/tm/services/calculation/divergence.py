"""Whether limits, integrals and series are infinite or finite, by comparison tests.

An infinite answer from SymPy's own ``integrate`` or ``summation`` does not say whether the pieces
cancel or oscillate, so those answers are not used for the outermost integral or series. The integrand is split
where it is singular, and each open end is compared with a function whose integral is known.
SymPy supplies one-sided limits, signs and zeros, and closes an integral that stands inside a
limit once that integral is shown to converge. A wrong answer from SymPy there would be a wrong
answer here; two or three numerical checks guard the closed form, they do not prove it.
Everything not covered raises :class:`Unknown`.
"""

import ast
import itertools

from .evaluate import numeric_eval, symbolic_eval
from .syntax import BINDERS, CONSTANTS, bounds, free_names


class Unknown(Exception):
    """The tests here do not decide this case."""


class Diverges(Unknown):
    """The integral or series has no finite value, whether or not it is a signed infinity."""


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


#: Name of the dummies that stand for a place in a finite range; expressions with them need factoring.
RATIO = "uRatio"


class Growth:
    """Behaviour of expressions in the positive symbol ``y``, as ``y`` goes to 0 or to oo."""

    def __init__(self, sp, series=False):
        self.sp = sp
        self.series = series
        self.y = sp.Dummy("yEnd", positive=True)

    def limit(self, expression, point):
        """A finite number or a signed infinity; anything else is Unknown."""
        sp = self.sp
        if expression.has(sp.sinh, sp.cosh, sp.tanh):
            # SymPy gives cosh(y)**2 - sinh(y)**2 a wrong limit unless it sees the exponentials.
            expression = sp.expand(expression.rewrite(sp.exp))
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
        if self.series and steady == 0 and len(moving) == 1 and self._never_fades(*moving[0], point):
            raise Diverges("terms")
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

    def _never_fades(self, coefficient, wave, point):
        """Terms ``c*cos(w*k)`` whose ``c`` does not tend to 0; the cosine comes back near 1."""
        sp, y = self.sp, self.y
        if not (isinstance(wave, sp.cos) and wave.args[0].is_polynomial(y)):
            return False
        phase = sp.Poly(wave.args[0], y)
        return bool(phase.degree() == 1 and phase.nth(0) == 0
                    and self.limit(sp.Abs(coefficient), point).is_extended_positive)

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
        self.x = sp.Dummy("xBody", real=True)
        self.growth = Growth(sp, series=call.func.id == "summ")
        self.absolute = False

    def body(self, x):
        sp = self.sp
        value = symbolic_eval(self.call.args[0], {**self.env, self.call.args[1].id: x}, sp)
        if self.absolute and isinstance(value, sp.Expr):
            # A sine or cosine of something real is at most 1; without it the body only gets larger.
            value = sp.Mul(*(factor for factor in sp.Mul.make_args(sp.Abs(value)) if not (
                isinstance(factor, sp.Abs) and isinstance(factor.args[0], (sp.sin, sp.cos))
                and factor.args[0].args[0].is_real)))
        if not isinstance(value, sp.Expr) or value.has(
                sp.Integral, sp.Sum, sp.Limit, sp.Derivative, sp.Piecewise, sp.nan, sp.zoo, sp.oo, -sp.oo, sp.I):
            raise Unknown("body")
        value = value.replace(sp.tan, lambda a: sp.sin(a) / sp.cos(a)).replace(
            sp.cot, lambda a: sp.cos(a) / sp.sin(a))
        if any(isinstance(symbol, sp.Dummy) and symbol.name == RATIO for symbol in value.free_symbols):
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
            improper = self._improper() if nested else None
            if improper is not None:
                try:
                    return improper.side()
                except Unknown:
                    pass
            return self._limit(nested)
        if nested:
            raise Unknown("nested")
        return self._integral() if self.call.func.id == "integrate" else self._series()

    def converges(self):
        """Return when the integral or series has a finite value, on its own or in absolute value.

        Raises Diverges when it has none and Unknown when that is open.
        """
        run = self._integral if self.call.func.id == "integrate" else self._series
        try:
            side = run()
        except Diverges:
            raise
        except Unknown:
            if self.call.func.id == "summ":
                try:
                    self._ratio()
                    return
                except Diverges:
                    raise
                except Unknown:
                    pass
            self.absolute = True
            try:
                if run() == 0:
                    return
            except Unknown:
                pass
            finally:
                self.absolute = False
            self._continuous()
            return
        if side:
            raise Diverges("infinite")

    def _continuous(self):
        """Between finite ends in either order, or over finitely many terms, nothing is singular."""
        sp, y = self.sp, self.growth.y
        low, high = self.end(self.call.args[2]), self.end(self.call.args[3])
        if self.call.func.id == "summ":
            if low.is_integer and high.is_finite:
                self._terms(low)
                return
            raise Unknown("bound")
        if not (low.is_finite and high.is_finite):
            raise Unknown("bound")
        for g, positive in _critical(self.body(self.x), self.x, sp):
            signs = {_fixed_sign(sp.factor(g.subs(self.x, (low + high * y) / (1 + y))), y, sp),
                     *(_sign(g.subs(self.x, end)) for end in (low, high))}
            if signs != {1} and (positive or signs != {-1}):
                raise Unknown("singular")

    def _improper(self):
        """``limit(integrate(f, t, a, T), T, oo)`` read as ``integrate(f, t, a, oo)``: the same thing by
        definition, and it sees a singular point that T passes on its way."""
        inner, name, target = self.call.args[0], self.call.args[1].id, self.call.args[2]
        if (not isinstance(inner, ast.Call) or inner.func.id != "integrate"
                or self.end(target) not in (self.sp.oo, -self.sp.oo) or name == inner.args[1].id):
            return None
        for place, other in ((3, 2), (2, 3)):
            bound = inner.args[place]
            if (isinstance(bound, ast.Name) and bound.id == name
                    and name not in free_names(inner.args[0]) | free_names(inner.args[other])):
                args = list(inner.args)
                args[place] = target
                return Judge(ast.Call(inner.func, args, []), self.env, self.sp)
        return None

    def near(self):
        """The variable of a limit, close to its point: one expression for each side."""
        sp = self.sp
        far = 1000 + sp.Dummy("far", positive=True)
        a = self.end(self.call.args[2])
        if a in (sp.oo, -sp.oo):
            return [far if a == sp.oo else -far]
        wanted = self.call.args[3].value if len(self.call.args) == 4 else "+-"
        return [a + 1 / far if one == "+" else a - 1 / far for one in wanted]

    def _limit(self, nested):
        sp, y = self.sp, self.growth.y
        a = self.end(self.call.args[2])
        if a in (sp.oo, -sp.oo):
            directions = [(y if a == sp.oo else -y, sp.oo)]
        else:
            wanted = self.call.args[3].value if len(self.call.args) == 4 else "+-"
            directions = [(a + y if one == "+" else a - y, 0) for one in wanted]
        if nested:
            for x in self.near():
                defined(self.call.args[0], {**self.env, self.call.args[1].id: x}, sp)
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
        """SymPy may close an inner integral on the wrong branch; compare with quadrature at some points."""
        import mpmath as mp

        sp, y = self.sp, self.growth.y
        others = sorted((h.free_symbols | x.free_symbols
                         | {s for e in self.env.values() for s in e.free_symbols}) - {y}, key=str)
        point = {symbol: sp.Integer(index + 1) for index, symbol in enumerate(others)}
        for value in (sp.Rational(1, 3), sp.Rational(3, 2), sp.Integer(9)):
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
            for g, _ in open_questions:
                cuts |= _zeros(g, x, low, high, sp)
            if (low.free_symbols | high.free_symbols) or any(g.free_symbols - {x} for g, _ in open_questions):
                # One place that moves with a parameter needs no ordering; signs beyond it stay open.
                if len(cuts) != 1 or any(positive for _, positive in open_questions):
                    raise Unknown("parameter")
                (cut,) = cuts
                return [(low, cut), (cut, high)]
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
        self._terms(first)
        return self.growth.accumulates(self._term(self.growth.y), sp.oo)

    def _term(self, at):
        sp, x = self.sp, self.x

        def alternate(base, power):
            """(-r)**k is r**k * cos(pi*k) at integers."""
            if base.is_negative and power.subs(x, sp.Dummy("k", integer=True)).is_integer:
                return (-base)**power * sp.cos(sp.pi * power)
            return base**power
        return self.body(x).replace(sp.Pow, alternate).subs(x, at)

    def _terms(self, first):
        """Every term from ``first`` on is a real number."""
        sp, x = self.sp, self.x
        step = sp.Dummy("step", integer=True, nonnegative=True)
        for g, positive in _critical(self._term(first + step), step, sp):
            sign = _fixed_sign(g, step, sp)
            # The slope test speaks of steps above 0 only; the first term is looked at by itself.
            start = g.subs(step, 0)
            if sign is not None and start.is_nonzero and not (positive and sign < 0):
                continue
            if g.free_symbols - {step}:
                raise Unknown("parameter")
            zeros = _zeros(g, step, -sp.Rational(1, 1000), sp.oo, sp)
            if any(zero.is_integer is not False for zero in zeros) or positive and (
                    zeros or not start.evalf(30).is_positive):
                raise Unknown("term")

    def _ratio(self):
        """The ratio test for a series without end: return when it converges."""
        sp = self.sp
        first, last = self.end(self.call.args[2]), self.end(self.call.args[3])
        if last != sp.oo or not first.is_integer:
            raise Unknown("bound")
        self._terms(first)
        n = sp.Dummy("n", integer=True, positive=True)
        ratio = sp.Abs(sp.powsimp(sp.gammasimp(sp.combsimp(self.body(n + 1) / self.body(n)))))
        limit = self.growth.limit(ratio.subs(n, self.growth.y), sp.oo)
        if _infinite(limit):
            raise Diverges("ratio")
        # 1 - limit**2 is a rational function where the limit itself is an absolute value.
        side = _sign(sp.factor(1 - limit**2))
        if side < 0:
            raise Diverges("ratio")
        if side == 0:
            raise Unknown("ratio")


def _covers(judge):
    """Expressions that together take every value of the call's own variable, as seen from inside."""
    sp, call = judge.sp, judge.call
    if call.func.id == "limit":
        return judge.near()
    if call.func.id in ("diff", "taylor"):
        return [judge.env[call.args[1].id]]
    if call.func.id == "residue":
        raise Unknown("nested")
    low, high = judge.end(call.args[2]), judge.end(call.args[3])
    if call.func.id == "summ":
        return [low + sp.Dummy("step", integer=True, nonnegative=True)]
    place = sp.Dummy(RATIO, positive=True)
    if low.is_finite and high.is_finite:
        return [(low + high * place) / (1 + place)]
    if low.is_finite or high.is_finite:
        end, other = (low, high) if low.is_finite else (high, low)
        return [end + place if other == sp.oo else end - place]
    return [place, -place]


def _holds_sums(tree):
    return any(isinstance(n, ast.Call) and n.func.id in ("integrate", "summ") for n in ast.walk(tree))


def turning_arguments(trees, variables=None):
    """``[(expression, exponent), ...]``: what stands inside abs, a root, a logarithm or an inverse sine.
    Identities change where it changes sign. ``exponent`` is given for a power, None otherwise.

    abs of something complex is left out: its zeros are single points and separate nothing.
    """
    found = {}
    for tree in trees:
        for node in ast.walk(tree):
            inner, exponent = (), None
            if isinstance(node, ast.Call) and node.func.id in ("abs", "sqrt", "log"):
                if node.func.id != "abs" or not variables or all(
                        variables.get(name) != "complex" for name in free_names(node.args[0])):
                    inner = [node.args[0]]
            elif isinstance(node, ast.Call) and node.func.id in ("asin", "acos"):
                one = ast.Constant(1)
                inner = [ast.BinOp(node.args[0], ast.Sub(), one), ast.BinOp(node.args[0], ast.Add(), one)]
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow) and not _literal_integer(node.right):
                inner, exponent = [node.left], node.right
            for part in inner:
                found[ast.dump(part), exponent and ast.dump(exponent)] = part, exponent
    return list(found.values())


def _literal_integer(node):
    if isinstance(node, ast.UnaryOp):
        node = node.operand
    return isinstance(node, ast.Constant) and type(node.value) is int


def _keeps_branch(judge, turns):
    """Return when no abs, root or logarithm in the body turns inside the range: past such a place the
    integral has another formula, and an algebra system may give the first one for the whole range.

    A turning place that depends on no parameter is reported through ``turns`` instead of refused.
    """
    sp, call = judge.sp, judge.call
    name = call.args[1].id
    for part, exponent in turning_arguments([call.args[0]]):
        if any(isinstance(n, ast.Call) and n.func.id in BINDERS for n in ast.walk(part)):
            raise Unknown("branch")
        signs = set()
        for cover in _covers(judge):
            env = {**judge.env, name: cover}
            if exponent is not None and symbolic_eval(exponent, env, sp).is_integer:
                signs.add(1)
                continue
            value = symbolic_eval(part, env, sp)
            place = next(iter(cover.free_symbols & cover.atoms(sp.Dummy)), None)
            if value.is_nonnegative:
                signs.add(1)
            elif value.is_nonpositive:
                signs.add(-1)
            else:
                signs.add(_fixed_sign(value, place, sp) if place else None)
        if len(signs) == 1 and None not in signs:
            continue
        if turns is None or (free_names(part) - {name}) or any(free_names(bound) for bound in call.args[2:]):
            raise Unknown("branch")
        turns.append(part)


def defined(tree, env, sp, turns=None):
    """Return when every integral and series in ``tree`` converges and keeps its branch for all values
    in ``env``."""
    if not _holds_sums(tree):
        return
    if not (isinstance(tree, ast.Call) and tree.func.id in BINDERS):
        for child in ast.iter_child_nodes(tree):
            defined(child, env, sp, turns)
        return
    judge = Judge(tree, {**_env(tree, env, sp)}, sp)
    for bound in tree.args[2:]:
        defined(bound, env, sp, turns)
    if _holds_sums(tree.args[0]):
        for cover in _covers(judge):
            defined(tree.args[0], {**env, tree.args[1].id: cover}, sp, turns)
    if tree.func.id in ("integrate", "summ"):
        _keeps_branch(judge, turns)
        if not _plain_sum(judge):
            _converges_in_parts(judge)


def _plain_sum(judge):
    """A sum with a finite end whose terms cannot be singular, such as the binomial theorem: it is built from
    sums, products, entire functions, and powers whose exponent is a whole number from 0 up at both ends."""
    sp, call = judge.sp, judge.call
    if call.func.id != "summ":
        return False
    low, high = judge.end(call.args[2]), judge.end(call.args[3])
    if not (low.is_integer and high.is_integer and high.is_finite):
        return False
    k = sp.Dummy("k", integer=True)
    for n in ast.walk(call.args[0]):
        if (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
                or isinstance(n, ast.Call) and n.func.id not in ("binomial", "exp", "sin", "cos", "abs", "Rational")):
            return False
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Pow):
            base, exponent = (symbolic_eval(part, {**judge.env, call.args[1].id: k}, sp) for part in (n.left, n.right))
            if not exponent.is_integer:
                return False
            # SymPy calls binomial(k, 3) nonzero for every k, so only a plain constant is taken at its word.
            constant = call.args[1].id not in free_names(n.left) and _finite_constant(n.left, judge.env, sp)
            if not (constant and base.is_nonzero) and not (exponent.is_polynomial(k) and sp.degree(exponent, k) <= 1 and all(
                    exponent.subs(k, end).is_nonnegative for end in (low, high))):
                return False
    return True


def _converges_in_parts(judge):
    """Convergence of the terms of the body one by one, without the factors that do not depend on its
    variable; where that shows nothing, of the body as a whole."""
    call, sp = judge.call, judge.sp
    parts = _parts(call.args[0], call.args[1].id, judge.env, sp)
    if [ast.dump(part) for part in parts] != [ast.dump(call.args[0])]:
        try:
            for part in parts:
                Judge(ast.Call(call.func, [part, *call.args[1:]], []), judge.env, sp).converges()
            return
        except Unknown:
            pass
    judge.converges()


def _parts(tree, name, env, sp):
    """The terms of ``tree``, each without its constant factors that are finite for all values in ``env``."""
    if isinstance(tree, ast.UnaryOp):
        return _parts(tree.operand, name, env, sp)
    if isinstance(tree, ast.BinOp):
        left, right = tree.left, tree.right
        if isinstance(tree.op, (ast.Add, ast.Sub)):
            return _parts(left, name, env, sp) + _parts(right, name, env, sp)
        if isinstance(tree.op, ast.Mult):
            for constant, other in ((left, right), (right, left)):
                if name not in free_names(constant) and _finite_constant(constant, env, sp):
                    return _parts(other, name, env, sp)
        if (isinstance(tree.op, ast.Div) and name not in free_names(right) and _finite_constant(right, env, sp)
                and _nonzero(right, env, sp)):
            return _parts(left, name, env, sp)
    return [tree]


def _nonzero(tree, env, sp):
    return bool(sp.factor(symbolic_eval(tree, env, sp)).is_nonzero)


def _finite_constant(tree, env, sp):
    """Plain arithmetic of numbers and parameters without a possible division by 0."""
    if isinstance(tree, ast.Constant):
        return True
    if isinstance(tree, ast.Name):
        return tree.id != "oo"
    if isinstance(tree, ast.UnaryOp):
        return _finite_constant(tree.operand, env, sp)
    if not isinstance(tree, ast.BinOp) or not all(_finite_constant(x, env, sp) for x in (tree.left, tree.right)):
        return False
    if isinstance(tree.op, ast.Div):
        return _nonzero(tree.right, env, sp)
    if isinstance(tree.op, ast.Pow):
        return _literal_integer(tree.right) and (isinstance(tree.right, ast.Constant) or _nonzero(tree.left, env, sp))
    return True


def convergence(problem, trees, cases, sp):
    """Whether the integrals and series of a claim have finite values, by one formula, over the whole range.

    Returns ``"converges"``, ``"turns"`` (they converge, and an abs or root in one of them changes branch
    at places that depend on no parameter), ``"open"``, or the point (a dict) where one side of an equation is an integral
    or series without a finite value while the other side has one.
    """
    variables = problem["vars"]

    def ranges(fixed):
        return {**{name: _general(name, domain, sp) for name, domain in variables.items()}, **fixed}

    turns = []
    fixed_cases = [{name: sp.Rational(str(end)) for name, end in ends.items()} for ends in cases]
    try:
        for fixed in fixed_cases:
            for tree in trees:
                defined(tree, ranges(fixed), sp, turns)
        return "turns" if turns else "converges"
    except Unknown:
        pass
    except Exception:  # noqa: BLE001 -- a failure inside SymPy is no verdict
        return "open"
    if problem["kind"] != "eq":
        return "open"
    names = sorted(set().union(*(free_names(tree) for tree in trees)))
    points = fixed_cases[1:] + [{}] * (0 if names else 1) + _witnesses(names, variables, sp)
    for given in points:
        point = {name: given.get(name, _points(variables[name], sp)[0]) for name in names}
        for side, other in (trees, trees[::-1]):
            try:
                call, _ = _call(side)
                if call.func.id == "limit":
                    continue
                Judge(call, _env(call, point, sp), sp).converges()
            except Diverges:
                try:
                    value = symbolic_eval(other, _env(other, point, sp), sp)
                    if value.is_finite is True and value.is_number:
                        return {name: str(v) for name, v in point.items()}
                except Exception:  # noqa: BLE001, S112 -- the other side has no value either
                    continue
            except Exception:  # noqa: BLE001, S112 -- open at this point; another may decide
                continue
    return "open"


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
        distance = sp.Dummy("uHalf" + name, positive=True)
        return sp.Rational(str(low)) + distance if high is None else sp.Rational(str(high)) - distance
    ratio = sp.Dummy(RATIO, positive=True)
    return (sp.Rational(str(low)) + sp.Rational(str(high)) * ratio) / (1 + ratio)


def turning_points(arguments, variables, sp):
    """``{variable: its zeros in order}`` for expressions of one variable; ``{}`` when none has a zero.

    Raises Unknown when an expression may change sign at a place that cannot be computed.
    """
    zeros, owner = set(), None
    for argument in arguments:
        names = sorted(free_names(argument))
        if any(variables[name] == "complex" for name in names):
            raise Unknown("complex")
        value = symbolic_eval(argument, {name: _general(name, variables[name], sp) for name in names}, sp)
        if value.is_nonzero:
            continue
        if not names and value.is_zero:
            continue
        if len(names) != 1 or owner not in (None, names[0]) or variables[names[0]] == "intpos":
            raise Unknown("parameter")
        owner = names[0]
        x = sp.Dummy(owner, real=True)
        domain = variables[owner]
        low, high = (0 if domain == "positive" else None, None) if isinstance(domain, str) else bounds(domain)[:2]
        g = sp.trigsimp(symbolic_eval(argument, {owner: x}, sp))
        zeros |= _zeros(g, x, -sp.oo if low is None else sp.Rational(str(low)),
                        sp.oo if high is None else sp.Rational(str(high)), sp)
    return {owner: _ordered(zeros, sp)} if zeros else {}


def contradicted_at_an_end(problem, trees, sp):
    """The end of the one variable's range near which an inequality fails, by the limit there; else "".

    Only for claims without limits, integrals or series of their own.
    """
    names = sorted(set().union(*(free_names(tree) for tree in trees)))
    if len(names) != 1 or any(isinstance(n, ast.Call) and n.func.id in BINDERS
                              for tree in trees for n in ast.walk(tree)):
        return ""
    domain = problem["vars"][names[0]]
    if domain in ("complex", "intpos"):
        return ""
    low, high = (0 if domain == "positive" else None, None) if isinstance(domain, str) else bounds(domain)[:2]
    growth = Growth(sp)
    for end, inward in ((low, 1), (high, -1)):
        x = -inward * growth.y if end is None else sp.Rational(str(end)) + inward * growth.y
        try:
            value = symbolic_eval(trees[0], {names[0]: x}, sp)
            sign = _sign(growth.limit(value, sp.oo if end is None else 0))
        except Exception:  # noqa: BLE001, S112 -- no limit there says nothing
            continue
        if sign == (-1 if problem["op"] in (">", ">=") else 1):
            return f"{names[0]}={end if end is not None else '-oo' if inward > 0 else 'oo'}"
    return ""


def _witnesses(names, variables, sp):
    """Four exact points; each variable goes through its own values in a different order."""
    return [{name: _points(variables[name], sp)[(index * (place + 1)) % 4] for place, name in enumerate(names)}
            for index in range(4 if names else 0)]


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
    for point in _witnesses(names, variables, sp):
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
