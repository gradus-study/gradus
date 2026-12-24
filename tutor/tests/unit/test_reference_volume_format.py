"""Volume marker regex and zh edition punctuation in reference formatting."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

from tm.services.citation_format import _VOLUME_IN_TITLE, format_reference  # noqa: E402


@pytest.mark.parametrize("title", ["Vol. 2", "Volume II", "Vol 3A", "VOLUME 1", "Algebra, vol. 4", "Band 3", "第2卷", "上册"])
def test_marker_matches(title):
    assert _VOLUME_IN_TITLE.search(title)


@pytest.mark.parametrize("title", ["Volcano", "Volumes of fluids", "Volume of Revolution", "Linear Algebra"])
def test_marker_not_matches(title):
    assert not _VOLUME_IN_TITLE.search(title)


def _book(title, **kw):
    b = {"kind": "book", "title": title, "authors": [{"family": "Smith", "given": "A B"}],
         "publisher": "Pub Press", "publish_place": "Boston", "year": "2011", "language": "en"}
    b.update(kw)
    return b


def test_volcano_title_still_gets_volume():
    out = format_reference(_book("Volcano Dynamics", volume="2"), style="gbt7714")
    assert "Volcano Dynamics: Vol. 2[M]" in out


def test_volumes_of_fluids_gets_volume():
    out = format_reference(_book("Volumes of Fluids", volume="2"), style="ieee")
    assert "vol. 2" in out


def test_title_with_marker_skips_volume():
    out = format_reference(_book("Algebra Vol. 1", volume="1"), style="ams")
    assert out == "A. B. Smith, *Algebra Vol. 1*, Pub Press, Boston, 2011."


def test_ams_zh_edition_no_double_punct():
    bib = {"kind": "book", "title": "线性代数", "language": "zh", "edition_num": 2,
           "authors": [{"name": "张三"}], "publisher": "某某出版社", "publish_place": "北京", "year": "2011"}
    assert format_reference(bib, style="ams") == "张三, *线性代数*, 2版, 某某出版社, 北京, 2011."


@pytest.mark.parametrize("title", ["Vol. civil", "Volume Civil engineering", "Vol. Xi"])
def test_roman_token_is_uppercase_only(title):
    assert not _VOLUME_IN_TITLE.search(title)


@pytest.mark.parametrize("title", ["Volume II", "Vol. IV", "VOLUME 1", "Vol 3A"])
def test_roman_and_digit_markers_still_match(title):
    assert _VOLUME_IN_TITLE.search(title)


@pytest.mark.parametrize("v,expect", [("第2卷", "线性代数: 第2卷[M]"), ("上册", "线性代数: 上册[M]"), ("上", "线性代数: 上册[M]")])
def test_zh_volume_with_own_unit_not_doubled(v, expect):
    bib = {"kind": "book", "title": "线性代数", "language": "zh", "volume": v}
    assert expect in format_reference(bib, style="gbt7714")


@pytest.mark.parametrize("v", ["Vol. 2", "Volume 2", "vol 2"])
def test_latin_volume_with_own_prefix_not_doubled(v):
    out = format_reference(_book("Linear Algebra", volume=v), style="gbt7714")
    assert out.count("ol") == 1 and f": {v}[M]" in out


@pytest.mark.parametrize("v", [0, "0", "00", "  ", ""])
def test_zero_or_blank_volume_renders_nothing(v):
    base = format_reference(_book("Linear Algebra"), style="ams")
    assert format_reference(_book("Linear Algebra", volume=v), style="ams") == base


@pytest.mark.parametrize("style,expect", [
    ("ams", "A. B. Smith, *Linear Algebra*, 2nd ed., vol. 2, Pub Press, Boston, 2011."),
    ("vancouver", "Smith AB. Linear Algebra. 2nd ed. Vol. 2. Boston: Pub Press; 2011."),
    ("aps", "A. B. Smith, *Linear Algebra*, 2nd ed., Vol. 2 (Pub Press, Boston, 2011)."),
    ("ieee", "A. B. Smith, *Linear Algebra*, vol. 2, 2nd ed. Boston: Pub Press, 2011."),
])
def test_edition_before_volume_order(style, expect):
    assert format_reference(_book("Linear Algebra", edition_num=2, volume="2"), style=style) == expect


def test_aps_no_edition_volume():
    assert format_reference(_book("Linear Algebra", volume="2"), style="aps") == "A. B. Smith, *Linear Algebra*, Vol. 2 (Pub Press, Boston, 2011)."


def test_vancouver_no_edition_volume():
    assert format_reference(_book("Linear Algebra", volume="2"), style="vancouver") == "Smith AB. Linear Algebra. Vol. 2. Boston: Pub Press; 2011."


def test_ams_latin_edition_unchanged():
    out = format_reference(_book("Linear Algebra", edition_num=2), style="ams")
    assert out == "A. B. Smith, *Linear Algebra*, 2nd ed., Pub Press, Boston, 2011."
