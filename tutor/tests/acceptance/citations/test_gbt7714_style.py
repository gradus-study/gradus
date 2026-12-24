"""gbt7714 style aligned to GB/T 7714-2025 (format_reference only). Synthetic bib dicts only."""

from __future__ import annotations

import importlib
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugin"
for _p in (str(ROOT), str(PLUGIN)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Synthetic compact records (the shape build_bib produces). No real titles.
GODARD_BOOK = {
    "kind": "book", "language": "en", "title": "Cinema Notes",
    "authors": [{"family": "Godard", "given": "Jean-Luc"}],
    "publisher": "Sample Press", "publish_place": "Paris", "year": 1980,
}
GODARD_BOOK_ED2 = dict(GODARD_BOOK, edition_num=2)
LEE_PAPER = {
    "kind": "paper", "language": "en", "title": "Wave Modes", "authors": [{"name": "Lee, Mary-Jane"}],
    "container_title": "Journal of Examples", "volume": "5", "issue": "1", "pages": "1-9", "year": 2018,
}

ZH_BOOK = {
    "kind": "book", "language": "zh", "title": "线性代数", "authors": [{"name": "张三"}],
    "publisher": "某某出版社", "publish_place": "北京", "year": 2011,
}
ZH_TR4 = dict(ZH_BOOK, translators=["甲甲", "乙乙", "丙丙", "丁丁"])
ZH_TR3 = dict(ZH_BOOK, translators=["甲甲", "乙乙", "丙丙"])
ZH_TR2 = dict(ZH_BOOK, translators=["李四", "王五"])

LAT_LONG_SUB = {
    "kind": "book", "language": "en", "title": "Introduction to Applied Probability Theory",
    "subtitle": "Discrete Models", "authors": [{"family": "Smith", "given": "Alice Brown"}],
    "publisher": "Pub Press", "publish_place": "Boston", "year": 2011,
}
LAT_SHORT_SUB = {
    "kind": "book", "language": "en", "title": "Calculus", "subtitle": "Early",
    "authors": [{"family": "Smith", "given": "Alice Brown"}],
    "publisher": "Pub Press", "publish_place": "Boston", "year": 2011,
}
ZH_LONG_SUB = {
    "kind": "book", "language": "zh", "title": "中国经济史研究方法", "subtitle": "理论与实证",
    "authors": [{"name": "张三"}], "publisher": "某某出版社", "publish_place": "北京", "year": 2011,
}
PAPER_SUB = {
    "kind": "paper", "language": "en", "title": "Graph Methods Overview", "subtitle": "Sparse Case",
    "authors": [{"family": "Smith", "given": "Alice Brown"}],
    "container_title": "Journal of Examples", "volume": "12", "issue": "3", "pages": "45-67", "year": 2019,
}

ZH_PLACE_ONLY = {"kind": "book", "language": "zh", "title": "线性代数", "authors": [{"name": "张三"}],
                 "publish_place": "北京", "year": 2011}
LAT_PLACE_ONLY = {"kind": "book", "language": "en", "title": "Linear Algebra",
                  "authors": [{"family": "Smith", "given": "Alice Brown"}], "edition_num": 2,
                  "publish_place": "Boston", "year": 2011}
ZH_PUB_ONLY = {"kind": "book", "language": "zh", "title": "线性代数", "authors": [{"name": "张三"}],
               "publisher": "某某出版社", "year": 2011}
ZH_NEITHER = {"kind": "book", "language": "zh", "title": "线性代数", "authors": [{"name": "张三"}],
              "year": 2011}

ZH_PAPER_ISSUE = {"kind": "paper", "language": "zh", "title": "图论方法", "authors": [{"name": "张三"}],
                  "container_title": "某某学报", "issue": "3", "pages": "45-67", "year": 2019}
LAT_PAPER_ISSUE = {"kind": "paper", "language": "en", "title": "Graph Methods",
                   "authors": [{"family": "Smith", "given": "Alice Brown"}],
                   "container_title": "Journal of Examples", "issue": "3", "pages": "45-67", "year": 2019}
LAT_PAPER_VI = {"kind": "paper", "language": "en", "title": "Graph Methods",
                "authors": [{"family": "Smith", "given": "Alice Brown"}],
                "container_title": "Journal of Examples", "volume": "12", "issue": "3",
                "pages": "45-67", "year": 2019}
PAPER_EN_DASH = dict(LAT_PAPER_VI, pages="45–67")
PAPER_EM_DASH = dict(LAT_PAPER_VI, pages="45—67")
PAPER_DOI = dict(LAT_PAPER_VI, doi="10.1000/syn.1")


def _fmt(bib, style, page=None, loc=None):
    cf = importlib.import_module("plugin.tm.services.citation_format")
    return cf.format_reference(bib, style=style, page=page, loc=loc)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by the GBT7714-ALIGN teaching gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


# ---------------------------------------------------------------- Hyphenated given names


def test_hyphen_given_name_kept_in_gbt_initials():
    assert _fmt(GODARD_BOOK, "gbt7714") == "Godard J-L. Cinema Notes[M]. Paris: Sample Press, 1980."


def test_hyphen_given_name_in_comma_form_gbt_paper():
    assert _fmt(LEE_PAPER, "gbt7714") == "Lee M-J. Wave Modes[J]. Journal of Examples, 2018, 5(1): 1-9."


def test_ams_and_ieee_hyphen_initials_unchanged():
    assert _fmt(GODARD_BOOK_ED2, "ams") == "J.-L. Godard, *Cinema Notes*, 2nd ed., Sample Press, Paris, 1980."
    assert _fmt(GODARD_BOOK, "ieee") == "J.-L. Godard, *Cinema Notes*. Paris: Sample Press, 1980."


# ---------------------------------------------------------------- Translators (zh)


def test_zh_translators_over_three_truncated_with_deng():
    assert _fmt(ZH_TR4, "gbt7714") == "张三. 线性代数[M]. 甲甲, 乙乙, 丙丙, 等, 译. 北京: 某某出版社, 2011."


def test_zh_translators_three_or_fewer_unchanged():
    assert _fmt(ZH_TR3, "gbt7714") == "张三. 线性代数[M]. 甲甲, 乙乙, 丙丙, 译. 北京: 某某出版社, 2011."
    assert _fmt(ZH_TR2, "gbt7714") == "张三. 线性代数[M]. 李四, 王五, 译. 北京: 某某出版社, 2011."


# ---------------------------------------------------------------- Title and subtitle


def test_latin_long_title_joined_with_subtitle_gbt():
    assert _fmt(LAT_LONG_SUB, "gbt7714") == (
        "Smith A B. Introduction to Applied Probability Theory: Discrete Models[M]. Boston: Pub Press, 2011.")


def test_latin_short_title_subtitle_form_unchanged():
    assert _fmt(LAT_SHORT_SUB, "gbt7714") == "Smith A B. Calculus: Early[M]. Boston: Pub Press, 2011."


def test_zh_long_title_joined_with_fullwidth_colon_gbt():
    assert _fmt(ZH_LONG_SUB, "gbt7714") == "张三. 中国经济史研究方法：理论与实证[M]. 北京: 某某出版社, 2011."


def test_gbt_paper_title_joined_with_subtitle():
    assert _fmt(PAPER_SUB, "gbt7714") == (
        "Smith A B. Graph Methods Overview: Sparse Case[J]. Journal of Examples, 2019, 12(3): 45-67.")


def test_ams_and_ieee_do_not_join_long_subtitle():
    assert _fmt(LAT_LONG_SUB, "ams") == (
        "A. B. Smith, *Introduction to Applied Probability Theory*, Pub Press, Boston, 2011.")
    assert _fmt(LAT_LONG_SUB, "ieee") == (
        "A. B. Smith, *Introduction to Applied Probability Theory*. Boston: Pub Press, 2011.")


# ---------------------------------------------------------------- Place without publisher


def test_zh_place_without_publisher_gbt():
    assert _fmt(ZH_PLACE_ONLY, "gbt7714") == "张三. 线性代数[M]. 北京: [出版者不详], 2011."


def test_zh_place_without_publisher_gbt_with_page():
    assert _fmt(ZH_PLACE_ONLY, "gbt7714", page=12) == "张三. 线性代数[M]. 北京: [出版者不详], 2011: 12."


def test_latin_place_without_publisher_gbt():
    assert _fmt(LAT_PLACE_ONLY, "gbt7714") == "Smith A B. Linear Algebra[M]. 2nd ed. Boston: [s.n.], 2011."


def test_latin_place_without_publisher_gbt_with_page():
    assert _fmt(LAT_PLACE_ONLY, "gbt7714", page=12) == (
        "Smith A B. Linear Algebra[M]. 2nd ed. Boston: [s.n.], 2011: 12.")


def test_publisher_without_place_unchanged():
    assert _fmt(ZH_PUB_ONLY, "gbt7714") == "张三. 线性代数[M]. 某某出版社, 2011."


def test_place_and_publisher_and_neither_unchanged():
    assert _fmt(ZH_BOOK, "gbt7714") == "张三. 线性代数[M]. 北京: 某某出版社, 2011."
    assert _fmt(ZH_NEITHER, "gbt7714") == "张三. 线性代数[M]. 2011."


def test_ams_and_ieee_place_only_unchanged():
    assert _fmt(LAT_PLACE_ONLY, "ams") == "A. B. Smith, *Linear Algebra*, 2nd ed., Boston, 2011."
    assert _fmt(LAT_PLACE_ONLY, "ieee") == "A. B. Smith, *Linear Algebra*, 2nd ed. Boston, 2011."


# ---------------------------------------------------------------- Issue without volume


def test_zh_journal_issue_without_volume_joins_year_and_issue():
    assert _fmt(ZH_PAPER_ISSUE, "gbt7714") == "张三. 图论方法[J]. 某某学报, 2019(3): 45-67."


def test_latin_journal_issue_without_volume_joins_year_and_issue():
    assert _fmt(LAT_PAPER_ISSUE, "gbt7714") == "Smith A B. Graph Methods[J]. Journal of Examples, 2019(3): 45-67."


def test_journal_volume_and_issue_unchanged():
    assert _fmt(LAT_PAPER_VI, "gbt7714") == "Smith A B. Graph Methods[J]. Journal of Examples, 2019, 12(3): 45-67."


# ---------------------------------------------------------------- Dashes and DOI


def test_gbt_page_range_en_dash_normalised():
    assert _fmt(PAPER_EN_DASH, "gbt7714") == "Smith A B. Graph Methods[J]. Journal of Examples, 2019, 12(3): 45-67."


def test_gbt_page_range_em_dash_normalised():
    assert _fmt(PAPER_EM_DASH, "gbt7714") == "Smith A B. Graph Methods[J]. Journal of Examples, 2019, 12(3): 45-67."


def test_gbt_book_page_en_dash_normalised():
    assert _fmt(LAT_PLACE_ONLY | {"publisher": "Pub Press"}, "gbt7714", page="24–29") == (
        "Smith A B. Linear Algebra[M]. 2nd ed. Boston: Pub Press, 2011: 24-29.")


def test_gbt_doi_no_space_after_colon():
    assert _fmt(PAPER_DOI, "gbt7714") == (
        "Smith A B. Graph Methods[J]. Journal of Examples, 2019, 12(3): 45-67. DOI:10.1000/syn.1.")


def test_other_styles_keep_dashes_and_doi_form():
    assert _fmt(PAPER_EN_DASH, "ams") == "A. B. Smith, *Graph Methods*, Journal of Examples **12** (2019), no. 3, 45–67."
    assert _fmt(PAPER_EN_DASH, "ieee") == (
        'A. B. Smith, "Graph Methods," *Journal of Examples*, vol. 12, no. 3, pp. 45–67, 2019.')
    assert _fmt(PAPER_DOI, "ieee") == (
        'A. B. Smith, "Graph Methods," *Journal of Examples*, vol. 12, no. 3, pp. 45–67, 2019, doi: 10.1000/syn.1.')
    assert _fmt(PAPER_DOI, "vancouver") == "Smith AB. Graph Methods. Journal of Examples. 2019;12(3):45-67. doi:10.1000/syn.1"
