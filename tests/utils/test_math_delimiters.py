"""Synthetic delimiter regressions shared with the tutor scanner."""

import pytest

from deeptutor.utils.math_delimiters import normalize_double_delimiters

pytestmark = pytest.mark.no_account


@pytest.mark.parametrize(
    ("source", "expected", "count"),
    [
        (r"Take \\(x+1\\) and \\[y=2\\].", r"Take \(x+1\) and \[y=2\].", 4),
        (r"\\(x\\)\\(y\\)\\[z\\]", r"\(x\)\(y\)\[z\]", 6),
        (r"Take \\(x\) and \(y\\).", r"Take \(x\) and \(y\).", 2),
        (r"Keep \(x\) and \[y\] and $z$.", r"Keep \(x\) and \[y\] and $z$.", 0),
        ("", "", 0),
        (r"\\(x", r"\\(x", 1),
        (r"x\\)", r"x\\)", 1),
        (r"\\(x\\]", r"\\(x\\]", 2),
        (r"\\(x\\]y\\) then \\(z\\)", r"\\(x\\]y\\) then \(z\)", 5),
        (r"\\\(x\\\)", r"\\\(x\\\)", 0),
        (r"$\text{\\(literal\\)}$", r"$\text{\\(literal\\)}$", 0),
        (r"\(\text{\\[literal\\]}\)", r"\(\text{\\[literal\\]}\)", 2),
        (r"<!-- \\(comment\\) --> \\(x\\)", r"<!-- \\(comment\\) --> \(x\)", 2),
        (
            "由此可得 "
            + r"\\(x+y\\)"
            + " 成立。\n\n"
            + r"\\[\begin{bmatrix}1&2\\(3)&4\\[2pt]5&6\end{bmatrix}\\]",
            "由此可得 "
            + r"\(x+y\)"
            + " 成立。\n\n"
            + r"\[\begin{bmatrix}1&2\\(3)&4\\[2pt]5&6\end{bmatrix}\]",
            4,
        ),
    ],
)
def test_delimiter_scanner(source, expected, count):
    assert normalize_double_delimiters(source) == (expected, count)
    assert normalize_double_delimiters(expected)[0] == expected


@pytest.mark.parametrize("environment", ["bmatrix", "align", "cases", "aligned", "custom"])
@pytest.mark.parametrize(
    ("left", "right", "canonical_left", "canonical_right", "count"),
    [
        ("", "", "", "", 0),
        ("$", "$", "$", "$", 0),
        ("$$", "$$", "$$", "$$", 0),
        (r"\[", r"\]", r"\[", r"\]", 0),
        (r"\\[", r"\\]", r"\[", r"\]", 2),
    ],
)
def test_environment_row_breaks_are_verbatim(
    environment,
    left,
    right,
    canonical_left,
    canonical_right,
    count,
):
    body = (
        r"\begin{" + environment + r"}(1)&2\\(3)&4\\[2pt](5)&6"
        r"\begin{matrix}a\\(b)\end{matrix}\end{" + environment + "}"
    )
    expected = canonical_left + body + canonical_right
    assert normalize_double_delimiters(left + body + right) == (expected, count)
    assert normalize_double_delimiters(expected)[0] == expected


def test_unclosed_environment_protects_remaining_row_breaks():
    source = r"\\[\begin{bmatrix}1\\(2)\\]"
    assert normalize_double_delimiters(source) == (source, 1)


def test_many_unmatched_openers_do_not_search_repeatedly_for_a_closer():
    source = r"\\(" * 50000
    assert normalize_double_delimiters(source) == (source, 50000)


@pytest.mark.parametrize(
    "code",
    [
        r"`\\(x\\)`",
        r"``backtick ` \\(x\\)``",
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
        "````text\n```\n" + r"\\(code\\)" + "\n````",
        "`code\\` then `" + r"\\(x\\)" + "`",
    ],
)
def test_code_stays_opaque_and_does_not_leak_state(code):
    source = code + "\n\n" + r"\\(y\\)"
    expected = code + "\n\n" + r"\(y\)"
    assert normalize_double_delimiters(source) == (expected, 2)
    assert normalize_double_delimiters(expected)[0] == expected


@pytest.mark.parametrize("prefix", ["Paragraph.\n    ", "Paragraph.\n\t", "   "])
def test_indentation_cannot_interrupt_a_paragraph(prefix):
    assert normalize_double_delimiters(prefix + r"\\(x\\)") == (prefix + r"\(x\)", 2)


def test_escaped_backtick_leaves_following_prose_available_for_repair():
    assert normalize_double_delimiters(r"\`literal \\(x\\)") == (r"\`literal \(x\)", 2)


def test_even_backslash_run_does_not_escape_a_code_opener():
    source = r"\\`\\(x\\)` then \\(y\\)"
    assert normalize_double_delimiters(source) == (r"\\`\\(x\\)` then \(y\)", 2)


@pytest.mark.parametrize("fence", ["~~~", "```", "~~~~", "````"])
@pytest.mark.parametrize(
    ("opening", "body", "closing"),
    [
        ("- ", "  ", "  "),
        ("+ ", "  ", "  "),
        ("* ", "  ", "  "),
        ("1. ", "   ", "   "),
        ("12) ", "    ", "    "),
        ("> ", "> ", "> "),
        ("   > ", "   > ", "   > "),
        ("> - ", ">   ", ">   "),
        ("- > ", "  > ", "  > "),
        ("> > 1. ", "> >    ", "> >    "),
        ("  -   ", "      ", "      "),
        ("\t> ", "\t> ", "\t> "),
    ],
)
def test_container_fences_are_opaque(fence, opening, body, closing):
    code = opening + fence + "tex\n" + body + r"\\(x\\) \\[y\\]" + "\n" + closing + fence
    source = code + "\n\n" + r"\\(outside\\)"
    expected = code + "\n\n" + r"\(outside\)"
    assert normalize_double_delimiters(source) == (expected, 2)
    assert normalize_double_delimiters(expected)[0] == expected


@pytest.mark.parametrize(
    "code",
    [
        r"<pre><code>\\(x\\)</code></pre>",
        "<pre><code>\n" + r"\\(x\\)" + "\n</code></pre>",
        r"<code>\\(x\\) \\[y\\]</code>",
        '<PRE class="sample"><CODE data-note=">">' + r"\\(x\\)" + "</CODE></PRE>",
        "<pre\n class='sample'>\n" + r"\\(x\\)" + "\n</pre>",
        '<code title="\n' + r"\\(attribute\\)" + '\n>">\n' + r"\\(x\\)" + "\n</code>",
        "<pre>\n~~~\n` <!--\n" + r"\\(x\\)" + "\n</pre>",
        "> <pre><code>\n> " + r"\\(x\\)" + "\n> </code></pre>",
    ],
)
def test_html_code_is_opaque_and_prose_after_closing_tag_is_repaired(code):
    source = code + " " + r"\\(outside\\)"
    expected = code + " " + r"\(outside\)"
    assert normalize_double_delimiters(source) == (expected, 2)
    assert normalize_double_delimiters(expected)[0] == expected


def test_unclosed_html_code_protects_remaining_text():
    source = "<pre><code>\n" + r"\\(x\\)" + "\n\n" + r"\\(y\\)"
    assert normalize_double_delimiters(source) == (source, 0)


def test_many_container_markers_and_html_tags_are_scanned_linearly():
    code = "> " * 50000 + "~~~tex\n" + r"\\(x\\)" + "\n~~~\n"
    code += "<pre>" + "<code></code>" * 50000 + r"\\(x\\)" + "</pre>"
    assert normalize_double_delimiters(code + r"\\(y\\)") == (code + r"\(y\)", 2)
