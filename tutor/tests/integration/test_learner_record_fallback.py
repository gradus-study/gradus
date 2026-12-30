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
    _events,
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
