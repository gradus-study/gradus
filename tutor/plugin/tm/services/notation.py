# MIT-licensed project file (not derived from DeepTutor sources).
"""Global notation table for the writer prompt.

The bundled table is data, not prose: one entry per symbol with a short concept
label and the standard item number.  Small classes carry the behaviour:

* :class:`NotationVariant` - one alternative writing plus its closed-set scope;
* :class:`NotationEntry`   - value object for one symbol, including discipline
  and area overrides;
* :class:`NotationTable`   - loads and validates ``runtime/notation/global_symbols.json``,
  exposes lookup and prompt rendering;
* :class:`NotationSelector`- discipline profile, focus detection and ordering;
* :class:`NotationConvention` - runtime-path facade used by the writer.

No model calls and no network access.  The writer still owns the switch; this
module never reads valves.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from ..infra.prompt_registry import PromptRegistry

log = logging.getLogger("teaching_manifold")


class NotationSchemaError(ValueError):
    """The notation table or a selector profile violates its contract."""


@dataclass(frozen=True)
class NotationVariant:
    """One alternative writing of a symbol, together with where it is used.

    ``scope`` is a closed vocabulary (several forms are routed through
    book profiles, so a bare LaTeX string is not enough):

    * ``global``            - a general alternative, no particular tradition;
    * ``iso``               - the ISO/IEC form kept as a variant;
    * ``zh``                - Chinese textbook practice;
    * ``book:*``            - any book profile may use it;
    * ``book:<category>``   - only that kind of book (math, probability, dsp, ...);
    * ``discipline:<d>``    - that discipline's practice (physics, engineering, ...).

    A block only stores the scope; it does not match a book's writing against it.
    """

    SCOPES: ClassVar[Tuple[str, ...]] = (
        "global", "iso", "zh",
        "book:*",
        "book:math", "book:analysis", "book:complex", "book:linear_algebra",
        "book:probability", "book:statistics",
        "book:signals", "book:dsp", "book:communications", "book:circuits",
        "book:physics", "book:chemistry", "book:medical", "book:cs",
        "discipline:math", "discipline:engineering", "discipline:cs",
        "discipline:physics", "discipline:chemistry", "discipline:medical",
    )

    latex: str
    scope: str

    @classmethod
    def from_dict(cls, raw: Any, entry_id: str = "") -> "NotationVariant":
        if not isinstance(raw, Mapping):
            raise NotationSchemaError(f"{entry_id}: variant must be an object with latex and scope")
        unknown = sorted(set(raw) - {"latex", "scope"})
        if unknown:
            raise NotationSchemaError(f"{entry_id}: unknown variant keys {unknown}")
        latex = str(raw.get("latex") or "").strip()
        scope = str(raw.get("scope") or "").strip()
        if not latex:
            raise NotationSchemaError(f"{entry_id}: variant is missing latex")
        if scope not in cls.SCOPES:
            raise NotationSchemaError(f"{entry_id}: unknown variant scope {scope!r}")
        return cls(latex=latex, scope=scope)


@dataclass(frozen=True)
class NotationEntry:
    """One immutable row of the global notation table."""

    ALLOWED_KEYS = frozenset({
        "id", "area", "concept", "latex_global", "discipline_overrides",
        "variants", "standard_ref", "reserved",
    })

    id: str
    area: str
    concept: str
    latex_global: str
    overrides: Mapping[str, str]
    variants: Tuple[NotationVariant, ...]
    standard_ref: str
    reserved: bool = False

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "NotationEntry":
        unknown = sorted(set(raw) - cls.ALLOWED_KEYS)
        if unknown:
            raise NotationSchemaError(f"{raw.get('id')}: unknown entry keys {unknown}")
        required = ("id", "area", "concept", "latex_global", "standard_ref")
        missing = [key for key in required if not str(raw.get(key) or "").strip()]
        if missing:
            raise NotationSchemaError(f"entry is missing {', '.join(missing)}: {raw!r}")
        overrides = raw.get("discipline_overrides") or {}
        if not isinstance(overrides, Mapping):
            raise NotationSchemaError(f"{raw.get('id')}: discipline_overrides must be an object")
        variants = raw.get("variants") or ()
        if not isinstance(variants, (list, tuple)):
            raise NotationSchemaError(f"{raw.get('id')}: variants must be a list")
        reserved = raw.get("reserved", False)
        if not isinstance(reserved, bool):
            raise NotationSchemaError(f"{raw.get('id')}: reserved must be a boolean")
        return cls(
            id=str(raw["id"]).strip(),
            area=str(raw["area"]).strip(),
            concept=str(raw["concept"]).strip(),
            latex_global=str(raw["latex_global"]).strip(),
            overrides={str(k): str(v).strip() for k, v in overrides.items() if str(v or "").strip()},
            variants=tuple(NotationVariant.from_dict(v, str(raw["id"])) for v in variants),
            standard_ref=str(raw["standard_ref"]).strip(),
            reserved=reserved,
        )

    def latex_for(self, discipline: str, area: str) -> str:
        """Discipline override first; an area override is more specific and wins."""
        for key in (area, discipline):
            value = self.overrides.get(key)
            if value:
                return value
        return self.latex_global

    def scope_of(self, latex: str) -> str:
        """Scope recorded for one variant writing, or "" when it is not a variant."""
        for variant in self.variants:
            if variant.latex == latex:
                return variant.scope
        return ""

    def variant_latex(self) -> Tuple[str, ...]:
        return tuple(variant.latex for variant in self.variants)


class NotationTable:
    """Loaded, validated global symbol table plus rendering helpers."""

    SCHEMA_VERSION = 1
    AREA_ORDER: Tuple[str, ...] = (
        "sets_logic",
        "number_sets",
        "operations",
        "functions_calculus",
        "exp_log_trig",
        "complex",
        "vectors_matrices",
        "probability_statistics",
        "signals",
    )
    AREA_LABELS: Mapping[str, str] = {
        "sets_logic": "集合与逻辑",
        "number_sets": "数集",
        "operations": "基本运算",
        "functions_calculus": "函数与微积分",
        "exp_log_trig": "指数、对数与三角",
        "complex": "复数",
        "vectors_matrices": "向量与矩阵",
        "probability_statistics": "概率与统计",
        "signals": "信号与系统",
    }
    MAX_CONCEPT_CHARS = 60
    MAX_LATEX_CHARS = 240
    MAX_REF_CHARS = 120
    MAX_VARIANTS = 8
    MAX_VARIANT_CHARS = 180
    _CACHE: Dict[str, Tuple[Tuple[float, int], "NotationTable"]] = {}
    _CJK = re.compile(r"[\u3400-\u9fff]")

    def __init__(self, raw: Mapping[str, Any], source: str = "") -> None:
        self.source = source
        self.schema_version = int(raw.get("schema_version") or 0)
        self.decision = str(raw.get("decision") or "")
        rows = raw.get("entries")
        if self.schema_version != self.SCHEMA_VERSION:
            raise NotationSchemaError(
                f"{source or 'notation table'}: schema_version must be {self.SCHEMA_VERSION}")
        if not isinstance(rows, list) or not rows:
            raise NotationSchemaError(f"{source or 'notation table'}: entries must be a non-empty list")
        self.entries: Tuple[NotationEntry, ...] = tuple(NotationEntry.from_dict(row) for row in rows)
        self._by_id = {entry.id: entry for entry in self.entries}
        self.validate()

    @classmethod
    def load(cls, path: str) -> "NotationTable":
        """Load once per (absolute path, mtime, size).

        Size is part of the key so a ``cp -p`` style replacement that keeps the
        timestamp still reloads when the content changed.
        """
        abspath = os.path.abspath(path)
        stat = os.stat(abspath)
        stamp = (stat.st_mtime, stat.st_size)
        cached = cls._CACHE.get(abspath)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        with open(abspath, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        table = cls(raw, source=abspath)
        cls._CACHE[abspath] = (stamp, table)
        return table

    def validate(self) -> "NotationTable":
        seen: set[str] = set()
        for entry in self.entries:
            if entry.id in seen:
                raise NotationSchemaError(f"duplicate entry id: {entry.id}")
            seen.add(entry.id)
            if not re.fullmatch(r"[a-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+", entry.id):
                raise NotationSchemaError(f"bad entry id: {entry.id}")
            if entry.area not in self.AREA_ORDER:
                raise NotationSchemaError(f"{entry.id}: unknown area {entry.area!r}")
            if len(entry.concept) > self.MAX_CONCEPT_CHARS:
                raise NotationSchemaError(f"{entry.id}: concept is too long")
            if len(entry.latex_global) > self.MAX_LATEX_CHARS:
                raise NotationSchemaError(f"{entry.id}: latex_global is too long")
            if len(entry.standard_ref) > self.MAX_REF_CHARS:
                raise NotationSchemaError(f"{entry.id}: standard_ref is too long")
            if len(entry.variants) > self.MAX_VARIANTS:
                raise NotationSchemaError(f"{entry.id}: too many variants")
            for variant in entry.variants:
                if variant.scope not in NotationVariant.SCOPES:
                    raise NotationSchemaError(f"{entry.id}: unknown variant scope {variant.scope!r}")
                if len(variant.latex) > self.MAX_VARIANT_CHARS:
                    raise NotationSchemaError(f"{entry.id}: variant is too long")
            for key, value in entry.overrides.items():
                if key not in self.AREA_ORDER and key not in NotationSelector.DISCIPLINES:
                    raise NotationSchemaError(f"{entry.id}: unknown override scope {key!r}")
                if len(value) > self.MAX_LATEX_CHARS:
                    raise NotationSchemaError(f"{entry.id}: override {key} is too long")
        return self

    def entry(self, entry_id: str) -> NotationEntry:
        try:
            return self._by_id[entry_id]
        except KeyError as exc:
            raise NotationSchemaError(f"unknown notation entry: {entry_id}") from exc

    def ids_for(self, discipline: str, context: str = "") -> Tuple[str, ...]:
        return tuple(entry.id for entry in NotationSelector(self).select(discipline, context))

    def latex_for(self, entry_id: str, discipline: str, area: str = "") -> str:
        entry = self.entry(entry_id)
        disc = NotationSelector.normalize(discipline)
        # Same rule as rendering: area override beats discipline override, for
        # every discipline (neutral simply never selects the specialist areas).
        return entry.latex_for(disc, area or entry.area)

    def select(self, discipline: str, context: str = "") -> Tuple[NotationEntry, ...]:
        return NotationSelector(self).select(discipline, context)

    def render(self, discipline: str, context: str = "", *, runtime_dir: str = "") -> str:
        disc = NotationSelector.normalize(discipline)
        return self._render_entries(self.select(disc, context), disc, runtime_dir=runtime_dir)

    def count(self, discipline: str, context: str = "") -> int:
        return len(self.select(discipline, context))

    def _render_entries(self, entries: Sequence[NotationEntry], discipline: str, *,
                        runtime_dir: str = "") -> str:
        """Compact area-grouped paragraph; no standard text, only symbols and labels."""
        if not entries:
            return ""
        registry = PromptRegistry(runtime_dir or None)
        grouped: Dict[str, List[str]] = {}
        for entry in entries:
            item = f"${entry.latex_for(discipline, entry.area)}$ {entry.concept}"
            grouped.setdefault(entry.area, []).append(item)
        lines = registry.get("notation/table_header").split("\n")
        for area in self.AREA_ORDER:
            items = grouped.get(area)
            if items:
                lines.append(f"{self.AREA_LABELS[area]}：" + "；".join(items))
        return "\n".join(lines)

    @classmethod
    def estimate_tokens(cls, text: str) -> int:
        """Conservative offline estimate: CJK char = 1 token, other chars = 1/3 token."""
        cjk = len(cls._CJK.findall(text or ""))
        rest = len(cls._CJK.sub("", text or ""))
        return int(cjk + (rest + 2) // 3)


class NotationSelector:
    """Discipline profile + optional course/topic focus, returning ordered entries.

    Areas are the table's coarse grouping.  The base lists below are the
    curated per-discipline cores; focus lists add the specialist rows only when
    the course/topic text points at that branch.  Unknown disciplines fall back
    to ``neutral`` (sets/logic, number sets, basic operations).
    """

    DISCIPLINES: Tuple[str, ...] = ("neutral", "math", "engineering", "cs", "physics", "chemistry", "medical")
    AREA_MAP: Mapping[str, Tuple[str, ...]] = {
        "neutral": ("sets_logic", "number_sets", "operations"),
        "math": ("sets_logic", "number_sets", "operations", "functions_calculus",
                 "exp_log_trig", "complex", "vectors_matrices", "probability_statistics", "signals"),
        "engineering": ("sets_logic", "number_sets", "operations", "functions_calculus",
                        "exp_log_trig", "complex", "vectors_matrices", "probability_statistics", "signals"),
        "cs": ("sets_logic", "number_sets", "operations", "functions_calculus",
               "exp_log_trig", "vectors_matrices", "probability_statistics"),
        "physics": ("sets_logic", "number_sets", "operations", "functions_calculus",
                    "exp_log_trig", "complex", "vectors_matrices", "probability_statistics", "signals"),
        "chemistry": ("sets_logic", "number_sets", "operations", "functions_calculus",
                      "exp_log_trig", "probability_statistics"),
        "medical": ("sets_logic", "number_sets", "operations", "functions_calculus",
                    "exp_log_trig", "probability_statistics"),
    }

    BASE: Mapping[str, Tuple[str, ...]] = {
        "neutral": (
            "logic.implies", "logic.iff", "set.in", "set.builder", "set.card", "set.empty",
            "set.subseteq", "set.subsetneq", "set.difference",
            "num.N", "num.Npos", "num.Z", "num.Q", "num.R", "num.C", "num.interval.open",
            "op.defeq", "op.mult", "op.div", "op.abs",
        ),
        "math": (
            "logic.implies", "logic.iff", "set.in", "set.subseteq", "set.subsetneq",
            "set.difference", "set.complement",
            "num.N", "num.Npos", "num.Z", "num.R", "num.C", "num.interval.open",
            "op.defeq", "op.asymp", "op.prop", "op.abs", "op.floor", "comb.binom",
            "fn.limit", "calc.d", "calc.deriv", "calc.partial", "calc.def",
            "const.e", "const.pi", "exp.exp", "log.ln", "log.lg", "trig.circ",
        ),
        "engineering": (
            "set.in", "set.subseteq",
            "num.N", "num.R", "num.C",
            "op.defeq", "op.abs",
            "fn.limit", "calc.d", "calc.deriv", "calc.partial", "calc.def",
            "const.e", "const.pi", "exp.exp", "log.ln", "log.lg", "trig.circ",
            "cx.i", "cx.re", "cx.im", "cx.abs", "cx.arg", "cx.conj",
            "vec.vector", "vec.norm", "vec.dot", "mat.matrix", "mat.transpose",
            "mat.herm", "mat.det",
        ),
        "cs": (
            "logic.implies", "logic.iff", "set.in", "set.builder", "set.card", "set.empty",
            "set.subseteq", "set.subsetneq",
            "num.N", "num.Z", "num.R", "num.C",
            "op.defeq", "op.mult", "op.div", "op.abs", "op.floor", "op.ceil",
            "op.asymp", "comb.binom",
            "fn.bigO", "calc.d", "calc.deriv",
            "const.e", "exp.exp", "log.ln", "log.lb", "log.unspecified",
            "vec.vector", "vec.norm", "vec.inner", "mat.matrix", "mat.transpose", "mat.herm",
        ),
        "physics": (
            "set.in", "set.subseteq",
            "num.N", "num.R", "num.C",
            "op.defeq", "op.mean", "op.abs",
            "fn.limit", "calc.d", "calc.deriv", "calc.partial", "calc.def",
            "const.e", "const.pi", "exp.exp", "log.ln", "trig.circ", "trig.inverse", "trig.hyp",
            "cx.i", "cx.re", "cx.im", "cx.abs", "cx.arg", "cx.conj",
            "vec.vector", "vec.norm", "vec.dot", "vec.inner", "vec.nabla", "vec.div",
            "vec.curl", "vec.laplacian",
            "mat.matrix", "mat.transpose", "mat.herm", "mat.det", "mat.trace",
        ),
        "chemistry": (
            "logic.implies", "set.in", "set.subseteq",
            "num.N", "num.R", "num.C", "num.interval.open",
            "op.defeq", "op.mean", "op.abs", "op.floor", "op.prop", "comb.binom",
            "calc.d", "calc.deriv", "calc.partial", "calc.def",
            "const.e", "const.pi", "exp.exp", "log.ln", "log.lg", "trig.circ",
        ),
        "medical": (
            "logic.implies", "set.in", "set.subseteq",
            "num.N", "num.R", "num.interval.open",
            "op.defeq", "op.mean", "op.abs", "op.floor",
            "calc.d", "calc.deriv", "calc.def", "calc.partial",
            "const.e", "const.pi", "exp.exp", "log.ln", "log.lg", "trig.circ",
        ),
    }

    FOCUS_KEYWORDS: Mapping[str, Tuple[str, ...]] = {
        "linear_algebra": ("线性代数", "矩阵", "向量", "行列式", "特征值", "特征向量", "秩",
                           "本征", "linear algebra", "matrix", "vector", "eigen"),
        "probability": ("概率", "统计", "随机", "期望", "方差", "分布",
                        "probability", "statistic", "random", "distribution"),
        "statistics": ("统计", "假设检验", "抽样", "回归", "statistic", "hypothesis", "regression"),
        "measure": ("测度", "概率空间", "σ代数", "sigma-algebra", "measure theory"),
        "complex": ("复变", "复分析", "复数", "留数", "解析函数", "complex"),
        "calculus": ("微积分", "数学分析", "极限", "导数", "积分", "级数",
                     "calculus", "analysis", "limit", "derivative", "integral", "series"),
        "special_functions": ("特殊函数", "伽马", "贝塞尔", "误差函数", "gamma", "bessel", "erf"),
        "sets_logic": ("集合", "逻辑", "证明", "映射", "数论", "组合",
                       "set", "logic", "proof", "number theory"),
        "signals": ("信号", "系统", "傅里叶", "拉普拉斯", "z变换", "卷积", "滤波", "采样",
                    "冲激", "阶跃", "signal", "fourier", "laplace", "convolution", "filter"),
        "dft": ("离散傅里叶", "数字信号", "dsp", "dft", "fft", "频谱"),
        "communications": ("通信", "调制", "解调", "带宽", "信噪比", "信道", "误码", "载波",
                           "噪声", "communication", "modulation", "bandwidth", "snr", "channel"),
        "circuits": ("电路", "运放", "放大器", "电阻", "电容", "电感", "相量", "阻抗",
                     "circuit", "amplifier", "phasor", "impedance"),
        "ml": ("机器学习", "深度学习", "神经网络", "machine learning", "neural"),
        "quantum": ("量子", "quantum"),
    }

    FOCUS: Mapping[str, Mapping[str, Tuple[str, ...]]] = {
        "math": {
            "linear_algebra": (
                "vec.vector", "vec.norm", "vec.inner", "vec.zero", "vec.basis",
                "mat.matrix", "mat.identity", "mat.transpose", "mat.conj", "mat.herm",
                "mat.adjugate", "mat.det", "mat.rank", "mat.trace", "mat.norm",
            ),
            "probability": (
                "pr.Omega", "pr.P", "pr.cond", "pr.rv", "pr.cdf", "pr.pdf", "pr.pmf",
                "pr.E", "pr.mean", "pr.Var", "pr.sd", "pr.Cov", "pr.corr", "pr.normal",
                "pr.stdnormal", "pr.indicator", "pr.hyp",
            ),
            "measure": ("pr.measure", "pr.sigma", "pr.rv", "pr.indicator", "pr.P", "pr.E"),
            "complex": (
                "cx.i", "cx.re", "cx.im", "cx.abs", "cx.arg", "cx.Arg", "cx.log",
                "cx.conj", "cx.polar", "cx.sgn",
            ),
            "calculus": (
                "calc.nderiv", "calc.totaldiff", "calc.indef", "calc.pv", "fn.domain",
                "fn.range", "fn.inverse", "fn.evalbar", "trig.inverse", "trig.hyp",
                "trig.invhyp", "num.interval.half",
                "log.base", "log.lb",
            ),
            "special_functions": ("sf.gamma", "sf.beta", "sf.erf", "sf.bessel"),
            "sets_logic": (
                "logic.exists", "set.builder", "set.card", "set.empty", "num.Q", "num.P",
                "num.restrict", "op.asympeq", "op.congruent", "comb.falling", "comb.rising",
                "comb.arrange", "op.int", "op.frac", "fn.map", "fn.mapsto", "fn.surj_inj",
            ),
            "signals": ("sig.ct", "sig.dt", "sig.step", "sig.delta", "sig.conv", "sig.ft",
                        "sig.ift", "sig.laplace"),
        },
        "engineering": {
            "signals": (
                "sig.ct", "sig.dt", "sig.step", "sig.delta", "sig.ft", "sig.ift", "sig.conv",
                "sig.s", "sig.laplace", "sig.ztrans", "sig.dtft", "sig.H", "sig.freq",
            ),
            "dft": ("sig.dft", "sig.dt", "sig.dtft", "sig.freq", "sig.sinc"),
            "communications": (
                "sig.ft", "sig.freq", "sig.dB", "sig.snr", "sig.psd", "sig.energy",
                "sig.bandwidth", "sig.analytic", "pr.P", "pr.E", "pr.Var", "pr.normal",
            ),
            "circuits": ("cx.phasor", "cx.polar", "mat.identity", "mat.rank", "op.sgn", "sig.ct",
                         "sig.s", "sig.laplace", "sig.step", "sig.freq"),
            "probability": ("pr.P", "pr.E", "pr.Var", "pr.cond", "pr.rv", "pr.cdf", "pr.pdf",
                            "pr.normal", "pr.stdnormal", "pr.Cov"),
            "linear_algebra": ("vec.inner", "mat.identity", "mat.adjugate", "mat.rank",
                               "mat.trace", "mat.norm"),
            "complex": ("cx.Arg", "cx.log", "cx.sgn", "cx.phasor", "cx.polar"),
        },
        "cs": {
            "ml": ("pr.Omega", "pr.P", "pr.E", "pr.Var", "pr.cond", "pr.cdf", "pr.mean",
                   "pr.corr", "pr.normal", "pr.stdnormal", "pr.rv", "pr.pdf",
                   "mat.rank", "mat.trace"),
            "probability": ("pr.Omega", "pr.P", "pr.E", "pr.Var", "pr.cond", "pr.cdf", "pr.mean",
                            "pr.sd", "pr.corr", "pr.normal", "pr.stdnormal", "pr.hyp", "pr.rv",
                            "pr.pdf", "pr.pmf", "pr.Cov", "pr.indicator"),
        },
        "physics": {
            "quantum": ("cx.Arg", "cx.sgn", "cx.polar", "vec.unit", "mat.conj"),
            "signals": ("sig.ft", "sig.ift", "sig.delta", "sig.conv", "sig.pair",
                        "sig.laplace", "sig.step"),
            "probability": ("pr.P", "pr.E", "pr.Var", "pr.cond", "pr.rv", "pr.cdf", "pr.pdf",
                            "pr.Cov", "pr.normal"),
            "linear_algebra": ("vec.AB", "vec.mag", "vec.kronecker", "mat.norm"),
        },
        "chemistry": {
            "statistics": ("pr.P", "pr.cond", "pr.E", "pr.Var", "pr.Cov", "pr.corr", "pr.sd",
                           "pr.normal", "pr.stdnormal", "pr.cdf", "pr.pdf", "pr.rv",
                           "pr.samplemean", "pr.samplevar", "pr.hyp"),
        },
        "medical": {
            "statistics": ("pr.Omega", "pr.P", "pr.cond", "pr.E", "pr.Var", "pr.sd", "pr.normal",
                           "pr.stdnormal", "pr.cdf", "pr.pdf", "pr.rv", "pr.hyp",
                           "pr.samplemean", "pr.samplevar"),
        },
    }

    def __init__(self, table: NotationTable) -> None:
        self._table = table

    @classmethod
    def normalize(cls, discipline: str) -> str:
        head = str(discipline or "").strip().split(":", 1)[0].strip().lower()
        head = {"medicine": "medical", "med": "medical"}.get(head, head)
        return head if head in cls.DISCIPLINES else "neutral"

    def select(self, discipline: str, context: str = "") -> Tuple[NotationEntry, ...]:
        disc = self.normalize(discipline)
        ids = list(self.base_ids(disc))
        for focus in self.detect_focuses(disc, context):
            ids.extend(self.focus_ids(disc, focus))
        wanted = set(ids)
        # Table order keeps the rendered grouping stable no matter how many
        # branches matched, and set() above removes the overlaps between them.
        ordered = [entry for entry in self._table.entries if entry.id in wanted]
        missing = wanted.difference(entry.id for entry in self._table.entries)
        if missing:
            raise NotationSchemaError(f"{disc}: unknown profile ids {sorted(missing)}")
        outside = sorted({entry.area for entry in ordered} - set(self.AREA_MAP[disc]))
        if outside:
            raise NotationSchemaError(f"{disc}: profile escapes mapped areas {outside}")
        return tuple(ordered)

    def base_ids(self, discipline: str) -> Tuple[str, ...]:
        return self.BASE[self.normalize(discipline)]

    def focus_ids(self, discipline: str, focus: str) -> Tuple[str, ...]:
        return self.FOCUS.get(self.normalize(discipline), {}).get(focus, ())

    def focuses(self, discipline: str) -> Tuple[str, ...]:
        """Branch names this discipline actually has, in keyword declaration order."""
        allowed = self.FOCUS.get(self.normalize(discipline), {})
        return tuple(focus for focus in self.FOCUS_KEYWORDS if focus in allowed)

    def detect_focuses(self, discipline: str, context: str = "") -> Tuple[str, ...]:
        """Every branch whose keywords appear in the course/topic text.

        「电路与信号系统」 must get both the circuit and the signal rows, so all
        hits are merged instead of stopping at the first one.
        """
        disc = self.normalize(discipline)
        if disc == "neutral" or not (context or "").strip():
            return ()
        low = str(context).lower()
        return tuple(focus for focus in self.focuses(disc)
                     if any(word in low for word in self.FOCUS_KEYWORDS[focus]))

    def areas_for(self, discipline: str, context: str = "") -> Tuple[str, ...]:
        selected = {entry.area for entry in self.select(discipline, context)}
        return tuple(area for area in NotationTable.AREA_ORDER if area in selected)


class NotationConvention:
    """Runtime facade: resolve the data file, load the table, render the writer section."""

    RELATIVE_PATH = os.path.join("notation", "global_symbols.json")
    # A missing file or a broken profile would otherwise log on every compose.
    _WARNED: set[str] = set()

    def __init__(self, runtime_dir: str) -> None:
        self.runtime_dir = str(runtime_dir or "")

    def path(self) -> str:
        candidates = []
        if self.runtime_dir:
            candidates.append(os.path.join(self.runtime_dir, self.RELATIVE_PATH))
        # Source-tree fallback: plugin/tm/services/notation.py -> plugin/runtime/notation/...
        candidates.append(os.path.abspath(os.path.join(
            os.path.dirname(__file__), "..", "..", "runtime", self.RELATIVE_PATH)))
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate
        return ""

    @classmethod
    def warn_once(cls, key: str, message: str, *args: Any) -> None:
        if key in cls._WARNED:
            return
        cls._WARNED.add(key)
        log.warning(message, *args)

    def table(self) -> Optional[NotationTable]:
        path = self.path()
        if not path:
            self.warn_once(f"missing:{self.runtime_dir}",
                           "全局符号表缺失：runtime_dir=%s", self.runtime_dir or "-")
            return None
        try:
            return NotationTable.load(path)
        except Exception as exc:  # noqa: BLE001 - a bad table must not break the writer
            self.warn_once(f"load:{path}", "全局符号表加载失败（%s）：%s", path, exc)
            return None

    def prompt(self, discipline: str, context: str = "") -> str:
        table = self.table()
        if table is None:
            return ""
        # The data file may fall back to the packaged copy while ``runtime_dir`` has no prompts
        # directory; render with the packaged prompt text in that case too.
        prompt_runtime = (self.runtime_dir
                          if os.path.isdir(os.path.join(self.runtime_dir, "prompts")) else "")
        try:
            return table.render(discipline, context, runtime_dir=prompt_runtime)
        except Exception as exc:  # noqa: BLE001 - a bad profile must not break the writer either
            self.warn_once(f"render:{table.source}:{discipline}",
                           "全局符号表渲染失败（%s，学科 %s）：%s",
                           table.source or "-", discipline, exc)
            return ""
