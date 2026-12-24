"""Asking by kind of material: the request on the wire, what a later request leaves out, and the labels."""
import asyncio
import json
from types import SimpleNamespace

import pytest
import teaching_pipe

from test_search_contract import client, endpoint, example, flow_for
from tm.infra.prompt_registry import PromptRegistry
from tm.services import dialogue_planner as dp
from tm.services.bridge import BridgeSource
from tm.services.citation_sources import render_citations
from tm.services.discipline import DisciplineVerdict
from tm.services.search_contract import validate_search
from tm.services.source_identity import MODEL_LABELS, reference_label
from tm.services.turn_model import RequestCriteria, RetrievalRequest

MATH = DisciplineVerdict("math", "course")


def request(kind="reference", **criteria):
    return RetrievalRequest("SYNTH passage", RequestCriteria(
        ("定义",), criteria.get("books", ()), criteria.get("discipline")), material_kind=kind)


def answer(rows=(), reason="retrieved", **extra):
    return {"schema_version": "dt.retrieval_search.v5", "outcome": "results" if rows else "weak",
            "reason_code": reason, "notes": [], "sources": list(rows), **extra}


def row(chunk_id, identity="public_reference", **extra):
    return {"chunk_id": chunk_id, "document_key": None if identity == "web" else "doc", "title": "scope.pdf",
            "text": f"SYNTH {chunk_id}", "page": 10, "score": 0.9, "source_identity": identity,
            "material_role": "none", **extra}


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_the_search_tool_asks_for_a_kind_and_names_no_place(protocol):
    tool = dp.search_tool_definition(protocol)
    body = tool.get("function", tool)
    schema = body["parameters"]
    assert schema["required"][0] == "material"
    assert schema["properties"]["material"]["enum"] == ["from_student", "reference"]
    text = json.dumps(tool, ensure_ascii=False).lower()
    for place in ("attach", "knowledge base", "library", "web", "internet", "upload", "chunk"):
        assert place not in text, place


def test_a_textbook_the_student_sent_is_asked_for_as_theirs():
    schema = dp.search_tool_definition("responses")["parameters"]["properties"]["material"]["description"]
    core, page = (PromptRegistry().get(name) for name in (
        "dialogue/planner/core", "dialogue/planner/wiki/T6-using-retrieved-material"))
    sent, looked_up = schema.split("reference:")
    assert "their textbook when they sent the book itself" in sent
    assert "a textbook they did not send" in looked_up
    assert "their textbook when they sent the book itself" in core and "a textbook they did not send" in core
    assert "When the book is a file they sent, it is `from_student`" in page


def test_a_request_without_a_kind_is_refused():
    raw = {"content": "SYNTH", "criteria": {"content_types": ["定义"], "discipline": None}}
    with pytest.raises(ValueError):
        dp.parse_search_request(json.dumps(raw))
    assert dp.parse_search_request(json.dumps({**raw, "material": "from_student"}))[0].material_kind == "from_student"


def test_what_the_student_sent_is_asked_for_without_anything_about_references():
    with endpoint(example("from_student")) as sent:
        hinted = client()
        hinted.learner_hint = {"learned_disciplines": ["math"]}
        flow, _, _, _ = flow_for([example("from_student")])
        flow._port = hinted
        flow.default_discipline = MATH
        outcome = asyncio.run(flow.retrieve_requests([request("from_student", books=("b",), discipline=MATH)]))
    (body,) = sent
    validate_search(body, "request")
    assert body["material_kind"] == "from_student"
    assert not {"intent", "discipline", "scope", "prefer_document_keys", "learner_hint"} & set(body)
    assert [item.source_identity for item in outcome.items] == ["from_student"]


def test_a_subject_in_doubt_does_not_split_a_search_of_the_students_files():
    for kind, calls in (("from_student", 1), ("reference", 2)):
        flow, port, _, _ = flow_for([answer([row("c1")])])
        flow.discipline_scope = (MATH, DisciplineVerdict("physics", "course"))
        # The recording port takes any keyword; the real one names them.
        flow._port_takes = lambda name: True
        asyncio.run(flow.retrieve_requests([request(kind)]))
        assert len(port.calls) == calls


def test_given_passages_are_left_out_of_the_next_search():
    flow, port, _, _ = flow_for([answer([row("c1")]), answer(reason="no_more_sources")])
    asyncio.run(flow.retrieve_requests([request()]))
    asyncio.run(flow.retrieve_requests([request()], given_ids=("c1", "web-1", "c1")))
    assert "exclude_chunk_ids" not in port.calls[0]
    assert port.calls[1]["exclude_chunk_ids"] == ("c1", "web-1")


def test_a_merged_question_and_answer_is_given_with_each_of_its_rows():
    merged = BridgeSource.from_row(row("q", members=[{"chunk_id": "q"}, {"chunk_id": "a"}, {"chunk_id": " "}]))
    assert merged.given_ids == ("q", "q", "a")
    assert BridgeSource.from_row(row("q")).given_ids == ("q",)


@pytest.mark.parametrize("kind", ["reference", "from_student"])
def test_the_exclusion_list_fits_the_contract_and_keeps_the_latest(kind):
    ids = [f"c{i}" for i in range(250)]
    with endpoint(answer([row("new")])) as sent:
        asyncio.run(client().search(query="q", material_kind=kind, intent={"intent_id": "x"}, top_k=10,
                                    exclude_chunk_ids=ids))
    validate_search(sent[0], "request")
    assert sent[0]["exclude_chunk_ids"] == ids[50:]


@pytest.mark.parametrize("identity, zh, en", [
    ("from_student", "（你发的文件）", "(your file)"),
    ("course_material", "（你的课程资料）", "(your course material)"),
    ("own_material", "（你的其他资料）", "(your own material)"),
    ("public_reference", "（公共参考书）", "(public reference book)"),
    ("web", "（网络）", "(web)"),
])
def test_the_reference_list_says_what_a_source_is_to_the_student(identity, zh, en):
    assert reference_label(identity, english=False) == zh
    assert reference_label(identity, english=True).strip() == en
    assert identity in MODEL_LABELS


@pytest.mark.parametrize("language, expected", [("zh", "scope, p.10（你发的文件）"), ("en", "scope, p.10 (your file)")])
def test_a_file_the_student_sent_is_not_listed_as_a_knowledge_base(language, expected):
    owner = SimpleNamespace(CIT_MARK_RE=teaching_pipe.Pipe.CIT_MARK_RE,
                            _loc_cleanup=teaching_pipe.Pipe._loc_cleanup, _turn_language=language, _bundle_meta={
        1: {"src": "scope.pdf", "title": "scope.pdf", "page": 10, "source_identity": "from_student"}})
    text = "The time base is set by the knob [c:1]." if language == "en" else "时基由旋钮设定 [c:1]。"
    out = render_citations(owner, text, "math")
    assert expected in out and "知识库" not in out and "knowledge base" not in out.lower()


@pytest.mark.parametrize("identity, label", sorted(MODEL_LABELS.items()))
def test_only_course_material_is_labelled_as_the_students_course(identity, label):
    assert ("课程" in label) == (identity == "course_material")


@pytest.mark.parametrize("identity, listed", [("own_material", True), ("public_reference", False)])
def test_the_students_own_material_never_reads_like_a_textbook(identity, listed):
    """A formatted entry has no label, except that the student's own material says what it is."""
    owner = SimpleNamespace(CIT_MARK_RE=teaching_pipe.Pipe.CIT_MARK_RE,
                            _loc_cleanup=teaching_pipe.Pipe._loc_cleanup, _turn_language="zh", _bundle_meta={
        1: {"src": "s", "title": "s", "page": 10, "source_identity": identity,
            "bib": {"title": "信号笔记", "language": "zh"}}})
    out = render_citations(owner, "定义 [c:1]。", "math")
    assert "信号笔记" in out and ("（你的其他资料）" in out) is listed
