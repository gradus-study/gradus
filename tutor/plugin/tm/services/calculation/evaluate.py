"""Interpret validated ASTs with SymPy or mpmath, without executing Python input."""

import ast
import operator

from .syntax import BINDERS, CONSTANTS, bounds

ARITHMETIC = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow,
}


def symbols(problem, trees, sp):
    """A SymPy value for every name; a half-infinite range becomes its end plus or minus a positive symbol."""
    result = {}
    for name, domain in problem["vars"].items():
        assumptions = {}
        if isinstance(domain, str):
            if domain == "real":
                assumptions["real"] = True
            if domain in ("positive", "intpos"):
                assumptions["positive"] = True
            if domain == "intpos":
                assumptions["integer"] = True
        else:
            low, high, _, _ = bounds(domain)
            if (low is None) != (high is None):
                distance = sp.Symbol(name, positive=True)
                result[name] = (sp.Rational(str(low)) + distance if high is None
                                else sp.Rational(str(high)) - distance)
                continue
            assumptions["real"] = True
            if low is not None and low >= 0:
                assumptions["positive"] = True
        result[name] = sp.Symbol(name, **assumptions)
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id not in CONSTANTS:
                result.setdefault(node.id, sp.Symbol(node.id))
    return result


def symbolic_eval(n, env, sp):
    def ev(node):
        return symbolic_eval(node, env, sp)
    if isinstance(n, ast.Constant):
        return n.value if isinstance(n.value, str) else sp.Rational(str(n.value))
    if isinstance(n, ast.Name):
        return {"pi": sp.pi, "E": sp.E, "I": sp.I, "oo": sp.oo, "EulerGamma": sp.EulerGamma}.get(n.id, env.get(n.id))
    if isinstance(n, ast.UnaryOp):
        return -ev(n.operand) if isinstance(n.op, ast.USub) else ev(n.operand)
    if isinstance(n, ast.BinOp):
        return ARITHMETIC[type(n.op)](ev(n.left), ev(n.right))
    if isinstance(n, ast.List):
        return [ev(x) for x in n.elts]
    name = n.func.id
    if name in BINDERS:
        # The variable bound here has nothing to do with the range declared for a variable of that name.
        outer = env.get(n.args[1].id)
        own = {"summ": {"integer": True}, "residue": {}}.get(name, {"real": True})
        if name in ("diff", "taylor") and isinstance(outer, sp.Symbol):
            bound = outer
        else:
            bound = sp.Dummy(n.args[1].id, **own)
        body = symbolic_eval(n.args[0], {**env, n.args[1].id: bound}, sp)
        args = [body, bound, *map(ev, n.args[2:])]
    else:
        args = [ev(arg) for arg in n.args]
    if name in ("diff", "taylor") and bound is not outer:
        order = int(args[2]) if len(args) == 3 else 1
        value = (sp.diff(body, bound, order) if name == "diff"
                 else sp.series(body, bound, args[2], int(args[3]) + 1).removeO())
        return value.subs(bound, outer)
    if name == "limit":
        f, x, a = args[:3]
        return sp.limit(f, x, a, dir=args[3] if len(args) == 4 else "+-" if a.is_finite else "+")
    functions = {
        "integrate": lambda f, x, a, b: sp.integrate(f, (x, a, b)),
        "summ": lambda f, k, a, b: sp.summation(f, (k, a, b)),
        "taylor": lambda f, x, a, k: sp.series(f, x, a, int(k) + 1).removeO(),
        "mat": sp.Matrix, "det": lambda a: a.det(), "inv": lambda a: a.inv(),
        "mpow": operator.pow, "mmul": operator.mul, "abs": sp.Abs,
    }
    return (functions[name] if name in functions else getattr(sp, name))(*args)


#: Binary magnitude up to which an argument of a function is computed; exp of more would not fit in memory.
MAX_ARGUMENT = 400


def numeric_eval(n, env, mp, size=None):
    """The value at one point. ``size``, a list with one number, is raised to the largest binary
    magnitude met on the way, which tells how many digits an addition may have swallowed."""
    value = _numeric_value(n, env, mp, size)
    if size is not None and not isinstance(value, (str, list, mp.matrix)) and value and mp.isfinite(value):
        size[0] = max(size[0], abs(int(mp.mag(value))))
    return value


def _numeric_value(n, env, mp, size):
    def ev(node, values=None):
        # Inside an integral or a limit, sizes are not tracked: exp(-t) far out loses nothing in the total.
        return numeric_eval(node, env, mp, size) if values is None else numeric_eval(node, values, mp)
    if isinstance(n, ast.Constant):
        return n.value if isinstance(n.value, str) else mp.mpf(str(n.value))
    if isinstance(n, ast.Name):
        constants = {"pi": mp.pi, "E": mp.e, "I": mp.j, "oo": mp.inf, "EulerGamma": mp.euler}
        return +constants[n.id] if n.id in constants else env[n.id]
    if isinstance(n, ast.UnaryOp):
        return -ev(n.operand) if isinstance(n.op, ast.USub) else ev(n.operand)
    if isinstance(n, ast.List):
        return [ev(x) for x in n.elts]
    if isinstance(n, ast.BinOp):
        left, right = ev(n.left), ev(n.right)
        if isinstance(n.op, ast.Pow) and isinstance(left, mp.matrix):
            if right != int(right):
                raise ValueError("matrix_power")
            return left ** int(right)
        return ARITHMETIC[type(n.op)](left, right)
    name, args = n.func.id, n.args
    if name in {"limit", "integrate", "summ", "diff", "taylor", "residue"}:
        def f(value):
            return ev(args[0], {**env, args[1].id: value})
        if name == "diff":
            order = int(ev(args[2])) if len(args) == 3 else 1
            return mp.diff(f, env[args[1].id], order)
        if name == "taylor":
            a, order = ev(args[2]), int(ev(args[3]))
            coefficients = mp.taylor(f, a, order)
            return mp.fsum(c * (env[args[1].id] - a)**k for k, c in enumerate(coefficients))
        if name == "residue":
            center = ev(args[2])
            # Two radii reject contours containing nearby singularities. This is
            # numerical evidence, never a symbolic proof of analyticity.
            def contour(radius):
                def g(theta):
                    offset = radius * mp.expj(theta)
                    return f(center + offset) * offset
                return stable_quad(g, [0, mp.pi/2, mp.pi, 3*mp.pi/2, 2*mp.pi], mp) / (2*mp.pi)
            a, b = contour(mp.mpf(".05")), contour(mp.mpf(".025"))
            stable(a, b, mp)
            return b
        a = ev(args[2])
        if name == "integrate":
            b = ev(args[3])
            return stable_quad(f, pieces(a, b, mp), mp)
        if name == "summ":
            b = ev(args[3])
            if b != mp.inf:
                if a != int(a) or b != int(b) or b - a > 10000:
                    raise ValueError("sum_bounds")
                return mp.fsum(f(k) for k in range(int(a), int(b) + 1))
            quick = summed(f, a, mp)
            if quick is not None:
                return quick
            first = mp.nsum(f, [a, b])
            with mp.workdps(mp.mp.dps + 15):
                second = mp.nsum(f, [a, b], method="r+s+e")
            stable(first, second, mp)
            approached(f, a, second, mp)
            return second
        direction = -1 if len(args) == 4 and ev(args[3]) == "-" else 1
        first = mp.limit(f, a, direction=direction)
        with mp.workdps(mp.mp.dps + 15):
            second = mp.limit(f, a, direction=direction)
        stable(first, second, mp, tolerance="1e-8")
        if len(args) == 3 and mp.isfinite(a):
            stable(second, mp.limit(f, a, direction=-1), mp, tolerance="1e-8")
        return second
    values = [ev(arg) for arg in args]
    if name not in ("mat", "det", "inv", "mpow", "mmul", "abs") and any(
            mp.isfinite(v) and v and mp.mag(v) > MAX_ARGUMENT for v in values):
        if size is None and name == "exp" and mp.re(values[0]) < 0:
            # The far end of an integral of exp(-x**2): too small to count, and only there is it a term of nothing else.
            return mp.mpf(0)
        raise ValueError("argument_size")
    if size is not None and name in ("tanh", "erf") and mp.isfinite(values[0]):
        # 1 - tanh(x) and 1 - erf(x) vanish without any large number on the way.
        lost = 3 * abs(values[0]) if name == "tanh" else 2 * abs(values[0])**2
        size[0] = max(size[0], int(min(lost, 10**9)))
    functions = {
        "mat": mp.matrix, "det": mp.det, "inv": lambda a: a**-1,
        "mpow": lambda a, k: a**int(k) if k == int(k) else fail(),
        "mmul": operator.mul, "Rational": operator.truediv, "Integer": mp.mpf,
        "abs": abs, "re": mp.re, "im": mp.im, "conjugate": mp.conj,
    }
    return (functions[name] if name in functions else getattr(mp, name))(*values)


def fail():
    raise ValueError("noninteger_power")


def stable(a, b, mp, tolerance="1e-10"):
    if not mp.isfinite(abs(a)) or not mp.isfinite(abs(b)):
        raise ValueError("nonfinite")
    if abs(a - b) > mp.mpf(tolerance) * max(1, abs(a), abs(b)):
        raise ValueError("unstable")


def summed(f, start, mp):
    """The plain sum of a series whose terms soon shrink geometrically, such as the one for exp(x); else
    None. It is far quicker than extrapolation, and terms much later must be small as well."""
    total, small, previous = mp.mpf(0), 0, None
    for k in range(400):
        term = f(start + k)
        total += term
        fading = previous is not None and abs(term) <= mp.mpf(".9") * abs(previous)
        small = small + 1 if fading and abs(term) <= mp.eps * abs(total) / 100 else 0
        previous = term
        if small == 5:
            later = max(abs(f(start + k + step)) for step in (100, 1000, 5000))
            return total if later <= abs(term) else None
    return None


def approached(f, start, value, mp):
    """The partial sums themselves come closer to ``value``. Extrapolation alone also gives
    divergent series a value: 1 + 2 + 4 + ... comes out as -1."""
    count, partial, errors, terms = 0, mp.mpf(0), [], []
    for stop in (50, 100, 200, 400):
        while count < stop:
            term = f(start + count)
            partial += term
            count += 1
        errors.append(abs(partial - value))
        terms.append(abs(term))
    small = mp.mpf("1e-15") * max(1, abs(value))
    if errors[-1] > small and not (errors[3] < mp.mpf(".9") * errors[1] and terms[3] <= terms[1]):
        raise ValueError("not_approached")


def pieces(a, b, mp):
    """The range cut at 0, where exp(-abs(t)) has its corner, and a long finite one at powers of ten from
    its start; exp(-t) up to 10**6 is lost otherwise."""
    if not mp.im(a) and not mp.im(b) and a < 0 < b:
        return [*pieces(mp.mpf(0), a, mp)[::-1], *pieces(mp.mpf(0), b, mp)[1:]]
    if mp.isinf(a) or mp.isinf(b) or mp.im(a) or mp.im(b) or abs(b - a) <= 20:
        return [a, b]
    toward = 1 if b > a else -1
    cuts = [mp.mpf(10)**k for k in range(1, int(mp.log10(abs(b - a))) + 1)]
    return [a, *(a + toward * cut for cut in cuts if cut < abs(b - a)), b]


def stable_quad(f, interval, mp):
    value, error = mp.quad(f, interval, error=True)
    with mp.workdps(mp.mp.dps + 15):
        other = mp.quad(f, interval)
    stable(value, other, mp)
    if error > mp.mpf("1e-10") * max(1, abs(value)):
        raise ValueError("quadrature_error")
    return other
