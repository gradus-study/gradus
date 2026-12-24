# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from deeptutor.services.rag.tm_blocks.latex_norm import normalize_latex


def test_spaced_operatorname_merged_and_counted() -> None:
    out, hits = normalize_latex(r"\operatorname{n u l l}(T)", {"spaced_words"})
    assert out == r"\operatorname{null}(T)"
    assert hits == {"spaced_words": 1}


def test_word_gap_keeps_single_space() -> None:
    out, hits = normalize_latex(r"\mathrm{f o r ~ s o m e}")
    assert out == r"\mathrm{for some}"
    assert hits["spaced_words"] == 2


def test_word_gap_variants() -> None:
    for gap in (r"\ ", r"\,", r"\;", r"\:", r"\quad ", "  ", "~"):
        out, _ = normalize_latex(rf"\text{{a b c{gap}d e f}}", {"spaced_words"})
        assert out == r"\text{abc def}", gap


def test_short_runs_and_digits_are_not_merged() -> None:
    for source in (r"\text{a b}", r"\mathrm{x 1 2}", r"\operatorname{a b}"):
        assert normalize_latex(source, {"spaced_words"}) == (source, {})


def test_real_words_are_left_alone() -> None:
    source = r"\text{if x > 0}"
    out, hits = normalize_latex(source, {"spaced_words"})
    assert out == source
    assert hits == {}


def test_edge_spacing_strips_decoration_only_at_edges() -> None:
    out, hits = normalize_latex(r"\, a \, b \;\!", {"edge_spacing"})
    assert out == r"a \, b"
    assert hits["edge_spacing"] == 3


def test_matrix_suspect_counts_binom_and_single_column() -> None:
    source = r"\binom{n}{k} + \begin{pmatrix} 1 \\ 2 \end{pmatrix}"
    out, hits = normalize_latex(source, {"matrix_suspect"})
    assert out == source
    assert hits["matrix_suspect"] == 2
    ok = r"\begin{pmatrix} 1 & 2 \\ 3 & 4 \end{pmatrix}"
    assert normalize_latex(ok, {"matrix_suspect"})[1] == {}


def test_unbalanced_reports_without_changing() -> None:
    for source in (r"\left( x", r"{a", r"\begin{x} a", "a $ b"):
        out, hits = normalize_latex(source, {"unbalanced"})
        assert out == source
        assert hits["unbalanced"] >= 1, source
    assert normalize_latex(r"\{a\} \left( x \right)", {"unbalanced"})[1] == {}


def test_bare_latex_is_report_only_and_never_rewrites() -> None:
    text = r"Take \frac{a}{b} and $x^{2}$ then x_{1}, \alpha_{i}, \mathbb{F}^{n}."
    out, hits = normalize_latex(text, {"bare_latex"})
    assert out == text
    assert hits["bare_latex"] >= 3


def test_bare_latex_skips_protected_regions_and_odd_dollars() -> None:
    for text in (
        r"in $\frac{a}{b}$ only",
        r"in \(\frac{a}{b}\) only",
        r"in \[\frac{a}{b}\] only",
        r"\begin{align} \frac{a}{b} \end{align}",
        r"price $5 and \frac{a}{b}",
        r"<td>\frac{a}{b}</td>",
        "x" * 2001 + r" \frac{a}{b}",
    ):
        assert normalize_latex(text, {"bare_latex"}) == (text, {}), text


def test_bare_latex_detector_is_linear_on_adversarial_input() -> None:
    import time

    text = " ".join([r"\frac{a}{b}"] * 40) + r" \x{"
    start = time.thread_time()
    for _ in range(10):
        normalize_latex(text, {"bare_latex"})
        normalize_latex(r"\a " * 40 + "{" * 40, {"bare_latex"})
    assert (time.thread_time() - start) / 20 < 0.1


def test_empty_rules_is_identity() -> None:
    source = r"\operatorname{n u l l} \, \binom{a}{b} {"
    assert normalize_latex(source, set()) == (source, {})


def test_edge_spacing_is_linear_on_long_whitespace_runs() -> None:
    import time

    for text in ("x" + " " * 30000 + "y", " " * 30000 + "x" + " " * 30000):
        start = time.thread_time()
        out, _ = normalize_latex(text, {"edge_spacing"})
        assert time.thread_time() - start < 0.1
        assert out.strip() == text.strip()
    assert normalize_latex(r"\quad x \, ", {"edge_spacing"})[0] == "x"
