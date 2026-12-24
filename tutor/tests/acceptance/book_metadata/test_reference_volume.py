"""Volume (卷次) rendering in format_reference, book branch. Synthetic bib dicts only."""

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

STYLES = ("gbt7714", "ams", "ieee", "vancouver", "aps")

# Synthetic compact records (the shape build_bib produces). No real titles.
LAT_BOOK = {
    "kind": "book", "language": "en", "title": "Linear Algebra",
    "authors": [{"family": "Smith", "given": "Alice Brown"}], "edition_num": 2,
    "publisher": "Pub Press", "publish_place": "Boston", "year": 2011,
}
LAT_VOL = dict(LAT_BOOK, volume="2")
LAT_MARK = dict(LAT_BOOK, title="Linear Algebra Volume 1", volume="1")

ZH_BOOK_NOED = {
    "kind": "book", "language": "zh", "title": "线性代数", "authors": [{"name": "张三"}],
    "publisher": "某某出版社", "publish_place": "北京", "year": 2011,
}
ZH_VOL = dict(ZH_BOOK_NOED, volume="2")
ZH_SHANG = dict(ZH_BOOK_NOED, volume="上")
ZH_4A = dict(ZH_BOOK_NOED, volume="4A")
ZH_MARK_NUM = dict(ZH_BOOK_NOED, title="线性代数 第3卷", volume="3")
ZH_MARK_SHANG = dict(ZH_BOOK_NOED, title="线性代数上册", volume="上")
ZH_MARK_SUB = dict(ZH_BOOK_NOED, subtitle="第3卷", volume="3")
CJK_TITLE_EN = {
    "kind": "book", "language": "en", "title": "线性代数",
    "publisher": "某某出版社", "publish_place": "北京", "year": 2011, "volume": "2",
}

PAPER = {
    "kind": "paper", "language": "en", "title": "Graph Methods",
    "authors": [{"family": "Smith", "given": "Alice Brown"}],
    "container_title": "Journal of Examples", "container_short": "J Ex",
    "volume": "12", "issue": "3", "pages": "45-67", "year": 2019, "doi": "10.1000/syn.1",
}
ZH_PAPER = {
    "kind": "paper", "language": "zh", "title": "图论方法", "authors": [{"name": "张三"}],
    "container_title": "某某学报", "volume": "12", "issue": "3", "pages": "45-67",
    "year": 2019, "doi": "10.1000/syn.1",
}
MANUAL_VOL = {
    "kind": "manual", "language": "en", "title": "Device Datasheet",
    "authors": [{"name": "Tool Vendor Creator"}], "publisher": "Vendor Inc", "year": 2015,
    "volume": "2",
}
NOTE_VOL = {"kind": "note", "language": "zh", "title": "线性代数", "volume": "2"}

# Expected strings. Each is derived in README.md from the current code's output without volume.
EXPECT_LAT_VOL_P12 = {
    "gbt7714": "Smith A B. Linear Algebra: Vol. 2[M]. 2nd ed. Boston: Pub Press, 2011: 12.",
    "ams": "A. B. Smith, *Linear Algebra*, 2nd ed., vol. 2, Pub Press, Boston, 2011, p. 12.",
    "ieee": "A. B. Smith, *Linear Algebra*, vol. 2, 2nd ed. Boston: Pub Press, 2011, p. 12.",
    "vancouver": "Smith AB. Linear Algebra. 2nd ed. Vol. 2. Boston: Pub Press; 2011. p. 12.",
    "aps": "A. B. Smith, *Linear Algebra*, 2nd ed., Vol. 2 (Pub Press, Boston, 2011), p. 12.",
}
EXPECT_ZH_VOL_P12 = {
    "gbt7714": "张三. 线性代数: 第2卷[M]. 北京: 某某出版社, 2011: 12.",
    "ams": "张三, *线性代数*, 第2卷, 某某出版社, 北京, 2011, p. 12.",
    "ieee": "张三, *线性代数*, 第2卷. 北京: 某某出版社, 2011, p. 12.",
    "vancouver": "张三. 线性代数. 第2卷. 北京: 某某出版社; 2011. p. 12.",
    "aps": "张三, *线性代数*, 第2卷 (某某出版社, 北京, 2011), p. 12.",
}
EXPECT_LAT_NOVOL = {
    "gbt7714": "Smith A B. Linear Algebra[M]. 2nd ed. Boston: Pub Press, 2011.",
    "ams": "A. B. Smith, *Linear Algebra*, 2nd ed., Pub Press, Boston, 2011.",
    "ieee": "A. B. Smith, *Linear Algebra*, 2nd ed. Boston: Pub Press, 2011.",
    "vancouver": "Smith AB. Linear Algebra. 2nd ed. Boston: Pub Press; 2011.",
    "aps": "A. B. Smith, *Linear Algebra*, 2nd ed. (Pub Press, Boston, 2011).",
}
EXPECT_ZH_NOVOL = {
    "gbt7714": "张三. 线性代数[M]. 北京: 某某出版社, 2011.",
    "ams": "张三, *线性代数*, 某某出版社, 北京, 2011.",
    "ieee": "张三, *线性代数*. 北京: 某某出版社, 2011.",
    "vancouver": "张三. 线性代数. 北京: 某某出版社; 2011.",
    "aps": "张三, *线性代数* (某某出版社, 北京, 2011).",
}
EXPECT_LAT_MARK = {
    "gbt7714": "Smith A B. Linear Algebra Volume 1[M]. 2nd ed. Boston: Pub Press, 2011.",
    "ams": "A. B. Smith, *Linear Algebra Volume 1*, 2nd ed., Pub Press, Boston, 2011.",
    "ieee": "A. B. Smith, *Linear Algebra Volume 1*, 2nd ed. Boston: Pub Press, 2011.",
    "vancouver": "Smith AB. Linear Algebra Volume 1. 2nd ed. Boston: Pub Press; 2011.",
    "aps": "A. B. Smith, *Linear Algebra Volume 1*, 2nd ed. (Pub Press, Boston, 2011).",
}
EXPECT_PAPER = {
    "gbt7714": "Smith A B. Graph Methods[J]. Journal of Examples, 2019, 12(3): 45-67. DOI:10.1000/syn.1.",
    "ams": "A. B. Smith, *Graph Methods*, J Ex **12** (2019), no. 3, 45–67.",
    "ieee": 'A. B. Smith, "Graph Methods," *J Ex*, vol. 12, no. 3, pp. 45–67, 2019, doi: 10.1000/syn.1.',
    "vancouver": "Smith AB. Graph Methods. J Ex. 2019;12(3):45-67. doi:10.1000/syn.1",
    "aps": "A. B. Smith, Graph Methods, J Ex **12**, 45–67 (2019).",
}
EXPECT_MANUAL = {
    "gbt7714": "Device Datasheet[Z]. Vendor Inc, 2015.",
    "ams": "*Device Datasheet*. Vendor Inc, 2015.",
    "ieee": "*Device Datasheet*. Vendor Inc, 2015.",
    "vancouver": "Device Datasheet. Vendor Inc, 2015.",
    "aps": "*Device Datasheet*. Vendor Inc, 2015.",
}


def _fmt(bib, style, page=None, loc=None):
    cf = importlib.import_module("plugin.tm.services.citation_format")
    return cf.format_reference(bib, style=style, page=page, loc=loc)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by the BOOK-META-DATA-TM teaching gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


# ---------------------------------------------------------------- Volume rendered


@pytest.mark.parametrize("style", STYLES)
def test_latin_book_with_volume_exact(style):
    assert _fmt(LAT_VOL, style, page=12) == EXPECT_LAT_VOL_P12[style]


@pytest.mark.parametrize("style", STYLES)
def test_zh_book_with_volume_exact(style):
    assert _fmt(ZH_VOL, style, page=12) == EXPECT_ZH_VOL_P12[style]


@pytest.mark.parametrize("style, expected", [
    ("gbt7714", "张三. 线性代数: 上册[M]. 北京: 某某出版社, 2011."),
    ("ieee", "张三, *线性代数*, 上册. 北京: 某某出版社, 2011."),
])
def test_zh_volume_shang_renders_shangce(style, expected):
    assert _fmt(ZH_SHANG, style) == expected


def test_zh_volume_keeps_letter_suffix():
    assert _fmt(ZH_4A, "gbt7714") == "张三. 线性代数: 第4A卷[M]. 北京: 某某出版社, 2011."


@pytest.mark.parametrize("style, expected", [
    ("gbt7714", "线性代数: 第2卷[M]. 北京: 某某出版社, 2011."),
    ("ams", "*线性代数*, 第2卷, 某某出版社, 北京, 2011."),
])
def test_zh_judgment_by_cjk_title_with_english_language(style, expected):
    assert _fmt(CJK_TITLE_EN, style) == expected


# ---------------------------------------------------------------- No extra volume when title has a marker


@pytest.mark.parametrize("style", STYLES)
def test_latin_title_with_volume_marker_gets_no_extra_volume(style):
    assert _fmt(LAT_MARK, style) == EXPECT_LAT_MARK[style]


@pytest.mark.parametrize("bib, expected", [
    (ZH_MARK_NUM, "张三. 线性代数 第3卷[M]. 北京: 某某出版社, 2011."),
    (ZH_MARK_SHANG, "张三. 线性代数上册[M]. 北京: 某某出版社, 2011."),
    (ZH_MARK_SUB, "张三. 线性代数：第3卷[M]. 北京: 某某出版社, 2011."),
])
def test_zh_title_with_volume_marker_gets_no_extra_volume(bib, expected):
    assert _fmt(bib, "gbt7714") == expected


# ---------------------------------------------------------------- regression: no volume unchanged


@pytest.mark.parametrize("style", STYLES)
def test_latin_book_without_volume_unchanged(style):
    for extra in ({}, {"volume": None}, {"volume": ""}):
        assert _fmt(dict(LAT_BOOK, **extra), style) == EXPECT_LAT_NOVOL[style], extra


@pytest.mark.parametrize("style", STYLES)
def test_zh_book_without_volume_unchanged(style):
    for extra in ({}, {"volume": None}, {"volume": ""}):
        assert _fmt(dict(ZH_BOOK_NOED, **extra), style) == EXPECT_ZH_NOVOL[style], extra


# ---------------------------------------------------------------- regression: other kinds unchanged


@pytest.mark.parametrize("style", STYLES)
def test_paper_volume_unchanged(style):
    assert _fmt(PAPER, style) == EXPECT_PAPER[style]


def test_zh_paper_volume_unchanged():
    assert _fmt(ZH_PAPER, "gbt7714") == "张三. 图论方法[J]. 某某学报, 2019, 12(3): 45-67. DOI:10.1000/syn.1."


@pytest.mark.parametrize("style", STYLES)
def test_manual_with_volume_never_renders_volume(style):
    assert _fmt(MANUAL_VOL, style) == EXPECT_MANUAL[style]


def test_note_with_volume_never_renders_volume():
    assert _fmt(NOTE_VOL, "gbt7714") == "线性代数（笔记）[Z]."
