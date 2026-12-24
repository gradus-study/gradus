"""A volume marker embedded in a book title moves to ``volume``.

GB/T 7714—2015 §7.2.3 example 5 cites a multi-volume monograph as
``题名: 第N卷 分卷名``.  The title keeps the common title, ``volume`` carries the
volume, and an empty subtitle receives the part name.  Synthetic merged documents
only; no book text is read.
"""

# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from deeptutor.services.rag.bib_label import BibDisplayLabel
from deeptutor.services.rag.book_meta_publish import build_bib, publish


def _cell(value, source="cip"):
    return {"value": value, "source": source, "confidence": "high"}


def _merged(title, *, subtitle=None, volume=None, edition=None, kind="book", display_label=None):
    fields = {"title": _cell(title)}
    if subtitle is not None:
        fields["subtitle"] = _cell(subtitle)
    if volume is not None:
        fields["volume"] = _cell(volume)
    if edition is not None:
        fields["edition"] = _cell(edition)
    return {
        "kind": kind,
        "fields": fields,
        "display_label": display_label or title,
        "source_path": "synthetic/g-book.pdf",
        "sha256": "a" * 64,
    }


def test_art_of_computer_programming_volume_moves_out_of_title():
    bib = build_bib(
        _merged(
            "The Art of Computer Programming: Volume 3",
            subtitle="Sorting and Searching",
            volume="3",
        )
    )
    assert bib["title"] == "The Art of Computer Programming"
    assert bib["subtitle"] == "Sorting and Searching"
    assert bib["volume"] == "3"


def test_tcp_ip_illustrated_volume_moves_out_of_title():
    bib = build_bib(_merged("TCP/IP illustrated, Volume 1", subtitle="The Protocols", volume="1"))
    assert bib["title"] == "TCP/IP illustrated"
    assert bib["subtitle"] == "The Protocols"
    assert bib["volume"] == "1"


def test_chinese_bracketed_volume_is_read_when_extraction_gave_no_volume():
    bib = build_bib(_merged("虚构引论(第3卷)基本结构"))
    assert bib["title"] == "虚构引论"
    assert bib["subtitle"] == "基本结构"
    assert bib["volume"] == "3"


def test_chinese_volume_and_edition_are_removed_from_title():
    bib = build_bib(_merged("虚构引论 第一卷·基础代数 第二版", edition="第2版"))
    assert bib["title"] == "虚构引论"
    assert bib["subtitle"] == "基础代数"
    assert bib["volume"] == "1"
    assert bib["edition"] == "第2版"


def test_already_split_record_keeps_the_target_shape():
    bib = build_bib(
        _merged(
            "虚构引论",
            subtitle="线性代数",
            volume="2",
            display_label="虚构引论·线性代数 第2卷",
        )
    )
    assert bib["title"] == "虚构引论"
    assert bib["subtitle"] == "线性代数"
    assert bib["volume"] == "2"
    assert bib["display_label"] == "虚构引论·线性代数 第2卷"


def test_subject_fascicle_is_not_a_volume():
    bib = build_bib(_merged("高等数学 线性代数分册"))
    assert bib["title"] == "高等数学 线性代数分册"
    assert "volume" not in bib


def test_standard_part_is_not_a_volume():
    bib = build_bib(_merged("IEEE 802.11 Part 11 Wireless LAN"))
    assert bib["title"] == "IEEE 802.11 Part 11 Wireless LAN"
    assert "volume" not in bib


@pytest.mark.parametrize(
    "title",
    [
        "ISO/IEC 9899:2018 Part 2",
        "IEEE/ISO 11073 Part 1",
        "ISO/TS 16949 Part 3",
        "GB/T 7714 第2部分",
    ],
)
def test_standard_prefix_is_not_a_volume(title):
    bib = build_bib(_merged(title))
    assert bib["title"] == title
    assert "volume" not in bib


@pytest.mark.parametrize("half", ["上", "中", "下"])
def test_half_volume_in_title_is_split_out(half):
    bib = build_bib(_merged(f"高等数学 {half}册"))
    assert bib["title"] == "高等数学"
    assert bib["volume"] == half


def test_split_half_volume_is_displayed_as_the_original_half_form():
    merged = _merged("线性代数（上册）")
    merged.pop("display_label")
    bib = build_bib(merged)
    assert bib["title"] == "线性代数"
    assert bib["volume"] == "上"
    assert "display_label" not in bib
    assert BibDisplayLabel.of(bib) == "线性代数 上册"


def test_title_volume_conflicting_with_existing_volume_is_left_alone():
    bib = build_bib(_merged("Algebra Volume 3", volume="2"))
    assert bib["title"] == "Algebra Volume 3"
    assert bib["volume"] == "2"


def test_half_marker_conflicting_with_existing_volume_is_left_alone():
    bib = build_bib(_merged("线性代数（上册）", volume="2"))
    assert bib["title"] == "线性代数（上册）"
    assert bib["volume"] == "2"


def test_part_already_in_subtitle_is_not_a_volume():
    bib = build_bib(_merged("Handbook of Examples", subtitle="Part 1"))
    assert bib["title"] == "Handbook of Examples"
    assert bib["subtitle"] == "Part 1"
    assert "volume" not in bib


def test_edition_stays_in_title_when_edition_field_is_empty():
    bib = build_bib(_merged("Calculus 2nd ed. Volume 2"))
    assert bib["title"] == "Calculus 2nd ed."
    assert bib["volume"] == "2"
    assert "edition" not in bib


def test_nfkc_is_not_written_back_into_the_title():
    bib = build_bib(_merged("Ａｌｇｅｂｒａ Volume 2"))
    assert bib["title"] == "Ａｌｇｅｂｒａ"
    assert bib["volume"] == "2"


def test_migrated_subtitle_keeps_the_title_cells_source():
    bib = build_bib(_merged("虚构引论 第3卷 基本结构"))
    assert bib["subtitle"] == "基本结构"
    assert bib["sources"]["subtitle"] == "cip"


def test_period_around_the_volume_marker_is_not_left_in_the_title_or_subtitle():
    bib = build_bib(_merged("Calculus. Volume 2."))
    assert bib["title"] == "Calculus"
    assert "subtitle" not in bib
    assert bib["volume"] == "2"


def test_file_name_title_with_a_period_before_the_volume_marker():
    from deeptutor.services.rag.book_meta import clean_filename

    title = clean_filename("Calculus. Volume 2.pdf")["title"]
    bib = build_bib(_merged(title))
    assert bib["title"] == "Calculus"
    assert "subtitle" not in bib
    assert bib["volume"] == "2"


def test_chinese_full_stop_before_the_volume_marker_is_removed():
    bib = build_bib(_merged("微积分。第2卷"))
    assert bib["title"] == "微积分"
    assert bib["volume"] == "2"


def test_abbreviation_period_before_the_volume_marker_is_kept():
    bib = build_bib(_merged("U.S. Volume 2"))
    assert bib["title"] == "U.S."
    assert bib["volume"] == "2"


@pytest.mark.parametrize(
    ("title", "edition", "expected_title", "expected_subtitle", "expected_volume"),
    [
        ("Calculus, Volume 2 (2nd ed., revised)", None, "Calculus", "(2nd ed., revised)", "2"),
        ("虚构引论（第3卷，修订版）", None, "虚构引论（修订版）", None, "3"),
        ("Calculus 2nd ed. Volume 2", "3rd ed.", "Calculus 2nd ed.", None, "2"),
        ("Calculus 2nd ed. Volume 2", "2nd ed.", "Calculus", None, "2"),
        ("Calculus. Volume 2.", None, "Calculus", None, "2"),
        ("微积分。第2卷", None, "微积分", None, "2"),
        ("Linear Algebra (Vol. 2)", None, "Linear Algebra", None, "2"),
        ("Physics, Vol. II, Part 1", None, "Physics", "Part 1", "2"),
        ("线性代数（上册）", None, "线性代数", None, "上"),
        ("Calculus, Volume 4A", None, "Calculus", None, "4A"),
        ("U.S. History Volume 2", None, "U.S. History", None, "2"),
        ("BS 7671 Part 2", None, "BS 7671 Part 2", None, None),
        ("CSA C22.1 Part 1", None, "CSA C22.1 Part 1", None, None),
        ("NFPA 70 Part 2", None, "NFPA 70 Part 2", None, None),
        ("API 579 Part 2", None, "API 579 Part 2", None, None),
        (
            "BS 7671 Requirements for Electrical Installations Part 2",
            None,
            "BS 7671 Requirements for Electrical Installations Part 2",
            None,
            None,
        ),
        ("Physics Vol. 1 & 2", None, "Physics Vol. 1 & 2", None, None),
        ("Physics Vol. 1 and 2", None, "Physics Vol. 1 and 2", None, None),
        ("Physics Vol. 1, 2", None, "Physics Vol. 1, 2", None, None),
        ("Physics Vol. 1/2", None, "Physics Vol. 1/2", None, None),
        ("Physics 第1、2卷", None, "Physics 第1、2卷", None, None),
        ("Calculus. An Introduction", None, "Calculus. An Introduction", None, None),
        ("中国中篇小说选", None, "中国中篇小说选", None, None),
        ("上下五千年", None, "上下五千年", None, None),
        ("中华上下五千年（上册）", None, "中华上下五千年", None, "上"),
        ("高等数学上册", None, "高等数学", None, "上"),
        ("代数第2卷", None, "代数", None, "2"),
        ("第二次世界大战史", None, "第二次世界大战史", None, None),
        ("微积分第2卷习题", None, "微积分第2卷习题", None, None),
        ("Calculus Vol. 2 of 3", None, "Calculus Vol. 2 of 3", None, None),
        ("Partial Differential Equations", None, "Partial Differential Equations", None, None),
        ("The Book 2", None, "The Book 2", None, None),
        ("Book of Proof", None, "Book of Proof", None, None),
    ],
)
def test_volume_and_edition_split_invariants(title, edition, expected_title, expected_subtitle, expected_volume):
    def balanced(text):
        pairs = {"(": ")", "（": "）", "[": "]", "【": "】", "《": "》"}
        stack = []
        for char in text:
            if char in pairs:
                stack.append(pairs[char])
            elif char in pairs.values():
                if not stack or stack.pop() != char:
                    return False
        return not stack

    merged = _merged(title, edition=edition)
    before = copy.deepcopy(merged)
    bib = build_bib(merged)
    assert merged == before
    assert bib["title"] == expected_title
    assert bib.get("subtitle") == expected_subtitle
    if expected_subtitle is None:
        assert "subtitle" not in bib
    assert bib.get("volume") == expected_volume
    for text in (bib["title"], bib.get("subtitle")):
        if text:
            assert balanced(text)
    if bib.get("subtitle"):
        assert any(char.isalnum() for char in bib["subtitle"])


def test_republish_with_prior_is_idempotent(tmp_path: Path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    old = {
        "bib": {"title": "虚构引论(第3卷)基本结构", "display_label": "虚构引论(第3卷)基本结构"}
    }
    path = root / "k1" / "doc_meta.json"
    path.write_text(json.dumps({"dk": old}, ensure_ascii=False) + "\n", encoding="utf-8")
    matches = {("k1", "dk"): _merged("虚构引论(第3卷)基本结构")}

    first = publish(root, matches)
    assert first["written"] == 1
    after_first = json.loads(path.read_text(encoding="utf-8"))
    assert after_first["dk"]["bib"]["title"] == "虚构引论"
    assert after_first["dk"]["bib"]["volume"] == "3"

    second = publish(root, matches)
    assert second["written"] == 0
    assert second["unchanged"] == 1
    assert json.loads(path.read_text(encoding="utf-8")) == after_first
