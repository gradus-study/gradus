"""Semi-semantic grading of math fill-in-the-blank answers.

The deterministic path may only decide *correct*. *Incorrect* is decided only when both sides are unsigned
pure rational literals (integer, fraction, finite decimal) and unequal. Everything else is deferred to the LLM
judge together with a fallback reason code.

Pipeline for each text (student answer and every stored answer):

1. Whitelist normalisation (superscripts, NFKC, math symbols, LaTeX subset). Unknown characters defer.
2. Path A: a hand-written recursive-descent parser that builds an AST (no eval).
3. Path B: sympy ``parse_expr`` over a token-whitelisted string with restricted ``global_dict``/``local_dict``.
4. Both paths must agree; the difference to a stored answer must reduce to zero (``cancel``/``expand``/
   ``radsimp``/``Expr.equals``).

Steps 3-4 run in a resident worker process pool with a hard wall-clock budget per task (``TIMEOUT_S``); a
worker that times out or crashes is killed with SIGKILL and replaced, so a pathological expression cannot keep
burning CPU. Time spent waiting for a free worker is bounded separately (``QUEUE_WAIT_S``, reason ``busy``) and does
not count against the computation budget.

Only the standard library is imported at module level; sympy is imported inside functions so that a missing
sympy degrades to the ``sympy_unavailable`` fallback instead of an import error.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import atexit
import collections
from dataclasses import dataclass
from fractions import Fraction
import json
import logging
import math
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
import unicodedata

logger = logging.getLogger(__name__)

TIMEOUT_S = 2.0
# Worker pool. Both are read at call time (tests and operators may change them).
POOL_SIZE = max(1, min(4, os.cpu_count() or 1))
QUEUE_WAIT_S = 5.0
# Reason codes, among them ``jev_vetoed`` (JEV vetoed the deterministic path) and ``busy``.
FALLBACK_REASONS = frozenset(
    {
        "not_fill_blank", "text_answer", "normalize_unsupported", "parse_error", "path_disagree", "timeout",
        "equals_none", "numeric_only", "domain_dependent", "multi_letter", "log_no_base", "constant_conflict",
        "ambiguous_juxtaposition", "relation_or_set", "units_or_notation", "not_equal_nonliteral",
        "sympy_unavailable", "form_required", "jev_vetoed", "busy",
    }
)  # fmt: skip
MAX_INPUT_CHARS = 200
MAX_EXPONENT = 100
MAX_INTEGER = 10**12
MAX_DEPTH = 100

FUNCS = ("sqrt", "sin", "cos", "tan", "exp", "log", "ln")


@dataclass(frozen=True)
class Decision:
    verdict: str | None  # "correct" | "incorrect" | None (defer to the LLM judge)
    reason: str | None  # fallback reason code when verdict is None
    feedback: str = ""


class _Defer(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _defer(reason: str) -> None:
    raise _Defer(reason)


# --------------------------------------------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------------------------------------------

_SUPERSCRIPTS = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9", "⁺": "+", "⁻": "-",
}  # fmt: skip
_SUPERSCRIPT_RUN = re.compile("[" + "".join(_SUPERSCRIPTS) + "]+")
_MATH_SYMBOLS = {
    "‐": "-", "‑": "-", "−": "-", "–": "-", "—": "-", "‒": "-", "﹣": "-",
    "×": "*", "·": "*", "⋅": "*", "∙": "*", "•": "*", "∗": "*",
    "÷": "/", "⁄": "/", "∕": "/",
}  # fmt: skip
_LATEX_SYMBOLS = {
    "cdot": "*", "times": "*", "div": "/",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "in": "∈", "cup": "∪", "cap": "∩", "infty": "∞", "pi": " pi ",
}  # fmt: skip
_RELATION_CHARS = set("=<>≤≥≠≈∈∉∪∩⊂⊆∅∞{}[]")
_UNIT_CHARS = set("%°℃‰′″")
_ALLOWED_CHARS = re.compile(r"[0-9A-Za-z+\-*/^(),.\s]*")
_CJK = re.compile("[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]")
_SIGN_RUN = re.compile(r"[+\-]\s*[+\-]")
_FOLDED_CHARS = re.compile("[\u2080-\u208e\u2460-\u24ff\u2160-\u217f]")
_MIDDLE_DOT_DECIMAL = re.compile(r"\d\s*[·⋅∙]\s*\d")
_NOTATION_PATTERNS = (
    re.compile(r"[+\-]\s*[Cc]\s*$"),  # integration constant
    re.compile(r"(?<![A-Za-z0-9])d[xyzt](?![A-Za-z0-9(])"),  # differential
    re.compile(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?!\d)"),  # thousands separator
    re.compile(r"\d(?:\.\d+)?\s*\*\s*10\s*\^"),  # scientific notation a*10^n
    re.compile(r"\d[eE][+-]?\d"),  # scientific notation 1e3
    re.compile(r"\d\s+[A-Za-z]{2,}(?![A-Za-z0-9])"),  # number followed by a unit word
)


def _balanced_arg(text: str, i: int) -> tuple[str, int]:
    while i < len(text) and text[i] == " ":
        i += 1
    if i >= len(text):
        _defer("normalize_unsupported")
    if text[i] == "{":
        depth = 0
        for j in range(i, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    return text[i + 1 : j], j + 1
        _defer("parse_error")
    if text[i].isalnum() and text[i].isascii():
        return text[i], i + 1
    _defer("normalize_unsupported")
    raise AssertionError  # unreachable


def _latex(text: str, depth: int = 0) -> str:
    """Convert the supported LaTeX subset. Unsupported commands defer."""
    if depth > 20:
        _defer("normalize_unsupported")
    out: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            m = re.match(r"\\([A-Za-z]+|.)", text[i:], re.S)
            if not m:
                _defer("normalize_unsupported")
            cmd = m.group(1)
            i += m.end()
            if cmd in ("left", "right"):
                continue
            if cmd in (",", ";", "!", " ", ":", "quad", "qquad"):
                out.append(" ")
            elif cmd in ("frac", "dfrac", "tfrac"):
                previous = "".join(out).rstrip()
                if previous[-1:].isdigit():  # 2\frac12: mixed number or product
                    _defer("ambiguous_juxtaposition")
                a, i = _balanced_arg(text, i)
                b, i = _balanced_arg(text, i)
                out.append(f"(({_latex(a, depth + 1)})/({_latex(b, depth + 1)}))")
            elif cmd == "sqrt":
                if text[i : i + 1] == "[":
                    _defer("normalize_unsupported")
                braced = text[i : i + 1] == "{" or text[i : i + 2] == " {"
                a, i = _balanced_arg(text, i)
                if not braced and text[i:].lstrip()[:1].isalnum():  # \sqrt2x
                    _defer("ambiguous_juxtaposition")
                out.append(f"sqrt({_latex(a, depth + 1)})")
            elif cmd in FUNCS:
                out.append(cmd)
            elif cmd in _LATEX_SYMBOLS:
                out.append(_LATEX_SYMBOLS[cmd])
            else:
                _defer("normalize_unsupported")
        elif c == "^" and text[i + 1 : i + 2] == "{":
            arg, i = _balanced_arg(text, i + 1)
            out.append(f"^({_latex(arg, depth + 1)})")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _vulgar_fractions(text: str) -> str:
    out: list[str] = []
    for index, ch in enumerate(text):
        decomposition = unicodedata.decomposition(ch)
        if decomposition.startswith("<fraction>"):
            digits = "".join(chr(int(code, 16)) for code in decomposition.split()[1:])
            if text[:index].rstrip()[-1:].isdigit():
                _defer("ambiguous_juxtaposition")  # mixed number such as 1½ or 5 ½
            out.append(f"({digits})")
        else:
            out.append(ch)
    return "".join(out)


def _sqrt_sub(match: re.Match) -> str:
    token = match.group(1)
    if token != "(" and match.string[match.end() :].lstrip()[:1].isalnum():  # √2x
        _defer("ambiguous_juxtaposition")
    return "sqrt(" if token == "(" else f"sqrt({token})"


def _normalize(raw: str) -> str:
    """Whitelist normalisation (spec 9.2). Returns the normalised text or raises _Defer."""
    text = str(raw if raw is not None else "")
    if len(text) > MAX_INPUT_CHARS:
        _defer("normalize_unsupported")
    text = text.strip()
    if not text:
        _defer("parse_error")
    text = text.strip("$").strip()
    if re.search(r"[±∓]|\\(?:pm|mp)(?![A-Za-z])", text):  # plus-minus: two answers in one
        _defer("ambiguous_juxtaposition")
    # Superscripts first: NFKC would turn them into plain digits and lose the exponent.
    text = _SUPERSCRIPT_RUN.sub(
        lambda m: "^(" + "".join(_SUPERSCRIPTS[ch] for ch in m.group(0)) + ")", text
    )
    if _FOLDED_CHARS.search(text):  # subscripts, circled numbers, roman numerals: NFKC would fold them
        _defer("normalize_unsupported")
    text = _vulgar_fractions(text)
    text = unicodedata.normalize("NFKC", text)
    if _MIDDLE_DOT_DECIMAL.search(text):  # 1·5 may be a British decimal point
        _defer("ambiguous_juxtaposition")
    for src, dst in _MATH_SYMBOLS.items():
        text = text.replace(src, dst)
    if _SIGN_RUN.search(text):  # +-2, -+2, --2: a typed plus-minus or a double sign
        _defer("ambiguous_juxtaposition")
    text = re.sub(r"√\s*(\(|\d+(?:\.\d+)?|[A-Za-z](?![A-Za-z]))", _sqrt_sub, text)
    text = _latex(text).replace("π", " pi ")
    if len(text) > MAX_INPUT_CHARS:
        _defer("normalize_unsupported")
    chars = set(text)
    if chars & _RELATION_CHARS:
        _defer("relation_or_set")
    if chars & _UNIT_CHARS:
        _defer("units_or_notation")
    if _CJK.search(text) or not _ALLOWED_CHARS.fullmatch(text):
        _defer("normalize_unsupported")
    text = " ".join(text.split())
    for pattern in _NOTATION_PATTERNS:
        if pattern.search(text):
            _defer("units_or_notation")
    return text


# --------------------------------------------------------------------------------------------------
# Path A: recursive-descent parser building an AST (no eval)
# --------------------------------------------------------------------------------------------------

_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?|\.\d+)|([A-Za-z]+)|(.))")


def _tokenize(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        if not text[pos:].strip():
            break
        m = _TOKEN.match(text, pos)
        if not m:
            break
        pos = m.end()
        if m.group(1) is not None:
            number = m.group(1)
            if number.startswith("."):
                _defer("parse_error")
            if int(number.split(".")[0]) > MAX_INTEGER:
                _defer("normalize_unsupported")
            tokens.append(("num", number))
        elif m.group(2) is not None:
            tokens.append(("word", m.group(2)))
        else:
            tokens.append(("op", m.group(3)))
    return tokens


def _approx(node):
    """Float estimate of a purely numeric subtree for the exponent budget; None if not numeric."""
    kind = node[0]
    try:
        if kind == "num":
            return float(node[1])
        if kind == "neg":
            v = _approx(node[1])
            return None if v is None else -v
        if kind in ("add", "mul", "div", "pow"):
            a, b = _approx(node[1]), _approx(node[2])
            if a is None or b is None:
                return None
            if kind == "add":
                return a + b
            if kind == "mul":
                return a * b
            if kind == "div":
                return a / b
            try:
                r = a**b
            except OverflowError:
                return math.inf
            return None if isinstance(r, complex) else r
        if kind == "func":
            args = [_approx(a) for a in node[2]]
            if any(a is None for a in args):
                return None
            name = node[1]
            if name == "sqrt":
                return math.sqrt(args[0])
            if name in ("ln", "log"):
                return math.log(args[0]) if len(args) == 1 else math.log(args[0], args[1])
            return getattr(math, name)(args[0])
    except (OverflowError, ValueError, ZeroDivisionError):
        return math.inf
    return None


def _pow_mass(node) -> float:
    """Product of numeric exponents along nested powers: bounds expansion cost such as ((x+1)^100)^100."""
    kind = node[0]
    if kind in ("num", "sym"):
        return 1
    if kind == "pow":
        value = _approx(node[2])
        factor = 1 if value is None else max(1, abs(value))
        return _pow_mass(node[1]) * factor
    if kind == "neg":
        return _pow_mass(node[1])
    if kind == "func":
        return max((_pow_mass(a) for a in node[2]), default=1)
    return max(_pow_mass(node[1]), _pow_mass(node[2]))


class _Parser:
    def __init__(self, text: str):
        self.tokens = _tokenize(text)
        self.pos = 0
        self.depth = 0
        self.flags: set[str] = set()

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else (None, None)

    def take(self):
        token = self.peek()
        self.pos += 1
        return token

    def is_op(self, *ops) -> bool:
        kind, value = self.peek()
        return kind == "op" and value in ops

    def starts_factor(self) -> bool:
        kind, value = self.peek()
        return kind in ("num", "word") or (kind == "op" and value == "(")

    def parse(self):
        if not self.tokens:
            _defer("parse_error")
        node = self.expr()
        if self.pos < len(self.tokens):
            _defer("relation_or_set" if self.is_op(",") else "parse_error")
        return node

    def expr(self):
        node = self.term()
        while self.is_op("+", "-"):
            op = self.take()[1]
            rhs = self.term()
            node = ("add", node, rhs if op == "+" else ("neg", rhs))
        return node

    def term(self):
        node = self.unary()
        while True:
            if self.is_op("*"):
                self.take()
                node = ("mul", node, self.unary())
            elif self.is_op("/"):
                self.take()
                node = ("div", node, self.unary())
                if self.starts_factor():  # 1/2x, x/2y: the reading depends on convention
                    _defer("ambiguous_juxtaposition")
            elif self.starts_factor():
                prev_kind, prev_value = self.tokens[self.pos - 1]
                kind, value = self.peek()
                if (
                    (prev_kind == "num" and kind == "num")
                    or (prev_value == ")" and kind == "num")
                    or (prev_kind == "word" and kind == "num")
                ):
                    _defer("ambiguous_juxtaposition")
                if prev_kind == "word" and value == "(":  # f(x+1): function notation or product
                    _defer("ambiguous_juxtaposition")
                if prev_kind == "word" and kind == "word":
                    _defer("multi_letter" if len(value) == 1 else "ambiguous_juxtaposition")
                node = ("mul", node, self.unary())
            else:
                return node

    def unary(self):
        if self.is_op("+", "-"):
            op = self.take()[1]
            operand = self.unary()
            return ("neg", operand) if op == "-" else operand
        return self.power()

    def power(self):
        base = self.atom()
        if self.is_op("^"):
            self.take()
            exponent = self.exponent()
            value = _approx(exponent)
            if value is not None and not abs(value) <= MAX_EXPONENT:
                _defer("normalize_unsupported")
            if exponent[:2] == ("num", 0) or base[:2] == ("num", 0):
                _defer("domain_dependent")  # x^0, 0^x: the value depends on the domain convention
            if exponent[0] == "num" or (exponent[0] == "neg" and exponent[1][0] == "num"):
                if self.starts_factor():  # 2^3x, x^2y
                    _defer("ambiguous_juxtaposition")
                if exponent[:2] == ("num", 1) and self.is_op("/"):  # x^1/2 may mean x^(1/2)
                    _defer("ambiguous_juxtaposition")
            node = ("pow", base, exponent)
            if _pow_mass(node) > MAX_EXPONENT:
                _defer("normalize_unsupported")
            return node
        return base

    def exponent(self):
        if self.is_op("+", "-"):
            op = self.take()[1]
            operand = self.exponent()
            return ("neg", operand) if op == "-" else operand
        return self.power()

    def atom(self):
        kind, value = self.take()
        if kind == "num":
            return ("num", Fraction(value), "." in value)
        if kind == "op" and value == "(":
            self.depth += 1
            if self.depth > MAX_DEPTH:
                _defer("normalize_unsupported")
            node = self.expr()
            if self.is_op(","):
                _defer("relation_or_set")
            if not self.is_op(")"):
                _defer("parse_error")
            self.take()
            self.depth -= 1
            return node
        if kind == "word":
            return self.word(value)
        _defer("parse_error")
        raise AssertionError  # unreachable

    def word(self, word: str):
        if word in FUNCS:
            if not self.is_op("("):
                _defer("log_no_base" if word == "log" else "ambiguous_juxtaposition")
            self.take()
            args = [self.expr()]
            while self.is_op(","):
                self.take()
                args.append(self.expr())
            if not self.is_op(")"):
                _defer("parse_error")
            self.take()
            if len(args) > 2 or (len(args) == 2 and word != "log"):
                _defer("parse_error")
            if len(args) == 2:  # log(a,b): the argument order is a convention
                _defer("log_no_base")
            if word == "log" and len(args) == 1:
                self.flags.add("bare_log")
            return ("func", word, args)
        if word.lower() in ("pi", "e", "i"):
            _defer("constant_conflict")
        if len(word) == 1:
            return ("sym", word)
        if any(word.startswith(name) for name in FUNCS):
            _defer("ambiguous_juxtaposition")
        _defer("multi_letter")
        raise AssertionError  # unreachable


def _prepare(raw: str):
    """Normalise and parse by path A. Returns (normalised text, ast, flags) or raises _Defer."""
    text = _normalize(raw)
    parser = _Parser(text)
    try:
        node = parser.parse()
    except RecursionError:
        _defer("normalize_unsupported")
    return text, node, frozenset(parser.flags)


def _literal(node):
    """(value, has_decimal) of an unsigned pure rational literal (integer, decimal, fraction), else None."""
    if node[0] == "num":
        return node[1], node[2]
    if node[0] == "div" and node[1][0] == "num" and node[2][0] == "num" and node[2][1] != 0:
        return node[1][1] / node[2][1], node[1][2] or node[2][2]
    return None


def looks_textual(raw: str) -> bool:
    """True for stored answers that are words, not math (CJK text, or a long ASCII letter run)."""
    text = str(raw or "")
    if _CJK.search(text):
        return True
    stripped = re.sub(r"\\[A-Za-z]+", " ", text)
    stripped = re.sub("|".join(FUNCS), " ", stripped)
    return bool(re.search(r"[A-Za-z]{3,}", stripped))


# --------------------------------------------------------------------------------------------------
# Path B: sympy parse_expr behind a token whitelist
# --------------------------------------------------------------------------------------------------

_B_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z]+)|([-+*/^(),]))")


def _path_b_parse(text):
    """Parse a normalised string with sympy ``parse_expr``. Raises ValueError on anything off-whitelist."""
    import sympy as sp
    from sympy.parsing.sympy_parser import auto_number, convert_xor, parse_expr

    pieces: list[tuple[str, str]] = []
    pos = 0
    text = str(text)
    while pos < len(text):
        if not text[pos:].strip():
            break
        m = _B_TOKEN.match(text, pos)
        if not m:
            raise ValueError("token outside whitelist")
        pos = m.end()
        if m.group(1) is not None:
            number = m.group(1)
            if "." in number:
                whole, frac = number.split(".")
                number = f"Rational({int(whole + frac)},{10 ** len(frac)})"
            pieces.append(("num", number))
        elif m.group(2) is not None:
            word = m.group(2)
            if word in FUNCS:
                pieces.append(("func", "log" if word == "ln" else word))
            elif len(word) == 1 and word not in "eEiI":
                pieces.append(("letter", word))
            else:
                raise ValueError("word outside whitelist")
        else:
            pieces.append(("op", m.group(3)))
    out: list[str] = []
    for index, (kind, value) in enumerate(pieces):
        if index:
            pk, pv = pieces[index - 1]
            ends_operand = pk in ("num", "letter") or (pk == "op" and pv == ")")
            starts_operand = kind in ("letter", "func") or (kind == "op" and value == "(")
            if ends_operand and starts_operand:
                out.append("*")
        out.append(value)
    source = "".join(out).replace("^", "**")
    global_dict = {
        "__builtins__": {},
        "Rational": sp.Rational,
        "Integer": sp.Integer,
        "sqrt": sp.sqrt,
        "sin": sp.sin,
        "cos": sp.cos,
        "tan": sp.tan,
        "exp": sp.exp,
        "log": sp.log,
    }
    local_dict = {
        letter: sp.Symbol(letter) for letter in "abcdfghjklmnopqrstuvwxyzABCDFGHJKLMNOPQRSTUVWXYZ"
    }
    return parse_expr(
        source,
        local_dict=local_dict,
        global_dict=global_dict,
        transformations=(auto_number, convert_xor),
        evaluate=True,
    )


# --------------------------------------------------------------------------------------------------
# Equivalence computation (runs in the bounded child)
# --------------------------------------------------------------------------------------------------


def _build(node, sp):
    kind = node[0]
    if kind == "num":
        return sp.Rational(node[1].numerator, node[1].denominator)
    if kind == "sym":
        return sp.Symbol(node[1])
    if kind == "neg":
        return -_build(node[1], sp)
    if kind == "add":
        return _build(node[1], sp) + _build(node[2], sp)
    if kind == "mul":
        return _build(node[1], sp) * _build(node[2], sp)
    if kind == "div":
        return _build(node[1], sp) / _build(node[2], sp)
    if kind == "pow":
        return _build(node[1], sp) ** _build(node[2], sp)
    if kind == "func":
        name = node[1]
        args = [_build(a, sp) for a in node[2]]
        if name == "sqrt":
            return sp.sqrt(args[0])
        if name in ("log", "ln"):
            return sp.log(*args)
        return getattr(sp, name)(args[0])
    raise ValueError(kind)


def _is_zero(d, sp) -> str:
    """'zero' | 'nonzero' | 'none' (undecided). Uses cancel/expand/radsimp, then Expr.equals."""
    if d == 0:
        return "zero"
    for simplify in (sp.cancel, sp.expand, sp.radsimp):
        if simplify(d) == 0:
            return "zero"
    result = d.equals(sp.Integer(0))
    if result is True:
        return "zero"
    return "none" if result is None else "nonzero"


def _zero_if_positive(d, sp) -> bool:
    """True if the difference vanishes once every symbol is assumed positive (domain-dependent equality)."""
    symbols = d.free_symbols
    if not symbols:
        return False
    d_pos = d.xreplace({s: sp.Symbol(s.name, positive=True) for s in symbols})
    for candidate in (d_pos, sp.expand_log(sp.expand(d_pos), force=True)):
        if candidate == 0 or sp.cancel(candidate) == 0 or sp.expand(candidate) == 0:
            return True
    return False


def _finite(expr, sp) -> bool:
    return not expr.has(sp.zoo, sp.nan, sp.oo, -sp.oo)


def _conditions(node, sp, out: set) -> None:
    """Collect definedness conditions of an AST: denominators, even-root radicands and log arguments.

    Evaluation by sympy erases them (x/x -> 1, sqrt(x)**2 -> x), so two sides that are equal as expressions
    but carry different conditions are domain-dependent equalities.
    """
    kind = node[0]
    if kind in ("num", "sym"):
        return
    if kind == "func":
        arg = node[2][0]
        if node[1] == "sqrt":
            out.add(("sqrt", _build(arg, sp)))
        elif node[1] in ("log", "ln"):
            out.add(("log", _build(arg, sp)))
        for sub in node[2]:
            _conditions(sub, sp, out)
        return
    if kind == "neg":
        _conditions(node[1], sp, out)
        return
    if kind == "div":
        out.add(("den", _build(node[2], sp)))
    if kind == "pow":
        value = _approx(node[2])
        if node[2][0] == "neg" or (value is not None and value < 0):
            out.add(("den", _build(node[1], sp)))
        if value is not None and value != int(value):
            out.add(("sqrt", _build(node[1], sp)))
    _conditions(node[1], sp, out)
    _conditions(node[2], sp, out)


def _condition_set(ast, sp):
    """Canonical set of (kind, irreducible factor). Raises _Defer for roots of negative constants."""
    raw: set = set()
    _conditions(ast, sp, raw)
    result = set()
    for kind, expr in raw:
        if not expr.free_symbols:
            if kind == "sqrt" and expr.is_negative:
                raise _Defer("domain_dependent")
            if kind == "log" and expr.is_nonpositive:
                raise _Defer("domain_dependent")
            continue
        try:
            _, factors = sp.factor_list(expr)
            keys = [sp.srepr(base) for base, _ in factors]
        except Exception:
            keys = [sp.srepr(expr)]
        result.update((kind, key) for key in keys)
    return result


def _compute(standards, answer):
    """Returns ('correct', None) or ('defer', reason). Each item is (text, ast, flags)."""
    import sympy as sp

    try:
        text, ast, flags = answer
        a_ans = _build(ast, sp)
        b_ans = _path_b_parse(text)
        if not _finite(a_ans, sp):
            return "defer", "parse_error"
        if not (a_ans == b_ans or _is_zero(a_ans - b_ans, sp) == "zero"):
            return "defer", "path_disagree"
        ans_conditions = _condition_set(ast, sp)
        reasons: list[str] = []
        for std_text, std_ast, std_flags in standards:
            a_std = _build(std_ast, sp)
            b_std = _path_b_parse(std_text)
            if not _finite(a_std, sp):
                reasons.append("parse_error")
                continue
            if not (a_std == b_std or _is_zero(a_std - b_std, sp) == "zero"):
                return "defer", "path_disagree"
            d = a_ans - a_std
            state = _is_zero(d, sp)
            bare_log = "bare_log" in flags or "bare_log" in std_flags
            if state == "zero":
                if bare_log:
                    reasons.append("log_no_base")
                elif _condition_set(std_ast, sp) != ans_conditions:
                    reasons.append("domain_dependent")
                else:
                    return "correct", None
                continue
            if _zero_if_positive(d, sp):
                reasons.append("domain_dependent")
            elif state == "none":
                reasons.append("equals_none")
            elif bare_log:
                reasons.append("log_no_base")
            else:
                reasons.append("not_equal_nonliteral")
        for reason in reasons:
            if reason != "not_equal_nonliteral":
                return "defer", reason
        return "defer", "not_equal_nonliteral"
    except _Defer as exc:
        return "defer", exc.reason
    except RecursionError:
        return "defer", "normalize_unsupported"
    except (ValueError, TypeError, ArithmeticError, SyntaxError, AttributeError):
        return "defer", "parse_error"
    except Exception as exc:  # sympy raises assorted errors for malformed input
        if type(exc).__module__.startswith("sympy"):
            return "defer", "parse_error"
        raise


# --------------------------------------------------------------------------------------------------
# Bounded child process
# --------------------------------------------------------------------------------------------------

_FORK_LOCK = threading.Lock()  # legacy fork path: keeps one call's pipe ends out of another call's forked child
_SLOTS = threading.BoundedSemaphore(max(1, min(4, os.cpu_count() or 1)))
MEMORY_LIMIT_BYTES = 512 * 1024 * 1024
_WORKER_READY_TIMEOUT_S = 20.0  # interpreter + sympy start-up; never counted against the computation budget
_WORKER_MAX_TASKS = 500  # a worker is recycled after this many tasks
_WORKER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fill_blank_worker.py")
_WORKER_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "HOME", "VIRTUAL_ENV", "TMPDIR")


class _Worker:
    """One resident child process computing equivalence tasks (JSON lines over stdin/stdout)."""

    def __init__(self) -> None:
        env = {key: os.environ[key] for key in _WORKER_ENV_KEYS if key in os.environ}
        # No os.fork here: Popen execs a fresh interpreter, so a multi-threaded parent raises no fork warning.
        self.proc = subprocess.Popen(
            [sys.executable, "-I", _WORKER_SCRIPT, os.path.abspath(__file__), str(MEMORY_LIMIT_BYTES)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            bufsize=0,
            close_fds=True,
        )
        self.ready = False
        self.tasks = 0
        self._fd = self.proc.stdout.fileno()
        self._in_fd = self.proc.stdin.fileno()
        os.set_blocking(self._in_fd, False)  # a stuck worker must not block the request thread (write deadline)
        self._buffer = b""

    def alive(self) -> bool:
        return self.proc.poll() is None

    def _read_line(self, deadline: float) -> bytes | None:
        poller = select.poll()
        poller.register(self._fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if not poller.poll(max(1, int(remaining * 1000))):
                continue
            chunk = os.read(self._fd, 65536)
            if not chunk:
                return None
            self._buffer += chunk
        line, _, self._buffer = self._buffer.partition(b"\n")
        return line

    def wait_ready(self, deadline: float) -> bool:
        if self.ready:
            return True
        try:
            self.ready = self._read_line(deadline) == b"ready"
        except OSError:
            self.ready = False
        return self.ready

    def run(self, task: dict, budget: float):
        """Send one task; returns ``(status, result)``: ``ok``, ``timeout``, ``dead`` (died mid-task) or ``stale``."""
        deadline = time.monotonic() + budget
        data = json.dumps(task).encode() + b"\n"
        written = 0
        poller = select.poll()
        poller.register(self._in_fd, select.POLLOUT | select.POLLERR)
        try:
            while written < len(data):
                try:
                    written += os.write(self._in_fd, data[written:])
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return "timeout", None  # the worker is not reading: the caller kills it
                    poller.poll(max(1, int(remaining * 1000)))
        except OSError:
            return ("stale" if written == 0 else "dead"), None
        self.tasks += 1
        try:
            line = self._read_line(deadline)
        except OSError:
            return "dead", None
        if line is None:
            return ("timeout" if self.alive() else "dead"), None
        try:
            return "ok", json.loads(line)
        except ValueError:
            return "dead", None

    def kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass


_POOL = threading.Condition()
_idle: list[_Worker] = []
_all_workers: set = set()
_waiters: collections.deque = collections.deque()
_in_use = 0
_shutdown_registered = False
_slot_state = threading.local()


def _reset_after_fork() -> None:  # a forked child must not touch the parent's workers or locks
    global _POOL, _idle, _all_workers, _waiters, _in_use, _slot_state
    _POOL = threading.Condition()
    _idle, _all_workers, _waiters, _in_use = [], set(), collections.deque(), 0
    _slot_state = threading.local()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _shutdown_pool() -> None:
    with _POOL:
        workers = list(_all_workers)
        _all_workers.clear()
        _idle.clear()
    for worker in workers:
        worker.kill()


def _pool_size() -> int:
    try:
        return max(1, int(POOL_SIZE))
    except (TypeError, ValueError):
        return 1


def _acquire_slot() -> bool:
    """Wait (FIFO, at most ``QUEUE_WAIT_S``) for one of ``POOL_SIZE`` computation slots."""
    global _in_use
    deadline = time.monotonic() + max(0.0, float(QUEUE_WAIT_S))
    ticket = object()
    with _POOL:
        _waiters.append(ticket)
        try:
            while not (_waiters[0] is ticket and _in_use < _pool_size()):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                _POOL.wait(remaining)
            _in_use += 1
            return True
        finally:
            _waiters.remove(ticket)
            _POOL.notify_all()


def _release_slot() -> None:
    global _in_use
    with _POOL:
        _in_use -= 1
        _POOL.notify_all()


def _take_worker() -> _Worker:
    """An idle live worker, or a new one (a slot is held, so the pool never exceeds ``POOL_SIZE``)."""
    global _shutdown_registered
    with _POOL:
        while _idle:
            worker = _idle.pop()
            if worker.alive() and worker.tasks < _WORKER_MAX_TASKS:
                return worker
            _all_workers.discard(worker)
            worker.kill()
        if not _shutdown_registered:
            atexit.register(_shutdown_pool)
            _shutdown_registered = True
    worker = _Worker()
    with _POOL:
        _all_workers.add(worker)
    return worker


def _return_worker(worker: _Worker) -> None:
    with _POOL:
        _idle.append(worker)


def _discard_worker(worker: _Worker, reason: str = "failed") -> None:
    logger.info("fill-blank worker replaced (%s)", reason)
    with _POOL:
        _all_workers.discard(worker)
        if worker in _idle:
            _idle.remove(worker)
    worker.kill()
    try:  # replace it now so the next caller does not pay the start-up
        replacement = _Worker()
    except Exception:
        return
    with _POOL:
        _all_workers.add(replacement)
        _idle.append(replacement)


def _run_pooled(task: dict):
    """Run one task on a resident worker under the caller's slot. Returns the result list, or None."""
    for _attempt in range(2):
        try:
            worker = _take_worker()
        except Exception:
            return None
        if not worker.wait_ready(time.monotonic() + _WORKER_READY_TIMEOUT_S):
            _discard_worker(worker, "not ready")
            continue
        status, result = worker.run(task, TIMEOUT_S)
        if status == "ok" and result is not None:
            _return_worker(worker)
            return result
        _discard_worker(worker, status)  # timeout (SIGKILL), crash or failed task: always replace
        if status == "timeout":
            logger.warning("fill-blank computation timed out after %.1f s", TIMEOUT_S)
        if status != "stale":  # "stale": the idle worker was already dead when the task was sent; retry once
            return None
    return None


def _child_limits() -> None:
    """Cap CPU and *additional* address space of the child (the forked image already counts)."""
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    try:
        with open("/proc/self/statm") as handle:
            current = int(handle.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        current = 0
    limit = current + MEMORY_LIMIT_BYTES
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _kill(pid: int, pidfd: int | None) -> None:
    try:
        if pidfd is not None:
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


try:  # originals of the two test seams, captured at import (see ``_hooks_patched``)
    import sympy as _sympy_for_seams

    _ORIG_EQUALS = _sympy_for_seams.Expr.equals
except Exception:
    _ORIG_EQUALS = None
_ORIG_PATH_B_PARSE = _path_b_parse
_hooks_warned = False


def _hooks_patched() -> bool:
    """True when one of the two test seams was replaced in this process (test-only).

    The seams are ``_path_b_parse`` and ``sympy.Expr.equals``, compared by identity with the originals captured at
    import. The hook tests patch them in the parent and rely on the per-call fork inheriting the patch;
    resident workers run pristine code, so a patched process uses the legacy fork path. Never true in production.
    """
    global _hooks_warned
    patched = _path_b_parse is not _ORIG_PATH_B_PARSE
    if not patched and _ORIG_EQUALS is not None:
        try:
            import sympy

            patched = sympy.Expr.equals is not _ORIG_EQUALS
        except Exception:
            patched = False
    if patched and not _hooks_warned:
        _hooks_warned = True
        logger.warning("fill-blank test seam patched: using the legacy per-call fork instead of the worker pool")
    return patched


def _run_bounded(func, *args):
    """Legacy per-call fork, used only when a test seam is patched (``_hooks_patched``); the request path uses the pool.

    Run ``func(*args)`` in a forked child; return its JSON-able result, or None on timeout or any failure.

    The wall-clock budget ``TIMEOUT_S`` covers waiting for a child slot as well as the computation. The child
    is SIGKILLed when the budget ends, so the computation really stops. A raw ``os.fork`` is used (not
    ``multiprocessing``) so the child inherits the loaded sympy and any test hooks. Infrastructure failures
    (fork, poll, pipe, crash) all return None, which the caller reports as ``timeout``.
    """
    if not hasattr(os, "fork"):
        return None
    deadline = time.monotonic() + TIMEOUT_S
    if not _SLOTS.acquire(timeout=TIMEOUT_S):
        return None
    try:
        return _fork_and_wait(deadline, func, args)
    except Exception:
        return None
    finally:
        _SLOTS.release()


def _fork_and_wait(deadline, func, args):
    read_fd = write_fd = -1
    pid = 0
    with _FORK_LOCK:
        try:
            read_fd, write_fd = os.pipe()
            pid = os.fork()
        except OSError:
            for fd in (read_fd, write_fd):
                if fd >= 0:
                    os.close(fd)
            return None
        if pid != 0:
            os.close(write_fd)
    if pid == 0:  # child
        code = 1
        try:
            os.closerange(3, write_fd)
            os.closerange(write_fd + 1, 65536)
            try:
                signal.set_wakeup_fd(-1)
            except Exception:
                pass
            try:
                signal.signal(signal.SIGALRM, signal.SIG_DFL)
                signal.alarm(int(TIMEOUT_S) + 2)  # backstop if the parent disappears
                _child_limits()
            except Exception:
                pass
            try:
                result = func(*args)
            except BaseException:
                result = None  # infrastructure-level failure (MemoryError, unexpected error)
            view = memoryview(json.dumps(result).encode() + b"\n")
            while view:
                view = view[os.write(write_fd, view) :]
            code = 0
        except BaseException:
            pass
        finally:
            os._exit(code)
    pidfd = None
    try:
        pidfd = os.pidfd_open(pid)
    except (AttributeError, OSError):
        pidfd = None
    chunks: list[bytes] = []
    finished = False
    poller = select.poll()
    try:
        poller.register(read_fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not poller.poll(max(1, int(remaining * 1000))):
                continue
            chunk = os.read(read_fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            if chunk.endswith(b"\n"):  # newline-terminated message: do not wait for EOF
                finished = True
                break
    except OSError:
        finished = False
    finally:
        os.close(read_fd)
        _kill(pid, pidfd)
        if pidfd is not None:
            os.close(pidfd)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
    if not finished or not chunks:
        return None
    try:
        return json.loads(b"".join(chunks))
    except ValueError:
        return None


# --------------------------------------------------------------------------------------------------
# Form requirement
# --------------------------------------------------------------------------------------------------

_FORM_WORDS_ZH = (
    "化简", "因式分解", "分解因式", "展开", "计算", "求值", "有理化", "约分", "通分", "合并同类项",
)  # fmt: skip
_FORM_WORDS_EN = re.compile(
    r"\b(?:simplify|factor|factorise|factorize|expand|evaluate|compute|rationalize|rationalise)\b",
    re.IGNORECASE,
)


def requires_form(prompt: str | None) -> bool:
    """True when the prompt asks for a particular form (simplify, factor, expand, ...)."""
    text = str(prompt or "")
    return any(word in text for word in _FORM_WORDS_ZH) or bool(_FORM_WORDS_EN.search(text))


def _canon(node):
    """Order-insensitive canonical form of an unevaluated AST (operand order of + and * is ignored)."""
    kind = node[0]
    if kind == "num":
        return ("num", str(node[1]), node[2])
    if kind == "sym":
        return node
    if kind in ("add", "mul"):
        operands: list = []

        def flatten(n):
            if n[0] == kind:
                flatten(n[1])
                flatten(n[2])
            else:
                operands.append(_canon(n))

        flatten(node)
        return (kind, tuple(sorted(operands, key=repr)))
    if kind == "func":
        return ("func", node[1], tuple(_canon(a) for a in node[2]))
    return (kind, *(_canon(n) for n in node[1:]))


# --------------------------------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------------------------------

_CORRECT_FEEDBACK = "确定性等价：学生答案与标准答案化简后相等。"
_INCORRECT_FEEDBACK = "两边都是整数或分数，数值不相等。"


def _fallback(reason: str) -> Decision:
    return Decision(verdict=None, reason=reason, feedback="")


def decide(standards: list[str], answer: str, *, require_form: bool = False) -> Decision:
    """Decide a fill-in answer against stored answers. ``standards`` is [expected, *accepted].

    With ``require_form`` (the prompt asks to simplify/factor/expand/...), *correct* needs the same form
    as a stored answer, not just an equal value; an equal value in another form defers as ``form_required``.
    """
    try:
        import sympy  # noqa: F401  (resolved per call so a missing sympy degrades gracefully)
        import sympy.parsing.sympy_parser  # noqa: F401  (pre-imported so the child never imports)
    except ImportError:
        return _fallback("sympy_unavailable")
    pooled = not _hooks_patched()
    if pooled and not _acquire_slot():
        logger.warning("fill-blank pool busy: no free slot within %.1f s", QUEUE_WAIT_S)
        return _fallback("busy")  # waited QUEUE_WAIT_S for a free worker slot
    try:
        return _decide(list(standards), answer, require_form, pooled)
    except _Defer as exc:
        return _fallback(exc.reason)
    except RecursionError:
        return _fallback("normalize_unsupported")
    finally:
        if pooled:
            _release_slot()


def _decide(standards: list[str], answer: str, form_required: bool, pooled: bool = False) -> Decision:
    prepared_answer = _prepare(answer)
    prepared: list = []
    prepared_raw: list[str] = []
    failure: str | None = None
    for stored in standards:
        try:
            prepared.append(_prepare(stored))
            prepared_raw.append(stored)
        except _Defer as exc:
            failure = failure or exc.reason

    if form_required:
        canon_answer = _canon(prepared_answer[1])
        for item in prepared:
            if _canon(item[1]) == canon_answer and not (item[2] or prepared_answer[2]):
                return Decision("correct", None, _CORRECT_FEEDBACK)
    if not prepared:
        return _fallback(failure or "parse_error")

    answer_literal = _literal(prepared_answer[1])
    if answer_literal is not None:
        answer_value, answer_decimal = answer_literal
        literals = [_literal(p[1]) for p in prepared]
        if any(v is not None and v[0] == answer_value for v in literals):
            if form_required:
                return _fallback("form_required")
            return Decision("correct", None, _CORRECT_FEEDBACK)
        if failure is None and all(v is not None for v in literals):
            # Decimals may be approximations ("to two places"): only integers and fractions are marked wrong.
            if answer_decimal or any(v[1] for v in literals):
                return _fallback("numeric_only")
            return Decision("incorrect", None, _INCORRECT_FEEDBACK)

    if pooled:
        outcome = _run_pooled({"standards": prepared_raw, "answer": answer})
    else:
        outcome = _run_bounded(_compute, prepared, prepared_answer)
    if not isinstance(outcome, list) or len(outcome) != 2:
        return _fallback("timeout")
    verdict, reason = outcome
    if verdict == "correct":
        return _fallback("form_required") if form_required else Decision("correct", None, _CORRECT_FEEDBACK)
    if reason == "not_equal_nonliteral" and failure:
        reason = failure
    return _fallback(reason)
