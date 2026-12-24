"""Global notation table, scoped variants, discipline selection, writer switch."""

from __future__ import annotations

import importlib
import json
import logging
import os
from pathlib import Path

import pytest

from plugin.tm.services.notation import (
    NotationConvention,
    NotationEntry,
    NotationSchemaError,
    NotationSelector,
    NotationTable,
    NotationVariant,
)

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "plugin" / "runtime"
TABLE_PATH = RUNTIME / "notation" / "global_symbols.json"
SERVICE_VALVES = ROOT / "service" / "tm_service" / "valves.json"

KEY_ENTRIES = (
    "calc.d", "const.e", "cx.i", "set.subseteq", "set.subsetneq", "num.N", "num.Npos",
    "mat.herm", "mat.adjugate", "mat.conj", "sig.dt", "sig.step", "sig.s", "sig.dB",
    "log.ln", "log.lg", "log.lb", "pr.P", "pr.E", "pr.Var", "pr.Cov",
    "op.prop", "op.asymp", "op.asympeq",
)


def _table() -> NotationTable:
    return NotationTable.load(str(TABLE_PATH))


def _raw() -> dict:
    return json.loads(TABLE_PATH.read_text(encoding="utf-8"))


def _selector() -> NotationSelector:
    return NotationSelector(_table())


def _combos():
    """Every (discipline, context) pair the profiles can produce, base included."""
    selector = _selector()
    for discipline in selector.DISCIPLINES:
        yield discipline, ""
        for focus in selector.focuses(discipline):
            yield discipline, selector.FOCUS_KEYWORDS[focus][0]


def _pipe():
    tp = importlib.import_module("teaching_pipe")
    p = tp.Pipe()
    p.valves.runtime_dir = str(RUNTIME)
    p._log = lambda *a, **k: None
    return p


def _contract(course: str, topic: str, discipline: str) -> dict:
    return {"course": course, "topic": topic,
            "discipline": discipline, "forbidden_scope": "无"}


@pytest.fixture(autouse=True)
def _reset_warn_once():
    NotationConvention._WARNED.clear()
    yield
    NotationConvention._WARNED.clear()


# ── schema ──────────────────────────────────────────────────────────────

def test_table_schema_has_required_fields_and_only_allowed_keys():
    raw = _raw()
    assert raw["schema_version"] == 1
    rows = raw["entries"]
    assert rows, "table must not be empty"
    ids = {row["id"] for row in rows}
    assert set(KEY_ENTRIES) <= ids
    assert len(ids) == len(rows), "duplicate ids"
    for row in rows:
        assert set(row) <= NotationEntry.ALLOWED_KEYS, (row["id"], set(row))
        for key in ("id", "area", "concept", "latex_global", "standard_ref"):
            assert str(row.get(key) or "").strip(), (key, row)
        assert row["area"] in NotationTable.AREA_ORDER
        assert "\n" not in row["concept"] and "\n" not in row["latex_global"]
        assert "；" not in row["concept"]  # renderer joins items with ；
        assert len(row["concept"]) <= NotationTable.MAX_CONCEPT_CHARS
        assert len(row["standard_ref"]) <= NotationTable.MAX_REF_CHARS
        for variant in row.get("variants") or []:
            assert set(variant) == {"latex", "scope"}, (row["id"], variant)
            assert variant["scope"] in NotationVariant.SCOPES, (row["id"], variant)
            assert variant["latex"].strip()
    assert NotationTable(raw).validate().source == ""


@pytest.mark.parametrize("row", [
    {"id": "x.y", "concept": "c", "latex_global": "x", "standard_ref": "无"},          # no area
    {"id": "x.y", "area": "operations", "concept": "c", "latex_global": "x",
     "standard_ref": "无", "note": "prose"},                                          # unknown key
    {"id": "x.y", "area": "operations", "concept": "c", "latex_global": "x",
     "standard_ref": "无", "variants": ["x'"]},                                       # bare string
    {"id": "x.y", "area": "operations", "concept": "c", "latex_global": "x",
     "standard_ref": "无", "variants": [{"latex": "x'", "scope": "everywhere"}]},     # open scope
    {"id": "x.y", "area": "operations", "concept": "c", "latex_global": "x",
     "standard_ref": "无", "variants": [{"latex": "x'"}]},                            # no scope
    {"id": "x.y", "area": "operations", "concept": "c", "latex_global": "x",
     "standard_ref": "无", "reserved": "yes"},                                        # non-bool
])
def test_bad_schema_is_rejected(row):
    with pytest.raises(NotationSchemaError):
        NotationTable({"schema_version": 1, "entries": [row]})


def test_simeq_is_a_variant_of_exactly_one_entry():
    owners = [e.id for e in _table().entries
              if any("\\simeq" in v.latex for v in e.variants)]
    assert owners == ["op.asymp"]


# ── The table's choices, one assertion group per row ──────────────────────────────

def test_d_e_i_are_italic_and_upright_forms_are_scoped():
    table = _table()
    assert table.entry("calc.d").latex_global == "d"
    assert table.entry("const.e").latex_global == "e"
    assert table.entry("cx.i").latex_global == "i"
    assert "斜体" in table.entry("calc.d").concept and "斜体" in table.entry("const.e").concept
    assert table.entry("cx.i").concept == "虚数单位"      # no typeface claim: engineering uses j
    assert table.entry("calc.d").scope_of("\\mathrm{d}") == "book:probability"
    assert table.entry("calc.indef").scope_of("\\int f(x)\\,\\mathrm{d}x") == "book:probability"
    assert table.entry("const.e").scope_of("\\mathrm{e}") == "iso"
    assert table.entry("cx.i").scope_of("\\mathrm{i}") == "iso"
    assert table.latex_for("cx.i", "engineering") == "j"


def test_inclusion_symbols_and_book_scoped_subset():
    table = _table()
    assert table.entry("set.subseteq").latex_global == "B \\subseteq A"
    assert table.entry("set.subsetneq").latex_global == "B \\subsetneq A"
    assert table.entry("set.subseteq").scope_of("B \\subset A") == "book:*"
    assert table.entry("set.subsetneq").scope_of("B \\subset A") == "book:*"


def test_naturals_include_zero_and_positive_integers_use_star():
    table = _table()
    assert table.entry("num.N").latex_global == "\\mathbb{N} = \\{0, 1, 2, \\dots\\}"
    assert table.entry("num.Npos").latex_global == "\\mathbb{N}^{*}"
    assert table.entry("num.Npos").scope_of("\\mathbb{N}_{+}") == "zh"
    assert table.entry("num.N").scope_of("\\mathbb{N} = \\{1, 2, \\dots\\}") == "book:math"


def test_adjoint_is_global_and_every_a_star_is_scoped():
    table = _table()
    assert table.entry("mat.herm").latex_global == "\\mathbf{A}^{\\mathrm{H}}"
    assert table.entry("mat.adjugate").latex_global == "\\operatorname{adj}\\mathbf{A}"
    # A* never means "conjugate transpose" globally: each occurrence carries a scope.
    assert table.entry("mat.herm").scope_of("\\mathbf{A}^{*}") == "book:math"
    assert table.entry("mat.adjugate").scope_of("\\mathbf{A}^{*}") == "zh"
    assert table.entry("mat.conj").scope_of("\\mathbf{A}^{*}") == "discipline:physics"
    assert table.entry("mat.herm").scope_of("\\mathbf{A}^{\\dagger}") == "discipline:physics"
    assert not table.entry("mat.herm").overrides
    text = table.render("math", "线性代数")
    assert "$\\mathbf{A}^{\\mathrm{H}}$" in text and "$\\operatorname{adj}\\mathbf{A}$" in text


def test_engineering_discrete_time_uses_brackets():
    table = _table()
    assert table.entry("sig.dt").latex_global == "x_n"
    assert table.latex_for("sig.dt", "engineering") == "x[n]"
    assert table.entry("sig.dt").scope_of("x(n)") == "book:dsp"
    assert table.entry("sig.dt").scope_of("x[n]") == "discipline:engineering"
    assert "ISO 80000-2:2019 2-19.3" in table.entry("sig.dt").standard_ref


def test_conflict_choices_outside_the_five_row_table():
    table = _table()
    assert table.entry("sig.step").latex_global == "u(t)"
    assert {"H(t)", "\\varepsilon(t)"} <= set(table.entry("sig.step").variant_latex())
    assert table.entry("sig.step").scope_of("\\vartheta(t)") == "iso"
    # The logarithm row: ln / lg / log_2, with log_10 as a variant.
    assert table.entry("log.ln").latex_global == "\\ln x"
    assert table.entry("log.lg").latex_global == "\\lg x"
    assert "\\log_{10} x" in table.entry("log.lg").variant_latex()
    assert table.entry("log.lb").latex_global == "\\log_2 x"
    for entry in table.entries:
        assert "\\lg x" not in entry.variant_latex(), entry.id
    assert table.entry("sig.dB").latex_global.startswith("10\\lg(")
    assert table.entry("pr.P").latex_global == "P(A)"
    assert table.entry("pr.E").latex_global == "E[X]"
    assert table.entry("pr.Var").latex_global == "\\operatorname{Var}(X)"
    assert table.entry("pr.Cov").latex_global == "\\operatorname{Cov}(X, Y)"
    assert table.entry("op.prop").latex_global == "a \\propto b"
    assert table.entry("op.asymp").latex_global == "f(x) \\sim g(x)"
    assert table.entry("op.asympeq").latex_global == "f(x) \\asymp g(x)"
    assert table.latex_for("sig.s", "engineering") == "s = \\sigma + j\\omega"
    assert table.latex_for("sig.ft", "engineering").startswith("X(j\\omega)")
    assert table.entry("pr.stdnormal").standard_ref == "GB/T 3358.1-2009 2.51"


def test_engineering_laplace_and_z_overrides_carry_their_limits():
    table = _table()
    assert table.latex_for("sig.laplace", "engineering") == \
        "X(s) = \\int_{-\\infty}^{\\infty} x(t)e^{-st}\\,dt"
    assert table.latex_for("sig.ztrans", "engineering") == \
        "X(z) = \\sum_{n=-\\infty}^{\\infty} x[n]z^{-n}"
    assert table.entry("sig.laplace").scope_of(
        "X(s) = \\int_{0^-}^{\\infty} x(t)e^{-st}\\,dt") == "book:circuits"
    assert table.entry("sig.ztrans").scope_of(
        "X(z) = \\sum_{n=0}^{\\infty} x[n]z^{-n}") == "book:circuits"


# ── discipline selection and overrides ─────────────────────────────────

def test_neutral_selects_only_basic_areas():
    table = _table()
    ids = set(table.ids_for("neutral"))
    assert {"set.subseteq", "set.subsetneq", "num.N", "op.defeq"} <= ids
    assert not any(i.startswith(("sig.", "cx.", "mat.", "pr.")) for i in ids)
    assert set(_selector().areas_for("neutral")) == {"sets_logic", "number_sets", "operations"}


def test_unknown_discipline_falls_back_to_neutral():
    table = _table()
    assert table.ids_for("astrology") == table.ids_for("neutral")
    assert table.ids_for("MEDICINE:clinical") == table.ids_for("medical")


def test_every_profile_and_focus_stays_inside_its_area_map():
    table = _table()
    selector = NotationSelector(table)
    for discipline, context in _combos():
        selected = {entry.area for entry in table.select(discipline, context)}
        assert selected <= set(selector.AREA_MAP[discipline]), (discipline, context)
    for discipline in selector.DISCIPLINES:
        everything = " ".join(word for focus in selector.focuses(discipline)
                              for word in selector.FOCUS_KEYWORDS[focus])
        selected = {entry.area for entry in table.select(discipline, everything)}
        assert selected <= set(selector.AREA_MAP[discipline]), discipline


def test_base_profiles_carry_no_specialist_rows():
    selector = _selector()
    assert not any(i.startswith("sig.") for i in selector.base_ids("engineering"))
    for discipline in ("engineering", "cs", "physics", "chemistry", "medical"):
        assert not any(i.startswith("pr.") for i in selector.base_ids(discipline)), discipline
    for discipline in selector.DISCIPLINES:
        base = selector.base_ids(discipline)
        assert len(base) == len(set(base)), discipline
        for focus in selector.focuses(discipline):
            ids = selector.focus_ids(discipline, focus)
            assert len(ids) == len(set(ids)), (discipline, focus)


def test_every_entry_is_reachable_or_explicitly_reserved():
    table = _table()
    seen = set()
    for discipline, context in _combos():
        seen.update(entry.id for entry in table.select(discipline, context))
    dead = [e.id for e in table.entries if e.id not in seen and not e.reserved]
    assert not dead, f"unreachable entries: {dead}"


def test_engineering_overrides_imaginary_unit_discrete_time_and_fourier():
    table = _table()
    assert table.latex_for("cx.i", "engineering") == "j"
    assert table.latex_for("cx.i", "math") == "i"
    assert table.latex_for("sig.dt", "math") == "x_n"
    text = table.render("engineering", "信号与系统")
    assert "$j$" in text and "$x[n]$" in text and "$X(j\\omega)" in text
    assert "$i$" not in text


def test_area_override_is_the_same_through_lookup_and_render():
    table = _table()
    assert table.latex_for("pr.indicator", "math") == "\\mathbf{1}_A"
    assert "$\\mathbf{1}_A$" in table.render("math", "概率论")
    assert table.entry("pr.indicator").latex_global == "\\chi_A"


# ── focus detection merges every hit ───────────────────────────────────

def test_focus_merges_all_hits_and_keeps_table_order():
    table = _table()
    selector = NotationSelector(table)
    assert set(selector.detect_focuses("engineering", "电路与信号系统")) == {"circuits", "signals"}
    ids = table.ids_for("engineering", "电路与信号系统")
    assert {"sig.laplace", "sig.ztrans", "sig.dtft", "sig.H", "cx.phasor"} <= set(ids)
    assert len(ids) == len(set(ids))
    order = {entry.id: n for n, entry in enumerate(table.entries)}
    assert list(ids) == sorted(ids, key=order.get)


def test_communication_courses_get_the_communication_rows():
    table = _table()
    ids = set(table.ids_for("engineering", "通信原理"))
    assert {"sig.dB", "sig.snr", "sig.psd", "sig.energy", "sig.bandwidth", "sig.analytic"} <= ids
    for context in ("调制与解调", "带宽与信噪比", "数字信号处理", "DSP 滤波器"):
        assert NotationSelector(table).detect_focuses("engineering", context)


def test_math_and_physics_signals_focus_include_laplace_and_step():
    table = _table()
    for discipline in ("math", "physics"):
        ids = set(table.ids_for(discipline, "拉普拉斯变换"))
        assert {"sig.laplace", "sig.step"} <= ids, discipline


def test_specialist_rows_arrive_only_with_their_focus():
    table = _table()
    generic = set(table.ids_for("engineering"))
    signals = set(table.ids_for("engineering", "傅里叶变换与滤波器"))
    assert "sig.ft" not in generic and "sig.ft" in signals
    chemistry = set(table.ids_for("chemistry"))
    statistics = set(table.ids_for("chemistry", "数理统计"))
    assert not any(i.startswith("pr.") for i in chemistry)
    assert {"pr.hyp", "pr.normal", "pr.samplemean"} <= statistics


# ── prompt wording and length ───────────────────────────────────────────

def test_prompt_points_at_source_excerpts_not_at_an_unknown_book():
    text = _table().render("math", "线性代数")
    assert "Where a source excerpt writes one differently" in text
    assert "the textbook writes …; below, …" in text
    assert "所读书籍" not in text


BASE_CASES = [(d, "") for d in NotationSelector.DISCIPLINES]
FOCUS_CASES = [
    ("math", "线性代数"), ("math", "概率论"), ("math", "复变函数"), ("math", "数学分析"),
    ("math", "集合论"), ("math", "特殊函数"), ("math", "测度论"),
    ("engineering", "信号与系统"), ("engineering", "电路分析"), ("engineering", "通信原理"),
    ("engineering", "数字信号处理"), ("engineering", "线性代数"),
    ("cs", "机器学习"), ("cs", "概率论"),
    ("physics", "量子力学"), ("physics", "傅里叶光学"),
    ("chemistry", "统计"), ("medical", "统计"),
]
MERGED_CASES = [
    ("engineering", "电路与信号系统"), ("engineering", "数字信号处理与通信系统"),
    ("cs", "机器学习 概率"), ("physics", "量子力学 矩阵"),
]


@pytest.mark.parametrize("discipline,focus", BASE_CASES)
def test_base_prompt_stays_within_budget(discipline, focus):
    text = _table().render(discipline, focus)
    assert text.startswith("# Course notation")
    assert _table().estimate_tokens(text) <= 550, discipline


@pytest.mark.parametrize("discipline,focus", FOCUS_CASES)
def test_single_branch_prompt_stays_within_budget(discipline, focus):
    text = _table().render(discipline, focus)
    assert _table().estimate_tokens(text) <= 700, (discipline, focus)


@pytest.mark.parametrize("discipline,focus", MERGED_CASES)
def test_merged_branch_prompt_stays_within_budget(discipline, focus):
    text = _table().render(discipline, focus)
    assert _table().estimate_tokens(text) <= 850, (discipline, focus)


# ── runtime facade: missing file, broken profile, cache ─────────────────

def test_convention_finds_runtime_file_and_renders():
    convention = NotationConvention(str(RUNTIME))
    assert convention.path().endswith("global_symbols.json")
    assert convention.prompt("math", "线性代数").startswith("# Course notation")


def test_convention_falls_back_to_the_packaged_table(tmp_path):
    # A runtime_dir without the data file still resolves the source-tree copy.
    assert NotationConvention(str(tmp_path / "nope")).prompt("math").startswith("# Course notation")


def test_missing_table_warns_once_and_returns_empty(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(NotationConvention, "path", lambda self: "")
    with caplog.at_level(logging.WARNING, logger="teaching_manifold"):
        assert NotationConvention(str(tmp_path)).prompt("math") == ""
        assert NotationConvention(str(tmp_path)).prompt("math") == ""
    assert len([r for r in caplog.records if "全局符号表缺失" in r.getMessage()]) == 1


def test_broken_profile_falls_back_to_empty_and_warns_once(monkeypatch, caplog):
    broken = {d: dict(f) for d, f in NotationSelector.FOCUS.items()}
    broken["chemistry"]["statistics"] = ("pr.does_not_exist",)
    monkeypatch.setattr(NotationSelector, "FOCUS", broken)
    convention = NotationConvention(str(RUNTIME))
    with caplog.at_level(logging.WARNING, logger="teaching_manifold"):
        assert convention.prompt("chemistry", "统计") == ""
        assert convention.prompt("chemistry", "统计") == ""
    assert len([r for r in caplog.records if "渲染失败" in r.getMessage()]) == 1
    # other disciplines keep working while one profile is broken
    assert convention.prompt("math", "线性代数").startswith("# Course notation")


def test_cache_key_includes_size_so_same_mtime_still_reloads(tmp_path):
    path = tmp_path / "global_symbols.json"
    path.write_text(TABLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    stamp = os.stat(path).st_mtime
    first = NotationTable.load(str(path))
    assert NotationTable.load(str(path)) is first          # unchanged file -> cached
    raw = _raw()
    raw["decision"] = "edited"
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n\n", encoding="utf-8")
    os.utime(path, (stamp, stamp))                          # cp -p style replacement
    second = NotationTable.load(str(path))
    assert second is not first and second.decision == "edited"


# ── writer switch ───────────────────────────────────────────────────────

def test_writer_switch_defaults_on_and_service_valve_is_explicit():
    p = _pipe()
    assert p.valves.inject_global_notation is True
    assert json.loads(SERVICE_VALVES.read_text(encoding="utf-8"))["inject_global_notation"] is True
