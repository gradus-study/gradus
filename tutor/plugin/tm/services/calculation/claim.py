"""One claim, ``lhs op rhs`` over declared ranges, turned into the neutral problem of verify().

The planner model writes a claim the way it is written in mathematics. Spellings with a
single possible reading are normalised here; anything that could be read two ways is refused
with the field to change, so that no verdict is ever given on a guessed claim.
"""

import ast
import html
import json
import re
import unicodedata

from .syntax import CONSTANTS, FUNCTIONS, InvalidProblem, free_names, identifier, parse, validate

OPERATORS = ("=", ">", ">=", "<", "<=")
#: Fixed codes of this module; with ``syntax.REASON_CODES`` they are all a log may contain.
CLAIM_CODES = frozenset({
    "unknown_field", "missing_lhs", "missing_op", "missing_rhs", "operator",
    "field_type", "field_conflict", "several_relations", "name_clash",
})
_LEGACY = {"expr", "kind", "category", "cat"}
_FIELDS = {"lhs", "op", "rhs", "vars"} | _LEGACY
_OP_SPELLINGS = {"==": "=", "≥": ">=", "⩾": ">=", "≤": "<=", "⩽": "<="}
_COMPARE = {ast.Eq: "=", ast.Gt: ">", ast.GtE: ">=", ast.Lt: "<", ast.LtE: "<="}
_CHARACTERS = {"^": "**", "−": "-", "·": "*", "×": "*", "π": " pi ", "∞": " oo ",
               "≥": ">=", "⩾": ">=", "≤": "<=", "⩽": "<="}
_CALLS = {"ln": "log", "arcsin": "asin", "arccos": "acos", "arctan": "atan", "Abs": "abs"}
_CALL_RE = re.compile(r"\b(" + "|".join(_CALLS) + r")(?=\s*\()")
_SINGLE_EQUALS = re.compile(r"(?<![<>=!])=(?!=)")
_NAME = re.compile(r"\b([^\W\d]\w*)(\s*\()?")
_QUOTED = re.compile(r"""(["'])([^"']*)\1""")
_INFINITE_ENDS = {"∞": "oo", "+oo": "oo", "+∞": "oo", "-∞": "-oo", "−∞": "-oo", "−oo": "-oo"}
_ADVICE = {
    "problem_type": "Send one JSON object with lhs, op, rhs and vars.",
    "variables": "vars must be an object giving a range for each variable, at most 12; use {} when there are none.",
    "variable_name": "A variable name in vars must start with a letter and must not be a constant "
                     f"({', '.join(sorted(CONSTANTS))}). Rename that variable.",
    "domain": 'A range in vars must be "real", "positive", "complex", "intpos", or ["interval", a, b] '
              'with numbers a<b, where a may be "-oo" and b "oo". Both ends are left out unless a fourth '
              'item says otherwise: "(]", "[)" or "[]".',
    "expression_size": "An expression must be a non-empty string of at most 4096 characters.",
    "syntax": "This is not a Python expression. Write * for every product and ** for powers.",
    "function": "Only these functions are supported, each with its own number of arguments: "
                + ", ".join(sorted(FUNCTIONS)) + ".",
    "bound_variable": "The second argument of limit, integrate, summ, diff, taylor and residue "
                      "must be a plain variable.",
    "limit_direction": 'The fourth argument of limit must be "+" or "-".',
    "matrix_shape": "mat takes rows of equal length, mat([[...],[...]]), at most 10 by 10.",
    "ast_node": "Use only arithmetic, function calls and mat([[...]]) inside an expression.",
    "identifier": "A name must be letters and digits starting with a letter.",
    "numeric_literal": "Use finite numbers no larger than 1e100.",
    "node_limit": "The expression is too long; check a smaller part.",
    "depth_limit": "The expression is nested too deeply; check a smaller part.",
}


class InvalidClaim(InvalidProblem):
    """``code`` is for logs; ``advice`` is for the model only, as it may quote its names."""

    def __init__(self, code, advice=""):
        super().__init__(code)
        self.code = code
        self.advice = advice or _ADVICE.get(code, "")


def _advise(field, exc):
    advice = _ADVICE.get(str(exc), "")
    return InvalidClaim(str(exc), f"{field}: {advice}" if advice else f"Change {field}.")


def _unquoted(text):
    """The text without quotation marks around the whole of it, as in op: "\\"<\\""."""
    text = html.unescape(text).strip()  # some models send "<" as "&lt;"
    match = _QUOTED.fullmatch(text)
    return match.group(2).strip() if match else text


def _range(value):
    """A range sent as text: ``'"real"'`` or ``'["interval", 0, 1]'``."""
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    if isinstance(value, list):
        return [_INFINITE_ENDS.get(item, item) if isinstance(item, str) else item for item in value]
    return _unquoted(value) if isinstance(value, str) else value


def _spelling(text):
    text = _unquoted(text)
    for character, plain in _CHARACTERS.items():
        text = text.replace(character, plain)
    return _CALL_RE.sub(lambda match: _CALLS[match.group(1)], text).strip()


def _plain_name(name, taken):
    """An identifier the engines accept for a name they do not: zeta, lambda, x_1, σ."""
    letters = "".join(c if c.isascii() else unicodedata.name(c, "").split(" ")[-1].lower() for c in name)
    letters = re.sub(r"[^A-Za-z0-9]", "", letters)[:24]
    base = letters if identifier(letters) and letters != "lambda" else f"{letters or 'v'}Var"
    plain, number = base, 1
    while plain in taken or not identifier(plain):
        number += 1
        plain = f"v{base}{number}"
    return plain


def _rename(texts, variables):
    """Rename what is used as a variable but reserved here. A declared variable written like a
    call, gamma(x+1), may be a product or the function, so it is refused."""
    used, called = set(variables), set()
    for text in texts.values():
        for name, call in _NAME.findall(text):
            (called if call else used).add(name)
    reserved = sorted(name for name in used - CONSTANTS
                      if name.isidentifier() and (name == "lambda" or not identifier(name)))
    clash = [name for name in reserved if name in variables and name in called]
    if clash:
        raise InvalidClaim("name_clash", f"{clash[0]} is declared in vars and also written as a call. "
                                         "Rename the variable, and write * for a product.")
    plain = {}
    for name in reserved:
        plain[name] = _plain_name(name, used | called | set(plain.values()))
    if not plain:
        return texts, variables, {}
    texts = {field: _NAME.sub(lambda m: m.group(0) if m.group(2) else plain.get(m.group(1), m.group(1)), text)
             for field, text in texts.items()}
    return texts, {plain.get(name, name): value for name, value in variables.items()}, plain


def _split(field, source):
    """The relation written inside one field as (lhs, op, rhs), or None for a plain expression."""
    try:
        root = ast.parse(_SINGLE_EQUALS.sub("==", source), mode="eval").body
    except (SyntaxError, RecursionError, ValueError, MemoryError):
        return None
    if isinstance(root, ast.BoolOp) or (isinstance(root, ast.Compare) and len(root.ops) > 1):
        raise InvalidClaim("several_relations", f"{field} holds more than one relation. Check one relation per call.")
    if not isinstance(root, ast.Compare):
        return None
    op = _COMPARE.get(type(root.ops[0]))
    if op is None:
        raise InvalidClaim("operator", "op must be one of " + " ".join(OPERATORS) + ".")
    return ast.unparse(root.left), op, ast.unparse(root.comparators[0])


def _tree(field, source):
    try:
        return parse(source)
    except InvalidProblem as exc:
        raise _advise(field, exc) from exc


def _same(first, second):
    return ast.dump(first) == ast.dump(second)


def _restates(source, lhs, op, rhs):
    """Whether a leftover ``expr`` says exactly what lhs, op and rhs already say."""
    try:
        relation = _split("expr", source)
        if relation:
            return (relation[1] == op and _same(parse(relation[0]), lhs)
                    and _same(parse(relation[2]), rhs))
        tree = parse(source)
    except InvalidProblem:
        return False
    return _same(tree, lhs) or _same(tree, ast.BinOp(lhs, ast.Sub(), rhs))


def problem_from_claim(claim):
    """Return ``(problem, rewritten)``.

    ``rewritten`` is the claim as it will be checked when the arguments were not already
    lhs/op/rhs, otherwise "". Raises InvalidClaim.
    """
    if not isinstance(claim, dict):
        raise InvalidClaim("problem_type")
    given = {key: value for key, value in claim.items() if value is not None and value != ""}
    if set(given) - _FIELDS:
        raise InvalidClaim("unknown_field", "Only lhs, op, rhs and vars are read. Put a condition on a "
                                            "variable into its range in vars and leave other fields out.")
    texts = {}
    for name in ("lhs", "op", "rhs", "expr", "kind"):
        if name in given:
            if not isinstance(given[name], str):
                raise InvalidClaim("field_type", f"{name} must be a string.")
            texts[name] = _unquoted(given[name]) if name in ("op", "kind") else _spelling(given[name])
    variables = given.get("vars", {})
    if not isinstance(variables, dict):
        raise InvalidClaim("variables")
    expressions, variables, plain = _rename(
        {name: texts[name] for name in ("lhs", "rhs", "expr") if name in texts},
        {name: _range(value) for name, value in variables.items()})
    texts.update(expressions)
    op = _OP_SPELLINGS.get(texts.get("op", ""), texts.get("op", ""))
    if op and op not in OPERATORS:
        raise InvalidClaim("operator", "op must be one of " + " ".join(OPERATORS) + ".")
    kind = texts.get("kind", "")
    field = "lhs" if "lhs" in texts else "expr"
    if field not in texts:
        raise InvalidClaim("missing_lhs", "lhs is missing: write the left side of the claim there.")
    left, right = texts[field], texts.get("rhs", "")
    relation = _split(field, left)
    if relation:
        if op or right:
            raise InvalidClaim("field_conflict", f"{field} already holds a whole relation. Write only the left side in "
                                                 "lhs, the relation in op and the right side in rhs.")
        left, op, right = relation
    if not op and kind == "eq":
        op = "="
    if not op:
        raise InvalidClaim("missing_op", "op is missing: one of " + " ".join(OPERATORS) + ".")
    if not right:
        raise InvalidClaim("missing_rhs", "rhs is missing: write the right side of the claim there, "
                                          "0 to compare with zero.")
    if kind == "eq" and op != "=":
        raise InvalidClaim("field_conflict", "kind and op disagree. Leave kind out; op alone says what is claimed.")
    lhs_tree, rhs_tree = _tree("lhs", left), _tree("rhs", right)
    if field == "lhs" and "expr" in texts and not _restates(texts["expr"], lhs_tree, op, rhs_tree):
        raise InvalidClaim("field_conflict", "Leave expr out: lhs, op and rhs already state the claim, "
                                             "and expr says something else.")
    if op == "=":
        problem = {"kind": "eq", "lhs": left, "rhs": right, "vars": variables}
    else:
        zero = isinstance(rhs_tree, ast.Constant) and rhs_tree.value == 0
        expression = ast.unparse(lhs_tree if zero else ast.BinOp(lhs_tree, ast.Sub(), rhs_tree))
        problem = {"kind": "rel", "expr": expression, "op": op, "vars": variables}
    try:
        validate(problem)
    except InvalidProblem as exc:
        if str(exc) == "undeclared_variable":
            written = {new: old for old, new in plain.items()}
            names = sorted(written.get(name, name) for name in
                           (free_names(lhs_tree) | free_names(rhs_tree)) - variables.keys())
            raise InvalidClaim("undeclared_variable", f"Give {', '.join(names)} a range in vars. "
                                                      f"The constants are {', '.join(sorted(CONSTANTS))}.") from exc
        raise InvalidClaim(str(exc)) from exc
    return problem, "" if field == "lhs" and not relation else f"{left} {op} {right}"
