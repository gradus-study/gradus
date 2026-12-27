"""JEV rerank of textbook recommendations in the draft card.

Observed through the draft-card REST response (POST /api/mastery-paths/topics/{path_id}/draft/rerank, then GET .../draft) and through the JEV
request bodies that the offline stub receives. Assumptions A1, A2, A4, A12 (helpers.py) and A13 below.
Everything is offline: the stub replaces the JEV decision client and the harness refuses external sockets.

  A13  JEV rerank. The rerank goes through the same JEV decision client used by library_search: module
          deeptutor.learning.fill_blank_jev, function default_client() (looked up at call time, as the harness does
          for A3). Each candidate that passes the discipline and rule filters is asked as one yes/no question of
          type "noul", with body {"model", "state", "questions"} and answers {"answers": {qid: {"noul": p}}}. The
          question text is "《书名》（作者）是否适合作为『课程名：学习目标』的参考教材？". A textbook is
          recommended when p >= 0.5, at most 3 textbooks are recommended, and recommended textbooks
          appear in the draft JSON in descending p order (document order, lists not reversed). When the client
          raises, times out or is not configured, the rule-based matcher decides.

Fixture note. The library fixture (helpers.write_library) writes metadata only, with no document body text, so the
question texts must match the question template exactly, so no text beyond title, author, course name and goal can reach JEV.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import re
from typing import Any

import pytest

from deeptutor.learning import fill_blank_jev
from tests.acceptance.course_draft.helpers import (
    candidates_of,
    create_topic,
    draft_card,
    write_library,
)

pytestmark = pytest.mark.asyncio

COURSE_NAME = "线性代数"
COURSE_GOAL = "我想精通线性代数的核心概念"
COURSE_TEXT = f"{COURSE_NAME}：{COURSE_GOAL}"
TEXTBOOK_CAP = 3
RERANK_ROUTE = "/api/mastery-paths/topics/{path_id}/draft/rerank"

TITLE_RE = re.compile(r"《([^》]+)》")
QUESTION_RE = re.compile(r"^《(?P<title>[^》]+)》（[^）]*）是否适合作为『(?P<course>[^』]+)』的参考教材？$")

# Four math textbooks (doc-a and doc-b carry math evidence in helpers.DOC_DISCIPLINE), used by J03 so that more
# than three textbooks pass the rule and the cap is exercised. doc-a and doc-b are reused across KBs on purpose.
FOUR_MATH_TEXTBOOKS: dict[str, tuple[str, str, dict[str, tuple[str, str]]]] = {
    "tb_a": ("textbook", "admin", {"doc-a": ("book", "Textbook A")}),
    "tb_b": ("textbook", "admin", {"doc-b": ("book", "Textbook B")}),
    "tb_a2": ("textbook", "admin", {"doc-a": ("book", "Textbook A2")}),
    "tb_b2": ("textbook", "admin", {"doc-b": ("book", "Textbook B2")}),
}


def _in_document_order(payload: Any) -> list[dict[str, Any]]:
    """Candidates in the order they appear in the JSON (candidates_of walks a stack and reverses lists)."""
    found: list[dict[str, Any]] = []

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            if "group" in item and "kb_name" in item:
                found.append(item)
            for value in item.values():
                walk(value)
        elif isinstance(item, list):
            for value in item:
                walk(value)

    walk(payload)
    return found


def _recommended_textbooks(payload: Any) -> list[str]:
    return [c["title"] for c in _in_document_order(payload) if c["group"] == "textbook" and c["recommended"]]


def _textbook_candidate_titles(payload: Any) -> set[str]:
    return {c["title"] for c in candidates_of(payload) if c["group"] == "textbook"}


def _textbook_texts(jev: Any) -> list[str]:
    """Every question text sent to JEV that asks about a textbook."""
    texts: list[str] = []
    for body in jev.bodies:
        for question in body.get("questions", {}).values():
            text = str(question.get("instructions", ""))
            if TITLE_RE.search(text) and "参考教材" in text:
                texts.append(text)
    return texts


def _textbook_bodies(jev: Any) -> list[dict[str, Any]]:
    return [body for body in jev.bodies if any("参考教材" in str(q.get("instructions", "")) for q in body.get("questions", {}).values())]


def _textbook_questions(jev: Any) -> list[dict[str, Any]]:
    return [
        question
        for body in jev.bodies
        for question in body.get("questions", {}).values()
        if "参考教材" in str(question.get("instructions", ""))
    ]


async def reranked_draft(env: Any, path_id: str) -> Any:
    """JEV runs only on the explicit POST; the card is then read with GET."""
    response = await env.api.post(RERANK_ROUTE.format(path_id=path_id))
    assert response.status_code == 200, response.text
    return await draft_card(env, path_id)


class _TimeoutClient:
    """A JEV client that always times out. Counts calls so the fallback is not vacuous."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        raise asyncio.TimeoutError("JEV timed out")


async def test_jev_probabilities_decide_textbooks(cc_env, library):
    """The yes-probabilities decide the textbook recommendation, ordered by p."""
    cc_env.jev.probs = {"Textbook A": 0.85, "Textbook B": 0.95, "Textbook C": 0.10}
    created = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    payload = await reranked_draft(cc_env, created["path_id"])
    asked = {TITLE_RE.search(t).group(1) for t in _textbook_texts(cc_env.jev)}
    assert {"Textbook A", "Textbook B"} <= asked, f"textbooks not asked of JEV: asked {sorted(asked)}"
    recommended = _recommended_textbooks(payload)
    assert recommended == ["Textbook B", "Textbook A"], (
        f"recommended {recommended}, want ['Textbook B', 'Textbook A'] (p 0.95 then 0.85; Textbook C at 0.10 out)"
    )


async def test_threshold_is_half(cc_env, library):
    """P 0.49 is not recommended; p 0.51 is."""
    cc_env.jev.probs = {"Textbook A": 0.49, "Textbook B": 0.51, "Textbook C": 0.0}
    created = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    payload = await reranked_draft(cc_env, created["path_id"])
    asked = {TITLE_RE.search(t).group(1) for t in _textbook_texts(cc_env.jev)}
    assert {"Textbook A", "Textbook B"} <= asked, f"textbooks not asked of JEV: asked {sorted(asked)}"
    recommended = _recommended_textbooks(payload)
    assert recommended == ["Textbook B"], f"recommended {recommended}, want ['Textbook B'] (threshold 0.5)"


async def test_at_most_three_textbooks(cc_env, tmp_path, monkeypatch):
    """At most 3 textbooks are recommended even when more pass the threshold."""
    write_library(tmp_path, library=FOUR_MATH_TEXTBOOKS, orphan=False)
    monkeypatch.chdir(tmp_path)
    cc_env.jev.probs = {"Textbook A": 0.9, "Textbook B": 0.9, "Textbook A2": 0.9, "Textbook B2": 0.9}
    created = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    payload = await reranked_draft(cc_env, created["path_id"])
    assert _textbook_texts(cc_env.jev), "no textbook question reached JEV; the cap must come from JEV"
    textbooks = [c for c in _in_document_order(payload) if c["group"] == "textbook"]
    assert len(textbooks) >= 4, f"only {len(textbooks)} textbook candidates; the cap is not exercised (fixture)"
    recommended = _recommended_textbooks(payload)
    assert len(recommended) <= TEXTBOOK_CAP, f"{len(recommended)} textbooks recommended, cap is {TEXTBOOK_CAP}"
    assert len(recommended) == TEXTBOOK_CAP, f"four pass at p 0.9, want exactly {TEXTBOOK_CAP}, got {recommended}"


async def test_binary_question_per_candidate(cc_env, library):
    """One yes/no question per candidate; no question lists two candidate titles (no list-choice)."""
    created = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    payload = await reranked_draft(cc_env, created["path_id"])
    texts = _textbook_texts(cc_env.jev)
    assert texts, "no textbook question reached JEV"
    candidate_titles = _textbook_candidate_titles(payload)
    for text in texts:
        named = TITLE_RE.findall(text)
        assert len(named) == 1, f"question names {len(named)} titles, want exactly one: {text!r}"
        assert named[0] in candidate_titles, f"question names a non-candidate {named[0]!r}"
    per_title = Counter(TITLE_RE.findall(t)[0] for t in texts)
    repeated = [title for title, count in per_title.items() if count > 1]
    assert not repeated, f"candidates asked more than once: {repeated} (one binary question per candidate)"
    for question in _textbook_questions(cc_env.jev):
        assert question.get("type") == "noul", f"textbook question is not a yes/no probability: {question!r}"


async def test_payload_carries_no_body_text(cc_env, library):
    """Only title, author, library and course name/goal reach JEV. The question texts match the template."""
    created = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    await reranked_draft(cc_env, created["path_id"])
    texts = _textbook_texts(cc_env.jev)
    assert texts, "no textbook question reached JEV"
    for text in texts:
        match = QUESTION_RE.match(text)
        assert match, f"question text outside the question template: {text!r}"
        assert match.group("course") == COURSE_TEXT, f"course part is {match.group('course')!r}, want {COURSE_TEXT!r}"


async def test_failure_falls_back_to_rules(cc_env, library, monkeypatch):
    """A JEV failure or timeout still serves the draft (200), with the rule-based recommendations."""
    cc_env.jev.mode = "unconfigured"
    baseline = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    expected = _recommended_textbooks(await reranked_draft(cc_env, baseline["path_id"]))
    assert expected, "the rule-based baseline recommends no textbook (fixture)"

    cc_env.jev.mode = "error"
    raised = await create_topic(cc_env, name="线性代数（回退）", goal=COURSE_GOAL)
    fallback = await reranked_draft(cc_env, raised["path_id"])
    assert cc_env.jev.bodies, "JEV was never asked, so the fallback is not exercised"
    assert _recommended_textbooks(fallback) == expected, (
        f"after a JEV error the recommendation is {_recommended_textbooks(fallback)}, rule-based is {expected}"
    )

    timeout_client = _TimeoutClient()
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: timeout_client)
    timed_out = await create_topic(cc_env, name="线性代数（超时）", goal=COURSE_GOAL)
    timeout_draft = await reranked_draft(cc_env, timed_out["path_id"])
    assert timeout_client.calls >= 1, "the timeout client was never called, so the fallback is not exercised"
    assert _recommended_textbooks(timeout_draft) == expected, (
        f"after a JEV timeout the recommendation is {_recommended_textbooks(timeout_draft)}, rule-based is {expected}"
    )


async def test_draft_is_cached_per_topic(cc_env, library):
    """A GET alone never asks JEV; after one POST /draft/rerank, two GETs leave JEV asked only once."""
    cc_env.jev.probs = {"Textbook A": 0.9, "Textbook B": 0.9}
    created = await create_topic(cc_env, name=COURSE_NAME, goal=COURSE_GOAL)
    path_id = created["path_id"]
    before = len(_textbook_bodies(cc_env.jev))
    await draft_card(cc_env, path_id)
    assert len(_textbook_bodies(cc_env.jev)) == before, "a GET alone asked JEV"
    response = await cc_env.api.post(RERANK_ROUTE.format(path_id=path_id))
    assert response.status_code == 200, response.text
    first = await draft_card(cc_env, path_id)
    after_first = len(_textbook_bodies(cc_env.jev))
    second = await draft_card(cc_env, path_id)
    after_second = len(_textbook_bodies(cc_env.jev))
    assert after_first > before, "the rerank POST did not ask JEV"
    assert after_second == after_first, f"the second draft asked JEV again ({after_second - after_first} request(s))"
    assert _recommended_textbooks(first) == _recommended_textbooks(second), "cached draft differs from the first draft"
