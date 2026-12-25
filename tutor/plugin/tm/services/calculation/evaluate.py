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
    used_as_binder = {n.args[1].id for tree in trees for n in ast.walk(tree)
                      if isinstance(n, ast.Call) and n.func.id in BINDERS}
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
            if (low is None) != (high is None) and name not in used_as_binder:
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
    args = [ev(arg) for arg in n.args]
    name = n.func.id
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


def numeric_eval(n, env, mp):
    def ev(node, values=None):
        return numeric_eval(node, env if values is None else values, mp)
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
            return stable_quad(f, [a, ev(args[3])], mp)
        if name == "summ":
            b = ev(args[3])
            if b != mp.inf:
                if a != int(a) or b != int(b) or b - a > 10000:
                    raise ValueError("sum_bounds")
                return mp.fsum(f(k) for k in range(int(a), int(b) + 1))
            first = mp.nsum(f, [a, b])
            with mp.workdps(mp.mp.dps + 15):
                second = mp.nsum(f, [a, b], method="r+s+e")
            stable(first, second, mp)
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


def stable_quad(f, interval, mp):
    value, error = mp.quad(f, interval, error=True)
    with mp.workdps(mp.mp.dps + 15):
        other = mp.quad(f, interval)
    stable(value, other, mp)
    if error > mp.mpf("1e-10") * max(1, abs(value)):
        raise ValueError("quadrature_error")
    return other
