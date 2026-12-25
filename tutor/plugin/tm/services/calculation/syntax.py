"""Bounded AST whitelist. No eval, sympify(string), or engine source input."""

import ast
import math
import re

FUNCTIONS = {
    **dict.fromkeys((
        "sin", "cos", "tan", "cot", "sinh", "cosh", "tanh", "asin",
        "acos", "atan", "exp", "log", "sqrt", "abs", "re", "im",
        "conjugate", "gamma", "erf", "erfc", "airyai", "factorial", "zeta",
        "det", "inv", "mat", "Integer",
    ), (1,)),
    **dict.fromkeys(("besselj", "binomial", "Rational", "mpow", "mmul"), (2,)),
    "limit": (3, 4), "integrate": (4,), "summ": (4,),
    "diff": (2, 3), "taylor": (4,), "residue": (3,),
}
CONSTANTS = {"pi", "E", "I", "oo", "EulerGamma"}
BINDERS = {"limit", "integrate", "summ", "diff", "taylor", "residue"}
DOMAINS = {"real", "positive", "complex", "intpos"}
#: The optional fourth item of an interval, written as in mathematics; without it both ends are open.
BRACKETS = ("()", "(]", "[)", "[]")
#: Every code InvalidProblem carries; fixed words, so a log may name them.
REASON_CODES = frozenset({
    "problem_type", "kind", "equation_fields", "relation_fields", "variables",
    "variable_name", "domain", "relation", "category", "undeclared_variable",
    "expression_size", "syntax", "node_limit", "depth_limit", "numeric_literal",
    "identifier", "function", "bound_variable", "limit_direction", "matrix_shape", "ast_node",
})
OPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Pow: "^"}


class InvalidProblem(ValueError):
    """The neutral problem is outside the supported language."""


def identifier(name):
    return (
        isinstance(name, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,31}", name)
        and name not in FUNCTIONS and name not in CONSTANTS
    )


def bounds(domain):
    """``(low, high, low_closed, high_closed)`` of ``["interval", a, b, brackets?]``.

    An infinite end is None and never closed. Raises InvalidProblem("domain").
    """
    if (not isinstance(domain, (list, tuple)) or len(domain) not in (3, 4) or domain[0] != "interval"
            or (len(domain) == 4 and domain[3] not in BRACKETS)):
        raise InvalidProblem("domain")
    low = None if domain[1] == "-oo" else domain[1]
    high = None if domain[2] == "oo" else domain[2]
    if (any(x is not None and (type(x) not in (int, float) or abs(x) > 10**100 or not math.isfinite(x))
            for x in (low, high))
            or (low is not None and high is not None and not low < high)):
        raise InvalidProblem("domain")
    brackets = domain[3] if len(domain) == 4 else "()"
    return low, high, brackets[0] == "[" and low is not None, brackets[1] == "]" and high is not None


def closed_ends(domain):
    """The finite ends that belong to the range."""
    if isinstance(domain, str):
        return []
    low, high, low_closed, high_closed = bounds(domain)
    return [low] * low_closed + [high] * high_closed


def infinite_claim(problem, trees):
    """``(tree, 1 or -1)`` for a claim that one side is oo or -oo, else None."""
    def infinity(n):
        sign = 1
        while isinstance(n, ast.UnaryOp):
            sign, n = -sign if isinstance(n.op, ast.USub) else sign, n.operand
        return sign if isinstance(n, ast.Name) and n.id == "oo" else 0

    if problem["kind"] != "eq":
        return None
    left, right = map(infinity, trees)
    if bool(left) == bool(right):
        return None
    return (trees[1], left) if left else (trees[0], right)


def parse(source):
    if not isinstance(source, str) or not 0 < len(source) <= 4096:
        raise InvalidProblem("expression_size")
    try:
        root = ast.parse(source, mode="eval").body
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise InvalidProblem("syntax") from exc
    nodes = list(ast.walk(root))
    if len(nodes) > 512:
        raise InvalidProblem("node_limit")

    def visit(n, depth=0):
        if depth > 40:
            raise InvalidProblem("depth_limit")
        children = []
        if isinstance(n, ast.Constant):
            if (type(n.value) not in (int, float) or abs(n.value) > 10**100
                    or not math.isfinite(n.value)):
                raise InvalidProblem("numeric_literal")
        elif isinstance(n, ast.Name):
            if n.id not in CONSTANTS and not identifier(n.id):
                raise InvalidProblem("identifier")
        elif isinstance(n, ast.UnaryOp) and type(n.op) in (ast.UAdd, ast.USub):
            children = [n.operand]
        elif isinstance(n, ast.BinOp) and type(n.op) in OPS:
            children = [n.left, n.right]
        elif isinstance(n, ast.List):
            children = n.elts
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            name = n.func.id
            if name not in FUNCTIONS or n.keywords or len(n.args) not in FUNCTIONS[name]:
                raise InvalidProblem("function")
            children = n.args
            if name in BINDERS and (not isinstance(n.args[1], ast.Name) or not identifier(n.args[1].id)):
                raise InvalidProblem("bound_variable")
            if name == "limit" and len(n.args) == 4:
                direction = n.args[3]
                if not isinstance(direction, ast.Constant) or direction.value not in ("+", "-"):
                    raise InvalidProblem("limit_direction")
                children = n.args[:3]
            if name == "mat":
                rows = n.args[0]
                if (not isinstance(rows, ast.List) or not 0 < len(rows.elts) <= 10
                        or any(not isinstance(r, ast.List) for r in rows.elts)
                        or not 0 < len(rows.elts[0].elts) <= 10
                        or any(len(r.elts) != len(rows.elts[0].elts) for r in rows.elts)):
                    raise InvalidProblem("matrix_shape")
        else:
            raise InvalidProblem("ast_node")
        for child in children:
            visit(child, depth + 1)
    visit(root)
    return root


def free_names(n, bound=frozenset()):
    if isinstance(n, ast.Name):
        return {n.id} - CONSTANTS - bound
    if isinstance(n, ast.Call):
        if n.func.id in BINDERS:
            # diff/taylor leave the evaluation variable free; limits/sums/integrals
            # and residues bind it only inside the body, never in their bounds.
            local = bound | {n.args[1].id}
            names = free_names(n.args[0], local)
            for arg in n.args[2:]:
                names |= free_names(arg, bound)
            if n.func.id in {"diff", "taylor"}:
                names |= {n.args[1].id} - bound
            return names
        children = n.args
    else:
        children = ast.iter_child_nodes(n)
    names = set()
    for child in children:
        names |= free_names(child, bound)
    return names


def validate(problem):
    if not isinstance(problem, dict):
        raise InvalidProblem("problem_type")
    kind = problem.get("kind")
    if kind not in ("eq", "rel"):
        raise InvalidProblem("kind")
    if kind == "eq":
        if "lhs" not in problem or "rhs" not in problem or "expr" in problem or "op" in problem:
            raise InvalidProblem("equation_fields")
    elif ("expr" not in problem or "op" not in problem
          or "lhs" in problem or "rhs" in problem):
        raise InvalidProblem("relation_fields")
    variables = problem.get("vars")
    if not isinstance(variables, dict) or len(variables) > 12:
        raise InvalidProblem("variables")
    for name, domain in variables.items():
        if not identifier(name):
            raise InvalidProblem("variable_name")
        if isinstance(domain, str) and domain in DOMAINS:
            continue
        bounds(domain)
    if kind == "rel" and problem.get("op") not in (">", ">=", "<", "<="):
        raise InvalidProblem("relation")
    category = problem.get("category", problem.get("cat", ""))
    if not isinstance(category, str) or len(category) > 64:
        raise InvalidProblem("category")
    fields = ("lhs", "rhs") if kind == "eq" else ("expr",)
    trees = [parse(problem.get(field)) for field in fields]
    if any(free_names(tree) - variables.keys() for tree in trees):
        raise InvalidProblem("undeclared_variable")
    return trees


def engine_order(problem, trees):
    calls = {n.func.id for t in trees for n in ast.walk(t) if isinstance(n, ast.Call)}
    names = {n.id for t in trees for n in ast.walk(t) if isinstance(n, ast.Name)}
    # A caller-supplied category can restrict routing, never bypass protection.
    branch = "residue" in calls
    # Real definite integrals (including log(sin(x))) keep the measured
    # Maxima-first route. Complex declarations/operations override it below.
    branch |= "integrate" not in calls and bool(calls & {"log", "sqrt", "asin", "acos", "atan"})
    branch |= "integrate" not in calls and any(
        isinstance(n, ast.BinOp) and isinstance(n.op, ast.Pow)
        and not (isinstance(n.right, ast.Constant) and type(n.right.value) is int)
        for tree in trees for n in ast.walk(tree)
    )
    if (branch or "I" in names or "complex" in problem["vars"].values()
            or problem.get("category", problem.get("cat")) in ("complex", "branch", "ineq")
            or problem["kind"] == "rel"
            # Only SymPy is asked about the ends of a closed range, and about infinite values.
            or any(closed_ends(domain) for domain in problem["vars"].values())
            or infinite_claim(problem, trees)):
        return ("sympy",)
    if "integrate" in calls:
        return ("maxima", "sympy")
    return ("sympy", "maxima")
