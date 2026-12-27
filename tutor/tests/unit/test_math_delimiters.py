"""Delimiter repair preserves mathematical row breaks and uncertain boundaries."""

import pytest

from tm.services.math_delimiters import normalize_double_delimiters, repair_display_mismatches

SCANNER_CASES = [
    (r"Take \\(x+1\\) and \\[y=2\\].", r"Take \(x+1\) and \[y=2\].", 4),
    (r"Take \\(x\) and \(y\\).", r"Take \(x\) and \(y\).", 2),
    (r"Keep \(x\) and \[y\] and $z$.", r"Keep \(x\) and \[y\] and $z$.", 0),
    (r"\\(x", r"\\(x", 1),
    (r"x\\)", r"x\\)", 1),
    (r"\\(x\\]", r"\\(x\\]", 2),
    (r"\\(x\\]y\\) then \\(z\\)", r"\\(x\\]y\\) then \(z\)", 5),
    (r"\\\(x\\\)", r"\\\(x\\\)", 0),
    (r"$\text{\\(literal\\)}$", r"$\text{\\(literal\\)}$", 0),
    (r"\(\text{\\[literal\\]}\)", r"\(\text{\\[literal\\]}\)", 2),
    (r"`\\(code\\)` then \\(x\\)", r"`\\(code\\)` then \(x\)", 2),
    ("```text\n" + r"\\(code\\)" + "\n```\n" + r"\\(x\\)",
     "```text\n" + r"\\(code\\)" + "\n```\n" + r"\(x\)", 2),
    ("~~~text\n" + r"\\(code\\)" + "\n~~~~\n" + r"\\(x\\)",
     "~~~text\n" + r"\\(code\\)" + "\n~~~~\n" + r"\(x\)", 2),
    ("````text\n```\n" + r"\\(code\\)" + "\n", "````text\n```\n" + r"\\(code\\)" + "\n", 0),
    (r"<!-- \\(comment\\) --> \\(x\\)", r"<!-- \\(comment\\) --> \(x\)", 2),
]

PRESENTATION_CASES = [
    (r"\(x\\)", "$x$"),
    (r"\\(x\)", "$x$"),
    (r"\\(x\\)", "$x$"),
    (r"\[x\\]", "$$\nx\n$$"),
    ("\\[x\n\ny\\\\]", "$$\nx\n\ny\n$$"),
    (r"\(a\)\(b\\)", "$a$ $b$"),
    (r"$a$\(b\\)$c$", "$a$ $b$ $c$"),
]

UNCERTAIN_CASES = [
    r"\alpha \neq 0\\)",
    r"\boldsymbol{u} = (1, 0)^{\mathrm{T}}\\)",
    r"\$x''' - 3x'' + 3x' - x = 0\\)",
    r"\(x\\] y\\)",
    r"\(a \(b\) x\\)",
    r"\(x$y$\)",
    r"\(x$\\)",
    "\\(x\n\n y\\\\)",
    "\\(x\n```text\ncode\n```\ny\\\\)",
    r"\(x `code` y\\)",
    r"\(x <!-- comment --> y\\)",
]

CODE_CASES = [
    r"\`literal `\\(x\\)`",
    "`orphan\n\n" + r"`\\(x\\)`",
    "`orphan\r\n \t\r\n" + r"`\\(x\\)`",
    '    print("' + r"\\(x\\)" + '")',
    '\tprint("' + r"\\(x\\)" + '")',
    '   \tprint("' + r"\\(x\\)" + '")',
    'Paragraph.\n\n    print("' + r"\\(x\\)" + '")',
    "    code\n\n\t" + r"\\(x\\)",
    "    code\n    " + r"\\(x\\)",
    "`orphan\n```python\n" + r"\\(x\\)" + "\n```",
    "  ~~~python\n" + r"\\[x\\]" + "\n  ~~~~",
    # Backslashes inside code spans cannot escape a closing backtick.
    "`code\\` then `" + r"\\(x\\)" + "`",
    r"`\(x\\)`",
    "``code\n" + r"\\(x\\)" + "``",
    "```latex\n" + r"\(x\\)" + "\n```",
    "~~~latex\n" + r"\\(x\\)" + "\n~~~",
    "    " + r"\(x\\)",
]


@pytest.mark.parametrize(("source", "expected", "count"), SCANNER_CASES)
def test_delimiter_scanner(source, expected, count):
    assert normalize_double_delimiters(source) == (expected, count)
    assert normalize_double_delimiters(expected)[0] == expected


@pytest.mark.parametrize("environment", ["bmatrix", "align", "cases", "aligned", "custom"])
@pytest.mark.parametrize(("left", "right", "canonical_left", "canonical_right", "count"), [
    ("", "", "", "", 0),
    ("$", "$", "$", "$", 0),
    ("$$", "$$", "$$", "$$", 0),
    (r"\[", r"\]", r"\[", r"\]", 0),
    (r"\\[", r"\\]", r"\[", r"\]", 2),
])
def test_environment_row_breaks_followed_by_brackets_are_verbatim(
    environment, left, right, canonical_left, canonical_right, count,
):
    body = (r"\begin{" + environment + r"}(1)&2\\(3)&4\\[2pt](5)&6"
            r"\begin{matrix}a\\(b)\end{matrix}\end{" + environment + "}")
    assert normalize_double_delimiters(left + body + right) == (
        canonical_left + body + canonical_right, count)


def test_unclosed_environment_protects_the_remaining_row_breaks():
    source = r"\\[\begin{bmatrix}1\\(2)\\]"
    assert normalize_double_delimiters(source) == (source, 1)


def test_many_unmatched_openers_do_not_search_repeatedly_for_a_closer():
    source = r"\\(" * 50000
    assert normalize_double_delimiters(source) == (source, 50000)


@pytest.mark.parametrize("code", CODE_CASES)
def test_reviewer_code_inputs_are_opaque_and_do_not_leak_state(code):
    source = code + "\n\n" + r"\\(y\\)"
    assert normalize_double_delimiters(source) == (code + "\n\n" + r"\(y\)", 2)


@pytest.mark.parametrize("prefix", ["Paragraph.\n    ", "Paragraph.\n\t", "   "])
def test_indentation_cannot_interrupt_a_paragraph_or_start_code_below_four_columns(prefix):
    assert normalize_double_delimiters(prefix + r"\\(x\\)") == (prefix + r"\(x\)", 2)


def test_escaped_backtick_leaves_following_prose_available_for_repair():
    source = r"\`literal \\(x\\)"
    assert normalize_double_delimiters(source) == (r"\`literal \(x\)", 2)


def test_even_backslash_run_does_not_escape_a_code_opener():
    source = r"\\`\\(x\\)` then \\(y\\)"
    assert normalize_double_delimiters(source) == (r"\\`\\(x\\)` then \(y\)", 2)


def test_quoted_literal_mentions_follow_existing_single_backslash_behavior():
    from tm.services import presentation

    source = r"Use '\\(' to open and '\\)' to close."
    single = r"Use '\(' to open and '\)' to close."
    repaired, count = normalize_double_delimiters(source)
    assert (repaired, count) == (single, 2)
    assert presentation.normalize(repaired) == presentation.normalize(single)


@pytest.mark.parametrize(("source", "expected"), PRESENTATION_CASES)
def test_presentation_uses_confirmed_pairs(source, expected):
    assert normalize_double_delimiters(source, dollars=True)[0].strip("\n") == expected


@pytest.mark.parametrize("source", UNCERTAIN_CASES)
@pytest.mark.parametrize("dollars", [False, True])
def test_uncertain_boundaries_are_never_invented_or_consumed(source, dollars):
    assert normalize_double_delimiters(source, dollars=dollars)[0] == source


@pytest.mark.parametrize("code", CODE_CASES)
def test_dollar_serialization_preserves_code(code):
    source = code + "\n\n" + r"\(y\\)"
    assert normalize_double_delimiters(source, dollars=True)[0] == code + "\n\n$y$"


REVIEW_CASES = [
    (r"Price $5; compute \(x+1\).", "Price $5; compute $x+1$."),
    (r"Price $ 5; compute \(x+1\).", "Price $ 5; compute $x+1$."),
    (r"Literal $orphan; compute \(x+1\).", "Literal $orphan; compute $x+1$."),
    (r"Price $5 and $10; compute \(x+1\).", "Price $5 and $10; compute $x+1$."),
    ("$orphan\n\n" + r"\(x+1\).", "$orphan\n\n$x+1$."),
    ("$$orphan\n\n" + r"\(x+1\).", "$$orphan\n\n$x+1$."),
    (r"\(a \(b\) \(c\) d\)", r"\(a \(b\) \(c\) d\)"),
    (r"\\(a \\(b\\) \\(c\\) d\\)", r"\\(a \\(b\\) \\(c\\) d\\)"),
    (r"\(a \[b\] \(c\) d\) then \(z\)", r"\(a \[b\] \(c\) d\) then $z$"),
    (r"`literal $$x$$ then \(y\)", "`literal $$x$$ then $y$"),
    (r"``literal ` then \(y\)", "``literal ` then $y$"),
    ("`literal\n" + r"\(y\)", "`literal\n$y$"),
    ("`literal\n\n" + r"\(y\)`", "`literal\n\n$y$`"),
    (r"$a \(literal\)$ then \(y\)", r"$a \(literal\)$ then $y$"),
    ("$a\n" + r"\(literal\)$ then \(y\)", "$a\n" + r"\(literal\)$ then $y$"),
    (r"Literal $a\$ then \(y\)", r"Literal $a\$ then $y$"),
]


@pytest.mark.parametrize(("source", "expected"), REVIEW_CASES)
def test_review_regressions(source, expected):
    assert normalize_double_delimiters(source, dollars=True)[0] == expected


def test_currency_does_not_block_later_repair_or_cross_a_paragraph():
    source = "$orphan\n\nPrice $5; compute " + r"\\(x+1\\)."
    expected = "$orphan\n\nPrice $5; compute " + r"\(x+1\)."
    assert normalize_double_delimiters(source) == (expected, 2)


@pytest.mark.parametrize("dollars", [False, True])
def test_normalization_is_idempotent_over_corpus_and_paragraph_combinations(dollars):
    corpus = [value for case in SCANNER_CASES + PRESENTATION_CASES + REVIEW_CASES
              for value in case[:2]]
    corpus += UNCERTAIN_CASES + CODE_CASES
    # Exercise state recovery as well as each individual input.
    for source in corpus + [left + "\n\n" + right for left in corpus for right in corpus]:
        normalized = normalize_double_delimiters(source, dollars=dollars)[0]
        assert normalize_double_delimiters(normalized, dollars=dollars)[0] == normalized, source


@pytest.mark.parametrize(("source", "expected"), [
    # Currency dollar is not an inline math opener.
    (r"Price $5; compute \(x+1\).", "Price $5; compute $x+1$."),
    # Closing one nested pair must not reopen the still-open outer pair.
    (r"\\(a \\(b\\) \\(c\\) d\\)", r"\\(a \\(b\\) \\(c\\) d\\)"),
    # An unmatched backtick does not open a code span, so one pass suffices.
    (r"`literal $$x$$ then \(y\)", "`literal\n\n$$\nx\n$$\n\n then $y$"),
])
def test_review_inputs_through_presentation_are_stable(source, expected):
    from tm.services import presentation

    once = presentation.normalize(source)
    assert once == expected
    assert presentation.normalize(once) == once


def test_closer_index_is_shared_per_paragraph_not_copied_per_line():
    runs = " ".join("`" * size for size in range(1, 401))
    source = "x\n" * 80000 + runs + "\n" + r"\\(y\\)"
    repaired, count = normalize_double_delimiters(source)
    assert repaired.endswith(r"\(y\)") and count == 2


@pytest.mark.parametrize("dollars", [False, True])
def test_dollar_inside_code_span_is_not_a_prose_closer(dollars):
    source = r"Literal $orphan `code $foo$` then \\(y\\)"
    expected = (
        r"Literal $orphan `code $foo$` then " + (r"$y$" if dollars else r"\(y\)")
    )
    once = normalize_double_delimiters(source, dollars=dollars)[0]
    assert once == expected
    assert normalize_double_delimiters(once, dollars=dollars)[0] == once


@pytest.mark.parametrize(("source", "expected"), [
    ("$$\nx^2\n\\]", "$$\nx^2\n$$"),
    ("\\[\nx^2\n$$", "\\[\nx^2\n\\]"),
    ("$x$ and \\[ y $$", "$x$ and \\[ y \\]"),
    ("$x$ and \\[ y $$\n\n$$z$$", "$x$ and \\[ y \\]\n\n$$z$$"),
    ("$$\nx\n\\]\n\n$$z$$", "$$\nx\n$$\n\n$$z$$"),
    ("\\[\nx\n$$\n\n\\[z\\]", "\\[\nx\n\\]\n\n\\[z\\]"),
])
def test_repair_display_mismatches_follows_the_opener(source, expected):
    assert repair_display_mismatches(source) == (expected, 1)


def test_repair_display_mismatches_keeps_confirmed_pairs_and_inline_dollars():
    source = "$$\nx\n$$\n\\[\ny\n\\]\ninline $z$"
    assert repair_display_mismatches(source) == (source, 0)


@pytest.mark.parametrize("source", [
    "```text\n$$\ncode\n\\]\n```",
    "`$$ code \\]`",
    "$x$ and \\[ y $$ z $$",
    "$x$ and \\[ y $$\nz\n$$",
])
def test_repair_display_mismatches_keeps_code_and_uncertain_text(source):
    assert repair_display_mismatches(source) == (source, 0)


@pytest.mark.parametrize("source", [
    "$$\nx\\in[0,1\\]\n$$",
    "\\[\nx\n$$\n\\]",
    # Symmetric cases: either display style can occur inside the other.
    "\\[\nx\\in[0,1$$\n\\]",
    "$$\nx\n\\]\n$$",
    # Lookahead also applies within a single line.
    r"$$ x\in[0,1\] $$",
    r"\[ x $$ \]",
])
def test_repair_display_mismatches_preserves_a_later_matching_closer(source):
    assert repair_display_mismatches(source) == (source, 0)


def test_repair_display_mismatches_is_linear_on_mixed_text():
    source = ("prose $x$\n$$\na\n\\]\n\n\\[\nb\n$$\n\n" * 5000)
    repaired, count = repair_display_mismatches(source)
    assert count == 10000
    assert repaired.count("$$") == source.count("$$")
