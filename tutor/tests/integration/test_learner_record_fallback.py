"""Optional learner summaries fail soft only at the real HTTP receiving boundary."""

from copy import deepcopy
import json
import logging

from contracts_helpers import CONTRACTS, errors
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
import snapshot_v4 as V4
from test_dialogue_turn import Script, _dialogue, _turn, plan
from test_tm_bridge import (  # noqa: F401
    TOKEN,
    FakeRetrieval,
    _bridge_factory,
    _configure_service_valves,
    _events,
    _LoopbackRetrieval,
    _success_payload,
    _turn_body,
    create_app,
    model_backend,
    service_files,
)

from service.tm_service.schemas import LearnerRecordSummary, TurnRequest

PRIVATE = "Synthetic-private-learner-record-不可外传"
BODY = "这是编的二次函数讲解：平方项的系数不能为零。"
TURN_SCHEMA = CONTRACTS / "tm.turn_request.v10.json"
RECORD_SCHEMA = CONTRACTS / "deeptutor.learner_record.v1.json"
DETAIL_PRIVATE = "Synthetic-private-opened-detail"


class OpenRecordScript(Script):
    opened = False

    def planning_events(self, body):
        named = body.get("tool_choice")
        forced = isinstance(named, dict) and named.get("name") == "search_material"
        offered = any(t.get("name") == "read_learner_record" for t in body.get("tools", []))
        if offered and not forced and not self.opened:
            self.opened = True
            self.calls.append(("record", json.dumps(body, ensure_ascii=False)))
            item = {
                "type": "function_call", "id": "fc_record", "call_id": "call_record",
                "name": "read_learner_record", "arguments": '{"ref":"t1"}',
            }
            return [
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed",
                 "response": {"status": "completed", "output": [item]}},
            ]
        return super().planning_events(body)


def record_detail():
    detail = json.loads(
        (CONTRACTS / "examples/dt.learner_record_detail.v1/response.trait.json").read_text()
    )
    detail["detail"]["situation"] = DETAIL_PRIVATE
    return detail


@pytest.mark.parametrize("with_summary", [True, False], ids=["valid-summary", "no-summary"])
def test_real_courseless_turn_opens_only_an_offered_record(
    service_files, monkeypatch, caplog, with_summary
):
    caplog.set_level(logging.INFO)
    body = _turn_body(knowledge_bases=[])
    body["metadata"] = {
        "tm_params": {},
        "deeptutor": {"learner_record": summary()} if with_summary else {},
    }
    script = OpenRecordScript([plan()], writer=[BODY])
    _configure_service_valves(service_files, **_dialogue())
    monkeypatch.setattr("local_teaching_backend._model_reply", script.model_reply)
    monkeypatch.setattr("dialogue_tool_protocol.planning_events", script.planning_events)
    before = len(service_files.backend.model_requests())
    with _LoopbackRetrieval(_success_payload(1), responder=lambda path, _body: (
        record_detail() if path == "/internal/tm/learning/record" else _success_payload(1)
    )) as endpoint:
        with TestClient(create_app(
            service_files.config, retrieval=FakeRetrieval(), bridge=_bridge_factory(endpoint.url)
        )) as client:
            response = client.post(
                "/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
            )
    assert response.status_code == 200
    events = _events(response.text)
    assert "".join(e["data"]["content"] for e in events if e["type"] == "content") == BODY
    assert events[-1]["type"] == "done"
    assert not any(e["type"] == "error" for e in events)
    planner = "".join(script.bodies("planner"))
    assert "<course_points>" not in planner
    assert (PRIVATE in planner) == with_summary
    assert (DETAIL_PRIVATE in planner) == with_summary
    assert script.opened == with_summary
    record_requests = [r for r in endpoint.requests if r["path"] == "/internal/tm/learning/record"]
    assert len(record_requests) == int(with_summary)
    offered = [
        tool["name"]
        for request in service_files.backend.model_requests()[before:]
        for tool in request["body"].get("tools", [])
    ]
    assert ("read_learner_record" in offered) == with_summary
    if with_summary:
        assert record_requests[0]["body"]["ref"] == "t1"
    log = (service_files.config.runtime_dir / "logs/tm.log").read_text()
    for private in (PRIVATE, DETAIL_PRIVATE):
        assert private not in "".join(script.bodies("writer"))
        assert private not in response.text
        assert private not in caplog.text
        assert private not in log


@pytest.mark.parametrize("echo", ["summary", "opened-detail"])
def test_real_model_http_error_echoing_private_records_never_reaches_logs(
    service_files, monkeypatch, caplog, echo
):
    caplog.set_level(logging.INFO)
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": summary()}
    script = OpenRecordScript([plan()], writer=[BODY])
    echoed = []

    def model_response(request):
        blob = json.dumps(request, ensure_ascii=False)
        private = PRIVATE if echo == "summary" else DETAIL_PRIVATE
        if request.get("tools") and private in blob:
            echoed.append(private)
            return 400, {"error": {"message": private}}
        return None

    monkeypatch.setattr(service_files.backend, "model_response", model_response)
    monkeypatch.setattr("local_teaching_backend._model_reply", script.model_reply)
    monkeypatch.setattr("dialogue_tool_protocol.planning_events", script.planning_events)
    _configure_service_valves(service_files, **_dialogue())
    with _LoopbackRetrieval(_success_payload(1), responder=lambda path, _body: (
        record_detail() if path == "/internal/tm/learning/record" else _success_payload(1)
    )) as endpoint:
        with TestClient(create_app(
            service_files.config, retrieval=FakeRetrieval(), bridge=_bridge_factory(endpoint.url)
        )) as client:
            response = client.post(
                "/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
            )
    assert response.status_code == 200
    events = _events(response.text)
    assert events[-1]["type"] == "done"
    assert any(e["type"] == "error" for e in events)
    assert echoed == [PRIVATE if echo == "summary" else DETAIL_PRIVATE]
    assert script.opened == (echo == "opened-detail")
    log = (service_files.config.runtime_dir / "logs/tm.log").read_text()
    assert not script.bodies("writer")
    for private in (PRIVATE, DETAIL_PRIVATE):
        assert private not in response.text
        assert private not in caplog.text
        assert private not in log
    assert '"detail": "HTTP 400"' in log


@pytest.mark.parametrize("reason", ["PRIVATE_LEARNER_SUMMARY", PRIVATE])
def test_real_json_responses_incomplete_reason_cannot_echo_summary_into_logs(
    service_files, monkeypatch, caplog, reason
):
    caplog.set_level(logging.INFO)
    record = summary()
    record["traits"][0]["situation"] = reason
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": record}
    model_id = "synthetic-json-record-planner"
    registry_path = service_files.config.model_registry_path
    registry = json.loads(registry_path.read_text())
    registry["models"].append({
        **registry["models"][0], "id": model_id, "model": model_id,
        "tools": False, "protocol": "responses",
    })
    registry_path.write_text(json.dumps(registry))
    _configure_service_valves(service_files, **_dialogue(planner_model=model_id))
    echoed = []

    def model_response(request):
        if request.get("model") != model_id:
            return None
        assert not request.get("tools")
        assert request["stream"] is False
        assert reason in json.dumps(request, ensure_ascii=False)
        echoed.append(reason)
        return 200, {
            "status": "incomplete", "incomplete_details": {"reason": reason}, "output": [],
        }

    monkeypatch.setattr(service_files.backend, "model_response", model_response)
    with TestClient(create_app(service_files.config, retrieval=FakeRetrieval())) as client:
        response = client.post(
            "/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
        )
    assert response.status_code == 200
    events = _events(response.text)
    assert events[-1]["type"] == "done"
    assert any(e["type"] == "error" for e in events)
    assert echoed == [reason]
    log = (service_files.config.runtime_dir / "logs/tm.log").read_text()
    assert reason not in caplog.text
    assert reason not in log
    assert reason not in response.text
    assert "response.incomplete (unknown)" in caplog.text
    assert '"detail": "model_error"' in log


def summary():
    return {
        "schema": "deeptutor.learner_record.v1",
        "mastery": [],
        "self_reports": [],
        "traits": [
            {"ref": "t1", "situation": PRIVATE, "how_to_use": PRIVATE, "confidence": "weak"}
        ],
        "conversations": [],
        "truncated": False,
    }


def invalid_summaries():
    valid = summary()
    return [
        pytest.param(PRIVATE, id="not-object"),
        pytest.param([], id="array"),
        pytest.param({**valid, "schema": PRIVATE}, id="wrong-version"),
        pytest.param({k: v for k, v in valid.items() if k != "traits"}, id="missing-field"),
        pytest.param({**valid, PRIVATE: PRIVATE}, id="unknown-field"),
        pytest.param(
            {**valid, "traits": [{**valid["traits"][0], "confidence": PRIVATE}]},
            id="invalid-trait",
        ),
        pytest.param({**valid, "traits": valid["traits"] * 2}, id="duplicate-refs"),
        pytest.param(
            {
                **valid,
                "conversations": [
                    {
                        "ref": "c1",
                        "date": "2026-12-20",
                        "course_name": None,
                        "title": PRIVATE,
                        "turn_count": 0,
                    }
                ],
            },
            id="empty-conversation",
        ),
    ]


@pytest.mark.parametrize("record", invalid_summaries())
def test_invalid_summary_is_discarded_but_real_turn_delivers_body(service_files, caplog, record):
    caplog.set_level(logging.INFO)
    original = deepcopy(record)
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": record}
    # Producers and direct contract consumers remain strict.
    with pytest.raises(ValidationError):
        LearnerRecordSummary.model_validate(record)
    with pytest.raises(ValidationError):
        TurnRequest.model_validate(body)

    script = Script([plan()], writer=[BODY])
    result = _turn(
        service_files,
        script,
        valves=_dialogue(),
        deeptutor={"learner_record": record},
    )
    assert result.text == BODY
    assert "error" not in result.types
    assert result.types[-1] == "done"
    assert script.bodies("planner") and script.bodies("writer")
    assert PRIVATE not in json.dumps(script.calls, ensure_ascii=False)
    assert PRIVATE not in json.dumps(result.logs, ensure_ascii=False)
    assert PRIVATE not in json.dumps(result.events, ensure_ascii=False)
    assert PRIVATE not in caplog.text
    assert record == original


def test_exported_contracts_still_reject_invalid_summary():
    record = {**summary(), PRIVATE: PRIVATE}
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": record}
    assert errors(RECORD_SCHEMA, "record", record)
    assert errors(TURN_SCHEMA, "request", body)


@pytest.mark.parametrize("record", [None, summary()], ids=["absent", "valid"])
def test_optional_or_valid_summary_keeps_the_normal_turn(service_files, caplog, record):
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": record}
    assert errors(TURN_SCHEMA, "request", body) == []
    TurnRequest.model_validate(body)
    script = Script([plan()], writer=[BODY])
    result = _turn(
        service_files,
        script,
        valves=_dialogue(),
        deeptutor={"learner_record": record},
    )
    assert result.text == BODY
    assert "error" not in result.types
    assert PRIVATE not in "".join(script.bodies("writer"))
    assert PRIVATE not in json.dumps(result.logs, ensure_ascii=False)
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize(
    ("change", "location"),
    [
        ({"schema_version": "tm.turn_request.v9"}, ["body", "schema_version"]),
        (
            {"style_card": {"description": PRIVATE * 30, "example": ""}},
            ["body", "style_card", "description"],
        ),
        ({"messages": []}, ["body", "messages"]),
        ({"handoff_allowed": "yes"}, ["body", "handoff_allowed"]),
        ({"metadata": {"unexpected": PRIVATE}}, ["body", "metadata", "unexpected"]),
        (
            {"metadata": {"deeptutor": {"workspace_id": 42}}},
            ["body", "metadata", "deeptutor", "workspace_id"],
        ),
        (
            {
                "attachments": [
                    {
                        "attachment_id": "same",
                        "kind": "file",
                        "filename": "",
                        "mime_type": "",
                        "turns_ago": 0,
                    },
                ]
                * 2
            },
            ["body"],
        ),
        (
            {
                "earlier_turns": [
                    {
                        "turns_ago": 1,
                        "archive_id": "hs-tutor-synthetic",
                        "reply_index": 0,
                        "student": "",
                        "points": {},
                    }
                ]
            },
            ["body"],
        ),
    ],
    ids=[
        "version",
        "style",
        "messages",
        "handoff",
        "metadata",
        "workspace",
        "attachment-invariant",
        "earlier-turn-invariant",
    ],
)
def test_invalid_summary_does_not_relax_other_request_validation(
    service_files, caplog, change, location
):
    body = _turn_body()
    body.update(deepcopy(change))
    body["metadata"].setdefault("deeptutor", {})["learner_record"] = {
        **summary(),
        PRIVATE: PRIVATE,
    }
    before = len(service_files.backend.requests)
    with TestClient(create_app(service_files.config, retrieval=FakeRetrieval())) as client:
        response = client.post("/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 422
    assert location in [item["loc"] for item in response.json()["detail"]]
    assert PRIVATE not in response.text
    assert PRIVATE not in caplog.text
    assert len(service_files.backend.requests) == before


@pytest.mark.parametrize("damage", ["missing-mastery", "old-version"])
def test_bad_summary_and_bad_snapshot_still_abort_before_models(service_files, caplog, damage):
    snapshot = V4.snapshot(V4.current("synthetic-current", "Synthetic point"))
    if damage == "missing-mastery":
        del snapshot["current"]["mastery"]
    else:
        snapshot["schema"] = "deeptutor.mastery_snapshot.v3"
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": PRIVATE, "mastery_snapshot": snapshot}
    log_path = service_files.config.runtime_dir / "logs" / "tm.log"
    assert not log_path.exists()
    before = len(service_files.backend.requests)
    # Snapshot rejection precedes Pipe/Journal construction, unlike a normal dialogue turn.
    with TestClient(create_app(service_files.config, retrieval=FakeRetrieval())) as client:
        response = client.post("/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    events = _events(response.text)
    assert [event["type"] for event in events] == ["error", "done"]
    assert events[0]["data"]["code"] == "invalid_snapshot"
    assert len(service_files.backend.requests) == before
    assert not log_path.exists()
    assert "discarding invalid learner record summary" in caplog.text
    assert PRIVATE not in response.text
    assert PRIVATE not in caplog.text


def test_authentication_still_precedes_summary_validation(service_files, caplog):
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"learner_record": PRIVATE}
    with TestClient(create_app(service_files.config, retrieval=FakeRetrieval())) as client:
        response = client.post("/v1/turns", json=body)
    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize(
    "body",
    [[], {**_turn_body(), "metadata": []}, {**_turn_body(), "metadata": {"deeptutor": []}}],
    ids=["request-array", "metadata-array", "deeptutor-array"],
)
def test_malformed_enclosing_fields_are_not_repaired(service_files, caplog, body):
    with TestClient(create_app(service_files.config, retrieval=FakeRetrieval())) as client:
        response = client.post("/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 422
    assert "discarding invalid learner record summary" not in caplog.text
