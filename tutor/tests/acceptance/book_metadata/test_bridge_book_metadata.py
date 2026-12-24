"""Bridge book_title/bib, number_bundle, citation style, reference formatting, render_citations. Synthetic fixtures only."""

from __future__ import annotations

import importlib
import re
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugin"
for _p in (str(ROOT), str(PLUGIN)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

CIT_MARK_RE = re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]")
STYLES = ("gbt7714", "ams", "ieee", "vancouver", "aps")

# Synthetic compact records (the shape build_bib produces). No real titles.
LAT_BOOK = {
    "kind": "book", "language": "en", "title": "Linear Algebra",
    "authors": [{"family": "Smith", "given": "Alice Brown"}], "edition_num": 2,
    "publisher": "Pub Press", "publish_place": "Boston", "year": 2011,
}
ZH_BOOK = {
    "kind": "book", "language": "zh", "title": "线性代数",
    "authors": [{"name": "张三"}], "edition_num": 2,
    "publisher": "某某出版社", "publish_place": "北京", "year": 2011,
}
LAT_PAPER = {
    "kind": "paper", "language": "en", "title": "Graph Methods",
    "authors": [{"family": "Smith", "given": "Alice Brown"}],
    "container_title": "Journal of Examples", "container_short": "J Ex",
    "volume": "12", "issue": "3", "pages": "45-67", "year": 2019, "doi": "10.1000/syn.1",
}
LAT_PAPER_NOSHORT = {k: v for k, v in LAT_PAPER.items() if k != "container_short"}
LAT_PAPER_ART = {k: v for k, v in LAT_PAPER.items() if k != "pages"}
LAT_PAPER_ART["article_number"] = "e0123"
ZH_PAPER = {
    "kind": "paper", "language": "zh", "title": "图论方法",
    "authors": [{"name": "张三"}], "container_title": "某某学报",
    "volume": "12", "issue": "3", "pages": "45-67", "year": 2019, "doi": "10.1000/syn.1",
}
MANUAL = {
    "kind": "manual", "language": "en", "title": "Device Datasheet",
    "authors": [{"name": "Tool Vendor Creator"}], "publisher": "Vendor Inc", "year": 2015,
}
OTHER_CONTEST = {
    "kind": "other", "language": "zh", "title": "某竞赛题",
    "authors": [{"name": "文件创建者"}], "year": 2016,
}
FOUR_LAT = [
    {"family": "Smith", "given": "Alice"}, {"family": "Jones", "given": "Carl"},
    {"family": "Brown", "given": "Dana"}, {"family": "Lee", "given": "Eve"},
]
FOUR_ZH = [{"name": "张三"}, {"name": "李四"}, {"name": "王五"}, {"name": "赵六"}]

ROW_BASE = {"chunk_id": "c-1", "text": "正文片段", "title": "线性代数.pdf", "page": 3,
            "document_key": "dk-1"}


def _mod(name: str):
    return importlib.import_module(name)


def _fmt(bib, style, page=None, loc=None):
    cf = _mod("plugin.tm.services.citation_format")
    return cf.format_reference(bib, style=style, page=page, loc=loc)


def _dash(text: str) -> str:
    return text.replace("\u2013", "-")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by the BOOK-META-D teaching gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


# ---------------------------------------------------------------- BridgeSource


def _src(**extra):
    bs = _mod("plugin.tm.services.bridge")
    row = dict(ROW_BASE)
    row.update(extra)
    return bs.BridgeSource.from_row(row)


def test_bridge_source_parses_book_title_and_bib():
    src = _src(book_title="线性代数", bib=LAT_BOOK)
    assert src is not None
    assert src.book_title == "线性代数"
    assert src.bib == LAT_BOOK
    assert src.title == "线性代数.pdf"        # the filename title is kept as before


@pytest.mark.parametrize("bad", [123, ["线性代数"], {"t": "x"}, b"raw-bytes"])
def test_bridge_source_ignores_non_string_book_title(bad):
    src = _src(book_title=bad)
    assert src is not None
    assert src.book_title == ""


@pytest.mark.parametrize("bad", ["not-a-dict", ["x"], 3, True])
def test_bridge_source_ignores_non_dict_bib(bad):
    src = _src(bib=bad)
    assert src is not None
    assert src.bib is None


def test_bridge_source_defaults_when_fields_absent():
    src = _src()
    assert src is not None
    assert src.book_title == ""
    assert src.bib is None


def test_bridge_source_bad_optional_fields_never_crash():
    src = _src(book_title=None, bib=float("nan"))
    assert src is not None, "a bad optional field must not drop the row"
    assert src.book_title == ""
    assert src.bib is None
    assert src.text == "正文片段"


# ---------------------------------------------------------------- number_bundle


def test_number_bundle_stores_book_title_and_bib():
    citation_sources = _mod("plugin.tm.services.citation_sources")
    owner = type("Owner", (), {})()
    owner._bundle_meta = {}
    item = _src(book_title="线性代数", bib=LAT_BOOK)
    citation_sources.number_bundle(owner, ["[来源: 教材A, p.3] 正文"], items=[item])
    meta = owner._bundle_meta[1]
    assert meta["book_title"] == "线性代数"
    assert meta["bib"] == LAT_BOOK


def test_number_bundle_marks_a_fallback_source_discipline_in_the_prompt_body():
    citation_sources = _mod("plugin.tm.services.citation_sources")
    bridge_mod = _mod("plugin.tm.services.bridge")
    owner = type("Owner", (), {})()
    owner._bundle_meta = {}
    item = _src(
        discipline_fallback=True,
        source_discipline={"main": "physics", "fine": "mechanics"},
    )
    outcome = bridge_mod.BridgeOutcome(
        sources=["[来源: 教材A, p.3] 正文"], items=[item]
    )
    text = citation_sources.number_bundle(owner, outcome.sources, items=outcome.items)
    assert "（来自物理教材，非本课程学科）" in text
    plain = citation_sources.number_bundle(owner, ["[来源: 教材A, p.3] 正文"], items=[_src()])
    assert "非本课程学科" not in plain


# ---------------------------------------------------------------- citation_style


def test_citation_style_language_first_for_chinese_sources():
    cf = _mod("plugin.tm.services.citation_format")
    assert cf.citation_style({"language": "zh", "title": "Linear"}, "math") == "gbt7714"
    assert cf.citation_style({"language": "zh", "title": "Linear"}, "physics") == "gbt7714"


def test_citation_style_cjk_title_forces_gbt():
    cf = _mod("plugin.tm.services.citation_format")
    assert cf.citation_style({"language": "en", "title": "线性代数"}, "math") == "gbt7714"


@pytest.mark.parametrize("discipline, expected", [
    ("math", "ams"),
    ("engineering", "ieee"), ("cs", "ieee"), ("通信", "ieee"), ("电子", "ieee"),
    ("physics", "aps"),
    ("medical", "vancouver"), ("medicine", "vancouver"),
    ("chemistry", "gbt7714"), ("neutral", "gbt7714"), (None, "gbt7714"),
])
def test_citation_style_by_discipline_for_latin_sources(discipline, expected):
    cf = _mod("plugin.tm.services.citation_format")
    got = cf.citation_style({"language": "en", "title": "Latin Only"}, discipline)
    assert got == expected
    assert got in STYLES


# ---------------------------------------------------------------- format_reference, exact


def test_gbt_zh_book_with_edition_exact():
    assert _fmt(ZH_BOOK, "gbt7714") == "张三. 线性代数[M]. 2版. 北京: 某某出版社, 2011."


def test_gbt_zh_book_first_edition_omits_edition_token():
    bib = dict(ZH_BOOK, edition_num=1)
    assert _fmt(bib, "gbt7714") == "张三. 线性代数[M]. 北京: 某某出版社, 2011."


def test_gbt_latin_book_exact():
    assert _fmt(LAT_BOOK, "gbt7714") == "Smith A B. Linear Algebra[M]. 2nd ed. Boston: Pub Press, 2011."


def test_gbt_zh_paper_exact():
    assert _fmt(ZH_PAPER, "gbt7714") == "张三. 图论方法[J]. 某某学报, 2019, 12(3): 45-67. DOI:10.1000/syn.1."


def test_gbt_latin_paper_exact():
    assert _fmt(LAT_PAPER, "gbt7714") == (
        "Smith A B. Graph Methods[J]. Journal of Examples, 2019, 12(3): 45-67. DOI:10.1000/syn.1.")


def test_gbt_note_carries_note_label():
    note = {"kind": "note", "language": "zh", "title": "线性代数"}
    assert "线性代数（笔记）" in _fmt(note, "gbt7714")


def test_gbt_manual_has_z_tag_and_no_authors():
    assert _fmt(MANUAL, "gbt7714") == "Device Datasheet[Z]. Vendor Inc, 2015."


def test_ams_book_exact():
    assert _fmt(LAT_BOOK, "ams") == "A. B. Smith, *Linear Algebra*, 2nd ed., Pub Press, Boston, 2011."


def test_ams_paper_exact():
    assert _fmt(LAT_PAPER_NOSHORT, "ams") == "A. B. Smith, *Graph Methods*, Journal of Examples **12** (2019), no. 3, 45–67."


def test_ieee_book_exact():
    assert _fmt(LAT_BOOK, "ieee") == "A. B. Smith, *Linear Algebra*, 2nd ed. Boston: Pub Press, 2011."


def test_ieee_paper_exact_with_short_container_and_pages():
    got = _dash(_fmt(LAT_PAPER, "ieee"))
    assert got == 'A. B. Smith, "Graph Methods," *J Ex*, vol. 12, no. 3, pp. 45-67, 2019, doi: 10.1000/syn.1.'


def test_ieee_article_number_replaces_pages():
    got = _fmt(LAT_PAPER_ART, "ieee")
    assert "Art. no. e0123" in got
    assert "pp." not in got


def test_vancouver_book_exact():
    assert _fmt(LAT_BOOK, "vancouver") == "Smith AB. Linear Algebra. 2nd ed. Boston: Pub Press; 2011."


def test_vancouver_paper_prefix_exact_and_doi():
    got = _dash(_fmt(LAT_PAPER, "vancouver"))
    assert got.startswith("Smith AB. Graph Methods. J Ex. 2019;12(3):45-67.")
    assert "doi:10.1000/syn.1" in got


def test_aps_book_exact():
    assert _fmt(LAT_BOOK, "aps") == "A. B. Smith, *Linear Algebra*, 2nd ed. (Pub Press, Boston, 2011)."


def test_aps_paper_exact():
    assert _dash(_fmt(LAT_PAPER, "aps")) == "A. B. Smith, Graph Methods, J Ex **12**, 45-67 (2019)."


# ---------------------------------------------------------------- page, et al, loc, manual rules


def test_page_token_per_style():
    assert _fmt(ZH_BOOK, "gbt7714", page=12).endswith("2011: 12.")
    assert _fmt(LAT_BOOK, "gbt7714", page=12).endswith("2011: 12.")
    for style in ("ams", "ieee", "vancouver", "aps"):
        assert _fmt(LAT_BOOK, style, page=12).endswith("p. 12."), style


def test_et_al_after_three_authors_latin_and_etc_for_zh():
    for style in STYLES:
        bib = dict(LAT_BOOK, authors=FOUR_LAT)
        text = _fmt(bib, style)
        assert "Smith" in text and "Jones" in text and "Brown" in text, style
        assert "Lee" not in text, f"{style}: the fourth author must not be listed"
        assert "et al" in text, style
    zh = dict(ZH_BOOK, authors=FOUR_ZH)
    text = _fmt(zh, "gbt7714")
    assert "张三" in text and "王五" in text
    assert "赵六" not in text
    assert "等" in text


def test_loc_is_appended_with_middle_dot_for_vancouver():
    got = _fmt(LAT_BOOK, "vancouver", loc="图2")
    assert " · 图2" in got


@pytest.mark.parametrize("style", STYLES)
def test_manual_and_other_never_list_authors(style):
    for bib in (MANUAL, OTHER_CONTEST):
        text = _fmt(bib, style)
        assert "Tool Vendor Creator" not in text
        assert "文件创建者" not in text
        assert text.strip()


_PARTIALS = [
    {"kind": "book", "language": "en", "title": "Only Title"},
    {"kind": "book", "language": "en", "title": "Only Title", "authors": [{"family": "Smith"}]},
    {"kind": "book", "language": "en", "title": "Only Title", "publisher": "Pub Press"},
    {"kind": "paper", "language": "en", "title": "Only Paper", "authors": [{"family": "Smith", "given": "Alice"}]},
    {"kind": "paper", "language": "en", "title": "Only Paper", "container_title": "Journal X", "year": 2001},
    {"kind": "paper", "language": "zh", "title": "只有论文", "authors": [{"name": "张三"}]},
    {"kind": "book", "language": "zh", "title": "只有书名", "edition_num": 3},
    {"kind": "manual", "language": "en", "title": "Only Manual", "year": 2010},
]


@pytest.mark.parametrize("style", STYLES)
def test_missing_fields_are_omitted_cleanly(style):
    for bib in _PARTIALS:
        text = _fmt(bib, style)
        assert text.strip() == text and text, (style, bib, text)
        assert "None" not in text, (style, text)
        for bad in (",,", "..", ", .", " ,", ",.", "  ", " ."):
            assert bad not in text, f"{style}: {bad!r} in {text!r}"
        assert text[0] not in ",.;:", (style, text)


# ---------------------------------------------------------------- render_citations


def _owner(meta, *, loc_lambda=None):
    return SimpleNamespace(
        _loc_cleanup=loc_lambda or (lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(" ,;")),
        CIT_MARK_RE=CIT_MARK_RE,
        _bundle_meta={1: meta},
    )


def _render(meta, discipline, text="正文 [c:1]。"):
    citation_sources = _mod("plugin.tm.services.citation_sources")
    return citation_sources.render_citations(_owner(meta), text, discipline)


def _ref_lines(out: str) -> list[str]:
    assert ":::references[参考与引用]\n" in out, out
    block = out.split(":::references[参考与引用]\n", 1)[1]
    assert block.rstrip().endswith(":::"), out
    return [line for line in block.splitlines() if line.startswith("::ref[")]


def test_render_bib_item_uses_formatted_reference_without_a_label():
    meta = {"src": "", "title": "", "page": 12, "bib": LAT_BOOK, "source_identity": "public_reference"}
    out = _render(meta, "math")
    lines = _ref_lines(out)
    assert lines == [r'::ref[A. B. Smith, \*Linear Algebra\*, 2nd ed., Pub Press, Boston, 2011, p. 12.]{n="1"}']
    assert "公共参考书" not in out


def test_render_chinese_bib_item_is_gbt_even_under_math():
    meta = {"src": "", "title": "", "page": 12, "bib": ZH_BOOK}
    lines = _ref_lines(_render(meta, "math"))
    assert lines == [r'::ref[张三. 线性代数\[M\]. 2版. 北京: 某某出版社, 2011: 12.]{n="1"}']


def test_render_book_title_only_falls_back_to_title_tag():
    meta = {"src": "教材A, p.12", "title": "", "page": 12, "book_title": "线性代数"}
    assert _ref_lines(_render(meta, "math")) == ['::ref[线性代数, p.12]{n="1"}']


def test_render_without_bib_or_book_title_keeps_current_behaviour():
    meta = {"src": "教材B, p.3", "title": "某书", "page": 3}
    assert _ref_lines(_render(meta, "math")) == ['::ref[某书, p.3]{n="1"}']


def test_render_web_source_unchanged():
    meta = {"src": "web|https://example.com/a/b", "title": "", "page": None}
    assert _ref_lines(_render(meta, "math")) == ['::ref[example.com（网络）]{n="1"}']


@pytest.mark.parametrize("discipline", ["medical", "medicine", "medical:clinical"])
def test_render_medical_branch_moves_loc_to_reference_line(discipline):
    meta = {"src": "", "title": "", "page": None, "bib": LAT_BOOK}
    out = _render(meta, discipline, text="正文 [c:1, 图2]。")
    assert out.split(":::references[")[0].startswith("正文 :cite[1]。")
    assert " · 图2" in _ref_lines(out)[0]


def test_render_math_keeps_loc_inline():
    meta = {"src": "", "title": "", "page": None, "bib": LAT_BOOK}
    out = _render(meta, "math", text="正文 [c:1, 图2]。")
    assert out.startswith('正文 :cite[1]{loc="图2"}。')
    assert "· 图2" not in _ref_lines(out)[0]
