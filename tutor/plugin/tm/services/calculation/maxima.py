"""Maxima text adapter. GPL executable is never imported or linked."""

import ast
from fractions import Fraction

from .syntax import OPS, bounds
from .types import Evidence

SUM_PACKAGE = "simplify_sum"
MAXIMA_UNSAFE_NAMES = {"inf", "minf", "infinity", "und", "ind", "oo"}

CHAIN = (
    ("identity", "lambda([q_],q_)"),
    ("ratsimp", "ratsimp"),
    ("fullratsimp", "fullratsimp"),
    ("trigsimp", "lambda([q_],ratsimp(trigsimp(q_)))"),
    ("trigexpand", "lambda([q_],ratsimp(trigsimp(trigexpand(q_))))"),
    ("trigreduce", "lambda([q_],ratsimp(trigreduce(q_)))"),
    ("exponentialize", "lambda([q_],ratsimp(exponentialize(q_)))"),
    ("gamma", "lambda([q_],ratsimp(minfactorial(makefact(q_))))"),
)


def number(value):
    f = Fraction(str(value))
    return f"({f.numerator}/{f.denominator})"


def emit(n, local=frozenset()):
    """Maxima text. ``local`` holds the names bound by an enclosing integral, sum or limit: they get a
    name of their own, or what is assumed about a variable called the same would apply to them."""
    if isinstance(n, ast.Constant):
        return number(n.value)
    if isinstance(n, ast.Name):
        return {"pi": "%pi", "E": "%e", "I": "%i", "oo": "inf",
                "EulerGamma": "%gamma"}.get(n.id, ("b_" if n.id in local else "v_") + n.id)
    if isinstance(n, ast.UnaryOp):
        if isinstance(n.op, ast.USub) and isinstance(n.operand, ast.Name) and n.operand.id == "oo":
            return "minf"
        return f"({'-' if isinstance(n.op, ast.USub) else '+'}{emit(n.operand, local)})"
    if isinstance(n, ast.BinOp):
        return f"({emit(n.left, local)}{OPS[type(n.op)]}{emit(n.right, local)})"
    if isinstance(n, ast.List):
        return "[" + ",".join(emit(x, local) for x in n.elts) + "]"
    name = n.func.id
    inner = local | {n.args[1].id} if name in ("integrate", "summ", "limit", "residue") else local
    args = [emit(x, inner if i < 2 else local) for i, x in enumerate(n.args[:3 if name == "limit" else None])]
    if name == "limit" and len(n.args) == 4:
        return f"limit({','.join(args)},{'plus' if n.args[3].value == '+' else 'minus'})"
    if name == "mat":
        return "matrix(" + ",".join(emit(row, local) for row in n.args[0].elts) + ")"
    if name in ("Rational", "mpow", "mmul"):
        return f"({args[0]}{'/' if name == 'Rational' else '^^' if name == 'mpow' else '.'}{args[1]})"
    if name == "Integer":
        return args[0]
    if name == "summ":
        return f"sum_simplify_(sum({','.join(args)}))"
    if name == "integrate" and not any(
        isinstance(node, ast.Name) and node.id == "oo"
        for bound in n.args[2:] for node in ast.walk(bound)
    ):
        # Maxima silently returns zero for odd singular integrands on symmetric
        # intervals, without even printing its Principal Value warning. Separate
        # the two halves so a divergent half cannot cancel its opposite.
        f, x, a, b = args
        midpoint = f"(({a}+{b})/2)"
        return f"(integrate({f},{x},{a},{midpoint})+integrate({f},{x},{midpoint},{b}))"
    if name == "taylor":
        return f"ratdisrep(taylor({','.join(args)}))"
    function = {"besselj": "bessel_j", "airyai": "airy_ai", "re": "realpart",
                "im": "imagpart", "det": "determinant", "inv": "invert"}.get(name, name)
    return f"{function}({','.join(args)})"


def script(problem, trees):
    lines = ["display2d:false$", "ratprint:false$"]
    uses_sum = any(
        isinstance(node, ast.Call) and node.func.id == "summ"
        for tree in trees for node in ast.walk(tree)
    )
    if uses_sum:
        lines += [
            f"sum_load_:errcatch(load({SUM_PACKAGE}))$",
            "sum_simplify_(q_):=if sum_load_=[] then q_ else simplify_sum(q_)$",
            'if sum_load_=[] then print("@@SUM_LOAD_FAILED")$',
        ]
    for name, domain in problem["vars"].items():
        var = "v_" + name
        if domain == "real":
            lines.append(f"declare({var},real)$")
        elif domain == "positive":
            lines.append(f"assume({var}>0)$")
        elif domain == "intpos":
            lines.append(f"declare({var},integer)$ assume({var}>0)$")
        elif isinstance(domain, (list, tuple)):
            low, high, _, _ = bounds(domain)
            lines.append(f"declare({var},real)$" if low is None and high is None else "assume(" + ",".join(
                f"{var}{side}{number(end)}" for side, end in ((">", low), ("<", high)) if end is not None) + ")$")
        else:
            raise ValueError("complex_maxima_disabled")
    if problem["kind"] != "eq":
        raise ValueError("maxima_relation_disabled")
    lines += [
        f"l_:errcatch({emit(trees[0])})$",
        f"r_:errcatch({emit(trees[1])})$",
        'if l_=[] or r_=[] then (print("@@ERROR"),quit())$',
        # Inspect each evaluated side before subtraction can cancel sentinels
        # or identical noun forms. verbify handles Maxima's noun operators.
        ("unsafe_(e_):=if atom(e_) then member(e_,["
         + ",".join(sorted(MAXIMA_UNSAFE_NAMES)) + "]) else "
         # The operator of li[2](x) is itself an expression, which verbify refuses.
         "(if atom(op(e_)) then member(verbify(op(e_)),['limit,'integrate,'sum]) else unsafe_(op(e_))) or "
         "some(unsafe_,args(e_))$"),
        "unsafe_result_:unsafe_(first(l_)) or unsafe_(first(r_))$",
        'if unsafe_result_ then (print("@@UNSAFE_EXPRESSION"),print("@@DONE"),quit())$',
        "d_:errcatch(first(l_)-first(r_))$",
        'if d_=[] then (print("@@ERROR"),quit())$',
        "d_:first(d_)$",
        "entries_(e_):=if matrixp(e_) then flatten(args(e_)) else [e_]$",
        "found_:false$",
        ('test_(name_,fn_):=block([r_],if found_ then return(false),'
        'r_:errcatch(map(fn_,entries_(d_))),'
        'if r_#[] and every(lambda([w_],is(w_=0)=true),first(r_)) then '
        '(found_:true,print("@@ZERO",name_)))$'),
    ]
    for name, function in CHAIN:
        lines.append(f'if not unsafe_result_ then test_("{name}",{function})$')
    # Only exact integer/rational differences are treated as symbolic disproof.
    # In particular, unresolved integrals cannot turn into a numeric disproof.
    lines += [
        ('if not found_ then for w_ in entries_(d_) do '
         'if not unsafe_result_ and numberp(w_) and w_#0 and freeof(%i,w_) then print("@@NONZERO",string(w_))$'),
        'print("@@DONE")$', "quit()$",
    ]
    return "\n".join(lines)


def decode(output):
    lines = [line.strip() for line in output.splitlines()]
    if "principal value" in output.casefold():
        return Evidence("maxima", "无法判断", "principal_value")
    if "@@UNSAFE_EXPRESSION" in lines:
        return Evidence("maxima", "无法判断", "unsafe_expression")
    if "@@DONE" not in lines or "@@ERROR" in lines:
        return Evidence("maxima", "无法判断", "incomplete_or_error")
    for line in lines:
        if line.startswith("@@ZERO "):
            return Evidence("maxima", "成立", line[7:80] + ": difference = 0")
        if line.startswith("@@NONZERO "):
            return Evidence("maxima", "不成立", "difference = " + line[10:170])
    return Evidence("maxima", "无法判断", "no symbolic conclusion")
