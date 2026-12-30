"""The dialogue path on a real tm-service turn.

Each test runs one turn through ``create_app`` → ``teaching_pipe.Pipe`` with the loopback
DeepTutor bridge and the local model stub; only the model replies are scripted, by the
prompt each call carries. No keys, no books, no paid calls; every string is synthetic.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
import copy
import dataclasses
import json
import pathlib
import re
import threading
from types import SimpleNamespace
from typing import Any, Callable, Optional, Sequence
from unittest.mock import patch

import dialogue_tool_protocol  # noqa: E402
from fastapi.testclient import TestClient
import jsonschema
import local_teaching_backend  # noqa: E402
from plans import assumption, handed_over, teaching_plan  # noqa: E402
import pytest
from retrieval_turn_fixtures import SEARCH_PATH, _chunk, _dt, source_text_example  # noqa: E402
import snapshot_v4 as V3  # noqa: E402

# test_tm_bridge puts tests/stubs on sys.path; its fixtures are used by name.
from test_tm_bridge import (  # noqa: F401, I001
    TOKEN,
    FakeRetrieval,
    _bridge_factory,
    _configure_service_valves,
    _events,
    _turn_body,
    create_app,
    model_backend,
    service_files,
)
from virtual_time import ManualClock

from service.tm_service.contracts import TurnEvents  # noqa: E402
import teaching_pipe  # noqa: E402
from tm.services import dialogue_planner, dialogue_turn, turn_points  # noqa: E402
from tm.services.dialogue_arms import resolve_arm  # noqa: E402
from tm.services.dialogue_attachments import NO_WORDS  # noqa: E402
from tm.services.dialogue_planner import NOT_SEARCHED, SEARCH_FAILED, SEARCH_UNAVAILABLE  # noqa: E402
from tm.services.presentation import closing_delimiters  # noqa: E402
from tm.services.teaching_plan import read_plan  # noqa: E402
from tm.services.turn_outcome import FAILURE_REPLIES  # noqa: E402

QUESTION = "二次函数到底是什么？"
DOC = "synth-algebra"
CHUNKS = [
    _chunk(
        "alg-1",
        DOC,
        12,
        20,
        "SYNTH textbook: a quadratic function is f(x)=ax^2+bx+c with a≠0.",
        chunk_type="定义",
    ),
    _chunk(
        "alg-2",
        DOC,
        15,
        23,
        "SYNTH textbook: the graph of a quadratic function is a parabola.",
        chunk_type="定义",
    ),
]

WRITER_MARK = "You write the words a tutor says in a one-on-one chat"
GUARD_MARK = "You review the last few turns of a tutoring chat"
QUERY = "二次函数的定义，独立对照核对"

REPLY = (
    "二次函数就是形如 $f(x)=ax^2+bx+c$ 的函数，其中 $a\\ne 0$ [1]。如果 $a=0$，它还是二次函数吗？"
)
GUARD_NO = '{"q1": "no", "q1_why": "", "q2": "no", "q3": "no"}'
GUARD_YES = '{"q1": "yes", "q1_why": "两次都没答出", "q2": "no", "q3": "no"}'

ARM = {"jev": True}


def experiment(accounts: list[str], **arms: dict[str, Any]) -> dict[str, Any]:
    return {"salt": "t5", "accounts": accounts, "arms": arms or {"a": ARM}}


def plan(
    notes: str = "quadratic function (new: 二次函数): general form $f(x)=ax^2+bx+c$; condition $a\\ne 0$",
    *,
    asks: Optional[str] = "whether they see that $a=0$ is no longer quadratic",
    **fields: Any,
) -> dict[str, Any]:
    return teaching_plan(notes, asks=asks, **{"shape": "Short explanation", **fields})


class Script:
    """Model replies by prompt; records each call's kind and body."""

    def __init__(
        self,
        plans: list[Optional[dict[str, Any]]],
        *,
        writer: list[str] = (REPLY,),
        guard: str = GUARD_NO,
        search: bool = True,
        queries: Optional[list[str]] = None,
        reads: tuple[str, ...] = (),
        on_plan: Optional[Callable[[], None]] = None,
    ) -> None:
        self.plans = list(plans)
        self.writer = list(writer)
        self.guard = guard
        self.on_plan = on_plan
        self.calls: list[tuple[str, str]] = []
        self.manual_calls: list[dict[str, Any]] = []
        self.queries = list(queries if queries is not None else [QUERY] if search else [])
        self.searches_sent = 0
        self.reads = list(reads)
        self._model_reply = local_teaching_backend._model_reply

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.calls]

    def bodies(self, kind: str) -> list[str]:
        return [body for k, body in self.calls if k == kind]

    @staticmethod
    def _next(queue: list[str]) -> str:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def model_reply(self, messages: list[dict[str, Any]]) -> str:
        blob = json.dumps(messages, ensure_ascii=False)
        if WRITER_MARK in blob:
            self.calls.append(("writer", blob))
            return self._next(self.writer)
        if GUARD_MARK in blob:
            self.calls.append(("guard", blob))
            return self.guard
        self.calls.append(("other", blob))
        return self._model_reply(messages)

    def planning_events(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        if not any(tool.get("name") == "submit_plan" for tool in body.get("tools") or []):
            raise AssertionError("a tool call that is not the dialogue planner's")
        # A provider told which tool to call calls it, scripted or not.
        named = body.get("tool_choice") if isinstance(body.get("tool_choice"), dict) else {}
        forced = named.get("name") == "search_material"
        if self.reads and not forced:
            archive = self.reads.pop(0)
            item = {
                "type": "function_call",
                "id": f"fc_read_{archive}",
                "call_id": f"call_read_{archive}",
                "name": "read_earlier_turn",
                "arguments": json.dumps({"archive_id": archive}),
            }
            return [
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {
                    "type": "response.completed",
                    "response": {"status": "completed", "output": [item]},
                },
            ]
        if self.queries or forced:
            query = self.queries.pop(0) if self.queries else QUERY
            self.searches_sent += 1
            if self.on_plan is not None:
                self.on_plan()
            # A query is for a reference unless it comes with its kind; a dict is sent as it is.
            kind, query = query if isinstance(query, tuple) else ("reference", query)
            request = (
                query
                if isinstance(query, dict)
                else {
                    "material": kind,
                    "content": query,
                    "criteria": {"content_types": ["定义"], "discipline": None},
                }
            )
            item = {
                "type": "function_call",
                "id": f"fc_search_{self.searches_sent}",
                "call_id": f"call_search_{self.searches_sent}",
                "name": "search_material",
                "arguments": json.dumps(request, ensure_ascii=False),
            }
            return [
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {
                    "type": "response.completed",
                    "response": {"status": "completed", "output": [item]},
                },
            ]
        self.calls.append(("planner", json.dumps(body, ensure_ascii=False)))
        if self.on_plan is not None:
            self.on_plan()
        args = self.plans.pop(0) if self.plans else None
        if args is None:  # no tool call: the planner re-asks once, then fails
            return [
                {"type": "response.completed", "response": {"status": "completed", "output": []}}
            ]
        return dialogue_tool_protocol.plan_events(args)


def _turn(
    sf: SimpleNamespace,
    script: Script,
    *,
    valves: Optional[dict[str, Any]] = None,
    messages: Optional[list[dict[str, Any]]] = None,
    patches: tuple = (),
    chunks: Any = None,
    deeptutor: Optional[dict[str, Any]] = None,
    fixture_dir: Optional[Any] = None,
    about_me: Optional[dict[str, Any]] = None,
    archives: Optional[dict[str, Any]] = None,
    attachments: Any = None,
    refs: tuple[dict[str, Any], ...] = (),
    earlier: tuple[dict[str, Any], ...] = (),
    handoff_allowed: bool = False,
) -> SimpleNamespace:
    settings = {"dialogue_experiment": {}}
    settings.update(valves or {})
    _configure_service_valves(sf, **settings)
    body = _turn_body(turn_id="dialogue-1", knowledge_bases=["kb-nt"])
    body["handoff_allowed"] = handoff_allowed
    body["messages"] = messages or [{"role": "user", "content": QUESTION}]
    body["metadata"]["deeptutor"] = {"citation_sources": True, **(deeptutor or {})}
    body["attachments"] = list(refs)
    body["earlier_turns"] = list(earlier)
    log_path = sf.config.runtime_dir / "logs" / "tm.log"
    offset = len(log_path.read_text(encoding="utf-8").splitlines()) if log_path.exists() else 0
    with _dt(
        chunks=CHUNKS if chunks is None else chunks, archives=archives, attachments=attachments
    ) as endpoint:
        if about_me is not None:
            endpoint.server.about_me_payload = about_me
        searches_at_plan: list[list[dict[str, Any]]] = []
        original_on_plan = script.on_plan

        def observe_plan() -> None:
            searches_at_plan.append(
                [r["body"] for r in endpoint.requests if r["path"] == SEARCH_PATH]
            )
            if original_on_plan is not None:
                original_on_plan()

        script.on_plan = observe_plan
        app = create_app(
            sf.config, retrieval=FakeRetrieval(), bridge=_bridge_factory(endpoint.url, timeout=5.0)
        )
        with ExitStack() as stack:
            if fixture_dir is not None:
                stack.enter_context(
                    patch.dict("os.environ", {"TM_DIALOGUE_FIXTURE_DIR": str(fixture_dir)})
                )
            stack.enter_context(patch("local_teaching_backend._model_reply", script.model_reply))
            stack.enter_context(
                patch("dialogue_tool_protocol.planning_events", script.planning_events)
            )
            for item in patches:
                stack.enter_context(item)
            with TestClient(app) as client:
                response = client.post(
                    "/v1/turns",
                    json=copy.deepcopy(body),
                    headers={"Authorization": f"Bearer {TOKEN}"},
                )
    assert response.status_code == 200
    events = _events(response.text)
    logs = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()[offset:]]
    text = "".join(e["data"]["content"] for e in events if e["type"] == "content")
    searches = [r["body"] for r in endpoint.requests if r["path"] == SEARCH_PATH]
    return SimpleNamespace(
        events=events,
        logs=logs,
        text=text,
        types=[e["type"] for e in events],
        searches=searches,
        searches_at_plan=searches_at_plan,
        about_me_requests=endpoint.about_me_requests,
    )


def _search_results(script: Script) -> list[dict[str, Any]]:
    """What each search_material call found, as the planner's submitting call carries it.

    The wiki page that comes with the first one is left out.
    """
    body = json.loads(script.bodies("planner")[0])
    results = [
        json.loads(item["output"])
        for item in body["input"]
        if item.get("type") == "function_call_output"
    ]
    return [
        {key: value for key, value in result.items() if key != "wiki_page"} for result in results
    ]


def _planner_sources(script: Script) -> str:
    return "".join(result.get("sources", "") for result in _search_results(script))


def _record(turn: SimpleNamespace) -> dict[str, Any]:
    (row,) = [row for row in turn.logs if row["code"] == "dialogue_turn"]
    return row


def _dialogue(**arm: Any) -> dict[str, Any]:
    return {"dialogue_experiment": experiment(["u1"], a={**ARM, **arm})}


def _history(rounds: int) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for index in range(rounds):
        rows += [
            {"role": "user", "content": f"第 {index + 1} 次：没懂"},
            {"role": "assistant", "content": f"那 $a=0$ 时呢？（第 {index + 1} 次）"},
        ]
    return rows + [{"role": "user", "content": "还是没懂"}]


# ── about me ─────────────────────────────────────────────────────────────────────


def test_about_me_is_read_once_and_not_sent_to_judging_or_sources(service_files):
    marker = "SYNTH-PRIVATE-ABOUT-ME"
    page = {
        "schema_version": "dt.about_me.v1",
        "address": "同学",
        "free_text": marker + " 我学物理，喜欢先看例子。",
    }
    before = len(service_files.backend.model_requests())
    judges_before = len(service_files.backend.judge_requests())
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue(), about_me=page)
    assert len(turn.about_me_requests) == 1
    sent = turn.about_me_requests[0]
    assert sent["body"]["schema_version"] == "dt.about_me.v1"
    assert set(sent["body"]) == {"schema_version", "grant"}
    models = service_files.backend.model_requests()[before:]
    assert any(marker in json.dumps(row["body"], ensure_ascii=False) for row in models)
    judges = service_files.backend.judge_requests()[judges_before:]
    assert judges, "the real JEV request must be captured"
    assert marker not in json.dumps(judges, ensure_ascii=False)
    assert marker not in json.dumps(turn.events, ensure_ascii=False)
    assert marker not in json.dumps(turn.logs, ensure_ascii=False)
    assert [row for row in turn.logs if row["code"] == "about_me"]


# ── dialogue path ──────────────────────────────────────────────────────────────────


def test_dialogue_happy_path(service_files) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue())
    assert script.kinds() == ["planner", "writer"]
    assert "如果 $a=0$，它还是二次函数吗？" in turn.text
    assert turn.types[-1] == "done" and "error" not in turn.types
    record = _record(turn)
    assert record["arm"] == "a" and record["plan"]["point_closed"] is False
    assert "guard" not in record and "failed" not in record
    assert record["retrieval"]["kept"] == 2 and record["writer"]["attempts"] == 1
    assert record["metrics"]["ends_with_question"] is True
    delivered = [row for row in turn.logs if row["code"] == "turn_outcome"]
    assert [(row["outcome"], row.get("path")) for row in delivered] == [("delivered", "dialogue")]
    usage = [row for row in turn.logs if row["code"] == "llm_usage" and "call" in row]
    assert {row["call"] for row in usage} == {"dialogue_planner", "dialogue_writer"}
    assert turn.searches_at_plan == [[], turn.searches]
    assert record["retrieval"]["latency"] >= 0
    assert record["plan"]["input_chars"] > 0
    # Retrieval runs only after the planner asks for material.
    statuses = [e["data"]["description"] for e in turn.events if e["type"] == "status"]
    assert any("查找知识库" in s for s in statuses) and any("正在撰写" in s for s in statuses)
    # No move_executed for a dialogue turn.
    learning = [e for e in turn.events if e["type"] == "learning_event"]
    assert all(e["data"].get("event") != "move_executed" for e in learning)


def test_learning_turn_delivers_an_explanation_without_practice_cards(service_files) -> None:
    snapshot = V3.snapshot(V3.current("kp-quadratic", "合成二次函数", level=0.25))
    reply = "二次函数的二次项系数不为零；例如 $f(x)=x^2$。"
    script = Script(
        [
            plan(
                asks=None,
                turn_focus={
                    "points": [
                        {
                            "label": "kp_0",
                            "relation": "teach",
                            "coverage": "partial",
                            "learner_said": "问二次函数并希望巩固。",
                            "taught": "二次项系数不为零。",
                        }
                    ],
                    "navigation": "stay",
                },
            )
        ],
        writer=[reply],
    )
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        messages=[{"role": "user", "content": "讲解二次函数，再帮我巩固一下。"}],
        deeptutor={
            "workspace_mode": "mastery_path",
            "course_id": "synthetic-course",
            "course": {
                "schema": "deeptutor.course.v1",
                "status": "bound",
                "course_id": "synthetic-course",
                "canonical_name": "合成代数",
                "discipline": "math",
                "discipline_sub": "",
            },
            "mastery_snapshot": snapshot,
            "learning_ingest": {"schema": "tm.learning_event.v6"},
        },
    )
    TurnEvents.model_validate(turn.events)
    assert script.kinds() == ["planner", "writer"]
    assert turn.text == reply
    assert turn.types[-1] == "done" and "error" not in turn.types
    assert set(turn.types) <= {
        "status",
        "content",
        "sources",
        "learning_event",
        "turn_points",
        "done",
    }
    (focus,) = [event["data"] for event in turn.events if event["type"] == "learning_event"]
    assert focus["event_type"] == "turn_focus" and focus["kp_id"] == "kp-quadratic"
    wire = json.dumps(turn.events, ensure_ascii=False)
    assert "practice_card" not in wire and "题卡" not in wire


def test_fixture_material_is_shared_by_planner_writer_and_citations(
    service_files, tmp_path
) -> None:
    first_text = "Synthetic fixture fact: sampling uses a chosen subset."
    second_text = "Synthetic fixture fact: a larger sample can reduce random variation."
    (tmp_path / "sampling.json").write_text(
        json.dumps(
            {
                "scenarios": [
                    {
                        "match": ["sampling", "采样"],
                        "sources": [
                            {
                                "title": "Synthetic methods note",
                                "page": 12,
                                "section": "Sampling",
                                "text": first_text,
                            },
                            {
                                "title": "Synthetic methods note",
                                "page": 13,
                                "section": "Variation",
                                "text": second_text,
                            },
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    script = Script([plan()], writer=["按材料 [1]，抽样会选取一个子集。还能说出什么？"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(retrieval="fixture", fixture_set="sampling"),
        messages=[{"role": "user", "content": "什么是采样？"}],
        fixture_dir=tmp_path,
    )

    planner, writer = script.bodies("planner")[0], script.bodies("writer")[0]
    for text in (first_text, second_text):
        assert text in planner and text in writer
    assert (
        _planner_sources(script).count('<source id="1"') == writer.count('<source id=\\"1\\"') == 1
    )
    assert (
        _planner_sources(script).count('<source id="2"') == writer.count('<source id=\\"2\\"') == 1
    )
    assert turn.searches == []
    record = _record(turn)["retrieval"]
    assert (record["mode"], record["set"], record["scenario_index"], record["count"]) == (
        "fixture",
        "sampling",
        0,
        2,
    )
    source_event = next(event for event in turn.events if event["type"] == "sources")
    # The sources event lists only what the reply cites (citation_sources.rows).
    assert [row["chunk_id"] for row in source_event["data"]["sources"]] == ["fx-sampling-1"]
    assert ":cite[1]" in turn.text


def test_fixture_miss_has_no_sources_and_is_logged(service_files, tmp_path) -> None:
    (tmp_path / "sampling.json").write_text(
        json.dumps(
            {
                "scenarios": [
                    {
                        "match": ["unmatched phrase"],
                        "sources": [
                            {
                                "title": "Synthetic note",
                                "page": 1,
                                "section": "A",
                                "text": "Synthetic text.",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    script = Script([plan()])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(retrieval="fixture", fixture_set="sampling"),
        messages=[{"role": "user", "content": QUESTION}],
        fixture_dir=tmp_path,
    )
    record = _record(turn)
    assert record["retrieval"]["scenario_index"] is None
    assert record["retrieval"]["count"] == 0
    assert not any(
        f'<source id=\\"{number}\\"' in body
        for kind in ("planner", "writer")
        for body in script.bodies(kind)
        for number in (1, 2)
    )
    assert turn.searches == []
    assert any(row["code"] == "fixture_miss" for row in turn.logs)


def test_malformed_fixture_fails_safe_and_turn_continues(service_files, tmp_path) -> None:
    (tmp_path / "sampling.json").write_text("{", encoding="utf-8")
    script = Script([plan()])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(retrieval="fixture", fixture_set="sampling"),
        messages=[{"role": "user", "content": QUESTION}],
        fixture_dir=tmp_path,
    )
    retrieval = _record(turn)["retrieval"]
    assert retrieval["count"] == 0 and retrieval["error"] == "JSONDecodeError"
    assert script.kinds() == ["planner", "writer"]
    assert turn.searches == []
    assert not any(
        f'<source id=\\"{number}\\"' in body
        for kind in ("planner", "writer")
        for body in script.bodies(kind)
        for number in (1, 2)
    )
    assert any(row["code"] == "dialogue_fixture_failed" for row in turn.logs)


@pytest.mark.parametrize("language", ["en", "zh-TW", "ja", "ms"])
def test_planner_and_writer_receive_the_same_raw_reply_language(service_files, language) -> None:
    script = Script([plan()])
    _turn(service_files, script, valves=_dialogue(), deeptutor={"language": language})
    for kind in ("planner", "writer"):
        assert f"<reply_language>{language}</reply_language>" in script.bodies(kind)[0]


def test_empty_reply_language_omits_both_runtime_tags(service_files) -> None:
    script = Script([plan()])
    _turn(service_files, script, valves=_dialogue(), deeptutor={"language": ""})
    # The cores name the tag in prose; an appended data block starts a line.
    data_block = re.compile(r"(?:^|\\n)<reply_language>")
    assert not data_block.search(script.bodies("planner")[0])
    writer = script.bodies("writer")[0]
    assert not data_block.search(writer)
    assert "<voice_card>" in writer


def test_retired_reask_guard_never_runs_even_with_repeated_questions(service_files) -> None:
    script = Script([plan()], guard=GUARD_YES)
    history = [
        {"role": "user", "content": "二次函数是什么？"},
        {"role": "assistant", "content": "你觉得它的最高次数是几？"},
        {"role": "user", "content": "不知道。"},
        {"role": "assistant", "content": "你觉得它的最高次数是几？"},
        {"role": "user", "content": "还是不知道。"},
    ]
    turn = _turn(service_files, script, valves=_dialogue(), messages=history)
    assert script.kinds() == ["planner", "writer"]
    assert "guard" not in _record(turn) and "replan" not in _record(turn)


def test_answered_questions_are_neither_logged_nor_rewritten(service_files) -> None:  # noqa: F811
    reply = "所以 h<1/L 并不限制区间。那么 h<1/L 会不会限制区间？"
    script = Script([plan()], writer=[reply])
    turn = _turn(service_files, script, valves=_dialogue())
    assert script.kinds() == ["planner", "writer"]
    assert reply in turn.text
    record = _record(turn)
    assert "C10:already_answered_question" not in record["checks"]
    assert "C10:already_answered_question" not in record["final_checks"]
    assert "length_rewrite" not in record


def test_citations_become_markers_and_sources_event(service_files) -> None:  # noqa: F811
    script = Script(
        [plan()],
        writer=[
            "二次函数是 $f(x)=ax^2+bx+c$ [1]，它的图像是抛物线 [2, 7]，"
            "数组下标 x[0] 不算引用。你能说出 $a$ 的作用吗？"
        ],
    )
    turn = _turn(service_files, script, valves=_dialogue())
    body, references = turn.text.split(":::references[")
    assert ":cite[1]" in body and ":cite[2]" in body and "x[0]" in body
    assert "[7]" not in body and "[c:" not in body
    (event,) = [e for e in turn.events if e["type"] == "sources"]
    rows = event["data"]["sources"]
    assert [row["n"] for row in rows] == [1, 2]
    assert {row["chunk_id"] for row in rows} == {"alg-1", "alg-2"}
    assert _record(turn)["citations_removed"] == 1
    writer = script.bodies("writer")[0]
    assert '<source id=\\"1\\"' in writer and "quadratic function is f(x)" in writer
    planner = script.bodies("planner")[0]
    for source_id in (1, 2):
        assert f'<source id="{source_id}"' in _planner_sources(script)
        assert f'<source id=\\"{source_id}\\"' in writer
    assert "quadratic function is f(x)" in planner
    assert "graph of a quadratic function is a parabola" in planner


def test_intervals_and_lists_reach_the_student_as_written(service_files) -> None:  # noqa: F811
    reply = (
        "二次函数是 $f(x)=ax^2+bx+c$ [1]。在 [0, 1] 上取三个点，按 [2, 1] 的顺序代入，"
        "排列 [3, 1, 2] 也行。你能说出 $a$ 的作用吗？"
    )
    script = Script([plan()], writer=[reply])
    turn = _turn(service_files, script, valves=_dialogue())
    body = turn.text.split(":::references[")[0]
    assert ":cite[1]" in body and body.count(":cite[") == 1
    for bracket in ("[0, 1]", "[2, 1]", "[3, 1, 2]"):
        assert bracket in body
    assert "citations_removed" not in _record(turn)
    assert not [check for check in _record(turn)["checks"] if check.startswith("CIT")]


def test_no_closing_question_is_appended(service_files) -> None:  # noqa: F811
    statement = "二次函数就是形如 $f(x)=ax^2+bx+c$ 的函数，其中 $a\\ne 0$ [1]。"
    script = Script([plan(asks=None)], writer=[statement])
    turn = _turn(service_files, script, valves=_dialogue())
    prose = turn.text.split(":::references[")[0].strip()
    assert prose.endswith("。") and "？" not in prose and "?" not in prose
    generic = service_files.config.runtime_dir / "prompts" / "writer" / "check_append_generic_zh.md"
    if generic.exists():
        tail = [
            line
            for line in generic.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("<!--")
        ]
        assert all(line.strip() not in turn.text for line in tail)


def test_structured_answer_is_written_in_dialogue(service_files) -> None:  # noqa: F811
    structured = plan("对比一次与二次函数", asks="问学生两者的区别", shape="Small comparison table")
    script = Script([structured])
    turn = _turn(service_files, script, valves=_dialogue())
    assert script.kinds() == ["planner", "writer"]
    assert "对比一次与二次函数" in script.bodies("writer")[0]
    assert "handoff" not in _record(turn)


def _failed(turn: SimpleNamespace, script: Script, code: str) -> dict[str, Any]:
    """The turn ended in one plain message for the student; returns its dialogue record."""
    assert set(script.kinds()) <= {"planner", "writer"}
    assert turn.text == "" and "sources" not in turn.types and turn.types[-2:] == ["error", "done"]
    (error,) = [e["data"] for e in turn.events if e["type"] == "error"]
    assert error == {"code": code, "message": FAILURE_REPLIES[code]}
    assert "[" not in error["message"]  # no internal marker reaches the student
    (outcome,) = [row for row in turn.logs if row["code"] == "turn_outcome"]
    assert (outcome["outcome"], outcome["reason"]) == ("blocked", code)
    assert turn.events[-3]["data"]["description"].startswith("⚠️ 中断")
    return _record(turn)


def test_a_failed_plan_ends_the_turn_with_a_message(service_files) -> None:  # noqa: F811
    script = Script([None, None])
    turn = _turn(service_files, script, valves=_dialogue())
    assert _failed(turn, script, "planning_failed")["failed"] == "planner:invalid_plan"
    assert script.kinds() == ["planner", "planner"]
    assert len(turn.searches) == 1  # only the planner's own


@contextmanager
def _settings_changed(
    sf: SimpleNamespace, *, registry: Optional[dict[str, Any]] = None, **valves: Any
):
    """Entered by :func:`_turn` once the service has started: its files are read again every turn."""
    _configure_service_valves(sf, **valves)
    if registry:
        path = sf.config.model_registry_path
        path.write_text(
            json.dumps({**json.loads(path.read_text(encoding="utf-8")), **registry}),
            encoding="utf-8",
        )
    yield


@pytest.mark.parametrize(
    "changed, missing",
    [
        ({"planner_model": "gone"}, {"planner": "gone"}),
        ({"writer_model": "gone"}, {"writer": "gone"}),
        (_dialogue(planner_model="gone"), {"planner": "gone"}),
        (_dialogue(writer_model="gone"), {"writer": "gone"}),
        ({"registry": {"tiers": {}, "default_writer": "gone"}}, {"writer": "gone"}),
    ],
    ids=["planner", "writer", "arm_planner", "arm_writer", "registry"],
)
def test_an_unregistered_model_fails_the_turn_before_any_model_call(
    service_files, changed, missing
) -> None:  # noqa: F811
    before = len(service_files.backend.model_requests())
    script = Script([plan()])
    turn = _turn(service_files, script, patches=(_settings_changed(service_files, **changed),))
    assert script.kinds() == [] and script.searches_sent == 0
    assert len(service_files.backend.model_requests()) == before
    assert turn.text == "" and turn.types[-2:] == ["error", "done"]
    (error,) = [e["data"] for e in turn.events if e["type"] == "error"]
    # The app knows a fixed set of codes, so the cause is in the logs, not on the wire.
    assert error == {"code": "turn_failed", "message": FAILURE_REPLIES["turn_failed"]}
    assert (_record(turn)["failed"], _record(turn)["unregistered_models"]) == (
        "model_not_registered",
        missing,
    )
    reasons = [
        row["reason"] for row in turn.logs if row["code"] in ("turn_outcome", "turn_failure_count")
    ]
    assert reasons == ["model_not_registered"] * 2


@pytest.mark.parametrize(
    "error, code",
    [
        (None, "empty_body"),
        ("output_too_long", "empty_body"),
        ("content_filtered: refusal", "empty_body"),
        ("ReadTimeout: silent", "writer_unavailable:timeout"),
        ("first_text_timeout", "writer_unavailable:timeout"),
        ("HTTP 429: quota", "writer_unavailable:quota"),
        ("HTTP 400: bad", "writer_unavailable:upstream"),
    ],
)
def test_a_failed_reply_ends_the_turn_with_a_message(
    service_files, monkeypatch, error, code
) -> None:  # noqa: F811
    from tm.services import dialogue_writer

    monkeypatch.setattr(dialogue_writer, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    script = Script([plan()], writer=[""])
    patches = ()
    if error is not None:
        from tm.infra.model_gateway import ModelGateway

        async def failing(self: Any, *args: Any, **kwargs: Any) -> Any:
            return "", error

        # The planner's tool calls use the other gateway methods.
        patches = (
            patch.object(ModelGateway, "chat", failing),
            patch.object(ModelGateway, "responses", failing),
        )
    record = _failed(
        _turn(service_files, script, valves=_dialogue(), patches=patches), script, code
    )
    assert record["failed"].startswith("writer:") and record["writer"]["attempts"] <= 2


def test_output_that_ran_too_long_is_written_once_more(service_files) -> None:  # noqa: F811
    from tm.infra.model_gateway import ModelGateway

    results = [("", "output_too_long"), ("二次函数是 $f(x)=ax^2+bx+c$，$a\\ne 0$ [1]。", None)]

    async def scripted(self: Any, *args: Any, **kwargs: Any) -> Any:
        return results.pop(0)

    turn = _turn(
        service_files,
        Script([plan()]),
        valves=_dialogue(),
        patches=(
            patch.object(ModelGateway, "chat", scripted),
            patch.object(ModelGateway, "responses", scripted),
        ),
    )
    assert "二次函数是" in turn.text and "error" not in turn.types
    record = _record(turn)
    assert (
        record["writer"]["attempts"] == 2 and record["writer"]["retry_reason"] == "output_too_long"
    )


def test_dialogue_turn_does_not_call_a_claim_checker(service_files) -> None:
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue())
    assert script.kinds() == ["planner", "writer"]
    assert "claim" not in _record(turn) and "claim_rewrite" not in _record(turn)


def test_retired_length_cap_does_not_rewrite_the_reply(service_files) -> None:  # noqa: F811
    long = "二次函数" + "的图像是一条抛物线，开口方向由二次项系数决定" * 20 + "。你明白了吗？"
    short = "二次函数是 $f(x)=ax^2+bx+c$，$a\\ne 0$ [1]。$a=0$ 时还是吗？"
    script = Script([plan()], writer=[long, short])
    budgets: list[float] = []
    original = dialogue_turn.write_turn

    async def recording(arm: Any, request: Any, context: Any) -> Any:
        budgets.append(context.budget_seconds)
        return await original(arm, request, context)

    turn = _turn(
        service_files,
        script,
        valves={**_dialogue(), "writer_call_timeout_seconds": 100.0},
        patches=(patch.object(dialogue_turn, "write_turn", recording),),
    )
    assert script.kinds() == ["planner", "writer"]
    assert len(budgets) == 1 and 99.0 < budgets[0] <= 100.0
    assert "<length>" not in script.bodies("writer")[0]
    assert "开口方向" in turn.text
    record = _record(turn)
    assert not any(f.startswith("C5:over_twice_cap") for f in record["checks"])
    assert "length_rewrite" not in record
    assert not any(f.startswith("C5") for f in record["final_checks"])


def test_cancellation_stops_the_turn_without_a_failure(service_files) -> None:  # noqa: F811
    import teaching_pipe

    state = {"cancelled": False}
    original = teaching_pipe.Pipe._check_cancelled

    def check(self: Any) -> None:
        if state["cancelled"]:
            raise teaching_pipe.asyncio.CancelledError()
        original(self)

    script = Script([plan()], on_plan=lambda: state.update(cancelled=True))
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        patches=(patch.object(teaching_pipe.Pipe, "_check_cancelled", check),),
    )
    assert script.kinds() == []
    assert turn.text == "" and turn.types[-1] == "done"
    record = _record(turn)
    assert record["cancelled"] is True and "failed" not in record


def test_failed_turn_merges_consecutive_student_messages(service_files) -> None:  # noqa: F811
    messages = [
        {"role": "user", "content": "先问一句"},
        {"role": "assistant", "content": "好的，你说。"},
        {"role": "user", "content": "上一轮没有回复的问题"},
        {"role": "user", "content": QUESTION},
    ]
    script = Script([plan()])
    _turn(service_files, script, valves=_dialogue(), messages=messages)
    writer = json.loads(script.bodies("writer")[0])
    roles = [m["role"] for m in writer]
    assert roles == ["system", "user", "assistant", "user"]
    assert writer[-1]["content"] == "上一轮没有回复的问题\n\n" + QUESTION


# ── experiment arms ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "experiment_valve",
    [
        pytest.param({}, id="no-experiment"),
        pytest.param(experiment(["u2"]), id="not-listed"),
    ],
)
def test_an_account_outside_the_experiment_is_taught_in_dialogue(
    service_files, experiment_valve
) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(service_files, script, valves={"dialogue_experiment": experiment_valve})
    assert script.kinds() == ["planner", "writer"]
    assert turn.types[-1] == "done" and "如果 $a=0$" in turn.text and _record(turn)["arm"] == "-"


@pytest.mark.parametrize("arm", ["a", "b"])
def test_a_two_arm_experiment_writes_with_the_models_of_the_assigned_arm(
    service_files, arm
) -> None:  # noqa: F811
    writers = {"a": "gpt-6-astra", "b": "gemini-4-hydrogen"}
    configs = (
        {
            **experiment(
                ["u1", "u7"],
                **{name: {**ARM, "writer_model": model} for name, model in writers.items()},
            ),
            "salt": f"t5-{index}",
        }
        for index in range(64)
    )
    config = next(
        config
        for config in configs
        if resolve_arm(SimpleNamespace(dialogue_experiment=config), "u1").arm == arm
    )
    before = len(service_files.backend.model_requests())
    script = Script([plan()])
    turn = _turn(service_files, script, valves={"dialogue_experiment": config})
    assert script.kinds() == ["planner", "writer"] and _record(turn)["arm"] == arm
    requested = [row["body"]["model"] for row in service_files.backend.model_requests()[before:]]
    assert requested[-1] == writers[arm]


def test_an_unexpected_exception_ends_the_turn_with_a_message(service_files) -> None:  # noqa: F811
    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic retrieval bug")

    script = Script([plan()])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        patches=(patch.object(dialogue_turn._Turn, "_plan", broken),),
    )
    record = _failed(turn, script, "turn_failed")
    assert record["failed"] == "exception" and record["error"] == "RuntimeError"
    # The exception can quote the student: neither the events nor the log carry its text.
    assert "synthetic retrieval bug" not in json.dumps([turn.events, turn.logs], ensure_ascii=False)
    (row,) = [row for row in turn.logs if row["code"] == "dialogue_turn_exception"]
    assert row["err"] == "RuntimeError" and re.fullmatch(r"dialogue_turn\.py:\d+", row["frame"])


def test_mastery_path_single_web_source_is_dropped(service_files) -> None:  # noqa: F811
    web = {
        "chunk_id": "web-1",
        "url": "https://example.test/quadratic",
        "title": "Quadratic web page",
        "text": "SYNTH WEB page about quadratic functions.",
        "source_identity": "web",
        "score": 0.4,
        "jev_score": 1.0,
        "material_role": "question_with_answer",
    }
    script = Script([plan()], writer=["二次函数是 $f(x)=ax^2+bx+c$，$a\\ne 0$。$a=0$ 时还是吗？"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=[web],
        deeptutor={"workspace_mode": "mastery_path"},
    )
    record = _record(turn)
    assert record["retrieval"]["single_web_dropped"] == 1 and record["retrieval"]["kept"] == 0
    assert record["sources_sent"] == 0
    assert "SYNTH WEB page" not in script.bodies("writer")[0]
    assert [row["code"] for row in turn.logs].count("single_web_source_dropped") == 1
    assert ":::references[" not in turn.text


def test_stored_citation_markup_does_not_reach_the_dialogue_prompts(service_files) -> None:  # noqa: F811
    stored = (
        '二次函数是 $f(x)=ax^2+bx+c$ 的函数:cite[1]{loc="p. 12"}。你能说出 $a$ 的作用吗？\n\n'
        ':::references[参考与引用]\n::ref[Synthetic Algebra, p.12]{n="1"}\n:::'
    )
    messages = [
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": stored},
        {"role": "user", "content": "a 决定开口方向"},
    ]
    script = Script([plan()])
    _turn(service_files, script, valves=_dialogue(), messages=messages)
    for kind in ("planner", "writer"):
        for body in script.bodies(kind):
            assert ":cite[" not in body and "references[" not in body and "::ref[" not in body, kind
    assert "你能说出 $a$ 的作用吗？" in script.bodies("writer")[0]


def test_a_message_without_text_is_answered_with_a_request_for_one(service_files) -> None:  # noqa: F811
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    script = Script([plan()])
    turn = _turn(
        service_files, script, valves=_dialogue(), messages=[{"role": "user", "content": [image]}]
    )
    assert script.kinds() == []
    assert _failed(turn, script, "empty_message")["failed"] == "empty_message"


# ── one time budget for the turn ──────────────────────────────────────────────────────


def test_every_stage_gets_what_the_turn_has_left(service_files, monkeypatch) -> None:  # noqa: F811
    clock = ManualClock().install(monkeypatch, dialogue_turn)
    seen: dict[str, float] = {}
    run_planner, write_turn = dialogue_turn.run_planner, dialogue_turn.write_turn

    async def planning(arm: Any, history: Any, latest: str, context: Any) -> Any:
        seen["planner"] = context.budget_seconds
        clock.advance(1.0)
        planned = await run_planner(arm, history, latest, context)
        clock.advance(planned.tool_wait_seconds)
        return planned

    async def writing(arm: Any, request: Any, context: Any) -> Any:
        seen["writer"] = context.budget_seconds
        return await write_turn(arm, request, context)

    # The writer's own limit is longer than the turn, or none.
    for own in (400.0, 5.0, 0.0):
        _turn(
            service_files,
            Script([plan()]),
            valves={**_dialogue(), "writer_call_timeout_seconds": own if own != 5.0 else 400.0},
            patches=(
                patch.object(dialogue_turn, "run_planner", planning),
                patch.object(dialogue_turn, "write_turn", writing),
            ),
        )
        total = dialogue_turn.TURN_BUDGET_SECONDS
        assert seen["planner"] == pytest.approx(total - dialogue_turn.WRITER_RESERVE_SECONDS)
        assert seen["writer"] == pytest.approx(total - 1.0)


def test_a_plan_finished_after_its_time_costs_the_writer_nothing(
    service_files, monkeypatch
) -> None:  # noqa: F811
    clock = ManualClock().install(monkeypatch, dialogue_turn)
    seen: list[float] = []
    run_planner, write_turn = dialogue_turn.run_planner, dialogue_turn.write_turn

    async def planning(arm: Any, history: Any, latest: str, context: Any) -> Any:
        planned = await run_planner(
            arm, history, latest, dataclasses.replace(context, budget_seconds=None)
        )
        clock.advance(4.0)
        return planned

    async def writing(arm: Any, request: Any, context: Any) -> Any:
        seen.append(context.budget_seconds)
        return await write_turn(arm, request, context)

    turn = _turn(
        service_files,
        Script([plan()]),
        valves=_dialogue(),
        patches=(
            patch.object(
                dialogue_turn, "TURN_BUDGET_SECONDS", dialogue_turn.WRITER_RESERVE_SECONDS + 1.0
            ),
            patch.object(dialogue_turn, "run_planner", planning),
            patch.object(dialogue_turn, "write_turn", writing),
        ),
    )
    assert turn.text and seen[0] > dialogue_turn.WRITER_RESERVE_SECONDS - 1.0


def test_waiting_for_the_planner_tools_costs_the_writer_nothing(service_files, monkeypatch) -> None:  # noqa: F811
    clock = ManualClock().install(monkeypatch, dialogue_turn)
    seen: list[float] = []
    run_planner, write_turn = dialogue_turn.run_planner, dialogue_turn.write_turn

    async def planning(arm: Any, history: Any, latest: str, context: Any) -> Any:
        planned = await run_planner(
            arm, history, latest, dataclasses.replace(context, budget_seconds=None)
        )
        clock.advance(2.0)
        return dataclasses.replace(planned, tool_wait_seconds=2.0)

    async def writing(arm: Any, request: Any, context: Any) -> Any:
        seen.append(context.budget_seconds)
        return await write_turn(arm, request, context)

    turn = _turn(
        service_files,
        Script([plan()]),
        valves=_dialogue(),
        patches=(
            patch.object(
                dialogue_turn, "TURN_BUDGET_SECONDS", dialogue_turn.WRITER_RESERVE_SECONDS + 1.0
            ),
            patch.object(dialogue_turn, "PLAN_GRACE_SECONDS", 0.0),
            patch.object(dialogue_turn, "run_planner", planning),
            patch.object(dialogue_turn, "write_turn", writing),
        ),
    )
    assert turn.text and seen[0] > dialogue_turn.WRITER_RESERVE_SECONDS - 1.0
    assert _record(turn)["plan"]["tool_wait"] == 2.0


def test_a_turn_out_of_time_starts_no_writer_call(service_files) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        patches=(
            patch.object(
                dialogue_turn._Turn,
                "_turn_remaining",
                lambda self: 0.0 if "plan" in self.record else 100.0,
            ),
        ),
    )
    assert "writer" not in script.kinds()
    record = _failed(turn, script, "writer_unavailable:timeout")
    assert record["failed"] == "writer:timeout" and record["writer"]["attempts"] <= 1


def test_a_stream_without_a_finish_mark_is_counted_in_the_log(service_files) -> None:  # noqa: F811
    write_turn = dialogue_turn.write_turn

    async def writing(*args: Any) -> Any:
        return dataclasses.replace(await write_turn(*args), finish_missing=1)

    turn = _turn(
        service_files,
        Script([plan()]),
        valves=_dialogue(),
        patches=(patch.object(dialogue_turn, "write_turn", writing),),
    )
    (row,) = [row for row in turn.logs if row["code"] == "stream_finish_missing"]
    assert row["count"] == 1 and row["delivered"] is True
    assert _record(turn)["writer"]["finish_missing"] == 1


# ── retrieval control arms (staging experiment) ───────────────────────────────────────

UNRELATED = "SYNTH 无关检索：光合作用的暗反应"


def test_normal_retrieval_uses_planner_tool_query_during_planning(service_files) -> None:  # noqa: F811
    script = Script([plan("SYNTH plan notes")])
    turn = _turn(service_files, script, valves=_dialogue(retrieval="normal"))
    (search,) = turn.searches
    assert search["query"] == "二次函数的定义，独立对照核对"
    assert search["query"] != QUESTION
    assert "二次函数" in search["query"] and "SYNTH plan" not in search["query"]
    assert turn.searches_at_plan == [[], [search]]
    assert "quadratic function is f(x)" in script.bodies("planner")[0]
    assert _record(turn)["searches"][0]["count"] == 2


def test_retrieval_off_sends_no_bridge_request_and_no_sources(service_files) -> None:  # noqa: F811
    script = Script(
        [plan()], writer=["二次函数是 $f(x)=ax^2+bx+c$ [1]，$a\\ne 0$。$a=0$ 时还是吗？"]
    )
    turn = _turn(service_files, script, valves=_dialogue(retrieval="off"))
    assert script.kinds() == ["planner", "writer"]
    assert turn.searches == []
    record = _record(turn)
    assert record["retrieval"]["mode"] == "off" and "failed" not in record
    assert record["retrieval"]["latency"] >= 0
    first = json.loads(script.bodies("planner")[0])
    assert SEARCH_UNAVAILABLE in json.dumps(first["input"], ensure_ascii=False).replace(
        "\\n", "\n"
    ).replace('\\"', '"')
    assert "search_material" not in [tool["name"] for tool in first["tools"]]
    assert record["sources_sent"] == 0 and record["source_ids"] == 0
    writer = script.bodies("writer")[0]
    # The writer core describes the <sources> block; no runtime block is attached.
    assert "<sources>\\n" not in writer and "<source id=" not in writer
    assert "quadratic function is f(x)" not in writer
    # The writer's stray [1] has no source to point to: removed, no reference list, no event.
    assert record["citations_removed"] == 1
    assert ":cite[" not in turn.text and ":::references[" not in turn.text
    assert not [e for e in turn.events if e["type"] == "sources"]


def test_retrieval_unrelated_sends_the_arm_query_with_the_same_criteria(service_files) -> None:  # noqa: F811
    normal = _turn(service_files, Script([plan()]), valves=_dialogue())
    script = Script([plan()])
    turn = _turn(
        service_files, script, valves=_dialogue(retrieval="unrelated", unrelated_query=UNRELATED)
    )
    (search,) = turn.searches
    (baseline,) = normal.searches
    assert search["query"] == UNRELATED
    assert {k: v for k, v in search.items() if k != "query"} == {
        k: v for k, v in baseline.items() if k != "query"
    }
    record = _record(turn)
    assert record["retrieval"]["mode"] == "unrelated"
    assert record["retrieval"]["kept"] == 2 and record["retrieval"]["sources"] == 2
    # The rows retrieved for the unrelated query are what the writer sees.
    assert '<source id=\\"1\\"' in script.bodies("writer")[0]
    assert '<source id="1"' in _planner_sources(script)


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError])
def test_retrieval_failure_still_plans_and_writes_without_material(service_files, error) -> None:  # noqa: F811
    import teaching_pipe

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise error("synthetic retrieval failure")

    script = Script([plan()])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        patches=(patch.object(teaching_pipe.Pipe, "_bridge_retrieve", broken),),
    )
    assert script.kinds() == ["planner", "writer"]
    assert _search_results(script)[0]["error"] == SEARCH_FAILED
    assert "<sources>\\n" not in script.bodies("writer")[0]
    record = _record(turn)
    assert record["retrieval"]["error"] == error.__name__ and "failed" not in record


def test_a_silent_judge_does_not_hold_up_a_dialogue_turn(service_files):
    from tm.infra.judge import JevClient
    from tm.services import discipline

    planned, waits = threading.Event(), []

    def silent(self, *_args):
        waits.append(planned.wait(20))
        raise ConnectionResetError(104, "reset")

    script = Script([plan()], search=False)
    script.on_plan = planned.set
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        patches=(
            patch.object(JevClient, "_post", silent),
            patch.object(discipline, "JUDGE_SECONDS", 0.3),
        ),
    )
    # The only judge call of the turn was still unanswered when planning began.
    assert waits == [True]
    assert "error" not in turn.types and turn.text
    assert "kev_discipline_timeout" in [row["code"] for row in turn.logs]
    assert any(
        "关键词回落" in e["data"]["description"] for e in turn.events if e["type"] == "status"
    )


def test_a_turn_calls_no_model_beside_the_planner_and_writer_and_judges_no_focus(service_files):
    course_state = V3.snapshot(V3.current("kp-vertex", "SYNTH 顶点式"), [])
    before = len(service_files.backend.judge_requests())
    script = Script([plan()], search=False)
    turn = _turn(
        service_files, script, valves=_dialogue(), deeptutor={"mastery_snapshot": course_state}
    )
    judged = [
        row
        for row in service_files.backend.judge_requests()[before:]
        if "SYNTH 顶点式" in json.dumps(row["body"], ensure_ascii=False)
    ]
    assert judged == [] and len(turn.searches) == 1 and len(_record(turn)["searches"]) == 1
    assert script.kinds() == ["planner", "writer"]


def _handed_over(turn: SimpleNamespace) -> str:
    """The ``request`` of a turn that was handed over exactly as the contract allows."""
    TurnEvents.model_validate(turn.events)
    assert turn.types[-2:] == ["handoff", "done"], turn.events
    return turn.events[-2]["data"]["request"]


ASKED = "把学过的二次函数串起来，看看还缺什么"


def test_a_planner_handoff_is_passed_on_and_nothing_is_written(service_files):  # noqa: F811
    script = Script([handed_over(ASKED)], search=False)
    # With the debug channel on, every stage of a turn reaches the stream.
    turn = _turn(service_files, script, valves={**_dialogue(), "debug": True}, handoff_allowed=True)
    assert _handed_over(turn) == ASKED
    assert script.kinds() == ["planner"] and len(turn.searches) == 1
    record = _record(turn)
    assert record["handoff"] == {
        "to": "academic_affairs",
        "request_from": "plan",
        "chars": len(ASKED),
    }
    assert record["plan"]["model"]
    (outcome,) = [row for row in turn.logs if row["code"] == "turn_outcome"]
    assert (outcome["outcome"], outcome["reason"]) == ("handed_over", "academic_affairs")
    assert ASKED not in json.dumps(turn.logs, ensure_ascii=False)


def test_a_refused_planner_handoff_is_taught_by_the_writer(service_files):  # noqa: F811
    script = Script([handed_over(ASKED), plan()], search=False)
    turn = _turn(service_files, script, valves=_dialogue(), handoff_allowed=False)
    assert "error" not in turn.types and turn.types[-1] == "done"
    assert turn.text and script.kinds() == ["planner", "planner", "writer"]
    assert "handoff" not in turn.types
    assert "handoff" not in _record(turn)


@pytest.mark.parametrize("handoff_allowed", [False, True])
def test_the_planner_hears_of_academic_affairs_only_when_the_turn_may_be_passed_on(
    service_files, handoff_allowed
):  # noqa: F811
    before = len(service_files.backend.model_requests())
    _turn(
        service_files,
        Script([plan()], search=False),
        valves=_dialogue(),
        handoff_allowed=handoff_allowed,
    )
    planner = [
        row["body"]
        for row in service_files.backend.model_requests()[before:]
        if WRITER_MARK not in json.dumps(row["body"], ensure_ascii=False)
    ]
    assert planner
    for body in planner:
        # What the planner is told: its instructions and the tools it may call.
        assert body["instructions"] and body["tools"]
        told = json.dumps([body["instructions"], body["tools"]], ensure_ascii=False)
        for words in ("<handoff>", "academic_affairs", "handoff_request"):
            assert (words in told) is handoff_allowed, words


@pytest.mark.parametrize("handoff_allowed", [True, False])
def test_handoff_permission_reaches_the_real_planner_context(service_files, handoff_allowed):
    script = Script([plan()], search=False)
    real_planner = dialogue_planner.run_planner
    with patch.object(dialogue_planner, "run_planner", wraps=real_planner) as wrapped:
        with patch.object(dialogue_turn, "run_planner", new=wrapped):
            _turn(service_files, script, valves=_dialogue(), handoff_allowed=handoff_allowed)

    assert wrapped.called
    context = wrapped.call_args.args[3]
    assert context.may_hand_off is handoff_allowed


@pytest.mark.parametrize(
    "fields, origin, request_text",
    [
        ({}, "student", QUESTION),
        ({"handoff_request": None}, "student", QUESTION),
        ({"handoff_request": "  "}, "student", QUESTION),
        ({"handoff_request": 3}, "student", QUESTION),
        ({"handoff_request": "先看\n\n 进度"}, "plan", "先看 进度"),
        ({"handoff_request": "长" * 801}, "plan", "长" * 799 + "…"),
        ({"handoff_request": "长" * 800}, "plan", "长" * 800),
    ],
)
def test_a_poor_handoff_request_costs_neither_the_turn_nor_a_call(
    service_files, fields, origin, request_text
):  # noqa: F811
    submitted = {**handed_over(), **fields}
    script = Script([submitted], search=False)
    turn = _turn(service_files, script, valves=_dialogue(), handoff_allowed=True)
    assert _handed_over(turn) == request_text
    assert script.kinds() == ["planner"] and _record(turn)["handoff"]["request_from"] == origin


def test_a_turn_that_fails_after_its_handoff_hands_nothing_over(service_files):  # noqa: F811
    flow = teaching_pipe.Pipe._flow

    async def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
        async for chunk in flow(self, *args, **kwargs):
            yield chunk
        raise RuntimeError("SYNTH")

    turn = _turn(
        service_files,
        Script([handed_over()], search=False),
        valves=_dialogue(),
        patches=(patch.object(teaching_pipe.Pipe, "_flow", broken),),
        handoff_allowed=True,
    )
    assert "handoff" not in turn.types and turn.types[-2:] == ["error", "done"]


def test_an_explained_turn_still_ends_with_its_finished_status(service_files):  # noqa: F811
    turn = _turn(service_files, Script([plan()], search=False), valves=_dialogue())
    assert "handoff" not in turn.types
    assert any(
        e["type"] == "status" and e["data"]["stage"] == "output" and e["data"]["done"]
        for e in turn.events
    )


def test_retrieved_identity_and_answer_labels_reach_plan_and_writer(service_files):
    chunks = copy.deepcopy(CHUNKS)
    chunks[0].update(source_identity="course_material", material_role="answer")
    chunks[1].update(source_identity="public_reference", material_role="question")
    script = Script([plan("Use reference [1]; compare [2].")])
    turn = _turn(service_files, script, valves=_dialogue(), chunks=chunks)
    for label in ("[学生课程用的·答案]", "[公共参考书，不是学生的课本·题目]"):
        assert label in _planner_sources(script)
        assert label in script.bodies("writer")[0]
    (entry,) = _record(turn)["searches"]
    assert entry["request"]["content"] == "二次函数的定义，独立对照核对"
    assert entry["count"] == 2 and entry["latency"] >= 0
    assert entry["source_ids"] == [1, 2]


# ── several searches in one turn ──────────────────────────────────────────


def _passage(query: str, rank: int, length: int) -> dict[str, Any]:
    """A textbook-length Chinese passage that can be told apart by its first and last words."""
    head, tail = f"〔{query}·{rank}·起〕", f"〔{query}·{rank}·止〕"
    filler = (
        "二次函数的图像是一条抛物线，开口方向由二次项系数的符号决定，对称轴与顶点可由配方得到。"
    )
    body = (filler * (length // len(filler) + 1))[: length - len(head) - len(tail)]
    return _chunk(
        f"{query}-{rank}",
        DOC,
        10 + rank,
        18 + rank,
        head + body + tail,
        chunk_type="定义",
        source_identity="public_reference",
    )


@pytest.mark.parametrize("length", [600, 1200, 2000])
def test_each_search_shows_its_own_material_and_the_writer_gets_what_the_plan_cites(
    service_files, length
) -> None:  # noqa: F811
    queries = ["甲", "乙", "丙"]
    script = Script(
        [plan("一般形式 [12]；条件 [21]；图像 [23]")],
        queries=queries,
        writer=["二次函数是 $f(x)=ax^2+bx+c$ [12]，$a\\ne 0$ [21]，图像是抛物线 [23]。"],
    )
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: [_passage(body["query"], n, length) for n in range(1, 11)],
    )
    results = _search_results(script)
    searches = _record(turn)["searches"]
    assert [row["query"] for row in turn.searches] == queries and len(results) == 3
    for index, (query, result, entry) in enumerate(zip(queries, results, searches)):
        ids = list(range(index * 10 + 1, index * 10 + 11))
        assert entry["source_ids"] == ids
        assert [int(n) for n in re.findall(r'<source id="(\d+)"', result["sources"])] == ids
        placeholders = result["sources"].count('status="omitted"')
        assert result["omitted"] == entry["omitted"] == placeholders
        # Every search has a whole budget: its best passages arrive complete, none crowded out
        # by the searches before it.
        whole = [n for n in range(1, 11) if f"〔{query}·{n}·止〕" in result["sources"]]
        assert whole == list(range(1, len(whole) + 1)) and len(whole) >= 5
    assert len({result["omitted"] for result in results}) == 1
    writer = script.bodies("writer")[0]
    for marker in ("乙·2", "丙·1", "丙·3"):
        assert f"〔{marker}·起〕" in writer and f"〔{marker}·止〕" in writer
    record = _record(turn)
    assert record["cited_omitted"] == 0 and "citations_removed" not in record
    (event,) = [e for e in turn.events if e["type"] == "sources"]
    assert {row["chunk_id"] for row in event["data"]["sources"]} == {"乙-2", "丙-1", "丙-3"}


def test_planner_is_told_that_nothing_was_searched_yet(service_files) -> None:  # noqa: F811
    script = Script([plan()], search=False)
    _turn(service_files, script, valves=_dialogue())
    body = json.loads(script.bodies("planner")[0])
    assert any(
        NOT_SEARCHED
        in json.dumps(item, ensure_ascii=False).replace("\\n", "\n").replace('\\"', '"')
        for item in body["input"]
    )
    assert "search_material" in [tool["name"] for tool in body["tools"]]


def test_citation_keeps_its_knowledge_base_when_the_last_search_fails(service_files) -> None:  # noqa: F811
    def rows(body: dict[str, Any]) -> Any:
        if body["query"] == QUERY:
            return CHUNKS
        return {
            "schema_version": "dt.retrieval_search.v5",
            "requested_top_k": 10,
            "returned_count": 0,
            "sources": [],
            "outcome": "unavailable",
            "reason_code": "search_failed",
            "notes": [],
        }

    script = Script([plan()], queries=[QUERY, "再查一次"])
    turn = _turn(service_files, script, valves=_dialogue(), chunks=rows)
    assert _search_results(script)[1]["error"] == SEARCH_FAILED
    (event,) = [e for e in turn.events if e["type"] == "sources"]
    assert [row["kb_name"] for row in event["data"]["sources"]] == ["kb-nt"]


def test_files_of_one_name_in_two_libraries_open_their_own_original(service_files) -> None:  # noqa: F811
    """The student's file has the name, the page and even the passage id of the textbook's."""
    book = {
        **CHUNKS[0],
        "title": "signals.pdf",
        "document_key": "signals.pdf",
        "library_ref": "textbooks",
    }
    own = {
        **book,
        "source_identity": "own_material",
        "library_ref": "account:kb:notes",
        "text": "SYNTH 学生笔记：二次函数的图像是抛物线。",
    }
    script = Script(
        [plan("定义 [1]；笔记 [2]")],
        queries=["一", "二"],
        writer=["二次函数是 $f(x)=ax^2+bx+c$ [1]，图像是抛物线 [2]。"],
    )
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: [book, own] if body["query"] == "一" else [own, book],
    )
    (event,) = [e for e in turn.events if e["type"] == "sources"]
    assert [
        (row["n"], row["kb_name"], row["document_key"], row["page"])
        for row in event["data"]["sources"]
    ] == [
        (1, "textbooks", "signals.pdf", book["page"]),
        (2, "account:kb:notes", "signals.pdf", book["page"]),
    ]
    listed = turn.text.split(":::references[")[1]
    assert listed.count("（你的课程资料）") == listed.count("（你的其他资料）") == 1
    # The planner learns what each is to the student, and nothing about where it is kept.
    shown = json.dumps(_search_results(script), ensure_ascii=False)
    assert "学生课程用的" in shown and "学生自己的其他资料" in shown
    assert "account:kb" not in shown and "textbooks" not in shown
    assert "account:kb" not in turn.text and "account:kb" not in script.bodies("writer")[0]
    # The second search returned nothing new.
    assert "SYNTH" not in json.dumps(_search_results(script)[1], ensure_ascii=False)


def test_the_page_attached_to_a_search_stays_with_the_planner(service_files) -> None:  # noqa: F811
    script = Script([plan()], queries=["一", "二"])
    turn = _turn(service_files, script, valves=_dialogue())
    assert len(turn.searches) == 2
    (planned,), (written,) = script.bodies("planner"), script.bodies("writer")
    title = "# T6 Using retrieved material"
    assert planned.count(title) == 1 and title not in written and title not in turn.text
    record = _record(turn)
    assert record["plan"]["t6"] == "attached" and record["plan"]["wiki_opened"] == []
    # It is not a source: it has no number and takes nothing from the evidence budget.
    assert record["source_ids"] == record["retrieval"]["kept"] == 2
    assert record["searches"][0]["omitted"] == record["searches"][0]["clipped"] == 0
    assert title not in json.dumps(turn.events, ensure_ascii=False) + json.dumps(
        turn.logs, ensure_ascii=False
    )


def test_the_page_attached_to_a_search_leaves_the_labels_of_the_sources_alone(
    service_files,
) -> None:  # noqa: F811
    own = {
        **CHUNKS[0],
        "chunk_id": "note-1",
        "source_identity": "own_material",
        "library_ref": "account:kb:notes",
        "text": "SYNTH 学生笔记：二次函数的图像是抛物线。",
    }
    script = Script([plan("定义 [1]")], queries=["一", "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: [CHUNKS[0], own] if body["query"] == "一" else [],
    )
    body = json.loads(script.bodies("planner")[0])
    first, second = [
        json.loads(item["output"])
        for item in body["input"]
        if item.get("type") == "function_call_output"
    ]
    assert first["wiki_page"]["id"] == "T6" and "wiki_page" not in second
    sources = dict(re.findall(r'<source id="(\d+)"[^>]*>(.*?)</source>', first["sources"], re.S))
    assert "学生课程用的" in sources["1"] and "学生自己的其他资料" not in sources["1"]
    assert "学生自己的其他资料" in sources["2"] and "学生课程用的" not in sources["2"]
    assert _record(turn)["plan"]["wiki_opened"] == []


def _search_response(
    sources: list, outcome: str, reason: str, notes: Sequence[str] = ()
) -> dict[str, Any]:
    return {
        "schema_version": "dt.retrieval_search.v5",
        "requested_top_k": 10,
        "returned_count": len(sources),
        "sources": sources,
        "outcome": outcome,
        "reason_code": reason,
        "notes": list(notes),
    }


def test_planner_is_told_what_a_search_could_not_look_at(service_files) -> None:  # noqa: F811
    web = "Web supplement failed: deadline; KB outcome and candidates retained."
    unread = "Student files not read yet: 2."
    diagnostic = "ConnectError: http://10.0.0.7:8080 timed out after 12.4s"
    answers = {
        "一": _search_response(
            copy.deepcopy(CHUNKS), "results", "retrieved", [web, unread, diagnostic]
        ),
        "二": _search_response(
            [], "weak", "no_sources", ["Student files searched: no matching passage."]
        ),
        "三": _search_response(
            [],
            "unavailable",
            "index_unavailable",
            [
                unread,
                "Text search unavailable: index_unavailable; no automatic web supplement attempted.",
            ],
        ),
    }
    script = Script([plan()], queries=list(answers))
    turn = _turn(
        service_files, script, valves=_dialogue(), chunks=lambda body: answers[body["query"]]
    )
    found, nothing, failed = _search_results(script)
    limit = "Files of the student not searched, because they are still being read: 2."
    assert '<source id="1"' in found["sources"]
    assert found["notes"] == ["A web search did not finish.", limit]
    assert nothing == {
        "sources": '<sources status="empty"/>',
        "omitted": 0,
        "notes": ["The student's files were searched; no passage matched."],
    }
    assert failed == {"error": SEARCH_FAILED, "notes": [limit]}
    told = json.dumps([found, nothing, failed], ensure_ascii=False)
    assert "deadline" not in told
    for body in script.bodies("planner"):
        assert "10.0.0.7" not in body and "Web supplement failed" not in body
    assert len(turn.searches) == 3


def test_a_later_searchs_web_page_is_new_material(service_files) -> None:  # noqa: F811
    def page(name: str) -> dict[str, Any]:
        row = {
            "chunk_id": "web-1",
            "document_key": None,
            "source_identity": "web",
            "url": f"https://example.test/{name}",
            "title": name,
            "text": f"SYNTH page {name}",
            "score": 0.9,
            "material_role": "none",
        }
        return _search_response([row], "results", "retrieved", [])

    script = Script([plan()], queries=["一", "二"])
    _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: page("one" if body["query"] == "一" else "two"),
    )
    one, two = _search_results(script)
    assert "SYNTH page one" in one["sources"]
    assert "SYNTH page two" in two["sources"] and "already_shown" not in two


def _long_file(body: dict[str, Any]) -> dict[str, Any]:
    return source_text_example("too_long")


def test_asking_again_leaves_out_what_the_planner_was_given(service_files) -> None:  # noqa: F811
    pair = {
        **_chunk("pair-q", DOC, 3, 11, "SYNTH 题目与答案"),
        "members": [{"chunk_id": "pair-q"}, {"chunk_id": "pair-a"}],
    }
    web = {
        "chunk_id": "web-9f",
        "document_key": None,
        "source_identity": "web",
        "material_role": "none",
        "url": "https://example.test/a",
        "title": "a",
        "text": "SYNTH page",
        "score": 0.9,
    }
    long = [_passage("长", n, 2000) for n in range(1, 9)]
    script = Script([plan()], queries=["一", "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: [pair, web, *long] if body["query"] == "一" else CHUNKS,
    )
    first, second = turn.searches
    assert "exclude_chunk_ids" not in first
    shown = _search_results(script)[0]["sources"]
    whole = {f"长-{n}" for n in range(1, 9) if f"〔长·{n}·止〕" in shown}
    # A passage that was cut off or did not fit may still come back whole.
    assert 0 < len(whole) < 8
    assert set(second["exclude_chunk_ids"]) == {"pair-q", "pair-a", "web-9f"} | whole


def test_a_figure_without_an_address_is_not_offered_or_left_out(service_files) -> None:  # noqa: F811
    figure = {"asset_id": "SYNTH-ASSET", "caption": "SYNTH-CAPTION"}
    script = Script([plan()], queries=["一", "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: {
            **_search_response(copy.deepcopy(CHUNKS), "results", "retrieved"),
            "figures": [figure],
        },
    )
    seen = json.dumps(script.calls, ensure_ascii=False) + json.dumps(
        turn.events, ensure_ascii=False
    )
    assert "SYNTH-ASSET" not in seen and "SYNTH-CAPTION" not in seen
    assert turn.searches[1]["exclude_chunk_ids"] and "exclude_asset_ids" not in turn.searches[1]


def _figure(name: str, page: int, **row: Any) -> dict[str, Any]:
    """A figure as the search returns it."""
    return {
        "asset_id": f"asset/{name}",
        "kind": "figure",
        "figure_label": "图 2-5",
        "caption": f"图 2-5 SYNTH {name}",
        "page": page,
        "page_index": page - 1,
        "source_document_key": DOC,
        "library_ref": "admin:kb:synth",
        "origin": "page_window",
        "for_chunk_ids": ["alg-2"],
        "selected": True,
        "source_identity": "public_reference",
        "book_title": "合成代数",
        "material_role": "none",
        **row,
    }


def _figure_turn(
    sf,
    writer: str | list[str],
    *,
    notes: str = "抛物线的开口 [fig-1]",
    history=(),
    queries=("一",),
    **kwargs,
):
    found = {"一": [_figure("parabola", 15)], "二": [_figure("parabola", 15), _figure("roots", 16)]}
    script = Script(
        [plan(notes, asks=None)],
        queries=list(queries),
        writer=[writer] if isinstance(writer, str) else writer,
    )
    turn = _turn(
        sf,
        script,
        valves=_dialogue(),
        chunks=lambda body: {
            **_search_response(
                [{**row, "library_ref": "admin:kb:synth"} for row in CHUNKS], "results", "retrieved"
            ),
            "figures": [
                row
                for row in found[body["query"]]
                if row["asset_id"] not in body.get("exclude_asset_ids", ())
            ],
        },
        messages=[*history, {"role": "user", "content": QUESTION}],
        **kwargs,
    )
    return script, turn


SRC = "/api/knowledge-bases/admin%3Akb%3Asynth/visual-assets/asset%2Fparabola"


def test_a_book_figure_goes_from_the_search_to_the_reply(service_files) -> None:  # noqa: F811
    script, turn = _figure_turn(
        service_files,
        "$a>0$ 时开口向上，见 [fig-1]。\n\n![图 2-5：$a>0$ 时的开口](fig-1)\n\n图像是抛物线 [2]。",
        queries=("一", "二"),
    )
    first, second = _search_results(script)
    assert first["figures"] == (
        '<figures>\n  <figure id="fig-1" label="图 2-5" book="合成代数" page="15" from="公共参考书，不是学生的课本">'
        "图 2-5 SYNTH parabola</figure>\n</figures>"
    )
    assert 'id="fig-2"' in second["figures"] and "parabola" not in second["figures"]
    assert turn.searches[1]["exclude_asset_ids"] == ["asset/parabola"]
    # The writer reads the figure the plan names, not the other one, and nobody reads an address.
    (writer,) = script.bodies("writer")
    assert "SYNTH parabola" in writer and "SYNTH roots" not in writer
    assert "asset/" not in json.dumps(script.calls, ensure_ascii=False)
    # Page 15 is also where source 2 stands, so both share one entry of the reference list.
    assert turn.text.startswith(
        "$a>0$ 时开口向上，见图 1。\n\n"
        f'::figure[$a>0$ 时的开口]{{n="1" label="图 1" src="{SRC}" source="1" '
        'note="（资料来源：文献[1]，图 2-5，第 15 页）"}\n\n图像是抛物线 :cite[1]。\n\n:::references[参考与引用]\n'
    )
    assert turn.text.count("::ref[") == 1
    (sources,) = [e["data"]["sources"] for e in turn.events if e["type"] == "sources"]
    assert [(row["n"], row["document_key"], row["page"], row["kb_name"]) for row in sources] == [
        (1, DOC, 15, "admin:kb:synth")
    ]
    assert sources[0]["chunk_ids"] == ["alg-2"]
    assert _record(turn)["figures"] == {"found": 2, "planned": 1, "shown": 1, "removed": []}


def test_a_figure_is_the_only_source_of_an_english_reply(service_files) -> None:  # noqa: F811
    _script, turn = _figure_turn(
        service_files,
        "The curve opens upwards.\n\n![Opening for $a>0$](fig-1)",
        deeptutor={"language": "en"},
    )
    assert (
        f'::figure[Opening for $a>0$]{{n="1" label="Figure 1" src="{SRC}" source="1" '
        'note="(Source: reference [1], Figure 2-5, p. 15)"}'
    ) in turn.text
    assert ":::references[References]\n::ref[合成代数, p.15" in turn.text


def test_pictures_that_do_not_exist_leave_no_gap(service_files) -> None:  # noqa: F811
    _script, turn = _figure_turn(
        service_files,
        "二次函数的图像是抛物线，如下图所示：\n\n![](images/0a1b.jpg)\n\n它有一条对称轴。",
        notes="抛物线",
    )
    assert turn.text == "二次函数的图像是抛物线，如下图所示：\n\n它有一条对称轴。"
    assert _record(turn)["figures"]["removed"] == ["address"]


def test_a_reply_of_nothing_but_a_dead_picture_is_written_again(service_files) -> None:  # noqa: F811
    script, turn = _figure_turn(
        service_files, ["![](images/0a1b.jpg)", "图像是抛物线。"], notes="抛物线"
    )
    assert turn.text == "图像是抛物线。" and len(script.bodies("writer")) == 2
    assert _record(turn)["writer"]["retry_reason"] == "empty_reply"


def test_an_earlier_figure_is_read_as_words(service_files) -> None:  # noqa: F811
    stored = (
        f'看图。\n\n::figure[开口 $a>0$]{{n="1" label="图 1" src="{SRC}" source="1" note="（资料来源：文献[1]）"}}'
        '\n\n:::references[参考与引用]\n::ref[合成代数]{n="1"}\n:::'
    )
    script, _turn_ = _figure_turn(
        service_files,
        "好。",
        history=[{"role": "user", "content": "图呢"}, {"role": "assistant", "content": stored}],
    )
    for body in (*script.bodies("planner"), *script.bodies("writer")):
        assert "（这里放了图 1：开口 $a>0$）" in body and "visual-assets" not in body


def test_a_request_with_nothing_left_is_answered_without_a_second_search(service_files) -> None:  # noqa: F811
    def rows(body: dict[str, Any]) -> Any:
        if body["material_kind"] == "from_student" or body["query"] == "一":
            return (
                [{**CHUNKS[0], "chunk_id": "attachment:f:1:0", "source_identity": "from_student"}]
                if body["material_kind"] == "from_student"
                else CHUNKS
            )
        return _search_response([], "weak", "no_more_sources")

    queries = ["一", "二", " 二", ("from_student", "四")]
    script = Script([plan()], queries=queries)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=rows,
        attachments=_long_file,
        refs=(_ref("f", "SYNTH-LONG.pdf", "file"),),
    )
    assert [row["query"] for row in turn.searches] == ["一", "二", "四"]
    _, told, repeated, other = _search_results(script)
    assert told == repeated == {"sources": dialogue_turn.NO_MORE["reference"]}
    # The answer known beforehand did not cost the third search, and the other kind is still searched.
    assert "SYNTH" in other["sources"] and "学生这次发来的" in other["sources"]
    assert _record(turn)["searches"][1]["no_more"] == "for_the_turn"


@pytest.mark.parametrize("kind", ["from_student", "reference"])
def test_other_words_are_searched_after_a_request_with_nothing_left(service_files, kind) -> None:  # noqa: F811
    """The page was never given: the first words did not match it."""
    page = {
        **CHUNKS[0],
        "chunk_id": "note-36",
        "text": "SYNTH hand in exactly 6 traces",
        "source_identity": "own_material",
    }
    answers = {
        "交几张图": [{**page, "chunk_id": "note-3", "text": "SYNTH sampling"}],
        "实验报告 张数": _search_response([], "weak", "no_more_sources"),
        "hand in traces per pair": [page],
    }
    script = Script([plan()], queries=[(kind, query) for query in answers])
    turn = _turn(
        service_files, script, valves=_dialogue(), chunks=lambda body: answers[body["query"]]
    )
    assert [row["query"] for row in turn.searches] == list(answers)
    _, told, found = _search_results(script)
    assert told == {"sources": dialogue_turn.NO_MORE[kind]}
    assert "hand in exactly 6 traces" in found["sources"]


@pytest.mark.parametrize(
    "unread, told",
    [
        (
            "Student's own materials not searched yet: 3 files.",
            "Some of the student's own material has not been read in, so it was not searched.",
        ),
        (
            "Student's own materials not searched: 1 libraries over the limit of 5.",
            "Some of the student's own material was not searched, and asking again this turn will not reach it.",
        ),
    ],
)
def test_what_no_search_can_reach_does_not_keep_the_search_open(
    service_files, unread, told
) -> None:  # noqa: F811
    """The same request again this turn would only spend searches."""
    script = Script([plan()], queries=["一", "二", "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: (
            _search_response(copy.deepcopy(CHUNKS), "results", "retrieved", [unread])
            if body["query"] == "一"
            else _search_response([], "weak", "no_more_sources", [unread])
        ),
    )
    assert [row["query"] for row in turn.searches] == ["一", "二"]
    assert _search_results(script)[1] == {
        "sources": dialogue_turn.NO_MORE["reference"],
        "notes": [told],
    }


def test_a_search_that_missed_some_files_can_be_asked_again(service_files) -> None:  # noqa: F811
    unread = "Student files in another language searched by shared words only: 59 passages."
    page = {**CHUNKS[0], "source_identity": "from_student", "document_key": "attachment:f"}
    answers = {
        "滴加速度": _search_response(
            [{**page, "chunk_id": "attachment:f:1:0"}], "results", "retrieved"
        ),
        "盐酸 滴加速度": _search_response([], "weak", "no_more_sources", [unread]),
        "HCl dropwise addition rate": _search_response(
            [{**page, "chunk_id": "attachment:f:40:0", "text": "SYNTH one drop per second"}],
            "results",
            "retrieved",
        ),
    }
    script = Script([plan()], queries=[("from_student", query) for query in answers])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_long_file,
        refs=(_ref("f", "SYNTH-LONG.pdf", "file"),),
        chunks=lambda body: answers[body["query"]],
    )
    assert [row["query"] for row in turn.searches] == list(answers)
    _, told, found = _search_results(script)
    assert told["sources"] == dialogue_turn.NOTHING_NEW and "59" in told["notes"][0]
    assert "SYNTH one drop per second" in found["sources"]


_NONE_LONG = "Student files: none in this conversation is long enough to be searched."
_LONG_NOTE = "《SYNTH-LONG.pdf》太长，没有整份读取，可以按页范围或按章节读取。"


def _own_rows() -> list[dict[str, Any]]:
    return [
        {
            **CHUNKS[0],
            "chunk_id": "attachment:f:1:0",
            "source_identity": "from_student",
            "document_key": "attachment:f",
            "title": "SYNTH-LONG.pdf",
        }
    ]


@pytest.mark.parametrize(
    "queries, answer, noted",
    [
        ([("from_student", "一")], _search_response(_own_rows(), "results", "retrieved"), False),
        (
            [("from_student", "一")],
            _search_response(
                [], "weak", "no_sources", ["Student files searched: no matching passage."]
            ),
            False,
        ),
        ([("from_student", "一")], _search_response([], "weak", "no_more_sources"), False),
        ([("reference", "一")], CHUNKS, True),
        ([], CHUNKS, True),
        # Nothing was looked at in these two, so the file is as unread as without a search.
        ([("from_student", "一")], _search_response([], "unavailable", "search_failed"), True),
        (
            [("from_student", "一")],
            _search_response(
                [], "weak", "no_sources", [_NONE_LONG, "Student files not read yet: 1."]
            ),
            True,
        ),
    ],
    ids=[
        "found",
        "no_match",
        "no_more",
        "reference_only",
        "mandatory_search",
        "failed",
        "still_being_read",
    ],
)
def test_the_student_is_told_of_a_long_file_only_when_it_was_not_searched(
    service_files, queries, answer, noted
) -> None:  # noqa: F811
    script = Script([plan()], queries=queries, search=bool(queries))
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_long_file,
        refs=(_ref("f", "SYNTH-LONG.pdf", "file"),),
        chunks=lambda body: copy.deepcopy(answer),
    )
    assert len(turn.searches) == max(1, len(queries))
    assert turn.text.endswith(_LONG_NOTE) is noted
    assert ("没有整份读取" in turn.text) is noted and "只查了" not in turn.text


@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize(
    "note, told",
    [
        (
            "Student files partly searched: 3000 of 4000 passages (newest files first, from their first page).",
            "Only part of the student's files was searched; the rest may still hold a match.",
        ),
        (
            "Student files not read yet: 1.",
            "Files of the student not searched, because they are still being read: 1.",
        ),
        (
            "部分检索不可用:search_timeout",
            "Part of the search did not finish; there may still be a match.",
        ),
    ],
)
def test_the_planner_is_told_what_a_search_of_the_students_files_missed(
    service_files, note, told, found
) -> None:  # noqa: F811
    answer = _search_response(
        _own_rows() if found else [],
        *(("results", "retrieved") if found else ("weak", "no_more_sources")),
        [note],
    )
    script = Script([plan()], queries=[("from_student", "一")])
    _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_long_file,
        refs=(_ref("f", "SYNTH-LONG.pdf", "file"),),
        chunks=lambda body: answer,
    )
    (result,) = _search_results(script)
    assert result["notes"] == [told]
    assert ('<source id="1"' in result["sources"]) is found


_MASTERY = {"workspace_mode": "mastery_path"}


def _web_row(name: str) -> dict[str, Any]:
    return {
        "chunk_id": f"web-{name}",
        "document_key": None,
        "url": f"https://example.test/{name}",
        "title": name,
        "text": f"SYNTH page {name}",
        "source_identity": "web",
        "score": 0.9,
        "material_role": "none",
    }


def test_a_web_page_next_to_a_book_given_before_is_kept(service_files) -> None:  # noqa: F811
    script = Script([plan()], queries=["一", "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        deeptutor=_MASTERY,
        chunks=lambda body: CHUNKS if body["query"] == "一" else [_web_row("a")],
    )
    assert "SYNTH page a" in _search_results(script)[1]["sources"]
    assert "single_web_source_dropped" not in [row["code"] for row in turn.logs]


def test_a_dropped_web_page_does_not_count_as_given(service_files) -> None:  # noqa: F811
    script = Script([plan()], queries=["一", "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        deeptutor=_MASTERY,
        chunks=lambda body: [
            row
            for row in [_web_row("a"), *([_web_row("b")] if body["query"] == "二" else [])]
            if row["chunk_id"] not in body.get("exclude_chunk_ids", ())
        ],
    )
    first, second = _search_results(script)
    assert "SYNTH page" not in first["sources"]
    assert "exclude_chunk_ids" not in turn.searches[1]
    # With a second page the first one is evidence again.
    assert "SYNTH page a" in second["sources"] and "SYNTH page b" in second["sources"]


def test_a_full_list_of_attachments_is_searched(service_files) -> None:  # noqa: F811
    refs = tuple(_ref(f"p{i}", f"{i}.jpg") for i in range(20))
    script = Script([plan()], queries=[("from_student", "第三题的题干")])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        patches=_vision(),
        refs=refs,
        chunks=[{**CHUNKS[0], "chunk_id": "attachment:old:1:0", "source_identity": "from_student"}],
    )
    assert len(turn.searches) == 1
    assert "学生这次发来的" in _search_results(script)[0]["sources"]


_SENT = pytest.mark.parametrize("refs", [(), (("ok", "a.jpg"),)], ids=["nothing_sent", "a_photo"])


def _ask_for_their_own(service_files, refs, chunks, queries=("第三题的题干",), **kwargs):
    script = Script([plan()], queries=[("from_student", query) for query in queries])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        patches=_vision(),
        refs=tuple(_ref(*ref) for ref in refs),
        chunks=chunks,
        **kwargs,
    )
    assert turn.types[-1] == "done" and "error" not in turn.types
    assert {row["material_kind"] for row in turn.searches} == {"from_student"}
    return turn, _search_results(script)


@_SENT
def test_what_the_student_saved_earlier_is_found_without_a_sent_file(service_files, refs) -> None:  # noqa: F811
    own = {
        **CHUNKS[0],
        "chunk_id": "note-1",
        "source_identity": "own_material",
        "library_ref": "account:kb:notes",
    }
    turn, (result,) = _ask_for_their_own(service_files, refs, [own])
    assert len(turn.searches) == 1 and "学生自己的其他资料" in result["sources"]
    assert "account:kb" not in json.dumps(result, ensure_ascii=False)


@_SENT
def test_the_student_is_asked_for_a_passage_only_after_an_empty_search(service_files, refs) -> None:  # noqa: F811
    turn, results = _ask_for_their_own(
        service_files, refs, _search_response([], "weak", "no_sources"), ("一", "二")
    )
    # Other words may match, so asking again is searched again.
    assert len(turn.searches) == 2
    assert results == [{"sources": dialogue_turn.nothing_found((), files_sent=bool(refs))}] * 2
    told = results[0]["sources"]
    assert "no passage of their other material matched" in told and "Ask the student" in told
    assert told.endswith(
        "Request it again only in different words, or another language, that the text itself would use."
    )
    for word in ("librar", "saved", "attach a", "upload", "storage"):
        assert word not in told.lower()


@_SENT
@pytest.mark.parametrize(
    "notes, unfinished",
    [
        (["Student's own materials could not be searched.", "部分检索不可用:search_timeout"], True),
        (["Student's own materials not searched yet: 2 files."], False),
        (["Student's own materials not searched: 2 libraries over the limit of 5."], False),
    ],
)
def test_a_part_that_was_not_searched_is_not_called_a_miss(
    service_files, refs, notes, unfinished
) -> None:  # noqa: F811
    _, (result,) = _ask_for_their_own(
        service_files, refs, _search_response([], "weak", "no_sources", notes)
    )
    told = result["sources"]
    assert result["notes"] and "no passage of their other material matched" not in told
    assert (
        "in the part of their other material that was searched, and notes says what was not" in told
    )
    again, ask = told.find("once more"), told.lower().find("ask the student")
    assert (0 < again < ask) if unfinished else (again < 0 < ask)


@pytest.mark.parametrize(
    "note",
    [
        "Student files not read yet: 1.",
        "Student files unreadable: 1.",
        "Student files with pages that could not be read: 3 pages.",
    ],
)
def test_a_sent_file_that_was_not_read_is_no_gap_in_the_other_material(service_files, note) -> None:  # noqa: F811
    _, (result,) = _ask_for_their_own(
        service_files, (("ok", "a.jpg"),), _search_response([], "weak", "no_sources", [note])
    )
    assert "no passage of their other material matched" in result["sources"]
    # The file itself is still reported, beside the answer and in <attachments>.
    assert result["notes"] and "<attachments> marks what could not" in result["sources"]


def test_short_files_given_whole_are_no_gap_in_the_search(service_files) -> None:  # noqa: F811
    _, (result,) = _ask_for_their_own(
        service_files,
        (("ok", "a.jpg"),),
        _search_response(
            [],
            "weak",
            "no_sources",
            ["Student files: none in this conversation is long enough to be searched."],
        ),
    )
    assert "no passage of their other material matched" in result["sources"]


@pytest.mark.parametrize("notes, searched", [([], 2), (["部分检索不可用:search_failed"], 3)])
def test_their_own_material_is_used_up_only_after_a_whole_search(
    service_files, notes, searched
) -> None:  # noqa: F811
    own = {**CHUNKS[0], "chunk_id": "note-1", "source_identity": "own_material"}
    turn, results = _ask_for_their_own(
        service_files,
        (),
        lambda body: (
            [own]
            if body["query"] == "一"
            else _search_response([], "weak", "no_more_sources", notes)
        ),
        ("一", "二", "二"),
    )
    assert len(turn.searches) == searched
    assert turn.searches[1]["exclude_chunk_ids"] == ["note-1"]
    assert results[2]["sources"] == (
        dialogue_turn.NOTHING_NEW if notes else dialogue_turn.NO_MORE["from_student"]
    )


def test_a_reference_leaves_out_what_came_from_their_own_material(service_files) -> None:  # noqa: F811
    own = {**CHUNKS[0], "chunk_id": "note-1", "source_identity": "own_material"}
    script = Script([plan()], queries=[("from_student", "一"), "二"])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: [own] if body["query"] == "一" else CHUNKS,
    )
    assert turn.searches[1]["material_kind"] == "reference"
    assert turn.searches[1]["exclude_chunk_ids"] == ["note-1"]


def test_a_request_with_unusable_criteria_is_searched_within_the_contract(service_files) -> None:  # noqa: F811
    contract = json.loads(
        (
            pathlib.Path(__file__).resolve().parents[3] / "contracts/dt.retrieval_search.v5.json"
        ).read_text("utf-8")
    )
    schema = {"$defs": contract["$defs"], "$ref": "#/$defs/RetrievalSearchV5Request"}
    script = Script(
        [plan()],
        queries=[
            {"material": "from_student", "content": "重结晶 溶剂 用量"},
            {
                "material": "reference",
                "content": "recrystallization",
                "criteria": {"content_types": [], "discipline": {"main": "geology", "sub": None}},
            },
        ],
    )
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_long_file,
        refs=(_ref("f", "SYNTH-LONG.pdf", "file"),),
    )
    # Without a usable type the wire carries none: any type may come back.
    assert [(body.get("intent") or {}).get("required_types", []) for body in turn.searches] == [
        [],
        [],
    ]
    assert [body["material_kind"] for body in turn.searches] == ["from_student", "reference"]
    for body in turn.searches:
        jsonschema.Draft202012Validator(schema).validate(body)
    record = _record(turn)
    assert len(record["searches"]) == 2 and [
        note["outcome"] for note in record["plan"]["search_notes"]
    ] == ["repaired"]


def test_a_mark_glued_to_a_unit_reaches_the_student_as_a_citation(service_files) -> None:  # noqa: F811
    script = Script(
        [plan("数值 [1]；另一本 [2]")],
        queries=["一"],
        writer=["正常约为 8～16 mmol/L[1][2]，而 x[2] 是第二项。"],
    )
    turn = _turn(service_files, script, valves=_dialogue())
    assert "8～16 mmol/L:cite[1]" in turn.text and "x[2] 是第二项" in turn.text
    assert "mmol/L[" not in turn.text and ":::references[" in turn.text


def test_a_citation_of_the_students_file_names_the_file_and_its_page(service_files) -> None:  # noqa: F811
    own = {k: v for k, v in CHUNKS[0].items() if k != "library_ref"} | {
        "source_identity": "from_student",
        "title": "SYNTH-LONG.pdf",
    }
    script = Script(
        [plan("定义 [1]；学生文件 [3]")],
        queries=["一", ("from_student", "二")],
        writer=["二次函数是 $f(x)=ax^2+bx+c$ [1]，你的文件里也这样写 [3]。"],
    )
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_long_file,
        refs=(_ref("f", "SYNTH-LONG.pdf", "file"),),
        chunks=lambda body: (
            CHUNKS
            if body["material_kind"] == "reference"
            else _search_response(
                [
                    {
                        **own,
                        "chunk_id": "attachment:f:11:0",
                        "document_key": "attachment:f",
                        "page": 12,
                        "page_index": 11,
                    }
                ],
                "results",
                "retrieved",
            )
        ),
    )
    (event,) = [e for e in turn.events if e["type"] == "sources"]
    book, sent = event["data"]["sources"]
    assert book["kb_name"] == "kb-nt"
    # The app finds the file by its key and opens it at the page; a library name would point to a book.
    assert sent == {
        "n": 2,
        "type": "rag",
        "title": sent["title"],
        "document_key": "attachment:f",
        "page": 12,
        "chunk_id": "attachment:f:11:0",
        "chunk_ids": ["attachment:f:11:0"],
    }
    assert "（你发的文件）" in turn.text and "（知识库）" not in turn.text


def test_a_search_without_limits_returns_what_it_always_did(service_files) -> None:  # noqa: F811
    limited = _search_response([], "weak", "no_sources", ["Student files unreadable: 1."])
    script = Script([plan()], queries=["一", "二"])
    _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: limited if body["query"] == "一" else CHUNKS,
    )
    first, second = _search_results(script)
    assert "notes" in first
    # Nor does it repeat what an earlier search could not look at.
    assert list(second) == ["sources", "omitted"]


def test_contract_mismatch_in_a_planner_search_ends_the_turn(service_files) -> None:  # noqa: F811
    wrong = {
        "schema_version": "dt.retrieval_search.v99",
        "requested_top_k": 10,
        "returned_count": 0,
        "sources": [],
        "outcome": "results",
        "reason_code": "retrieved",
        "notes": [],
    }
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue(), chunks=lambda body: wrong)
    assert script.kinds() == [] and turn.text == ""
    (error,) = [e for e in turn.events if e["type"] == "error"]
    assert error["data"]["code"] == "unsupported_schema_version" and turn.types[-1] == "done"
    record = _record(turn)
    assert record["fatal"] == "unsupported_schema_version" and "failed" not in record


def test_bound_course_books_are_left_to_the_app_ranking(service_files) -> None:  # noqa: F811
    course = {
        "schema": "deeptutor.course.v1",
        "status": "bound",
        "course_id": "c-1",
        "canonical_name": "合成代数",
        "discipline": "math",
        "discipline_sub": "",
        "aliases": [],
        "books": [DOC],
    }
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue(), deeptutor={"course": course})
    (search,) = turn.searches
    # On the wire a preferred book is searched alone first, and a scope switches the web off.
    assert "prefer_document_keys" not in search and "scope" not in search
    assert script.kinds() == ["planner", "writer"]


GRADE = {
    "is_correct": False,
    "knowledge_point_id": "kp-1",
    "question_id": "q-1",
    "result": {
        "question_id": "q-1",
        "is_correct": False,
        "learner_answer": "B",
        "learner_body": "a 可以取 0",
        "correct_label": "D",
        "correct_body": "SYNTH 正确选项",
        "explanation": "a 为 0 时退化为一次函数。",
        "feedback": "漏看了二次项系数的条件。",
    },
}


@pytest.mark.parametrize(
    "grade", [GRADE, {**GRADE, "is_correct": True}, {"card-1": "correct"}, "broken"]
)
def test_a_graded_card_answer_is_an_ordinary_turn(service_files, grade) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue(), deeptutor={"mastery_card_grade": grade})
    assert "error" not in turn.types and turn.text
    assert script.kinds() == ["planner", "writer"] and "failed" not in _record(turn)
    bodies = json.dumps(script.calls, ensure_ascii=False)
    assert "SYNTH 正确选项" not in bodies and "漏看了二次项系数" not in bodies
    assert not [
        e
        for e in turn.events
        if e["type"] == "learning_event" and e["data"]["event_type"] == "hint_given"
    ]


def test_cited_material_that_did_not_fit_the_writer_is_counted(service_files) -> None:  # noqa: F811
    script = Script([plan("整段推导 [1]–[10]")])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        chunks=lambda body: [_passage(body["query"], n, 2000) for n in range(1, 11)],
    )
    record, writer = _record(turn), script.bodies("writer")[0]
    whole = sum(f"〔{QUERY}·{n}·止〕" in writer for n in range(1, 11))
    begun = sum(f"〔{QUERY}·{n}·起〕" in writer for n in range(1, 11))
    assert (
        record["cited_clipped"] == begun - whole == 1 and record["cited_omitted"] == 10 - begun > 0
    )


# ── long conversations ────────────────────────────────────────────────────

#: A summary as the app stores it: one compact JSON object (deeptutor/learning/explanation_memory.py).
SUMMARY = json.dumps(
    {
        "version": 1,
        "covered_archive_ids": ["hs-tutor-12", "hs-tutor-14", "hs-tutor-16"],
        "learner_state": [
            {
                "note": "学生把 $k$ 当成顶点的横坐标，纠正后改对了一次（见 hs-tutor-14）",
                "archive_ids": ["hs-tutor-14"],
            }
        ],
        "preferences": [
            {
                "note": "约定把顶点写成 $(h,k)$，开口系数写成 $\\alpha$，不用 $a$",
                "archive_ids": ["hs-tutor-12"],
            }
        ],
        "open_items": [
            {
                "note": "Learner question: 为什么配方时要减去 $\\alpha h^2$？",
                "archive_ids": ["hs-tutor-16"],
            }
        ],
        "teaching_history": [
            {"note": "用配方法推过顶点式", "archive_ids": ["hs-tutor-14", "hs-tutor-16"]}
        ],
        "source_anchors": [{"note": "《合成代数》第 41 页", "archive_ids": ["hs-tutor-14"]}],
    },
    ensure_ascii=False,
    separators=(",", ":"),
)
#: The row the app sends in place of a latest exchange that alone exceeds its history budget, verbatim.
POINTER = (
    "[Tutoring history retained in exact recall]\n"
    "The latest prior exchange exceeds the inline history budget. "
    "Use read_source with source_id=hs-tutor-18 for its original details. "
    "Do not infer missing answers, understanding, or preferences."
)
ARCHIVE_16 = [
    {"role": "user", "content": "配方我只做到 $\\alpha(x-h)^2$ 这一步"},
    {"role": "assistant", "content": "对:cite[1]。接着要把多出来的 $\\alpha h^2$ 减掉。"},
]


def _long_session(*rows: dict[str, str]) -> list[dict[str, str]]:
    recent = rows or (
        {"role": "user", "content": "那顶点怎么找？"},
        {"role": "assistant", "content": "先配方。你试试？"},
    )
    return [{"role": "system", "content": SUMMARY}, *recent, {"role": "user", "content": QUESTION}]


def test_notation_agreed_in_a_summarised_turn_reaches_planner_and_writer(service_files) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue(), messages=_long_session())
    body = json.loads(script.bodies("planner")[0])
    user = body["input"][0]["content"]
    user = user if isinstance(user, str) else "".join(part.get("text", "") for part in user)
    system = json.loads(script.bodies("writer")[0])[0]["content"]
    for prompt in (user, system):
        assert "开口系数写成 $\\alpha$" in prompt and "为什么配方时要减去" in prompt
    # Background, ahead of the conversation: never the student's words.
    assert (
        user.index("<session_summary>")
        < user.index("</session_summary>")
        < user.index("Conversation:")
    )
    assert user.rstrip().endswith("Student (latest): " + QUESTION)
    roles = [(m["role"], m["content"]) for m in json.loads(script.bodies("writer")[0])[1:]]
    assert roles == [
        ("user", "那顶点怎么找？"),
        ("assistant", "先配方。你试试？"),
        ("user", QUESTION),
    ]
    # Only the planner can open an exchange, so only it sees ids; passages are not the writer's to cite.
    assert "[hs-tutor-12]" in user and "《合成代数》" in user
    assert "hs-tutor" not in script.bodies("writer")[0] and "《合成代数》" not in system
    # The notation facts must not deny what the summary records.
    assert "already used in this conversation: none in the turns shown here" in system
    assert "read_earlier_turn" in [tool["name"] for tool in body["tools"]]
    record = _record(turn)["session_summary"]
    assert record["notes"] == 5 and record["dropped"] is False and record["missing_turn"] is False


def test_planner_reads_the_exchange_behind_a_summary_note(service_files) -> None:  # noqa: F811
    script = Script(
        [plan("学生停在 $\\alpha(x-h)^2$ [hs-tutor-16]；补上减去的一项 [1]")],
        reads=("hs-tutor-16", "hs-tutor-99"),
    )
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        messages=_long_session(),
        archives={"hs-tutor-16": ARCHIVE_16},
    )
    results = _search_results(script)
    read = next(row for row in results if row.get("archive_id") == "hs-tutor-16")
    unknown = next(row for row in results if "error" in row)
    assert read.pop("total_chars") == len(read["text"])
    assert read == {
        "archive_id": "hs-tutor-16",
        "offset": 0,
        "text": "Student: 配方我只做到 $\\alpha(x-h)^2$ 这一步\n\n"
        "Tutor: 对。接着要把多出来的 $\\alpha h^2$ 减掉。",
    }
    assert "Unknown archive_id" in unknown["error"]
    assert [row.get("error") for row in _record(turn)["earlier_turns_read"]] == [
        None,
        "archive_id_not_in_summary",
    ]
    # The id stays with the planner, also when its notes repeat it.
    writer = script.bodies("writer")[0]
    assert "hs-tutor" not in writer and "学生停在" in writer and "hs-tutor" not in turn.text


@pytest.mark.parametrize("summary", [True, False])
def test_the_apps_pointer_to_an_oversized_turn_is_not_the_students_message(
    service_files, summary
) -> None:  # noqa: F811
    messages = _long_session({"role": "user", "content": POINTER})[0 if summary else 1 :]
    # Long enough for the app to leave it out: its history budget is at most 20,000 tokens.
    long_reply = "".join(
        f"第 {i} 步推导" + "，把这一项展开再合并" * 4 + ":cite[1]。\n" for i in range(700)
    )
    script = Script([plan()], reads=("hs-tutor-18",))
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        messages=messages,
        archives={
            "hs-tutor-18": [
                {"role": "user", "content": "从头讲一遍"},
                {
                    "role": "assistant",
                    "content": long_reply + "最后留给你：$\\alpha h^2$ 该加还是该减？",
                },
            ]
        },
    )
    writer = json.loads(script.bodies("writer")[0])
    assert [m["content"] for m in writer[1:]] == [QUESTION]
    for blob in (*script.bodies("planner"), *script.bodies("writer")):
        assert "exact recall" not in blob and "read_source" not in blob
    assert "none in the turns shown here" in writer[0]["content"]
    # The planner is told that the previous turn is missing, and can open it.
    assert '<missing_turn archive_id=\\"hs-tutor-18\\">' in script.bodies("planner")[0]
    # The student's message continues from the end of that turn, so the end comes first.
    read = next(row for row in _search_results(script) if row.get("archive_id") == "hs-tutor-18")
    assert (
        read["text"].endswith("最后留给你：$\\alpha h^2$ 该加还是该减？")
        and ":cite" not in read["text"]
    )
    assert read["total_chars"] > 24_000 and read["offset"] == read["total_chars"] - len(
        read["text"]
    )
    assert _record(turn)["session_summary"]["missing_turn"] is True


def _earlier(
    turns_ago: int, reply_index: Optional[int], say: str, student: str = ""
) -> dict[str, Any]:
    points = turn_points.event_data(
        read_plan(teaching_plan(say, student=[assumption("s1", "学过配方", "猜的")])), ()
    )
    return {
        "turns_ago": turns_ago,
        "archive_id": f"hs-tutor-{turns_ago}",
        "reply_index": reply_index,
        "student": student,
        "points": points,
    }


THREE_TURNS = [
    {"role": "user", "content": "什么是二次函数？"},
    {"role": "assistant", "content": "REPLY TWO AGO"},
    {"role": "user", "content": "顶点怎么找？"},
    {"role": "assistant", "content": "REPLY ONE AGO"},
    {"role": "user", "content": QUESTION},
]


def test_the_planner_reads_earlier_turns_by_their_points_and_the_writer_by_their_replies(
    service_files,
) -> None:  # noqa: F811
    script = Script([plan()], reads=("hs-tutor-3",))
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        messages=THREE_TURNS,
        earlier=(
            _earlier(3, None, "POINT THREE AGO", "抛物线是什么？"),
            _earlier(2, 1, "POINT TWO AGO"),
            _earlier(1, 3, "POINT ONE AGO"),
        ),
        archives={"hs-tutor-3": ARCHIVE_16},
    )
    told = script.bodies("planner")[0]
    order = [
        told.index(text)
        for text in (
            "抛物线是什么？",
            "POINT THREE AGO",
            "什么是二次函数？",
            "POINT TWO AGO",
            "顶点怎么找？",
            "POINT ONE AGO",
            "REPLY ONE AGO",
        )
    ]
    assert order == sorted(order) and "REPLY TWO AGO" not in told
    # Without a summary too, the words of a turn that shows only its points can be opened.
    read = next(row for row in _search_results(script) if row.get("archive_id") == "hs-tutor-3")
    assert read["text"].startswith("Student: 配方我只做到")
    writer = script.bodies("writer")[0]
    assert "REPLY TWO AGO" in writer and "REPLY ONE AGO" in writer
    assert (
        "AGO" not in writer.replace("REPLY TWO AGO", "").replace("REPLY ONE AGO", "")
        and "学过配方" not in writer
    )
    assert "none in the turns shown here" in writer
    shown = _record(turn)["earlier_points"]
    assert (shown["listed"], shown["shown"]) == (3, 3)
    assert "POINT" not in json.dumps(turn.logs, ensure_ascii=False)


def test_a_turn_reports_the_points_it_was_written_from(service_files) -> None:  # noqa: F811
    turn = _turn(
        service_files,
        Script([plan("一般形式 [1]", student=[assumption("s1", "学过配方", "猜的")])]),
        valves=_dialogue(),
    )
    (points,) = [event["data"] for event in turn.events if event["type"] == "turn_points"]
    assert points["schema"] == "tm.turn_points.v2" and points["student"][0]["gist"] == "学过配方"
    assert [row["n"] for row in points["materials"]] == [1] and points["question"]["id"] == "q1"
    assert "学过配方" not in turn.text


def test_ids_next_to_chinese_text_do_not_reach_the_writer(service_files) -> None:  # noqa: F811
    messages = _long_session()
    summary = json.loads(messages[0]["content"])
    summary["learner_state"][0]["note"] = "学生在hs-tutor-14中把符号搞反"
    messages[0]["content"] = json.dumps(summary, ensure_ascii=False)
    script = Script([plan("学生在hs-tutor-16里停在第二步；补上减去的一项 [1, hs-tutor-16]")])
    _turn(service_files, script, valves=_dialogue(), messages=messages)
    writer = script.bodies("writer")[0]
    assert "hs-tutor" not in writer
    assert "补上减去的一项 [1]" in writer and "学生在之前那一轮中把符号搞反" in writer


def test_an_unreadable_summary_is_logged_without_its_text(service_files) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        messages=[
            {"role": "system", "content": "SYNTH prose summary"},
            {"role": "user", "content": QUESTION},
        ],
    )
    (row,) = [row for row in turn.logs if row["code"] == "session_summary_unreadable"]
    assert row["chars"] == 19 and "SYNTH prose" not in json.dumps(turn.logs, ensure_ascii=False)
    system = json.loads(script.bodies("writer")[0])[0]["content"]
    assert "this is the first turn" not in system and "none in the turns shown here" in system


def test_a_short_conversation_gets_no_summary_block_or_tool(service_files) -> None:  # noqa: F811
    script = Script([plan()])
    turn = _turn(service_files, script, valves=_dialogue(), messages=_history(1))
    body = json.loads(script.bodies("planner")[0])
    assert "read_earlier_turn" not in [tool["name"] for tool in body["tools"]]
    assert "<session_summary>\\n" not in script.bodies("writer")[0]
    assert "session_summary" not in _record(turn)


# ── Attachments ──────────────────────────────────────────────────────────────


PIXELS = "UElYRUxT"


def _photo_answer(body: dict[str, Any]) -> dict[str, Any]:
    ident = body["material"]["document_id"]
    if ident == "gone":
        return source_text_example("dependency_unavailable")
    answer = source_text_example("ok_photo")
    answer["material"].update(document_id=ident, title="SYNTH-NAME.jpg")
    answer["pages"][0]["image"]["data_base64"] = PIXELS
    return answer


def _ref(ident: str, name: str, kind: str = "image", turns_ago: int = 0) -> dict[str, Any]:
    return {
        "attachment_id": ident,
        "kind": kind,
        "filename": name,
        "mime_type": "",
        "turns_ago": turns_ago,
    }


def _vision(on: bool = True) -> tuple:
    return (patch.object(dialogue_turn, "model_has_vision", lambda *_: on),)


def _contents(turn: SimpleNamespace) -> list[str]:
    return [e["data"]["content"] for e in turn.events if e["type"] == "content"]


def test_planner_and_writer_know_two_files_by_their_names(service_files) -> None:  # noqa: F811
    """The writer copied the internal number of a file from the plan: "[附件 F2]" (v0.2.3, staging)."""
    script = Script([plan()], search=False)
    _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        patches=_vision(),
        refs=(_ref("p", "SYNTH-scope.pptx", "file"), _ref("w", "SYNTH-lockin.docx", "file")),
    )
    (writer,) = script.bodies("writer")
    planner = script.bodies("planner")[0]
    for body in (planner, writer):
        assert "SYNTH-scope.pptx" in body and "SYNTH-lockin.docx" in body
        assert not re.search(r"\bF[12]\b", body[body.rindex("<attachments>") :])


@pytest.mark.parametrize("words", [QUESTION, ""])
def test_planner_and_writer_see_the_photo_and_the_log_does_not(
    service_files, words, caplog
) -> None:  # noqa: F811
    caplog.set_level("INFO")
    script = Script([plan()], search=False)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        messages=[{"role": "user", "content": words}],
        patches=_vision(),
        refs=(_ref("ok", "SYNTH-NAME.jpg"), _ref("gone", "SYNTH-LOST.pdf", "file")),
    )
    (planned,), (written,) = script.bodies("planner"), script.bodies("writer")
    for body in (planned, written):
        assert body.count(PIXELS) == 1 and "picture 1 (sent with the latest message)" in body
        assert "SYNTH-LOST.pdf" in body and (NO_WORDS in body) == (not words)
    assert '"turn_picture"' in planned
    # The note is the last text of the turn, after the reply and before the events that close it.
    assert (
        _contents(turn)[-1] == "\n\n《SYNTH-LOST.pdf》这次没能取到，讲解没有参考它，可以再问一次。"
    )
    assert turn.text.count("SYNTH-LOST") == 1 and "SYNTH-NAME" not in turn.text
    assert turn.types[-1] == "done" and "error" not in turn.types
    logged = json.dumps(turn.logs, ensure_ascii=False) + caplog.text
    assert PIXELS not in logged and "SYNTH-" not in logged
    assert "images=1 files=1 sent_now=2" in caplog.text
    assert _record(turn)["attachments"]["states"] == {"image:read": 1, "file:unavailable": 1}


def test_pictures_are_numbered_as_the_student_sent_them(service_files) -> None:  # noqa: F811
    script = Script([plan()], search=False)

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        out = _photo_answer(body)
        out["pages"][0]["image"]["data_base64"] = {
            "z": "WlpaWg==",
            "a": "QUFBQQ==",
            "m": "TU1NTQ==",
        }[body["material"]["document_id"]]
        return out

    _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=answer,
        patches=_vision(),
        refs=(_ref("z", "z.jpg"), _ref("a", "a.jpg"), _ref("m", "m.jpg", turns_ago=1)),
    )
    body = script.bodies("planner")[0]
    order = [
        body.index(mark)
        for mark in (
            "picture 1 (sent with",
            "WlpaWg==",
            "picture 2 (sent with",
            "QUFBQQ==",
            "picture 3 (sent 1",
            "TU1NTQ==",
        )
    ]
    assert order == sorted(order)


@pytest.mark.parametrize("summary", [False, True])
def test_a_follow_up_fetches_the_picture_of_an_earlier_turn(service_files, summary) -> None:  # noqa: F811
    script = Script([plan()], search=False)
    messages = ([] if summary else [{"role": "user", "content": ""}]) + [
        {"role": "assistant", "content": "这题先看判别式。"},
        {"role": "user", "content": "刚才那张图的第二问呢"},
    ]
    if summary:  # the turn that brought the picture is only in the notes by now
        messages = [{"role": "system", "content": "SYNTH prose summary"}, *messages]
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        patches=_vision(),
        messages=messages,
        refs=(_ref("ok", "a.jpg", turns_ago=1), _ref("gone", "b.jpg", turns_ago=2)),
    )
    for body in script.bodies("planner") + script.bodies("writer"):
        assert PIXELS in body and "picture 1 (sent 1 student turn" in body
        # The earlier picture-only message still stands before the tutor's reply to it.
        assert (NO_WORDS in body) is not summary
    # Earlier attachments were explained when they were sent.
    assert "没能取到" not in turn.text


def test_a_planner_without_vision_gets_no_picture_and_neither_does_the_writer(
    service_files,
) -> None:  # noqa: F811
    script = Script([plan()], search=False)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        refs=(_ref("ok", "a.jpg"),),
        patches=_vision(False),
    )
    assert PIXELS not in script.bodies("planner")[0] + script.bodies("writer")[0]
    assert "turn_picture" not in script.bodies("planner")[0].split('"tools"')[1]
    assert _contents(turn)[-1] == "\n\n这次没能看《a.jpg》，讲解没有参考它。"
    assert _record(turn)["attachments"]["hidden"] == "planner_no_vision"


@pytest.mark.parametrize("words", ["帮我把这份讲义转成 Word", ""])
def test_a_handoff_says_nothing_about_unread_attachments(service_files, words) -> None:  # noqa: F811
    script = Script([handed_over()], search=False)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        handoff_allowed=True,
        messages=[{"role": "user", "content": words}],
        refs=(_ref("gone", "a.jpg"),),
    )
    assert _handed_over(turn) == (words or "See the student's latest message.")
    assert "a.jpg" not in json.dumps(turn.events, ensure_ascii=False)


def test_a_failed_turn_says_only_that_it_failed(service_files) -> None:  # noqa: F811
    script = Script([None, None, None, None], search=False)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        refs=(_ref("gone", "a.jpg"),),
    )
    (error,) = [e["data"] for e in turn.events if e["type"] == "error"]
    assert error["code"] == "planning_failed" and not turn.text
    assert "a.jpg" not in json.dumps(turn.events, ensure_ascii=False)


def test_an_empty_message_with_only_earlier_pictures_is_still_empty(service_files) -> None:  # noqa: F811
    turn = _turn(
        service_files,
        Script([plan()], search=False),
        valves=_dialogue(),
        attachments=_photo_answer,
        messages=[
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "a"},
            {"role": "user", "content": ""},
        ],
        refs=(_ref("ok", "a.jpg", turns_ago=1),),
    )
    assert [e["data"]["code"] for e in turn.events if e["type"] == "error"] == ["empty_message"]


def _scan(pages: list[Any], notes: tuple[str, ...], omitted: int = 0) -> Any:
    """An answer for a file: ``(text, has a picture)`` per page."""

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        out = source_text_example("ok_photo")
        shown = out["pages"][0]["image"]
        out["material"].update(document_id=body["material"]["document_id"], page_count=len(pages))
        out["pages"] = [
            {"page_index": i, "page": str(i + 1), "text": text, **({"image": shown} if pic else {})}
            for i, (text, pic) in enumerate(pages)
        ]
        return {**out, "notes": list(notes), "images_omitted": omitted}

    return answer


_UNREAD = "These pages could not be read, so their text is missing or incomplete: "


@pytest.mark.parametrize(
    "name, pages, notes, omitted, told",
    [
        (
            "a.docx",
            [(None, 0)] * 2,
            (_UNREAD + "1, 2.", "Page images are available for PDF attachments only."),
            0,
            ["《a.docx》没能识别出内容，请换成 PDF，或把要问的部分截图发来。"],
        ),
        (
            "a.pdf",
            [(None, 0)] * 2,
            (_UNREAD + "1, 2.", "Page images are unavailable; complete text is returned."),
            0,
            ["《a.pdf》没能识别出内容，请换成 PDF，或把要问的部分截图发来。"],
        ),
        (
            "a.pdf",
            [("甲", 0), *[(None, 1)] * 4, (None, 0)],
            (_UNREAD + "2, 3, 4, 5, 6.",),
            1,
            [
                "《a.pdf》的第 6 页只能当图片看，一次最多看 4 张，这次没有看到。可以把要问的那几页截图发来。"
            ],
        ),
    ],
)
def test_what_was_not_read_of_a_file_is_told_as_it_is(  # noqa: F811
    service_files, name, pages, notes, omitted, told
) -> None:
    script = Script([plan()], search=False)
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_scan(pages, notes, omitted),
        patches=_vision(),
        refs=(_ref("f", name, "file"),),
    )
    assert _contents(turn)[-1] == "\n\n" + "\n\n".join(told)
    for body in script.bodies("planner") + script.bodies("writer"):
        assert "It is not empty, and what is on it is not known" in body


_EARLIER_NOTES = (
    "《a.jpg》这次没能取到，讲解没有参考它，可以再问一次。",
    "“a.jpg” was not looked at this time, so this reply does not draw on it.",
)


@pytest.mark.parametrize("note", _EARLIER_NOTES)
def test_the_note_of_an_earlier_turn_is_not_the_tutors_word(service_files, note) -> None:  # noqa: F811
    script = Script([plan()], search=False)
    seen: list[str] = []
    reply = script.model_reply

    def recording(messages: Any) -> Any:
        seen.append(json.dumps(messages, ensure_ascii=False))
        return reply(messages)

    script.model_reply = recording
    turn = _turn(
        service_files,
        script,
        valves=_dialogue(),
        attachments=_photo_answer,
        patches=_vision(),
        refs=(_ref("ok", "a.jpg", turns_ago=1),),
        messages=[
            {"role": "user", "content": "看这张图"},
            {"role": "assistant", "content": f"先看判别式ANS。\n\n{note}"},
            {"role": "user", "content": QUESTION},
        ],
    )
    everything = "".join(
        seen + [json.dumps(call, ensure_ascii=False, default=str) for call in script.calls]
    )
    assert "error" not in turn.types and "先看判别式ANS。" in everything
    assert "a.jpg" not in everything


@pytest.mark.parametrize(
    "tail, closer",
    [
        ("判别式是 $$b^2-4ac", "$$"),
        ("判别式是\n\n\\[b^2-4ac", ""),
        ("代码：\n\n```python\nx = 1", "\n```"),
    ],
)
def test_a_note_never_lands_in_an_open_formula_or_code_block(service_files, tail, closer) -> None:  # noqa: F811
    turn = _turn(
        service_files,
        Script([plan()], search=False, writer=[tail]),
        valves=_dialogue(),
        attachments=_photo_answer,
        refs=(_ref("gone", "a.jpg"),),
    )
    last = _contents(turn)[-1]
    if closer:
        assert last.startswith(closer + "\n\n《a.jpg》")
    assert closing_delimiters(turn.text[: turn.text.rindex("《a.jpg》")]) == ""


def test_a_file_still_being_recognized_is_mentioned_again(service_files) -> None:  # noqa: F811
    turn = _turn(
        service_files,
        Script([plan()], search=False),
        valves=_dialogue(),
        patches=_vision(),
        attachments=lambda body: (
            source_text_example("parsing")
            if body["material"]["document_id"] == "p"
            else _photo_answer(body)
        ),
        messages=[
            {"role": "user", "content": "讲讲"},
            {"role": "assistant", "content": "好"},
            {"role": "user", "content": "现在能看了吗"},
        ],
        refs=(_ref("p", "a.pdf", "file", 1), _ref("ok", "b.jpg", turns_ago=1)),
    )
    assert (
        _contents(turn)[-1] == "\n\n《a.pdf》还在识别，这次的讲解没有参考它，过一会儿再问就能用上。"
    )


def test_without_attachments_nothing_is_fetched_or_added(service_files) -> None:  # noqa: F811
    asked: list[Any] = []
    script = Script([plan()], search=False)
    turn = _turn(
        service_files, script, valves=_dialogue(), attachments=lambda body: asked.append(body)
    )
    assert not asked and "attachments" not in _record(turn)
    body = json.loads(script.bodies("planner")[0])
    assert all(isinstance(item["content"], str) for item in body["input"] if "content" in item)
    assert "turn_picture" not in {tool["name"] for tool in body["tools"]}
    messages = json.loads(script.bodies("writer")[0])
    assert all(isinstance(message["content"], str) for message in messages)
