"""What a search could not look at reaches the planner; how it failed does not."""

import asyncio

import pytest

from tm.services import TopKPolicy
from tm.services.bridge import BridgeRetrievalFlow, BridgeSource, search_incomplete, search_limits
from tm.services.dialogue_planner import EVIDENCE_TOKENS
from tm.services.discipline import DisciplineVerdict
from tm.services.turn_model import RequestCriteria, RetrievalRequest
from tm.services.writer_budget import budget_sources

PART_FAILED = "部分检索不可用:search_timeout"


def _row(name, **fields):
    return {"chunk_id": name, "document_id": "book-id", "title": "b", "text": name, **fields}


def _web(position, page):
    """The same position in two searches can be two pages; a web row has no document key."""
    return _row(f"web-{position}", document_key=None, source_identity="web",
                text=page, url=f"https://example.test/{page}")


def _response(rows, outcome="weak", reason="low_match", notes=()):
    return {"sources": rows, "outcome": outcome, "reason_code": reason, "notes": list(notes)}


def _flow(answer, disciplines=("math", "engineering")):
    calls = []

    class Port:
        async def search(self, *, discipline=None, **kwargs):
            calls.append(getattr(discipline, "main", None))
            return answer[calls[-1]] if isinstance(answer, dict) and calls[-1] in answer else answer

    flow = BridgeRetrievalFlow(Port(), TopKPolicy, lambda _: asyncio.sleep(0),
                               lambda *args, **kwargs: None)
    flow.discipline_scope = tuple(DisciplineVerdict(name, "jev") for name in disciplines)
    return flow, calls


@pytest.mark.parametrize(("note", "expected"), [
    (PART_FAILED, "Part of the search did not finish; there may still be a match."),
    ("Student files: none in this conversation is long enough to be searched.",
     "The files sent in this conversation are not searched: each is short enough to be given to you whole."),
    ("Student files searched: no matching passage.",
     "The student's files were searched; no passage matched."),
    ("Student files not read yet: 1.",
     "Files of the student not searched, because they are still being read: 1."),
    ("Student files unreadable: 1.",
     "Files of the student that could not be read, so they were not searched: 1."),
    ("Student files with pages that could not be read: 7 pages.",
     "Pages of the student's long files that could not be read, so they were not searched: 7."),
    ("Student files left out: 3 matching passages.",
     "Passages of the student's files that matched but are not in this result: 3."),
    ("Student files in another language searched by shared words only: 412 passages.",
     "Passages of the student's files in another language than this request, so only names, symbols "
     "and numbers could match them: 412. Ask again with the key terms in their language."),
    ("Student files partly searched: 3000 of 41250 passages (newest files first, from their first page).",
     "Only part of the student's files was searched; the rest may still hold a match."),
    ("Student's own materials in another language searched by shared words only: 412 passages.",
     "Passages of the student's own material in another language than this request, so only names, symbols "
     "and numbers could match them: 412. Ask again with the key terms in their language."),
    ("Student's own materials not searched yet: 3 files.",
     "Some of the student's own material has not been read in, so it was not searched."),
    ("Student's own materials in a format that cannot be searched: 1 files.",
     "Some of the student's own material has not been read in, so it was not searched."),
    ("Student's own materials not searched: 2 libraries without a clear owner.",
     "Some of the student's own material was not searched, and asking again this turn will not reach it."),
    ("Student's own materials not searched: 1 libraries over the limit of 5.",
     "Some of the student's own material was not searched, and asking again this turn will not reach it."),
    ("Textbook routing completed without a selected knowledge base.",
     "No reference books were searched."),
    ("shared_libraries_unreadable",
     "Shared materials could not be read right now; the student's own materials were still searched."),
    ("Web supplement failed: deadline; KB outcome and candidates retained.",
     "A web search did not finish."),
])
def test_a_limit_of_the_search_gets_one_fixed_sentence(note, expected):
    assert search_limits([note, note]) == [expected]


@pytest.mark.parametrize("note", [
    "Search diagnostic: hybrid_request_failed.",
    "Text search unavailable: search_failed; no automatic web supplement attempted.",
    "Web supplement failed: low_confidence; KB outcome and candidates retained.",
    "Web supplement failed: no_results; KB outcome and candidates retained.",
    "Web supplement skipped: scope.",
    "Query writer fallback used.",
    "Student's own materials could not be searched.",
    "部分检索weak:low_match",
    "ConnectError: http://10.0.0.7:8080/search timed out after 12.4s",
    "Student files not read yet: http://10.0.0.7.",
])
def test_diagnostics_and_unknown_notes_stay_out(note):
    assert search_limits([note]) == []


@pytest.mark.parametrize("note, incomplete", [
    ("Student files in another language searched by shared words only: 59 passages.", True),
    ("Student's own materials in another language searched by shared words only: 59 passages.", True),
    ("Student files partly searched: 3000 of 41250 passages (newest files first, from their first page).", True),
    ("Student files not read yet: 1.", True),
    ("Student files unreadable: 1.", True),
    ("Student files with pages that could not be read: 7 pages.", True),
    (PART_FAILED, True),
    ("Web supplement failed: deadline; KB outcome and candidates retained.", True),
    ("Student files searched: no matching passage.", False),
    ("Student's own materials not searched yet: 3 files.", False),
    ("Student's own materials not searched: 2 libraries without a clear owner.", False),
    ("Student's own materials not searched: 1 libraries over the limit of 5.", False),
    ("Student's own materials in a format that cannot be searched: 1 files.", False),
    ("Student files: none in this conversation is long enough to be searched.", False),
    ("Web supplement failed: no_results; KB outcome and candidates retained.", False),
])
def test_which_limits_leave_room_for_another_match(note, incomplete):
    assert search_incomplete([note]) is incomplete


@pytest.mark.parametrize("missed", ["Student files not read yet: 1.", "Student files unreadable: 1."])
def test_an_unread_file_is_not_said_to_have_been_given_whole(missed):
    none = "Student files: none in this conversation is long enough to be searched."
    assert search_limits([none, missed]) == ["None of the files sent in this conversation was searched.", *search_limits([missed])]


def test_one_limit_is_told_once_whichever_searches_report_it():
    assert len(search_limits([PART_FAILED, "部分检索不可用:search_failed",
                              "Student files not read yet: 2.", "Student files not read yet: 1."])) == 2


def test_unreadable_shared_materials_replace_the_unselected_textbook_notice():
    limits = search_limits([
        "shared_libraries_unreadable",
        "Textbook routing completed without a selected knowledge base.",
    ])
    assert limits == [
        "Shared materials could not be read right now; the student's own materials were still searched."
    ]


def test_what_is_left_of_the_students_own_material_is_told_once_and_without_places():
    told = search_limits(["Student's own materials not searched: 2 libraries without a clear owner.",
                          "Student's own materials not searched: 1 libraries over the limit of 5."])
    assert len(told) == 1
    assert not any(word in told[0].lower() for word in ("librar", "1", "2", "5", "owner"))


def test_web_pages_ahead_of_weak_rows_survive_the_merge_and_the_evidence_budget():
    """Full lists from two disciplines, with bodies long enough that the budget cuts the tail."""
    def ranked(side, pages):
        return _response([_web(n, page) for n, page in enumerate(pages, 1)]
                         + [_row(f"{side}{i}", text=f"{side}{i}" + "合成材料正文" * 330)
                            for i in range(10 - len(pages))], "results", "retrieved")

    flow, _ = _flow({"math": ranked("m", ["wa", "wb"]), "engineering": ranked("e", ["wc", "wa"])})
    request = RetrievalRequest("q", RequestCriteria(("定义",), (), None))
    outcome = asyncio.run(flow.retrieve_requests([request]))
    # The two searches number their pages alike: web-1 is another page in each.
    assert [item.text[:2] for item in outcome.items] == [
        "wa", "wc", "wb", "m0", "e0", "m1", "e1", "m2", "e2", "m3"]
    block = budget_sources(outcome.sources, outcome.items, EVIDENCE_TOKENS)
    assert block.omitted or block.clipped
    assert not {1, 2, 3} & {*block.omitted, *block.clipped}


def test_a_second_search_does_not_take_another_web_page_for_a_known_one():
    first, second = (BridgeSource.from_row(_web(1, page)) for page in ("wa", "wb"))
    assert first.identity != second.identity
    assert first.identity == BridgeSource.from_row(_web(4, "wa")).identity
    assert (BridgeSource.from_row(_row("c1", library_ref="a")).identity
            != BridgeSource.from_row(_row("c1", library_ref="b")).identity)
