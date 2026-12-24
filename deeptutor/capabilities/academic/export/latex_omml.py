# MIT-licensed project file (not derived from DeepTutor sources).
"""LaTeX formulas as Word's own equation markup, so the student can go on editing them.

Covers the notation of textbooks and answers. Anything else raises
:class:`UnsupportedFormula`: a formula drawn without one of its parts would look right and be
wrong, so the caller shows its source instead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
import unicodedata
from xml.sax.saxutils import escape, quoteattr

MAX_LENGTH = 20_000
MAX_DEPTH = 60


class UnsupportedFormula(ValueError):
    """The formula has a part that cannot be written as a Word equation."""


_GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ϵ", "varepsilon": "ε",
    "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "varkappa": "ϰ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "omicron": "ο", "pi": "π",
    "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ",
    "upsilon": "υ", "phi": "ϕ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
}  # fmt: skip
#: Drawn upright, as TeX does.
_UPRIGHT = {
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ",
    "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "infty": "∞", "partial": "∂", "nabla": "∇", "forall": "∀", "exists": "∃", "nexists": "∄",
    "emptyset": "∅", "varnothing": "∅", "neg": "¬", "lnot": "¬", "top": "⊤", "bot": "⊥",
    "angle": "∠", "measuredangle": "∡", "triangle": "△", "square": "□", "Box": "□",
    "blacksquare": "■", "diamond": "⋄", "bigstar": "★", "star": "⋆", "ell": "ℓ", "hbar": "ℏ",
    "hslash": "ℏ", "imath": "ı", "jmath": "ȷ", "Re": "ℜ", "Im": "ℑ", "wp": "℘", "aleph": "ℵ",
    "prime": "′", "backprime": "‵", "degree": "°", "circledR": "®", "checkmark": "✓",
    "ldots": "…", "dots": "…", "dotsc": "…", "dotsb": "⋯", "dotsm": "⋯", "dotsi": "⋯",
    "cdots": "⋯", "vdots": "⋮", "ddots": "⋱", "S": "§", "P": "¶", "pounds": "£", "yen": "¥",
    "because": "∵", "therefore": "∴", "clubsuit": "♣", "diamondsuit": "♢", "heartsuit": "♡",
    "spadesuit": "♠", "flat": "♭", "natural": "♮", "sharp": "♯", "%": "%", "$": "$", "#": "#",
    "&": "&", "_": "_", "textbar": "|", "backslash": "\\", "textdegree": "°",
}  # fmt: skip
_BINARY = {
    "times": "×", "div": "÷", "cdot": "⋅", "cdotp": "⋅", "ast": "∗", "circ": "∘", "bullet": "∙",
    "pm": "±", "mp": "∓", "oplus": "⊕", "ominus": "⊖", "otimes": "⊗", "oslash": "⊘", "odot": "⊙",
    "cap": "∩", "cup": "∪", "sqcap": "⊓", "sqcup": "⊔", "wedge": "∧", "land": "∧", "vee": "∨",
    "lor": "∨", "setminus": "∖", "smallsetminus": "∖", "wr": "≀", "dagger": "†", "ddagger": "‡",
    "amalg": "⨿", "uplus": "⊎", "ltimes": "⋉", "rtimes": "⋊", "bigcirc": "◯",
    "triangleleft": "◁", "triangleright": "▷",
}  # fmt: skip
#: Long arrows are the short ones: few fonts have the long, and a missing sign is a wrong formula.
_RELATIONS = {
    "le": "≤", "leq": "≤", "leqslant": "⩽", "ge": "≥", "geq": "≥", "geqslant": "⩾", "ne": "≠",
    "neq": "≠", "lt": "<", "gt": ">", "ll": "≪", "gg": "≫", "approx": "≈", "approxeq": "≊",
    "equiv": "≡", "sim": "∼", "simeq": "≃", "cong": "≅", "propto": "∝", "asymp": "≍",
    "doteq": "≐", "triangleq": "≜", "coloneqq": "≔", "in": "∈", "ni": "∋", "notin": "∉",
    "subset": "⊂", "subseteq": "⊆", "subsetneq": "⊊", "supset": "⊃", "supseteq": "⊇",
    "supsetneq": "⊋", "nsubseteq": "⊈", "sqsubseteq": "⊑", "sqsupseteq": "⊒", "mid": "∣",
    "nmid": "∤", "parallel": "∥", "nparallel": "∦", "perp": "⊥", "prec": "≺", "succ": "≻",
    "preceq": "⪯", "succeq": "⪰", "lesssim": "≲", "gtrsim": "≳", "lessgtr": "≶", "models": "⊨",
    "vdash": "⊢", "dashv": "⊣", "Vdash": "⊩", "vDash": "⊨", "bowtie": "⋈", "smile": "⌣",
    "frown": "⌢", "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←",
    "leftrightarrow": "↔", "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔",
    "longrightarrow": "→", "longleftarrow": "←", "longleftrightarrow": "↔",
    "Longrightarrow": "⇒", "Longleftarrow": "⇐", "Longleftrightarrow": "⇔", "implies": "⇒",
    "impliedby": "⇐", "iff": "⇔", "mapsto": "↦", "longmapsto": "↦", "hookrightarrow": "↪",
    "hookleftarrow": "↩", "uparrow": "↑", "downarrow": "↓", "updownarrow": "↕", "Uparrow": "⇑",
    "Downarrow": "⇓", "nearrow": "↗", "searrow": "↘", "swarrow": "↙", "nwarrow": "↖",
    "rightharpoonup": "⇀", "rightharpoondown": "⇁", "leftharpoonup": "↼", "leftharpoondown": "↽",
    "rightleftharpoons": "⇌", "leftrightharpoons": "⇋", "rightleftarrows": "⇄",
    "leftrightarrows": "⇆", "rightrightarrows": "⇉", "twoheadrightarrow": "↠",
    "rightsquigarrow": "⇝", "leadsto": "⇝", "nrightarrow": "↛", "nleftarrow": "↚",
    "colon": ":", "vcentcolon": ":",
}  # fmt: skip
_NEGATED = {
    "=": "≠", "∈": "∉", "∋": "∌", "⊂": "⊄", "⊃": "⊅", "⊆": "⊈", "⊇": "⊉", "≡": "≢", "∼": "≁",
    "≃": "≄", "≅": "≇", "≈": "≉", "≤": "≰", "≥": "≱", "<": "≮", ">": "≯", "∣": "∤", "∥": "∦",
    "∃": "∄", "⇒": "⇏", "⇐": "⇍", "⇔": "⇎", "→": "↛", "←": "↚",
}  # fmt: skip
_INTEGRALS = {
    "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮", "oiint": "∯", "oiiint": "∰",
}  # fmt: skip
_SUMS = {
    "sum": "∑", "prod": "∏", "coprod": "∐", "bigcup": "⋃", "bigcap": "⋂", "bigvee": "⋁",
    "bigwedge": "⋀", "bigoplus": "⨁", "bigotimes": "⨂", "bigodot": "⨀", "biguplus": "⨄",
    "bigsqcup": "⨆",
}  # fmt: skip
_FUNCTIONS = frozenset(
    "sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh coth log ln lg exp arg deg dim "
    "hom ker".split()
)
#: Operators whose subscript stands underneath.
_LIMITS = {
    "lim": "lim", "max": "max", "min": "min", "sup": "sup", "inf": "inf", "det": "det",
    "gcd": "gcd", "Pr": "Pr", "limsup": "lim sup", "liminf": "lim inf",
}  # fmt: skip
_ACCENTS = {
    "hat": "\u0302", "widehat": "\u0302", "tilde": "\u0303", "widetilde": "\u0303",
    "vec": "\u20d7", "dot": "\u0307", "ddot": "\u0308", "dddot": "\u20db", "bar": "\u0305",
    "check": "\u030c", "breve": "\u0306", "acute": "\u0301", "grave": "\u0300",
    "mathring": "\u030a", "overrightarrow": "\u20d7", "overleftarrow": "\u20d6",
}  # fmt: skip
_ARROWS = {
    "xrightarrow": "→", "xleftarrow": "←", "xRightarrow": "⇒", "xLeftarrow": "⇐",
    "xleftrightarrow": "↔", "xrightleftharpoons": "⇌", "xmapsto": "↦",
}  # fmt: skip
_DELIMITERS = {
    "(": "(", ")": ")", "[": "[", "]": "]", "|": "|", "/": "/", ".": "", "<": "⟨", ">": "⟩",
    "\\{": "{", "\\}": "}", "\\|": "‖", "\\lbrace": "{", "\\rbrace": "}", "\\lbrack": "[",
    "\\rbrack": "]", "\\langle": "⟨", "\\rangle": "⟩", "\\lfloor": "⌊", "\\rfloor": "⌋",
    "\\lceil": "⌈", "\\rceil": "⌉", "\\vert": "|", "\\lvert": "|", "\\rvert": "|", "\\Vert": "‖",
    "\\lVert": "‖", "\\rVert": "‖", "\\backslash": "\\", "\\uparrow": "↑", "\\downarrow": "↓",
    "\\updownarrow": "↕", "\\lgroup": "(", "\\rgroup": ")",
}  # fmt: skip
_SPACES = {
    ",": "\u2009", ":": "\u2005", ">": "\u2005", ";": "\u2004", " ": "\u00a0", "!": "",
    "quad": "\u2003", "qquad": "\u2003\u2003", "enspace": "\u2002", "thinspace": "\u2009",
    "medspace": "\u2005", "thickspace": "\u2004", "negthinspace": "", "space": "\u00a0",
}  # fmt: skip
#: They change size, position or numbering, not what the formula says.
_LAYOUT_ONLY = frozenset(
    "displaystyle textstyle scriptstyle scriptscriptstyle nonumber notag allowbreak nobreak "
    "limits nolimits relax big Big bigg Bigg bigl Bigl biggl Biggl bigr Bigr biggr Biggr bigm "
    "Bigm biggm Biggm".split()
)
_TEXT = frozenset(
    "text textrm textnormal textup mbox hbox textsf texttt textit textbf emph".split()
)
_ALPHABETS = {
    "mathrm": "p", "mathup": "p", "operatorname": "p", "mathsf": "p", "mathtt": "p",
    "mathit": "i", "mathnormal": "i", "mathbf": "b", "boldsymbol": "bi", "bm": "bi",
    "symbf": "b", "pmb": "bi",
}  # fmt: skip
_LETTER_NAMES = {
    "mathbb": ("DOUBLE-STRUCK", "MATHEMATICAL DOUBLE-STRUCK"),
    "mathcal": ("SCRIPT", "MATHEMATICAL SCRIPT"),
    "mathscr": ("SCRIPT", "MATHEMATICAL SCRIPT"),
    "mathfrak": ("BLACK-LETTER", "MATHEMATICAL FRAKTUR"),
}
_MATRICES = {
    "matrix": ("", ""), "smallmatrix": ("", ""), "pmatrix": ("(", ")"), "bmatrix": ("[", "]"),
    "Bmatrix": ("{", "}"), "vmatrix": ("|", "|"), "Vmatrix": ("‖", "‖"),
}  # fmt: skip
#: Environments of lines; the value says whether ``&`` lines the lines up.
_LINES = {
    "aligned": True, "align": True, "alignat": True, "alignedat": True, "split": True,
    "eqnarray": True, "flalign": True, "gather": False, "gathered": False, "multline": False,
    "equation": False,
}  # fmt: skip

_TOKEN = re.compile(r"\\[A-Za-z]+\*?|\\.|\s+|[\s\S]", re.DOTALL)
_RELATION_CHARS = frozenset("=<>:≤≥≠≈≡∈→⇒")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")


def _run(text: str, style: str = "", *, words: bool = False) -> str:
    """One run; ``style`` is Word's sty value, and ``words`` marks ordinary text."""
    if words:
        inner = "<m:rPr><m:nor/></m:rPr>"
    elif style:
        inner = f'<m:rPr><m:sty m:val="{style}"/></m:rPr>'
    else:
        inner = ""
    bold = "<w:b/>" if style in {"b", "bi"} else ""
    slanted = "<w:i/>" if style in {"", "i", "bi"} and not words else ""
    fonts = '<w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"/>'
    return (
        f"<m:r>{inner}<w:rPr>{fonts}{bold}{slanted}</w:rPr>"
        f'<m:t xml:space="preserve">{escape(text)}</m:t></m:r>'
    )


#: Signs that may stand in front of a number.
_SIGNS = frozenset("+−±∓")
_NOTHING = _run("\u200b", words=True)


def _value(tag: str, value: str) -> str:
    return f"<m:{tag} m:val={quoteattr(value)}/>"


def _e(content: str, tag: str = "e") -> str:
    return f"<m:{tag}>{content}</m:{tag}>"


def _delimited(begin: str, parts: list[str], end: str, separators: str = "") -> str:
    properties = _value("begChr", begin)
    if separators:
        properties += _value("sepChr", separators)
    properties += _value("endChr", end)
    return f"<m:d><m:dPr>{properties}</m:dPr>{''.join(_e(part) for part in parts)}</m:d>"


def _matrix(rows: list[list[str]], columns: list[str], *, tight: bool = False) -> str:
    width = max(len(columns), *(len(row) for row in rows))
    columns = columns + [columns[-1] if columns else "center"] * (width - len(columns))
    described = "".join(
        f"<m:mc><m:mcPr>{_value('count', '1')}{_value('mcJc', column)}</m:mcPr></m:mc>"
        for column in columns
    )
    gap = _value("cGpRule", "3") + _value("cGp", "0") if tight else ""
    body = "".join(
        "<m:mr>"
        + "".join(_e(cell or _NOTHING) for cell in row + [""] * (width - len(row)))
        + "</m:mr>"
        for row in rows
    )
    return f"<m:m><m:mPr>{gap}<m:mcs>{described}</m:mcs></m:mPr>{body}</m:m>"


def _styled_letter(command: str, char: str) -> str:
    """The letter's own code point, which survives programs that ignore Word's script setting."""
    case = "CAPITAL" if char.isupper() else "SMALL"
    kind = "DIGIT" if char.isdigit() else case
    name = unicodedata.name(char, "").rsplit(" ", 1)[-1]
    for prefix in _LETTER_NAMES[command]:
        try:
            return unicodedata.lookup(f"{prefix} {kind} {name}")
        except KeyError:
            continue
    raise UnsupportedFormula(f"\\{command}{{{char}}}")


def _bold(text: str, slanted: bool) -> str:
    """Bold letters by code point, for the same reason."""
    out = []
    for char in text:
        name = unicodedata.name(char, "")
        found = re.fullmatch(r"(?:LATIN|GREEK) (CAPITAL|SMALL) LETTER ([A-Z ]+)", name)
        if found:
            name = f"MATHEMATICAL BOLD {'ITALIC ' if slanted else ''}{found[1]} {found[2]}"
        elif char.isdigit():
            name = f"MATHEMATICAL BOLD {name}"
        elif char in "∇∂":
            name = f"MATHEMATICAL BOLD {name}"
        elif char.isalpha():
            raise UnsupportedFormula(f"bold {char}")
        try:
            out.append(unicodedata.lookup(name) if name else char)
        except KeyError:
            raise UnsupportedFormula(f"bold {char}") from None
    return "".join(out)


@dataclass(slots=True)
class _Atom:
    xml: str
    kind: str = "ord"  # ord, rel, bin, func, limits, nary, space, empty
    chr: str = ""
    #: For large operators: whether limits stand above and below.
    stacked: bool = False


class _Parser:
    def __init__(self, source: str, *, display: bool) -> None:
        if len(source) > MAX_LENGTH:
            raise UnsupportedFormula("too long")
        source = _CONTROL.sub("", source)
        self._tokens = _TOKEN.findall(source)
        self._at = 0
        self._display = display
        self._depth = 0
        self.tag = ""

    # ---- tokens ----------------------------------------------------------

    def _peek(self) -> str:
        """The next token that is not a space; empty at the end."""
        while self._at < len(self._tokens) and self._tokens[self._at].isspace():
            self._at += 1
        return self._tokens[self._at] if self._at < len(self._tokens) else ""

    def _next(self) -> str:
        token = self._peek()
        self._at += 1
        return token

    def _expect(self, token: str) -> None:
        if self._next() != token:
            raise UnsupportedFormula(f"missing {token}")

    def _raw_group(self) -> str:
        """The source text of the next ``{…}``."""
        self._expect("{")
        depth, start = 1, self._at
        while self._at < len(self._tokens):
            token = self._tokens[self._at]
            depth += (token == "{") - (token == "}")
            self._at += 1
            if not depth:
                return "".join(self._tokens[start : self._at - 1])
        raise UnsupportedFormula("missing }")

    def _optional(self) -> str | None:
        """The content of ``[…]``, if it comes next."""
        if self._peek() != "[":
            return None
        self._next()
        xml = self._sequence({"]"})
        self._expect("]")
        return xml

    def _argument(self) -> str:
        """The next group or single item, as LaTeX reads an argument."""
        if self._peek() == "{":
            self._next()
            xml = self._sequence({"}"})
            self._expect("}")
            return xml
        token = self._peek()
        if not token or token in {"}", "&", "\\\\", "^", "_"}:
            raise UnsupportedFormula("missing argument")
        if token.isdigit():
            self._next()
            return _run(token)
        return self._atom().xml

    # ---- structure -------------------------------------------------------

    def formula(self) -> str:
        """The body of one ``m:oMath``."""
        if self._display and self._peek().startswith("\\begin"):
            start = self._at
            self._next()
            name = self._raw_group().rstrip("*")
            if name in _LINES and (group := self._numbered_lines(name)):
                return group
            self._at, self.tag = start, ""
        rows = self._rows(set(), split_cells=False)
        if self._peek():
            raise UnsupportedFormula(self._peek())
        lines = [self._with_tag("".join(row), tag) for row, tag in rows if any(row) or tag]
        if not lines:
            raise UnsupportedFormula("empty")
        return lines[0] if len(lines) == 1 else _matrix([[line] for line in lines], ["center"])

    def _numbered_lines(self, name: str) -> str:
        """The group as a grid with its numbers in a last column; empty if more follows it.

        Not Word's own equation array: LibreOffice shows the ``&`` that lines it up.
        """
        if name in {"alignat", "alignedat"}:
            self._raw_group()
        self._optional()
        rows = [row for row in self._rows({"\\end"}, split_cells=True) if any(row[0]) or row[1]]
        self._close(name)
        number = ""
        while token := self._peek():
            if token not in {"\\tag", "\\tag*", "\\label"}:
                return ""
            self._next()
            text = self._raw_group()
            number = text if token != "\\label" else number
        if not rows:
            raise UnsupportedFormula("empty")
        if number:
            rows[-1] = (rows[-1][0], number)
        width = max(len(cells) for cells, _ in rows)
        grid = [cells + [""] * (width - len(cells)) for cells, _ in rows]
        columns = (["right", "left"] * width)[:width] if _LINES[name] else ["center"] * width
        if any(tag for _, tag in rows):
            grid = [
                [*cells, self._with_tag("", tag)]
                for cells, (_, tag) in zip(grid, rows, strict=True)
            ]
            columns.append("right")
        return _matrix(grid, columns, tight=True) if len(grid) > 1 else "".join(grid[0])

    @staticmethod
    def _with_tag(xml: str, tag: str) -> str:
        if not tag:
            return xml
        shown = tag if tag.startswith("(") else f"({tag})"
        return xml + _run(f"\u2003\u2003{shown}", words=True)

    def _close(self, name: str) -> None:
        self._expect("\\end")
        if self._raw_group().rstrip("*") != name:
            raise UnsupportedFormula(f"\\begin{{{name}}} without its end")

    def _rows(self, stop: set[str], *, split_cells: bool) -> list[tuple[list[str], str]]:
        """Lines up to ``stop``, each as its cells and its number."""
        rows: list[tuple[list[str], str]] = []
        cells: list[str] = []
        ends = stop | {"\\\\", "\\cr", "\\newline"} | ({"&"} if split_cells else set())
        outer, self.tag = self.tag, ""
        while True:
            cells.append(self._sequence(ends))
            token = self._peek()
            if token == "&" and split_cells:
                self._next()
                continue
            rows.append((cells, self.tag))
            cells, self.tag = [], ""
            if token not in {"\\\\", "\\cr", "\\newline"}:
                self.tag = outer
                return rows
            self._next()
            if token == "\\\\" and self._peek() == "[":
                self._skip_row_gap()

    def _skip_row_gap(self) -> None:
        """Drop ``\\\\[4pt]``; a bracket that is not a length starts the next line."""
        ahead = "".join(self._tokens[self._at : self._at + 12])
        if match := re.match(r"\[\s*-?[\d.]+\s*(?:pt|em|ex|mm|cm|in|mu)\s*\]", ahead):
            taken = 0
            while taken < match.end():
                taken += len(self._tokens[self._at])
                self._at += 1

    def _sequence(self, stop: set[str]) -> str:
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise UnsupportedFormula("nested too deeply")
        atoms: list[_Atom] = []
        while (token := self._peek()) and token not in stop:
            if token in {"}", "&", "\\end", "\\right", "\\middle"}:
                raise UnsupportedFormula(token)
            atoms.append(self._atom(stop=stop))
        self._depth -= 1
        # LibreOffice takes a sign without something on both sides for an error and draws "¿".
        signs = [atom for atom in atoms if atom.kind not in {"space", "empty"}]
        out = "".join(atom.xml for atom in atoms)
        if signs and signs[0].kind in {"rel", "bin"} and signs[0].chr not in _SIGNS:
            out = _NOTHING + out
        if signs and signs[-1].kind in {"rel", "bin"}:
            out += _NOTHING
        return out

    # ---- one item with its scripts ----------------------------------------

    def _atom(self, stop: set[str] | None = None) -> _Atom:
        base = self._base()
        sub = sup = None
        stacked = base.stacked
        while (token := self._peek()) in {"^", "_", "'", "\\limits", "\\nolimits"}:
            if token in {"\\limits", "\\nolimits"}:
                stacked = token == "\\limits"
                self._next()
            elif token == "'":
                primes = 0
                while self._peek() == "'":
                    self._next()
                    primes += 1
                sup = (sup or "") + _run({2: "″", 3: "‴"}.get(primes, "′" * primes), "p")
                if self._peek() == "^":
                    self._next()
                    sup += self._argument()
            else:
                self._next()
                argument = self._argument()
                if token == "^" and sup is None:
                    sup = argument
                elif token == "_" and sub is None:
                    sub = argument
                else:
                    raise UnsupportedFormula("double script")
        if base.kind == "nary":
            return self._large_operator(base, sub, sup, stacked, stop or set())
        if base.kind == "limits" or (stacked and (sub or sup)):
            xml = base.xml
            if sub is not None:
                xml = f"<m:limLow>{_e(xml)}{_e(sub, 'lim')}</m:limLow>"
            if sup is not None:
                xml = f"<m:limUpp>{_e(xml)}{_e(sup, 'lim')}</m:limUpp>"
        else:
            xml = self._scripts(base.xml, sub, sup)
        if base.kind in {"func", "limits"}:
            return _Atom(self._applied(xml, stop or set()))
        return _Atom(xml, base.kind if sub is None and sup is None else "ord", base.chr)

    @staticmethod
    def _scripts(xml: str, sub: str | None, sup: str | None) -> str:
        if sub is not None and sup is not None:
            return f"<m:sSubSup>{_e(xml)}{_e(sub, 'sub')}{_e(sup, 'sup')}</m:sSubSup>"
        if sub is not None:
            return f"<m:sSub>{_e(xml)}{_e(sub, 'sub')}</m:sSub>"
        if sup is not None:
            return f"<m:sSup>{_e(xml)}{_e(sup, 'sup')}</m:sSup>"
        return xml

    def _ends_operand(self, stop: set[str]) -> bool:
        token = self._peek()
        return (
            not token
            or token in stop
            or token in {"}", ")", "]", "&", "\\\\", "\\end", "\\right", "\\middle", "\\tag"}
        )

    def _applied(self, name: str, stop: set[str]) -> str:
        """A function name with what it is applied to, which gives Word the spacing between them."""
        token = self._peek()
        if (
            self._ends_operand(stop)
            or token in {",", "，", ";", "=", "+", "-"}
            or token in _DELIMITERS
            or token.lstrip("\\") in _RELATIONS
            or token.lstrip("\\") in _BINARY
        ):
            return name
        operand = self._atom(stop=stop).xml
        return f"<m:func>{_e(name, 'fName')}{_e(operand)}</m:func>" if operand else name

    def _large_operator(
        self, base: _Atom, sub: str | None, sup: str | None, stacked: bool, stop: set[str]
    ) -> _Atom:
        operand: list[str] = []
        while not self._ends_operand(stop):
            token = self._peek()
            name = token.lstrip("\\") if token.startswith("\\") else ""
            if token in {"+", "-", ",", "，", ";"} or token in _RELATION_CHARS:
                break
            if name in _RELATIONS or name in {"pm", "mp", "quad", "qquad"}:
                break
            operand.append(self._atom(stop=stop).xml)
        properties = _value("chr", base.chr) + _value("limLoc", "undOvr" if stacked else "subSup")
        if sub is None:
            properties += _value("subHide", "1")
        if sup is None:
            properties += _value("supHide", "1")
        return _Atom(
            f"<m:nary><m:naryPr>{properties}</m:naryPr>{_e(sub or '', 'sub')}"
            f"{_e(sup or '', 'sup')}{_e(''.join(operand))}</m:nary>"
        )

    # ---- one item --------------------------------------------------------

    def _base(self) -> _Atom:
        token = self._peek()
        if not token:
            raise UnsupportedFormula("missing argument")
        if token in {"^", "_", "'"}:
            # Scripts in front of a symbol, as in an isotope, hang on nothing.
            return _Atom("", "empty")
        self._next()
        if token == "{":
            xml = self._sequence({"}"})
            self._expect("}")
            return _Atom(xml)
        if token.startswith("\\") and len(token) > 1:
            return self._command(token[1:])
        if token.isdigit():
            number = token
            while self._at < len(self._tokens) and re.fullmatch(r"[\d.]", self._tokens[self._at]):
                following = self._tokens[self._at + 1 : self._at + 2]
                if self._tokens[self._at] == "." and not (following and following[0].isdigit()):
                    break
                number += self._tokens[self._at]
                self._at += 1
            return _Atom(_run(number, "p"))
        if token == "~":
            return _Atom(_run("\u00a0", "p"), "space")
        if token in {"$", "#"}:
            raise UnsupportedFormula(token)
        token = {"-": "−", "*": "∗", "，": ","}.get(token, token)
        if token in _RELATION_CHARS:
            return _Atom(_run(token, "p"), "rel", token)
        if token in {"+", "−", "∗", "/"}:
            return _Atom(_run(token, "p"), "bin", token)
        if ord(token) > 0x2E7F:
            return _Atom(_run(token, words=True))
        return _Atom(_run(token) if token.isalpha() else _run(token, "p"))

    def _command(self, name: str) -> _Atom:
        plain = name.rstrip("*")
        if name in _GREEK:
            return _Atom(_run(_GREEK[name]))
        if name in _UPRIGHT:
            return _Atom(_run(_UPRIGHT[name], "p"))
        if name in _BINARY:
            return _Atom(_run(_BINARY[name], "p"), "bin", _BINARY[name])
        if name in _RELATIONS:
            return _Atom(_run(_RELATIONS[name], "p"), "rel", _RELATIONS[name])
        if name in _INTEGRALS:
            return _Atom("", "nary", _INTEGRALS[name])
        if name in _SUMS:
            return _Atom("", "nary", _SUMS[name], stacked=self._display)
        if name in _FUNCTIONS:
            return _Atom(_run(name, words=True), "func")
        if name in _LIMITS:
            return _Atom(_run(_LIMITS[name], words=True), "limits")
        if name in _SPACES:
            space = _SPACES[name]
            # As words: LibreOffice drops a run of an equation that is only space.
            return _Atom(_run(space, words=True) if space else "", "space")
        if name in _LAYOUT_ONLY:
            return _Atom("", "space")
        if "\\" + name in _DELIMITERS:
            return _Atom(_run(_DELIMITERS["\\" + name], "p"))
        if plain in _TEXT:
            return self._words(plain)
        if name in _ACCENTS:
            properties = f"<m:accPr>{_value('chr', _ACCENTS[name])}</m:accPr>"
            return _Atom(f"<m:acc>{properties}{_e(self._argument())}</m:acc>")
        if name in _ARROWS:
            return self._labelled_arrow(_ARROWS[name])
        if plain in _ALPHABETS:
            return self._alphabet(name)
        if name in _LETTER_NAMES:
            letters = self._raw_group() if self._peek() == "{" else self._next()
            if not re.fullmatch(r"[A-Za-z0-9\s]+", letters):
                raise UnsupportedFormula(f"\\{name}")
            text = "".join(_styled_letter(name, char) for char in letters if not char.isspace())
            return _Atom(_run(text, "p"))
        build: Callable[[], _Atom] | None = getattr(self, f"_do_{plain}", None)
        if build is None:
            raise UnsupportedFormula(f"\\{name}")
        return build()

    def _words(self, command: str) -> _Atom:
        raw = self._raw_group()
        parts = re.split(r"(?<!\\)\$([^$]*)\$", raw)
        style = {"textbf": "b", "textit": "i", "emph": "i"}.get(command, "")
        out = []
        for index, part in enumerate(parts):
            if index % 2:
                out.append(self._nested(part))
                continue
            text = re.sub(r"\\([%$#&_{} ])", r"\1", part).replace("~", "\u00a0")
            text = text.replace("\\textbar ", "|").replace("\\textbar", "|")
            if "\\" in text or "{" in text or "}" in text:
                raise UnsupportedFormula(f"\\{command}{{{part}}}")
            if text:
                out.append(_run(text, style, words=not style))
        return _Atom("".join(out))

    def _nested(self, source: str) -> str:
        inner = _Parser(source, display=False)
        inner._depth = self._depth + 1
        return inner.formula()

    def _alphabet(self, name: str) -> _Atom:
        style = _ALPHABETS[name.rstrip("*")]
        raw = self._raw_group() if self._peek() == "{" else self._next()
        kind = "ord"
        if name.startswith("operatorname"):
            kind = "limits" if name.endswith("*") else "func"
            raw = raw.replace("\\,", " ")
        if re.fullmatch(r"[A-Za-z0-9 .,'\-]*", raw):
            text = raw if name.startswith("operatorname") else raw.replace(" ", "")
            if style == "p":
                return _Atom(_run(text, words=True), kind)
            if style == "i":
                return _Atom(_run(text, "i"), kind)
        xml = self._nested(raw)
        if style in {"b", "bi"}:
            xml = re.sub(
                r"(<m:t[^>]*>)([^<]*)", lambda run: run[1] + _bold(run[2], style == "bi"), xml
            )
        elif style == "p":
            xml = xml.replace("<w:i/>", "")
            xml = xml.replace("<m:r><w:rPr>", f"<m:r><m:rPr>{_value('sty', 'p')}</m:rPr><w:rPr>")
        return _Atom(xml, kind)

    def _labelled_arrow(self, arrow: str) -> _Atom:
        below, above = self._optional(), self._argument()
        xml = _run(arrow, "p")
        if below:
            xml = f"<m:limLow>{_e(xml)}{_e(below, 'lim')}</m:limLow>"
        if above:
            xml = f"<m:limUpp>{_e(xml)}{_e(above, 'lim')}</m:limUpp>"
        return _Atom(xml, "rel", arrow)

    # ---- commands with arguments -----------------------------------------

    def _fraction(self, properties: str = "") -> _Atom:
        top, bottom = self._argument(), self._argument()
        return _Atom(f"<m:f>{properties}{_e(top, 'num')}{_e(bottom, 'den')}</m:f>")

    def _do_frac(self) -> _Atom:
        return self._fraction()

    _do_dfrac = _do_tfrac = _do_frac

    def _do_cfrac(self) -> _Atom:
        self._optional()
        return self._fraction()

    def _do_binom(self) -> _Atom:
        stacked = self._fraction(f"<m:fPr>{_value('type', 'noBar')}</m:fPr>").xml
        return _Atom(_delimited("(", [stacked], ")"))

    _do_dbinom = _do_tbinom = _do_binom

    def _do_sqrt(self) -> _Atom:
        degree = self._optional()
        hidden = f"<m:radPr>{_value('degHide', '1')}</m:radPr>" if degree is None else ""
        return _Atom(f"<m:rad>{hidden}{_e(degree or '', 'deg')}{_e(self._argument())}</m:rad>")

    def _bar(self, position: str) -> _Atom:
        properties = f"<m:barPr>{_value('pos', position)}</m:barPr>"
        return _Atom(f"<m:bar>{properties}{_e(self._argument())}</m:bar>")

    def _do_overline(self) -> _Atom:
        return self._bar("top")

    def _do_underline(self) -> _Atom:
        return self._bar("bot")

    def _brace(self, char: str, position: str) -> _Atom:
        properties = _value("chr", char) + _value("pos", position)
        properties += _value("vertJc", "bot" if position == "top" else "top")
        xml = f"<m:groupChr><m:groupChrPr>{properties}</m:groupChrPr>{_e(self._argument())}"
        return _Atom(f"{xml}</m:groupChr>", stacked=True)

    def _do_overbrace(self) -> _Atom:
        return self._brace("⏞", "top")

    def _do_underbrace(self) -> _Atom:
        return self._brace("⏟", "bot")

    def _do_overset(self) -> _Atom:
        above, base = self._argument(), self._argument()
        return _Atom(f"<m:limUpp>{_e(base)}{_e(above, 'lim')}</m:limUpp>")

    _do_stackrel = _do_overset

    def _do_underset(self) -> _Atom:
        below, base = self._argument(), self._argument()
        return _Atom(f"<m:limLow>{_e(base)}{_e(below, 'lim')}</m:limLow>")

    def _do_boxed(self) -> _Atom:
        return _Atom(f"<m:borderBox>{_e(self._argument())}</m:borderBox>")

    _do_fbox = _do_boxed

    def _do_not(self) -> _Atom:
        target = self._base()
        if target.chr not in _NEGATED:
            raise UnsupportedFormula("\\not")
        return _Atom(_run(_NEGATED[target.chr], "p"), "rel", _NEGATED[target.chr])

    def _do_pmod(self) -> _Atom:
        inner = _run("mod\u2005", words=True) + self._argument()
        return _Atom(_run("\u2003", "p") + _delimited("(", [inner], ")"))

    def _do_bmod(self) -> _Atom:
        return _Atom(_run("\u2005mod\u2005", words=True), "bin")

    _do_mod = _do_bmod

    def _do_tag(self) -> _Atom:
        self.tag = self._raw_group()
        return _Atom("", "space")

    def _do_label(self) -> _Atom:
        self._raw_group()
        return _Atom("", "space")

    def _do_hspace(self) -> _Atom:
        self._raw_group()
        return _Atom(_run("\u2003", "p"), "space")

    def _do_color(self) -> _Atom:
        self._raw_group()
        return _Atom("", "space")

    def _do_textcolor(self) -> _Atom:
        self._raw_group()
        return _Atom(self._argument())

    def _do_mathop(self) -> _Atom:
        return _Atom(self._argument(), "limits")

    def _plain_argument(self) -> _Atom:
        return _Atom(self._argument())

    _do_mathbin = _do_mathrel = _do_mathord = _do_mathopen = _do_mathclose = _plain_argument
    _do_mathinner = _do_mathstrut = _plain_argument

    def _do_substack(self) -> _Atom:
        self._expect("{")
        rows = self._rows({"}"}, split_cells=False)
        self._expect("}")
        return _Atom("<m:eqArr>" + "".join(_e("".join(row)) for row, _ in rows) + "</m:eqArr>")

    def _do_left(self) -> _Atom:
        begin, parts, separators = self._delimiter(), [], []
        while True:
            parts.append(self._sequence({"\\middle", "\\right"}))
            token = self._next()
            if token == "\\middle":
                separators.append(self._delimiter())
                continue
            if token != "\\right":
                raise UnsupportedFormula("\\left without \\right")
            end = self._delimiter()
            break
        if len(set(separators)) > 1:
            raise UnsupportedFormula("\\middle")
        return _Atom(_delimited(begin, parts, end, separators[0] if separators else ""))

    def _delimiter(self) -> str:
        token = self._next()
        if token not in _DELIMITERS:
            raise UnsupportedFormula(token or "delimiter")
        return _DELIMITERS[token]

    # ---- environments ----------------------------------------------------

    def _do_begin(self) -> _Atom:
        name = self._raw_group().rstrip("*")
        columns = ["center"]
        begin = end = ""
        tight = False
        if name in _MATRICES:
            begin, end = _MATRICES[name]
            if name != "smallmatrix" and (given := self._column_option()):
                columns = given
        elif name in {"cases", "dcases", "rcases"}:
            begin, end = ("", "}") if name == "rcases" else ("{", "")
            columns = ["left"]
        elif name == "array":
            return self._array()
        elif name in _LINES:
            if name in {"alignat", "alignedat"}:
                self._raw_group()
            self._optional()
            columns = ["right", "left"] if _LINES[name] else ["center"]
            tight = True
        else:
            raise UnsupportedFormula(f"\\begin{{{name}}}")
        rows = self._cells(name)
        if tight and _LINES[name]:
            columns = columns * max(1, (max(len(row) for row in rows) + 1) // 2)
        xml = _matrix(rows, columns, tight=tight)
        return _Atom(_delimited(begin, [xml], end) if begin or end else xml)

    def _column_option(self) -> list[str]:
        if self._peek() != "[":
            return []
        ahead = "".join(self._tokens[self._at : self._at + 4])
        if not (match := re.match(r"\[([lcr])\]", ahead)):
            return []
        self._at += 3
        return [{"l": "left", "c": "center", "r": "right"}[match[1]]]

    def _cells(self, name: str) -> list[list[str]]:
        rows = self._rows({"\\end"}, split_cells=True)
        self._close(name)
        if any(tag for _, tag in rows):
            raise UnsupportedFormula("\\tag inside a formula")
        cells = [row for row, _ in rows]
        if cells and not any(cells[-1]):
            cells.pop()
        if not cells:
            raise UnsupportedFormula(f"\\begin{{{name}}}")
        return cells

    def _array(self) -> _Atom:
        self._optional()
        layout = self._raw_group().replace(" ", "")
        if not re.fullmatch(r"[lcr|]+", layout):
            raise UnsupportedFormula("\\begin{array}")
        rows = self._cells("array")
        columns: list[str] = []
        ruled: list[list[str]] = [[] for _ in rows]
        taken = 0
        # Word has no vertical rule inside a matrix: the bar of an augmented matrix becomes a column.
        for char in layout:
            if char == "|":
                columns.append("center")
                for row in ruled:
                    row.append(_run("|", "p"))
                continue
            columns.append({"l": "left", "c": "center", "r": "right"}[char])
            for row, source in zip(ruled, rows, strict=True):
                row.append(source[taken] if taken < len(source) else "")
            taken += 1
        if any(len(row) > taken for row in rows):
            raise UnsupportedFormula("\\begin{array}")
        return _Atom(_matrix(ruled, columns))

    # ---- chemistry -------------------------------------------------------

    def _do_ce(self) -> _Atom:
        return _Atom(_chemistry(self._raw_group()))


_CHEMISTRY = re.compile(
    r"(?P<space>\s+)"
    r"|(?P<arrow><=>|<->|->|<-|=>)(?:\[(?P<above>[^\]{}\\$]*)\])?(?:\[(?P<below>[^\]{}\\$]*)\])?"
    r"|\^(?:\{(?P<sup>[^{}\\$]*)\}|(?P<sup1>\d*[+-]|\S))"
    r"|_(?:\{(?P<sub>[^{}\\$]*)\}|(?P<sub1>\d+|\S))"
    r"|(?P<letters>[A-Za-z]+)"
    r"|(?P<number>\d+(?:\.\d+)?(?:/\d+)?)"
    r"|(?P<charge>[+-](?=[\s\])}]|$))"
    r"|(?P<other>[()\[\].,=#*+\-])"
)
_CHEMISTRY_ARROWS = {"->": "→", "<-": "←", "<->": "↔", "<=>": "⇌", "=>": "⇒"}


def _chemistry(source: str) -> str:
    r"""The everyday part of ``\ce``: formulas, charges, isotopes, and reaction arrows."""
    out: list[str] = []
    base: str | None = None
    sub = sup = None
    at = 0

    def flush() -> None:
        nonlocal base, sub, sup
        if base is not None or sub is not None or sup is not None:
            out.append(_Parser._scripts(base or "", sub, sup))
        base = sub = sup = None

    while at < len(source):
        match = _CHEMISTRY.match(source, at)
        if match is None:
            raise UnsupportedFormula("\\ce")
        before, at = source[at - 1 : at] if at else "", match.end()
        kind = match.lastgroup or ""
        script_sup = match["sup"] if match["sup"] is not None else match["sup1"]
        script_sub = match["sub"] if match["sub"] is not None else match["sub1"]
        if match["space"]:
            flush()
            out.append(_run("\u2005", "p"))
        elif match["arrow"]:
            flush()
            xml = _run(_CHEMISTRY_ARROWS[match["arrow"]], "p")
            for label, tag, limit in (("below", "limLow", "lim"), ("above", "limUpp", "lim")):
                if match[label]:
                    xml = f"<m:{tag}>{_e(xml)}{_e(_run(match[label], words=True), limit)}</m:{tag}>"
            out.append(xml)
        elif script_sup is not None:
            if sup is not None:
                raise UnsupportedFormula("\\ce")
            sup = _run(script_sup.replace("-", "−"), "p")
        elif script_sub is not None:
            if sub is not None:
                raise UnsupportedFormula("\\ce")
            sub = _run(script_sub, "p")
        elif match["number"] and (before.isalpha() or before in {")", "]"}) and sub is None:
            sub = _run(match["number"], "p")
        elif match["charge"] and before and not before.isspace() and sup is None:
            sup = _run(match["charge"].replace("-", "−"), "p")
        else:
            # A letter group hangs its digits on its last element only.
            flush()
            text = match[kind] if kind in {"letters", "number", "other"} else match[0]
            text = {"*": "·", "-": "−", "#": "≡"}.get(text, text)
            if match["letters"] and (head := re.match(r"(.*?)([A-Z][a-z]?)$", text)) and head[1]:
                out.append(_run(head[1], words=True))
                text = head[2]
            base = _run(text, "p", words=text.isalpha())
    flush()
    return "".join(out)


def convert(source: str, *, display: bool) -> str:
    """Translate one formula, given without its delimiters, into the body of an ``m:oMath``."""
    try:
        body = _Parser(source.strip(), display=display).formula()
    except RecursionError as exc:
        raise UnsupportedFormula("nested too deeply") from exc
    return body


__all__ = ["UnsupportedFormula", "convert"]
