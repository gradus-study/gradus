"""Closed schema and model boundaries for the learner-record contracts."""

from __future__ import annotations

from copy import deepcopy

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.learner_record_contract import LearnerRecordV1
from deeptutor.adapters.tm_service.learner_record_detail_contract import (
    LearnerRecordDetailRequest,
    LearnerRecordDetailResponse,
)
from deeptutor.adapters.tm_service.learning_draft_contract import MasteryFact, MasterySnapshotV4
from tests.contracts.helpers import CONTRACTS, errors
from tests.contracts.learner_record_examples import build_learner_record_examples
from tests.contracts.learning_draft_examples import build_learning_draft_examples

EXAMPLES = build_learner_record_examples()


def test_all_new_contract_examples_match_the_schema_and_models() -> None:
    for relative, payload in EXAMPLES.items():
        schema_name, file_name = relative.split("/")
        role = file_name.split(".")[0]
        assert errors(CONTRACTS / f"{schema_name}.json", role, payload) == [], relative
        if role == "record":
            LearnerRecordV1.model_validate(payload)
        elif role == "request":
            LearnerRecordDetailRequest.model_validate(payload)
        else:
            LearnerRecordDetailResponse.model_validate(payload)


def test_learner_record_is_closed_and_labels_reference_and_self_report() -> None:
    record = deepcopy(EXAMPLES["deeptutor.learner_record.v1/record.course.json"])
    record["unexpected"] = "not allowed"
    with pytest.raises(ValidationError):
        LearnerRecordV1.model_validate(record)
    record = deepcopy(EXAMPLES["deeptutor.learner_record.v1/record.course.json"])
    record["self_reports"][0]["is_evidence"] = True
    assert errors(CONTRACTS / "deeptutor.learner_record.v1.json", "record", record)


def test_related_mastery_has_at_most_three_single_reference_only_conditions() -> None:
    record = deepcopy(EXAMPLES["deeptutor.learner_record.v1/record.course.json"])
    row = deepcopy(record["mastery"][-1])
    record["mastery"].extend(
        [
            {**row, "ref": f"m{index}", "knowledge_point_name": f"Point {index}"}
            for index in range(5, 8)
        ]
    )
    assert errors(CONTRACTS / "deeptutor.learner_record.v1.json", "record", record)
    with pytest.raises(ValidationError):
        LearnerRecordV1.model_validate(record)


def test_learner_record_keeps_all_learning_traits_without_an_array_cap() -> None:
    record = deepcopy(EXAMPLES["deeptutor.learner_record.v1/record.empty.json"])
    record["traits"] = [
        {
            "ref": f"t{index}",
            "situation": f"合成情形 {index}",
            "how_to_use": "先说明对象，再逐步推导。",
            "confidence": "weak",
        }
        for index in range(1, 42)
    ]
    LearnerRecordV1.model_validate(record)
    assert not errors(CONTRACTS / "deeptutor.learner_record.v1.json", "record", record)


@pytest.mark.parametrize("status", ["unassessed", "not_mastered", "partial", "mastered"])
def test_mastery_status_has_only_the_four_contract_values(status: str) -> None:
    assert MasteryFact.model_validate({"status": status}).status == status


def test_snapshot_v3_and_removed_fields_are_rejected() -> None:
    snapshot = build_learning_draft_examples()[
        "deeptutor.mastery_snapshot.v4/snapshot.mid_course.json"
    ]
    with pytest.raises(ValidationError):
        MasterySnapshotV4.model_validate({**snapshot, "schema": "deeptutor.mastery_snapshot.v3"})
    for field in ("level", "open_question"):
        changed = deepcopy(snapshot)
        if field == "level":
            changed["current"]["mastery"]["level"] = 0.9
        else:
            changed[field] = None
        with pytest.raises(ValidationError):
            MasterySnapshotV4.model_validate(changed)


def test_detail_has_only_not_found_as_its_failure_outcome() -> None:
    assert (
        LearnerRecordDetailResponse.model_validate(
            {"schema_version": "dt.learner_record_detail.v1", "outcome": "not_found"}
        ).detail
        is None
    )
    with pytest.raises(ValidationError):
        LearnerRecordDetailResponse.model_validate(
            {"schema_version": "dt.learner_record_detail.v1", "outcome": "forbidden"}
        )


def test_detail_page_is_only_valid_for_conversation_refs() -> None:
    request = {
        "schema_version": "dt.learner_record_detail.v1",
        "grant": "synthetic-grant",
        "ref": "m1",
        "page": 1,
    }
    assert errors(CONTRACTS / "dt.learner_record_detail.v1.json", "request", request)
    with pytest.raises(ValidationError):
        LearnerRecordDetailRequest.model_validate(request)
