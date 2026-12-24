from types import SimpleNamespace

import pytest

import teaching_pipe
from tm.services import citation_sources
from tm.services.citation_sources import render_citations


def _render(bundle, text, discipline="math"):
    logs = []
    owner = SimpleNamespace(
        _bundle_meta=bundle,
        CIT_MARK_RE=teaching_pipe.Pipe.CIT_MARK_RE,
        _loc_cleanup=teaching_pipe.Pipe._loc_cleanup,
        _log=lambda level, code, **fields: logs.append((code, fields)),
    )
    rendered = render_citations(owner, text, discipline)
    return rendered, owner, logs


def test_no_sources_drop_invented_marks_and_emit_no_references():
    text, owner, logs = _render({}, "凭自身知识讲解[c:1][c:2]。")

    assert text == "凭自身知识讲解。"
    assert owner._cite_groups == {}
    assert owner._cite_marker_map == []
    assert owner._cite_out_first == {}
    assert citation_sources.rows(owner) == []
    assert logs == [("citation_render", {"citations_dropped": 2})]


@pytest.mark.parametrize("discipline", ["math", "medicine"])
def test_only_delivered_source_numbers_survive_including_sparse_ids(discipline):
    bundle = {
        1: {"src": "教材甲", "chunk_id": "a"},
        3: {"src": "教材乙", "chunk_id": "b"},
    }
    text, owner, logs = _render(
        bundle, "甲[c:9]乙[c:0,2,3, p. 7]丙[c:1, c:99]丁[c:8, 图2]。",
        discipline,
    )

    body, references = text.split(":::references[参考与引用]\n")
    expected_loc = "" if discipline == "medicine" else '{loc="p. 7"}'
    assert body.rstrip() == f"甲乙:cite[1]{expected_loc}丙:cite[2]丁。"
    reference_loc = " · p. 7" if discipline == "medicine" else ""
    assert f'::ref[教材乙{reference_loc}]{{n="1"}}' in references
    assert '::ref[教材甲]{n="2"}' in references
    assert set(owner._cite_groups) == {1, 2}
    assert owner._cite_out_first == {1: 3, 2: 1}
    assert [(row["out"], row["chunk_ids"]) for row in owner._cite_marker_map] == [
        (1, ["b"]), (2, ["a"]),
    ]
    assert all(body[row["pos"]:].startswith(":cite[") for row in owner._cite_marker_map)
    assert logs == [("citation_render", {"citations_dropped": 5})]


def test_valid_marks_and_reference_list_are_unchanged():
    bundle = {1: {"src": "教材甲", "chunk_id": "a"}}
    clean, _, logs = _render(bundle, "甲[c:1, p. 7]乙[c:1]。")
    filtered, _, dropped_logs = _render(bundle, "甲[c:1,9, p. 7]乙[c:1]。")

    assert filtered == clean
    assert logs == []
    assert dropped_logs == [("citation_render", {"citations_dropped": 1})]
