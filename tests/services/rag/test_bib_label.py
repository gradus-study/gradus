"""Display labels derived from published bib records."""

# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.services.rag.bib_label import BibDisplayLabel


def test_english_volume_is_appended_as_vol():
    assert BibDisplayLabel.of({"title": "Algebra", "volume": "2", "kind": "book"}) == "Algebra, Vol. 2"


@pytest.mark.parametrize(("volume", "expected"), [("上", "高等数学 上册"), ("中", "高等数学 中册"), ("下", "高等数学 下册")])
def test_chinese_half_volume_is_appended_as_ce(volume, expected):
    assert BibDisplayLabel.of({"title": "高等数学", "volume": volume, "kind": "book"}) == expected


@pytest.mark.parametrize("kind", ["journal", "paper"])
def test_non_book_kind_never_appends_a_volume(kind):
    assert BibDisplayLabel.of({"title": "Journal of Algebra", "volume": "2", "kind": kind}) == "Journal of Algebra"


def test_title_that_already_has_the_volume_is_not_repeated():
    assert (
        BibDisplayLabel.of({"title": "Algebra Volume 2", "volume": "2", "kind": "book"})
        == "Algebra Volume 2"
    )


def test_conflicting_title_volume_is_not_appended():
    assert BibDisplayLabel.of({"title": "代数 第3卷", "volume": "2", "kind": "book"}) == "代数 第3卷"


def test_letter_suffixed_volume_is_not_repeated_in_the_label():
    assert (
        BibDisplayLabel.of({"title": "Calculus, Volume 4A", "volume": "4A", "kind": "book"})
        == "Calculus, Volume 4A"
    )
    assert BibDisplayLabel.of({"title": "Calculus", "volume": "4A", "kind": "book"}) == "Calculus, Vol. 4A"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Calculus, Vol. 2e", set()),
        ("Calculus, Part 3D", set()),
        ("Calculus, Vol. 4A", {"4A"}),
    ],
)
def test_volume_markers_do_not_consume_edition_or_part_suffixes(title, expected):
    from deeptutor.services.rag.book_meta_merge import _record_volumes

    assert _record_volumes(title) == expected


@pytest.mark.parametrize(
    ("bib", "expected"),
    [
        ({"title": "Calculus", "display_label": "Calculus: 第2卷", "volume": "2", "kind": "book"}, "Calculus: 第2卷"),
        ({"title": "Calculus", "volume": "2"}, "Calculus"),
        ({"title": "Calculus", "volume": "", "kind": "book"}, "Calculus"),
        ({"title": "Calculus", "volume": None, "kind": "book"}, "Calculus"),
    ],
)
def test_label_prefers_display_label_and_ignores_missing_or_empty_inputs(bib, expected):
    assert BibDisplayLabel.of(bib) == expected
