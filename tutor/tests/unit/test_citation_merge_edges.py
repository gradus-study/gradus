"""Citation merging edge cases (fakes only, no network)."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]

from plugin.tm.services.citation_sources import render_citations  # noqa: E402

MARK = re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]")


def _run(metas, text, discipline="math"):
    owner = SimpleNamespace(
        _loc_cleanup=lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(" ,;"),
        CIT_MARK_RE=MARK, _bundle_meta=dict(metas))
    return render_citations(owner, text, discipline), owner


def _kb(cid, dk, page=3):
    return {"src": "书, p.%s" % page, "chunk_id": cid, "document_key": dk, "page": page,
            "title": "书", "book_title": "书", "bib": None}


def test_no_markers_resets_records_and_returns_text() -> None:
    out, owner = _run({}, "没有引用。")
    assert out == "没有引用。" and owner._cite_groups == {} and owner._cite_marker_map == []


def test_member_without_chunk_id_is_skipped_but_group_exists() -> None:
    metas = {1: _kb("", "dk", 3), 2: _kb("c-2", "dk", 3)}
    out, owner = _run(metas, "甲 [c:1]。乙 [c:2]。")
    assert owner._cite_groups[1]["members"] == ["c-2"]
    assert owner._cite_groups[1]["pages"] == [3]
    assert [r["chunk_ids"] for r in owner._cite_marker_map] == [[], ["c-2"]]


def test_one_record_per_out_number_with_only_its_members() -> None:
    metas = {1: _kb("c-1", "dk-A"), 2: _kb("c-2", "dk-A"), 3: _kb("c-3", "dk-B")}
    out, owner = _run(metas, "甲 [c:1,2,3]。")
    recs = owner._cite_marker_map
    assert [(r["out"], r["chunk_ids"]) for r in recs] == [(1, ["c-1", "c-2"]), (2, ["c-3"])]
    assert len({r["pos"] for r in recs}) == 1 and out[recs[0]["pos"]:].startswith(":cite[")


def test_marker_order_inside_marker_is_kept() -> None:
    metas = {1: _kb("c-1", "dk-A"), 2: _kb("c-2", "dk-B")}
    out, _ = _run(metas, "甲 [c:2,1]。")
    assert out.split("\n")[0] == "甲 :cite[1,2]。"
    out, _ = _run(metas, "甲 [c:1]。乙 [c:2,1]。")
    assert out.split("\n")[0] == "甲 :cite[1]。乙 :cite[2,1]。"


def test_pages_use_int_page_and_pos_survives_prior_collapsing() -> None:
    metas = {1: _kb("c-1", "dk", "12-13"), 2: _kb("c-2", "dk", 12)}
    out, owner = _run(metas, "甲 [c:1,2]。乙 [c:2]。")
    assert owner._cite_groups[1]["pages"] == [12, 12]
    body = out.split(":::references[")[0]
    assert [r["pos"] for r in owner._cite_marker_map] == [m.start() for m in re.finditer(r":cite\[", body)]


def test_existing_reference_section_still_records_anchors() -> None:
    metas = {1: _kb("c-1", "dk")}
    out, owner = _run(metas, '甲 [c:1]。\n\n:::references[参考与引用]\n::ref[x]{n="1"}\n:::')
    assert owner._cite_groups[1]["members"] == ["c-1"] and out.count(":::references[") == 1


def test_medical_distinct_locs_per_member_joined() -> None:
    metas = {1: _kb("c-1", "dk"), 2: _kb("c-2", "dk")}
    out, _ = _run(metas, "甲 [c:1, 图1]。乙 [c:2, 图1]。", discipline="medical")
    assert "p.3 · 图1" in out


def test_duplicate_chunk_id_under_two_numbers_is_listed_once() -> None:
    metas = {1: _kb("A", "dk", 3), 2: _kb("A", "dk", 3), 3: _kb("B", "dk", 3)}
    _, owner = _run(metas, "甲 [c:1]。乙 [c:2]。丙 [c:3]。")
    g = owner._cite_groups[1]
    assert g["members"] == ["A", "B"] and g["pages"] == [3, 3]


def test_reference_entries_are_separate_markdown_blocks() -> None:
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-B", 4), 3: _kb("c-3", "dk-C", 5)}
    out, _ = _run(metas, "甲 [c:1]。乙 [c:2]。丙 [c:3]。")
    tail = out.split(":::references[参考与引用]\n", 1)[1]
    blocks = tail.removesuffix("\n:::").split("\n")
    assert len(blocks) == 3
    assert [re.search(r'n="(\d+)"', b)[1] for b in blocks] == ["1", "2", "3"]
    assert all(b.startswith("::ref[") for b in blocks)
    assert all("\n" not in b for b in blocks)
