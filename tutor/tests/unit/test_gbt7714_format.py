"""GB/T 7714 reference formatting edge cases."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

from tm.services.citation_format import format_reference  # noqa: E402


def _g(bib, **kw):
    return format_reference(bib, style="gbt7714", **kw)


def test_hyphen_initials_name_form():
    bib = {"kind": "book", "title": "Notes", "authors": [{"name": "Jean-Luc Godard"}], "year": "1980"}
    assert _g(bib) == "Godard J-L. Notes[M]. 1980."


def test_translators_exactly_four_truncated_five_too():
    bib = {"kind": "book", "title": "线性代数", "language": "zh", "translators": list("甲乙丙丁戊"), "year": "2011"}
    assert "甲, 乙, 丙, 等, 译" in _g(bib)
    assert "丁" not in _g(bib)


def test_subtitle_joined_for_note_and_other_kinds():
    bib = {"kind": "other", "title": "Introduction to Applied Probability", "subtitle": "Sub", "year": "2011"}
    assert _g(bib).startswith("Introduction to Applied Probability: Sub[Z]")


def test_place_only_with_page_range_dash():
    bib = {"kind": "book", "title": "Algebra", "publish_place": "Boston", "year": "2011"}
    assert _g(bib, page="24—29") == "Algebra[M]. Boston: [s.n.], 2011: 24-29."


def test_issue_without_volume_or_year():
    bib = {"kind": "paper", "title": "T", "container_title": "J", "issue": "3"}
    assert _g(bib) == "T[J]. J, (3)."


def test_volume_before_subtitle():
    zh = {"kind": "book", "title": "代数学", "subtitle": "基本结构", "volume": "2", "language": "zh", "year": "2011"}
    assert _g(zh) == "代数学: 第2卷 基本结构[M]. 2011."
    la = {"kind": "book", "title": "The Art of Computer Programming", "subtitle": "Fundamental Algorithms", "volume": "1", "year": "1997"}
    assert _g(la) == "The Art of Computer Programming: Vol. 1 Fundamental Algorithms[M]. 1997."
    assert _g({**la, "subtitle": ""}) == "The Art of Computer Programming: Vol. 1[M]. 1997."
    assert _g({**la, "volume": ""}) == "The Art of Computer Programming: Fundamental Algorithms[M]. 1997."
    assert _g({**zh, "volume": ""}) == "代数学：基本结构[M]. 2011."


def test_letter_prefixed_page_ranges():
    p = {"kind": "paper", "title": "T", "container_title": "J", "volume": "1", "year": "2000"}
    assert _g({**p, "pages": "e123–e130"}).endswith("1: e123-e130.")
    assert _g({**p, "pages": "S12—S15"}).endswith("1: S12-S15.")


def test_subtitle_duplicate_and_trailing_colon():
    b = {"kind": "book", "title": "Linear Algebra: Done Right", "subtitle": " done right ", "year": "2011"}
    assert _g(b) == "Linear Algebra: Done Right[M]. 2011."
    b2 = {"kind": "book", "title": "Algebra:", "subtitle": "Sub", "year": "2011"}
    assert _g(b2) == "Algebra: Sub[M]. 2011."
    b3 = {"kind": "book", "title": "代数：", "subtitle": "副", "year": "2011"}
    assert _g(b3) == "代数：副[M]. 2011."


def test_doi_prefix_stripped():
    for raw in ("doi:10.1/x", "DOI: 10.1/x", "https://doi.org/10.1/x", "http://dx.doi.org/10.1/x", "10.1/x"):
        bib = {"kind": "paper", "title": "T", "container_title": "J", "year": "2000", "doi": raw}
        assert _g(bib).endswith("DOI:10.1/x."), raw


def test_other_styles_keep_en_dash_and_doi_space():
    bib = {"kind": "paper", "title": "T", "container_title": "J", "volume": "1", "pages": "4–10", "year": "2000", "doi": "10.1/x"}
    assert "4–10" in format_reference(bib, style="ams")
    assert "doi: 10.1/x" in format_reference(bib, style="ieee")


def test_chinese_standard_from_explicit_kind_and_number():
    bib = {
        "kind": "standard",
        "number": "GB/T 7714-2015",
        "title": "信息与文献 参考文献著录规则",
        "language": "zh",
        "publish_place": "北京",
        "publisher": "中国标准出版社",
        "year": 2015,
    }
    assert _g(bib) == "GB/T 7714—2015 信息与文献 参考文献著录规则[S]. 北京: 中国标准出版社, 2015."


def test_english_standard_from_standard_number_field():
    bib = {
        "kind": "other",  # no explicit standard type: the standard_number field decides
        "standard_number": "ISO 690:2010",
        "title": "Information and documentation — Guidelines for bibliographic references and citations to information resources",
        "publish_place": "Geneva",
        "publisher": "ISO",
        "year": 2010,
    }
    assert _g(bib) == (
        "ISO 690:2010 Information and documentation — Guidelines for bibliographic references and "
        "citations to information resources[S]. Geneva: ISO, 2010."
    )


def test_standard_from_explicit_type_without_publication_place():
    bib = {"type": "standard", "number": "ISO/IEC 2382:2015", "title": "Data elements and interchange formats"}
    assert _g(bib) == "ISO/IEC 2382:2015 Data elements and interchange formats[S]."


def test_industry_standard_prefix_in_number_field():
    bib = {"kind": "paper", "number": "WS/T 500-2016", "title": "电子病历共享文档规范", "language": "zh", "year": 2016}
    assert _g(bib) == "WS/T 500—2016 电子病历共享文档规范[S]. 2016."


def test_isbn_in_number_field_is_not_a_standard():
    bib = {"kind": "book", "number": "ISBN 978-7-115-00000-0", "title": "A Book", "year": 2020}
    assert _g(bib) == "A Book[M]. 2020."


def test_arxiv_preprint_renders_pp_with_identifier_and_doi():
    bib = {
        "kind": "paper",
        "title": "Attention Is All You Need",
        "authors": [{"name": "Ashish Vaswani"}],
        "year": 2017,
        "container_title": "arXiv",
        "arxiv_id": "1706.03762",
        "doi": "https://doi.org/10.48550/arXiv.1706.03762",
    }
    assert _g(bib) == (
        "Vaswani A. Attention Is All You Need[PP]. arXiv, 2017: 1706.03762. DOI:10.48550/arXiv.1706.03762."
    )


def test_arxiv_preprint_from_doi_prefix_without_container():
    bib = {"kind": "paper", "title": "Learning Representations", "year": 2013, "doi": "10.48550/arXiv.1301.3781"}
    assert _g(bib) == "Learning Representations[PP]. arXiv, 2013: 1301.3781. DOI:10.48550/arXiv.1301.3781."


def test_biorxiv_preprint_renders_pp_with_doi():
    bib = {
        "kind": "paper",
        "title": "A single-cell atlas of the human lung",
        "year": 2020,
        "container_title": "bioRxiv",
        "doi": "10.1101/2020.01.01.123456",
    }
    assert _g(bib) == "A single-cell atlas of the human lung[PP]. bioRxiv, 2020. DOI:10.1101/2020.01.01.123456."


def test_medrxiv_preprint_from_doi_prefix():
    bib = {"kind": "paper", "title": "Clinical findings", "year": 2021, "doi": "10.1101/2021.02.03.21234567"}
    assert "[PP]" in _g(bib)
    assert "DOI:10.1101/2021.02.03.21234567" in _g(bib)


def test_journal_article_mentioning_standard_stays_journal():
    bib = {
        "kind": "paper",
        "title": "Standard Methods for Testing",
        "container_title": "Journal of Testing",
        "year": 2020,
        "volume": "3",
        "pages": "1-9",
    }
    assert _g(bib) == "Standard Methods for Testing[J]. Journal of Testing, 2020, 3: 1-9."


def test_standard_number_in_title_alone_is_not_a_standard():
    bib = {
        "kind": "paper",
        "title": "GB/T 7714-2015 在学术写作中的应用",
        "language": "zh",
        "container_title": "编辑学报",
        "year": 2018,
        "volume": "30",
        "pages": "1-5",
    }
    assert _g(bib) == "GB/T 7714-2015 在学术写作中的应用[J]. 编辑学报, 2018, 30: 1-5."
