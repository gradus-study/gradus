"""Merging same-book/same-page and same-URL references in render_citations. Synthetic fixtures only."""

from __future__ import annotations

import importlib
from pathlib import Path
import re
import socket
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugin"
for _p in (str(ROOT), str(PLUGIN)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

CIT_MARK_RE = re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]")

LAT_BOOK = {
    "kind": "book", "language": "en", "title": "Linear Algebra",
    "authors": [{"family": "Smith", "given": "Alice Brown"}], "edition_num": 2,
    "publisher": "Pub Press", "publish_place": "Boston", "year": 2011,
}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by the CIT-MERGE teaching gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


# ---------------------------------------------------------------- helpers


def _owner(metas):
    # Same lightweight fake as tests/gates/book_meta_d (render_citations uses _loc_cleanup,
    # CIT_MARK_RE and _bundle_meta only; the side records are written onto this object).
    return SimpleNamespace(
        _loc_cleanup=lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(" ,;"),
        CIT_MARK_RE=CIT_MARK_RE,
        _bundle_meta=dict(metas),
    )


def _render(metas, text, discipline="math"):
    owner = _owner(metas)
    citation_sources = importlib.import_module("plugin.tm.services.citation_sources")
    out = citation_sources.render_citations(owner, text, discipline)
    return out, owner


def _body(out):
    return out.split(":::references[", 1)[0].rstrip("\n")


def _ref_lines(out):
    assert ":::references[参考与引用]\n" in out, out
    return [
        line
        for line in out.split(":::references[参考与引用]\n", 1)[1].strip().splitlines()
        if line.startswith("::ref[")
    ]


def _kb(chunk_id, dk, page=3, book="线性代数"):
    src = book if page is None else "%s, p.%s" % (book, page)
    return {"src": src, "chunk_id": chunk_id, "document_key": dk, "page": page,
            "title": book, "book_title": book, "bib": None}


def _web(chunk_id, url):
    return {"src": "web|" + url, "chunk_id": chunk_id, "document_key": None, "page": None,
            "title": "", "book_title": "", "bib": None}


def _bib(chunk_id, dk, page, bib):
    return {"src": "", "chunk_id": chunk_id, "document_key": dk, "page": page,
            "title": "", "book_title": "", "bib": bib}


def _chunks_by_pos(owner):
    by_pos: dict = {}
    for rec in owner._cite_marker_map:
        by_pos.setdefault(rec["pos"], set()).update(rec["chunk_ids"])
    return by_pos


# ---------------------------------------------------------------- grouping


def test_same_book_same_page_merged():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 3)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[1]。"
    assert _ref_lines(out) == ["::ref[线性代数, p.3]{n=\"1\"}"]


def test_same_book_different_pages_not_merged():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 4)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[2]。"
    assert _ref_lines(out) == ["::ref[线性代数, p.3]{n=\"1\"}", "::ref[线性代数, p.4]{n=\"2\"}"]


def test_page_none_pair_merges_none_counts_as_a_value():
    metas = {1: _kb("c-1", "dk-A", None), 2: _kb("c-2", "dk-A", None)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[1]。"
    assert _ref_lines(out) == ["::ref[线性代数]{n=\"1\"}"]


def test_page_none_and_int_page_not_merged():
    metas = {1: _kb("c-1", "dk-A", None), 2: _kb("c-2", "dk-A", 3)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[2]。"


@pytest.mark.parametrize("p1, p2", [(3, "3"), (3, 3.0), (12, "12-13")])
def test_page_compared_as_int_after_int_page(p1, p2):
    metas = {1: _kb("c-1", "dk-A", p1), 2: _kb("c-2", "dk-A", p2)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[1]。"
    assert len(_ref_lines(out)) == 1


def test_web_merged_by_url_not_by_host():
    metas = {
        1: _web("c-1", "https://example.com/a"),
        2: _web("c-2", "https://example.com/a"),
        3: _web("c-3", "https://example.com/b"),
    }
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。丙 [c:3]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[1]。丙 :cite[2]。"
    assert _ref_lines(out) == ["::ref[example.com（网络）]{n=\"1\"}", "::ref[example.com（网络）]{n=\"2\"}"]


def test_missing_document_key_never_merged():
    metas = {1: _kb("c-1", None, 3), 2: _kb("c-2", None, 3)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[2]。"
    assert len(_ref_lines(out)) == 2


def test_titles_match_but_document_keys_differ_not_merged():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-B", 3)}
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[2]。"
    assert _ref_lines(out) == ["::ref[线性代数, p.3]{n=\"1\"}", "::ref[线性代数, p.3]{n=\"2\"}"]


# ---------------------------------------------------------------- markers and numbering


def test_combined_marker_with_one_group_collapses_to_one_number():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 3)}
    out, _ = _render(metas, "甲 [c:1,2]。")
    assert _body(out) == "甲 :cite[1]。"
    assert _ref_lines(out) == ["::ref[线性代数, p.3]{n=\"1\"}"]


def test_combined_marker_partial_collapse():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 3), 3: _kb("c-3", "dk-B", 3)}
    out, _ = _render(metas, "甲 [c:1,2,3]。")
    assert _body(out) == "甲 :cite[1,2]。"
    assert len(_ref_lines(out)) == 2


def test_normalized_variant_marker_merges():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-B", 3), 3: _kb("c-3", "dk-A", 3)}
    out, _ = _render(metas, "甲 [c:1, c:3]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[2]。"


def test_numbering_follows_first_appearance_of_any_member():
    metas = {
        1: _kb("c-1", "dk-B", 3, book="B书"),
        2: _kb("c-2", "dk-A", 3, book="A书"),
        3: _kb("c-3", "dk-A", 3, book="A书"),
    }
    out, _ = _render(metas, "甲 [c:2]。乙 [c:1]。丙 [c:3]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[2]。丙 :cite[1]。"
    assert _ref_lines(out) == ["::ref[A书, p.3]{n=\"1\"}", "::ref[B书, p.3]{n=\"2\"}"]


def test_inline_locator_kept_on_marker_non_medical():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 3), 3: _kb("c-3", "dk-B", 5)}
    out, _ = _render(metas, "甲 [c:1, 图2]。乙 [c:2, 图3]。丙 [c:3]。丁 [c:1,2, 图4]。")
    assert _body(out) == "甲 :cite[1]{loc=\"图2\"}。乙 :cite[1]{loc=\"图3\"}。丙 :cite[2]。丁 :cite[1]{loc=\"图4\"}。"
    lines = _ref_lines(out)
    assert lines == ["::ref[线性代数, p.3]{n=\"1\"}", "::ref[线性代数, p.5]{n=\"2\"}"]
    assert not any("图" in line for line in lines)


def test_medical_loc_joined_and_deduplicated():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 3), 3: _kb("c-3", "dk-A", 3)}
    out, _ = _render(metas, "甲 [c:1, 图1]。乙 [c:2, 图2]。丙 [c:3, 图1]。", discipline="medical")
    assert _body(out) == "甲 :cite[1]。乙 :cite[1]。丙 :cite[1]。"
    assert _ref_lines(out) == ["::ref[线性代数, p.3 · 图1; 图2]{n=\"1\"}"]


def test_bib_entry_uses_first_member_metadata():
    metas = {
        1: _bib("c-1", "dk-A", 12, LAT_BOOK),
        2: _bib("c-2", "dk-A", 12, dict(LAT_BOOK, title="Other Title")),
    }
    out, _ = _render(metas, "甲 [c:1]。乙 [c:2]。")
    assert _body(out) == "甲 :cite[1]。乙 :cite[1]。"
    assert _ref_lines(out) == [
        "::ref[A. B. Smith, \\*Linear Algebra\\*, 2nd ed., Pub Press, Boston, 2011, p. 12.]{n=\"1\"}"]


# ---------------------------------------------------------------- P5 anchors


def test_cite_groups_content():
    metas = {
        1: _kb("c-1", "dk-A", 3),
        2: _kb("c-2", "dk-A", 3),
        3: _web("c-3", "https://example.com/a"),
        4: _kb("c-4", "dk-B", 5),
    }
    out, owner = _render(metas, "甲 [c:2]。乙 [c:1]。丙 [c:3]。丁 [c:4]。")
    groups = owner._cite_groups
    assert set(groups) == {1, 2, 3}
    assert groups[1] == {"members": ["c-2", "c-1"], "pages": [3, 3],
                         "document_key": "dk-A", "kind": "kb"}
    assert groups[3] == {"members": ["c-4"], "pages": [5],
                         "document_key": "dk-B", "kind": "kb"}
    assert groups[2]["members"] == ["c-3"]
    assert groups[2]["kind"] == "web"


def test_marker_map_recovers_each_marker_chunk_ids():
    metas = {
        1: _kb("c-1", "dk-A", 3),
        2: _kb("c-2", "dk-A", 3),
        3: _web("c-3", "https://example.com/a"),
        4: _kb("c-4", "dk-B", 5),
    }
    out, owner = _render(metas, "甲 [c:2]。乙 [c:1,3]。丙 [c:4, 图5]。")
    body = _body(out)
    assert body == "甲 :cite[1]。乙 :cite[1,2]。丙 :cite[3]{loc=\"图5\"}。"
    positions = [m.start() for m in re.finditer(r":cite\[", body)]
    assert len(positions) == 3
    by_pos = _chunks_by_pos(owner)
    assert set(by_pos) == set(positions)
    expected = [{"c-2"}, {"c-1", "c-3"}, {"c-4"}]
    for pos, want in zip(positions, expected):
        assert by_pos[pos] == want
        nums = {int(x) for x in re.match(r":cite\[(\d+(?:,\s*\d+)*)", out[pos:]).group(1).split(",")}
        for rec in owner._cite_marker_map:
            if rec["pos"] == pos:
                assert rec["out"] in nums


def test_marker_map_recovers_chunk_ids_for_medical_locators():
    metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-A", 3)}
    out, owner = _render(metas, "甲 [c:1, 图1]。乙 [c:2, 图2]。", discipline="medical")
    body = _body(out)
    assert body == "甲 :cite[1]。乙 :cite[1]。"
    positions = [m.start() for m in re.finditer(r":cite\[", body)]
    by_pos = _chunks_by_pos(owner)
    assert by_pos[positions[0]] == {"c-1"}
    assert by_pos[positions[1]] == {"c-2"}
    assert {rec["out"] for rec in owner._cite_marker_map} == {1}
