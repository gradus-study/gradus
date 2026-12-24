"""citation_format, BridgeSource bibliographic fields and render_citations."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]

from plugin.tm.services import citation_format as cf  # noqa: E402
from plugin.tm.services.bridge import BridgeSource  # noqa: E402
from plugin.tm.services.citation_sources import render_citations  # noqa: E402

CIT = re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]")
BOOK = {"kind": "book", "language": "en", "title": "Calculus", "authors": [{"name": "Jane Q. Doe"}],
        "publisher": "Pub", "year": 2001, "publish_place": "Boston"}


@pytest.mark.parametrize("disc,style", [
    ("networking", "ieee"), ("fpga", "ieee"), ("ml_optimization", "ieee"), ("medical_chemistry", "vancouver"),
    ("medical:clinical", "vancouver"), ("Math", "ams"), ("contest", "gbt7714"), ("curriculum", "gbt7714"), ("", "gbt7714")])
def test_discipline_alias_table(disc, style):
    assert cf.citation_style({"language": "en", "title": "X"}, disc) == style


def test_latin_name_forms_and_initials():
    def one(a, style):
        return cf.format_reference(dict(BOOK, authors=[a]), style=style)

    assert one({"name": "Doe, Jane Q."}, "ams").startswith("J. Q. Doe, ")
    assert one({"family": "Smith", "given": "Jean-Pierre"}, "vancouver").startswith("Smith JP. ")
    assert one({"name": "Madonna"}, "gbt7714").startswith("Madonna. ")
    assert one({"name": "Texas Instruments", "org": True}, "ieee").startswith("Texas Instruments, ")
    assert one({"family": "张", "given": "三"}, "gbt7714").startswith("张三. ")


def test_author_joiners_two_and_three_and_et_al_flag():
    two = [{"family": "Smith", "given": "A"}, {"family": "Jones", "given": "B"}]
    three = two + [{"family": "Lee", "given": "C"}]
    assert cf.format_reference(dict(BOOK, authors=two), style="ams").startswith("A. Smith and B. Jones, ")
    assert cf.format_reference(dict(BOOK, authors=three), style="ieee").startswith("A. Smith, B. Jones, and C. Lee, ")
    assert cf.format_reference(dict(BOOK, authors=three), style="vancouver").startswith("Smith A, Jones B, Lee C. ")
    assert "et al." in cf.format_reference(dict(BOOK, authors=two, authors_et_al=True), style="vancouver")
    assert "等" in cf.format_reference(dict(BOOK, language="zh", title="微积分", authors=[{"name": "张三"}], authors_et_al=True), style="gbt7714")


@pytest.mark.parametrize("n,tok", [(2, "2nd ed"), (3, "3rd ed"), (4, "4th ed"), (11, "11th ed"), (22, "22nd ed")])
def test_ordinal_editions(n, tok):
    assert tok in cf.format_reference(dict(BOOK, edition_num=n), style="vancouver")


def test_edition_one_or_invalid_is_omitted():
    for ed in (1, 0, None, "x", ""):
        assert "ed" not in cf.format_reference(dict(BOOK, edition_num=ed), style="gbt7714").split("Boston")[0].split("[M].")[-1]


def test_page_ranges_use_en_dash_except_vancouver_and_gbt():
    paper = {"kind": "paper", "language": "en", "title": "T", "container_short": "J", "volume": "1", "issue": "2",
             "pages": "10-12", "year": 2000}
    assert "10\u201312" in cf.format_reference(paper, style="ams")
    assert "10\u201312" in cf.format_reference(paper, style="ieee")
    assert "10\u201312" in cf.format_reference(paper, style="aps")
    assert "10-12" in cf.format_reference(paper, style="vancouver")
    assert "10-12" in cf.format_reference(paper, style="gbt7714")


def test_ams_uses_short_container_else_full_and_page_only_for_non_papers():
    paper = {"kind": "paper", "language": "en", "title": "T", "container_title": "Journal Long", "container_short": "J Sh",
             "volume": "1", "year": 2000}
    assert "J Sh **1** (2000)" in cf.format_reference(paper, style="ams")
    assert "Journal Long" in cf.format_reference({k: v for k, v in paper.items() if k != "container_short"}, style="ams")
    assert "p. 9" not in cf.format_reference(paper, style="ams", page=9)


def test_note_and_manual_all_styles():
    note = {"kind": "note", "language": "zh", "title": "神经", "authors": [{"name": "某人"}]}
    for style in cf.STYLES:
        out = cf.format_reference(note, style=style)
        assert "神经（笔记）" in out and "某人" not in out
    man = {"kind": "manual", "language": "en", "title": "Guide", "publisher": "Vendor", "year": 2020, "authors": [{"name": "X Y"}]}
    assert cf.format_reference(man, style="ams") == "*Guide*. Vendor, 2020."
    assert cf.format_reference(man, style="vancouver", page=4) == "Guide. Vendor, 2020, p. 4."
    assert cf.format_reference(man, style="gbt7714", page=4) == "Guide[Z]. Vendor, 2020: 4."
    assert cf.format_reference({"kind": "syllabus", "title": "大纲", "year": 2026}, style="gbt7714") == "大纲[Z]. 2026."


def test_loc_appended_for_every_style_and_unknown_style_falls_back():
    for style in cf.STYLES:
        assert cf.format_reference(BOOK, style=style, loc="图2").endswith(" · 图2")
    assert cf.format_reference(BOOK, style="nope") == cf.format_reference(BOOK, style="gbt7714")
    assert cf.format_reference({}, style="ams") == ""


def test_vancouver_paper_without_pages_uses_article_number_and_doi_last():
    paper = {"kind": "paper", "language": "en", "title": "T", "container_short": "J", "volume": "1", "issue": "2",
             "article_number": "e5", "year": 2000, "doi": "10.1/x"}
    out = cf.format_reference(paper, style="vancouver")
    assert out == "T. J. 2000;1(2):e5. doi:10.1/x"


def test_ieee_paper_with_only_title_and_authors_is_clean():
    assert cf.format_reference({"kind": "paper", "title": "Only", "language": "en"}, style="ieee") == '"Only."'
    assert cf.format_reference({"kind": "paper", "title": "Only", "language": "en", "authors": [{"family": "Roe", "given": "R"}]},
                               style="ieee") == 'R. Roe, "Only."'


# ---------------------------------------------------------------- BridgeSource


def _row(**extra):
    row = {"chunk_id": "c", "text": "t", "title": "f.pdf"}
    row.update(extra)
    return BridgeSource.from_row(row)


def test_bridge_book_title_is_stripped_and_bib_copied_and_source_hashable():
    bib = {"title": "T", "authors": [{"family": "F"}]}
    src = _row(book_title="  书名 ", bib=bib)
    assert src.book_title == "书名"
    bib["authors"][0]["family"] = "changed"
    assert src.bib["authors"][0]["family"] == "F"
    hash(src)  # the dict field must not break hashing
    assert _row(bib={"x": 1}) == _row(bib={"x": 2})  # bib is not part of equality


def test_bridge_web_rows_keep_working_with_bib_fields():
    src = _row(source_identity="web", url="https://example.com/a", book_title="x", bib={"title": "y"})
    assert src is not None and src.is_web


# ---------------------------------------------------------------- render_citations


def _render(meta, discipline, text="正文 [c:1]。"):
    owner = SimpleNamespace(_loc_cleanup=lambda loc: (loc or "").strip(" ,;"), CIT_MARK_RE=CIT,
                            _bundle_meta={1: meta}, _log=lambda *args, **kwargs: None)
    return render_citations(owner, text, discipline)


def test_render_bib_ignores_page_zero_and_uses_style_of_run_discipline():
    out = _render({"src": "", "page": 0, "bib": BOOK}, "physics")
    assert out.rstrip().endswith('::ref[J. Q. Doe, \\*Calculus\\* (Pub, Boston, 2001).]{n="1"}\n:::')


def test_render_bib_for_web_source_still_renders_as_web():
    out = _render({"src": "web|https://example.com/x", "page": None, "bib": BOOK}, "math")
    assert out.rstrip().endswith('::ref[example.com（网络）]{n="1"}\n:::')


def test_render_book_title_with_medical_loc_and_no_page():
    out = _render({"src": "书", "page": None, "book_title": "线性代数"}, "medical:x", text="正文 [c:1, 图2]。")
    assert out.rstrip().endswith('::ref[线性代数 · 图2]{n="1"}\n:::')


def test_render_dropped_citation_removes_preceding_space_only():
    out = _render({"src": "书", "page": 1}, "math", text="句子 [c:9]。")
    assert out.startswith("句子。")


def test_render_dropped_citation_keeps_spacing_around_kept_mark():
    out = _render({"src": "书", "page": 1}, "math", text="句子 [c:9] [c:1]。")
    assert out.startswith("句子 :cite[1]。")
    out = _render({"src": "书", "page": 1}, "math", text="句子 [c:1] [c:9]。")
    assert out.startswith("句子 :cite[1]。")


def test_render_dropped_citation_does_not_remove_newline():
    out = _render({"src": "书", "page": 1}, "math", text="句子\n [c:9]。")
    assert out.startswith("句子\n。")


def test_render_non_dict_or_empty_bib_falls_back():
    for bad in ("x", {}, None, 3):
        out = _render({"src": "教材, p.3", "title": "某书", "page": 3, "bib": bad}, "math")
        assert out.rstrip().endswith('::ref[某书, p.3]{n="1"}\n:::')


def test_render_marks_a_discipline_fallback_source_with_its_source_discipline():
    out = _render(
        {
            "src": "",
            "page": 12,
            "bib": BOOK,
            "discipline_fallback": True,
            "source_discipline": {"main": "physics", "fine": "mechanics"},
        },
        "math",
    )
    assert out.rstrip().endswith('（来自物理教材）]{n="1"}\n:::')
    plain = _render({"src": "", "page": 12, "bib": BOOK}, "math")
    assert "来自" not in plain


# ---------------------------------------------------------------- edge cases


def test_bridge_bib_keeps_only_known_keys_with_sane_types():
    raw = {"title": " T ", "year": "2011", "edition_num": 3, "authors": "not a list", "evil": {"x": 1},
           "publisher": 5, "translators": ["Tr", 3, ""], "sources": {"a": "b"}, "authors_et_al": "yes", "volume": 12}
    src = _row(bib=raw)
    assert src.bib == {"title": "T", "year": 2011, "edition_num": 3, "translators": ["Tr"], "volume": "12"}
    good = _row(bib={"authors": [{"family": "F", "given": 3, "x": 1}, "Name Only", 7, {"name": "Org", "org": True}], "authors_et_al": True})
    assert good.bib == {"authors": [{"family": "F"}, {"name": "Name Only"}, {"name": "Org", "org": True}], "authors_et_al": True}
    assert _row(bib={"evil": 1}).bib is None


def test_authors_string_or_garbage_never_iterated_per_character():
    for bad in ("Smith", 5, {"a": 1}, [None, 3]):
        out = cf.format_reference(dict(BOOK, authors=bad), style="gbt7714")
        assert out == "Calculus[M]. Boston: Pub, 2001."


def test_render_falls_back_when_formatting_raises(monkeypatch):
    from plugin.tm.services import citation_sources

    def boom(*a, **k):
        raise RuntimeError("bad record")

    monkeypatch.setattr(citation_sources, "format_reference", boom)
    out = _render({"src": "教材, p.3", "title": "某书", "page": 3, "bib": BOOK, "book_title": "线性代数"}, "math")
    assert out.rstrip().endswith('::ref[线性代数, p.3]{n="1"}\n:::')
    out = _render({"src": "教材, p.3", "title": "某书", "page": 3, "bib": BOOK}, "math")
    assert out.rstrip().endswith('::ref[某书, p.3]{n="1"}\n:::')


def test_reference_title_strips_document_extension_and_never_none():
    out = cf.format_reference({"kind": "other", "language": "zh", "title": "培养方案.docx", "year": 2026}, style="gbt7714")
    assert out == "培养方案[Z]. 2026."
    assert cf.format_reference({"kind": "book", "title": "3 Body Problem", "language": "en"}, style="ams") == "*3 Body Problem*."


def test_gbt_page_without_imprint_and_dangling_audit():
    assert cf.format_reference({"kind": "book", "language": "zh", "title": "书"}, style="gbt7714", page=12) == "书[M]: 12."
    assert cf.format_reference({"kind": "book", "language": "zh", "title": "书", "edition_num": 2}, style="gbt7714", page=12) == "书[M]. 2版: 12."
    assert cf.format_reference({"kind": "manual", "language": "en", "title": "Guide"}, style="gbt7714", page=3) == "Guide[Z]: 3."
    assert cf.format_reference({"kind": "paper", "language": "en", "title": "P", "pages": "5-6"}, style="gbt7714") == "P[J]: 5-6."


def test_all_styles_never_leave_dangling_separators_for_sparse_records():
    base = {"kind": "book", "language": "en", "title": "Sparse"}
    variants = [{}, {"year": 2000}, {"publisher": "P"}, {"publish_place": "X"}, {"edition_num": 3}, {"edition_num": 3, "year": 2000},
                {"authors": [{"family": "Roe"}], "edition_num": 2}, {"publish_place": "X", "year": 1999}]
    bad = re.compile(r",,|\.\.|, \.|\s,|,\.|\s{2}|\s\.|\. :|: \.|; \.|\(\)|\*\*|\[\]|None|, ,|\. ,")
    for style in cf.STYLES:
        for v in variants:
            for page in (None, 7):
                for kind in ("book", "manual", "note", "paper"):
                    bib = dict(base, **v, kind=kind)
                    out = cf.format_reference(bib, style=style, page=page)
                    assert out and not bad.search(out) and out[0] not in ",.;:", (style, kind, v, page, out)


def test_ieee_edition_without_imprint_and_single_page_forms():
    bib = {"kind": "book", "language": "en", "title": "Calculus", "authors": [{"family": "Roe", "given": "R"}],
           "edition_num": 4, "year": 2013}
    assert cf.format_reference(bib, style="ieee") == "R. Roe, *Calculus*, 4th ed., 2013."
    assert cf.format_reference(dict(bib, edition_num=1), style="ieee") == "R. Roe, *Calculus*, 2013."
    paper = {"kind": "paper", "language": "en", "title": "T", "container_short": "J", "pages": "e3", "year": 2000}
    assert "p. e3" in cf.format_reference(paper, style="ieee") and "pp." not in cf.format_reference(paper, style="ieee")
    assert "pp. 5–9" in cf.format_reference(dict(paper, pages="5-9"), style="ieee")


@pytest.mark.parametrize("given,ams,vanc", [("W.Y.", "W. Y. Doe", "Doe WY"), ("J.P.", "J. P. Doe", "Doe JP"),
                                              ("Wei-Sheng", "W.-S. Doe", "Doe WS"), ("Alice Brown", "A. B. Doe", "Doe AB")])
def test_initials_dotted_and_hyphenated(given, ams, vanc):
    bib = dict(BOOK, authors=[{"family": "Doe", "given": given}])
    assert cf.format_reference(bib, style="ams").startswith(ams + ", ")
    assert cf.format_reference(bib, style="vancouver").startswith(vanc + ". ")


@pytest.mark.parametrize("name,expect", [
    ("Ludwig van Beethoven", "L. van Beethoven"), ("John Smith Jr.", "J. Smith Jr."), ("Silverman J.", "J. Silverman"),
    ("Silverman R A", "R. A. Silverman"), ("Doe, Jane Q.", "J. Q. Doe"), ("Jean de la Fontaine", "J. de la Fontaine")])
def test_free_text_names_particles_suffixes_and_inverted_initials(name, expect):
    assert cf.format_reference(dict(BOOK, authors=[{"name": name}]), style="ams").startswith(expect + ", ")


def test_subtitle_only_for_short_titles_and_gbt_translators():
    assert cf.format_reference({"kind": "book", "language": "en", "title": "Calculus", "subtitle": "Early"}, style="vancouver").startswith("Calculus: Early.")
    assert "Subtitle" not in cf.format_reference({"kind": "book", "language": "en", "title": "A Rather Long Title Here", "subtitle": "Subtitle"}, style="vancouver")
    zh = {"kind": "book", "language": "zh", "title": "微积分", "subtitle": "初步", "authors": [{"name": "张三"}],
          "translators": ["李四", "王五"], "edition_num": 2, "publisher": "出版社", "publish_place": "北京", "year": 2011}
    assert cf.format_reference(zh, style="gbt7714") == "张三. 微积分：初步[M]. 李四, 王五, 译. 2版. 北京: 出版社, 2011."
    assert "译" not in cf.format_reference(dict(zh, language="en", title="Calc"), style="gbt7714")


@pytest.mark.parametrize("title", ["Calculus, 3rd Edition", "Calculus (2nd ed.)", "微积分（第二版）", "Calculus Second Edition"])
def test_edition_not_repeated_when_title_carries_it(title):
    out = cf.format_reference(dict(BOOK, title=title, edition_num=2), style="vancouver")
    assert out.count("ed") <= 2 and ". 2nd ed. " not in out
    assert " 2版" not in cf.format_reference({"kind": "book", "language": "zh", "title": title, "edition_num": 2}, style="gbt7714")
