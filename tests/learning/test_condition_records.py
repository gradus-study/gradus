"""Synthetic condition evidence and mastery behavior."""

from pathlib import Path

import pytest

from deeptutor.learning.application import LearningApplication
from deeptutor.learning.condition_store import (
    ConditionRecord,
    ConditionRecordStore,
    SelfReport,
)
from deeptutor.learning.service import LearningService
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import SessionScope, TurnVoided


def record(
    condition: str,
    *,
    session: str,
    turn: str,
    date: str,
    assessed_at: float,
    turn_at: float | None = None,
    result: str = "met",
    independent: str | None = "independent",
    version: str = "v1",
) -> ConditionRecord:
    return ConditionRecord(
        knowledge_point_id="kp-synthetic",
        conditions_version=version,
        condition_number=condition,
        condition_text=f"Synthetic condition {condition}",
        result=result,
        independent=independent,
        learner_quote=f"Synthetic quote {condition}",
        evidence_description="Synthetic evidence",
        session_id=session,
        turn_id=turn,
        turn_date=date,
        turn_at=assessed_at if turn_at is None else turn_at,
        assessed_at=assessed_at,
        next_check="Use a new synthetic example",
    )


def store(tmp_path: Path, user: str = "student-1") -> ConditionRecordStore:
    learning = LearningStore(tmp_path, scope=SessionScope(user, "workspace-1"))
    return LearningService(learning).condition_records


def saved_reports(conditions, knowledge_point_id):
    with conditions._database.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                """SELECT * FROM student_condition_self_reports
               WHERE user_id=? AND workspace_id=? AND knowledge_point_id=?
               ORDER BY reported_at,id""",
                (conditions._scope.user_id, conditions._scope.workspace_id, knowledge_point_id),
            )
        ]


def judge(
    records: list[ConditionRecord],
    condition_store: ConditionRecordStore,
    *,
    conditions: tuple[str, ...] = ("1", "2"),
):
    return condition_store.replace_turn(records, conditions=conditions)


def test_mastered_needs_two_conversations_or_two_dates(tmp_path):
    conditions = store(tmp_path)
    first = [
        record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1),
        record("2", session="s1", turn="t1", date="2026-01-01", assessed_at=1),
    ]
    assert judge(first, conditions).mastery == "partially_mastered"

    second = [
        record("1", session="s2", turn="t2", date="2026-01-01", assessed_at=2),
        record("2", session="s2", turn="t2", date="2026-01-01", assessed_at=2),
    ]
    assert judge(second, conditions).mastery == "mastered"


def test_mastered_can_cross_a_date_inside_one_conversation(tmp_path):
    conditions = store(tmp_path)
    judge(
        [
            record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1),
            record("2", session="s1", turn="t1", date="2026-01-01", assessed_at=1),
        ],
        conditions,
    )
    result = judge(
        [
            record("1", session="s1", turn="t2", date="2026-01-02", assessed_at=2),
            record("2", session="s1", turn="t2", date="2026-01-02", assessed_at=2),
        ],
        conditions,
    )
    assert result.mastery == "mastered"


def test_prompted_evidence_never_reaches_mastered(tmp_path):
    conditions = store(tmp_path)
    for number, session, turn, when in (("1", "s1", "t1", 1), ("2", "s2", "t2", 2)):
        result = judge(
            [
                record(
                    number,
                    session=session,
                    turn=turn,
                    date=f"2026-01-0{when}",
                    assessed_at=when,
                    independent="prompted",
                )
            ],
            conditions,
            conditions=(number,),
        )
        assert result.mastery == "partially_mastered"


def test_unassessed_starts_at_raw_and_rises_only_one_level_per_conversation(tmp_path):
    conditions = store(tmp_path)
    partial = judge(
        [record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1)],
        conditions,
        conditions=("1", "2"),
    )
    assert partial.mastery == "partially_mastered"
    assert (
        judge(
            [record("1", session="s1", turn="t2", date="2026-01-01", assessed_at=2)],
            conditions,
            conditions=("1", "2"),
        ).mastery
        == "partially_mastered"
    )
    assert (
        judge(
            [record("2", session="s2", turn="t3", date="2026-01-02", assessed_at=3)],
            conditions,
            conditions=("1", "2"),
        ).mastery
        == "mastered"
    )


def test_correct_turn_does_not_downgrade_and_two_conversations_are_needed_to_downgrade(tmp_path):
    conditions = store(tmp_path)
    for session, turn, when in (("s1", "t1", 1), ("s2", "t2", 2)):
        judge(
            [record("1", session=session, turn=turn, date=f"2026-01-0{when}", assessed_at=when)],
            conditions,
            conditions=("1",),
        )
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "mastered"
    assert (
        judge(
            [
                record(
                    "1",
                    session="s3",
                    turn="t3",
                    date="2026-01-03",
                    assessed_at=3,
                    independent="prompted",
                )
            ],
            conditions,
            conditions=("1",),
        ).mastery
        == "mastered"
    )
    assert (
        judge(
            [
                record(
                    "1",
                    session="s4",
                    turn="t4",
                    date="2026-01-04",
                    assessed_at=4,
                    independent="prompted",
                )
            ],
            conditions,
            conditions=("1",),
        ).mastery
        == "mastered"
    )

    def wrong(session, turn, when):
        return judge(
            [
                record(
                    "1",
                    session=session,
                    turn=turn,
                    date=f"2026-01-0{when}",
                    assessed_at=when,
                    result="not_met",
                    independent=None,
                )
            ],
            conditions,
            conditions=("1",),
        )

    assert wrong("s4", "t4", 4).mastery == "mastered"
    assert wrong("s4", "t5", 5).mastery == "mastered"
    assert wrong("s5", "t6", 6).mastery == "partially_mastered"


def test_old_contradiction_is_cleared_by_a_later_correct_turn(tmp_path):
    conditions = store(tmp_path)
    for session, turn, when in (("s1", "t1", 1), ("s2", "t2", 2)):
        judge(
            [record("1", session=session, turn=turn, date=f"2026-01-0{when}", assessed_at=when)],
            conditions,
            conditions=("1",),
        )
    judge(
        [
            record(
                "1",
                session="s3",
                turn="t3",
                date="2026-01-03",
                assessed_at=3,
                result="not_met",
                independent=None,
            )
        ],
        conditions,
        conditions=("1",),
    )
    assert (
        judge(
            [record("1", session="s4", turn="t4", date="2026-01-04", assessed_at=4)],
            conditions,
            conditions=("1",),
        ).mastery
        == "mastered"
    )


def test_further_contradictions_in_one_conversation_do_not_downgrade_twice(tmp_path):
    conditions = store(tmp_path)
    for when in (1, 2):
        assert judge(
            [
                record(
                    "1",
                    session=f"s{when}",
                    turn=f"t{when}",
                    date="2026-01-01",
                    assessed_at=when,
                )
            ],
            conditions,
            conditions=("1",),
        ).mastery == ("partially_mastered" if when == 1 else "mastered")
    for session, turn, when, expected in (
        ("s3", "t3", 3, "mastered"),
        ("s4", "t4", 4, "partially_mastered"),
        ("s4", "t5", 5, "partially_mastered"),
        ("s4", "t6", 6, "partially_mastered"),
        ("s5", "t7", 7, "not_mastered"),
    ):
        assert (
            judge(
                [
                    record(
                        "1",
                        session=session,
                        turn=turn,
                        date="2026-01-01",
                        assessed_at=when,
                        result="not_met",
                        independent=None,
                    )
                ],
                conditions,
                conditions=("1",),
            ).mastery
            == expected
        )


def test_combining_two_conversations_of_contradictions_respects_the_starting_level():
    synthesis = {
        "conversation_start": "mastered",
        "contradiction_sessions": ["s3"],
    }
    assert (
        ConditionRecordStore._combine("mastered", "not_mastered", synthesis, "s4", True)
        == "partially_mastered"
    )
    synthesis["contradiction_sessions"] = ["s3"]
    assert (
        ConditionRecordStore._combine("partially_mastered", "not_mastered", synthesis, "s4", True)
        == "partially_mastered"
    )
    synthesis["conversation_start"] = "partially_mastered"
    assert (
        ConditionRecordStore._combine("partially_mastered", "not_mastered", synthesis, "s5", True)
        == "not_mastered"
    )


def test_reassessing_an_earlier_turn_does_not_replace_the_latest_condition_state(tmp_path):
    conditions = store(tmp_path)
    for turn, turn_at, assessed_at, result in (
        ("t1", 1, 1, "met"),
        ("t2", 2, 2, "met"),
        ("t1", 1, 3, "not_met"),
    ):
        assert (
            judge(
                [
                    record(
                        "1",
                        session="s1",
                        turn=turn,
                        date="2026-01-01",
                        turn_at=turn_at,
                        assessed_at=assessed_at,
                        result=result,
                        independent="independent" if result == "met" else None,
                    )
                ],
                conditions,
            ).mastery
            == "partially_mastered"
        )
    assert (
        judge(
            [
                record(
                    "2",
                    session="s2",
                    turn="t3",
                    date="2026-01-01",
                    assessed_at=4,
                    result="not_met",
                    independent=None,
                )
            ],
            conditions,
        ).mastery
        == "partially_mastered"
    )
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "partially_mastered"


def test_a_correct_turn_does_not_reuse_another_sessions_same_turn_id_contradiction(tmp_path):
    conditions = store(tmp_path)
    for when in (1, 2):
        judge(
            [
                record(
                    number,
                    session=f"s{when}",
                    turn=f"t{when}",
                    date="2026-01-01",
                    assessed_at=when,
                )
                for number in ("1", "2")
            ],
            conditions,
        )
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "mastered"
    for session, number, result, when in (
        ("s3", "1", "not_met", 3),
        ("s4", "2", "met", 4),
    ):
        assert (
            judge(
                [
                    record(
                        number,
                        session=session,
                        turn="shared-turn-id",
                        date="2026-01-01",
                        assessed_at=when,
                        result=result,
                        independent="prompted" if result == "met" else None,
                    )
                ],
                conditions,
            ).mastery
            == "mastered"
        )


def test_same_turn_id_in_another_session_is_a_new_condition_judgment(tmp_path):
    conditions = store(tmp_path)
    for session, result, when, expected in (
        ("s1", "met", 1, "partially_mastered"),
        ("s2", "not_met", 2, "partially_mastered"),
        ("s3", "not_met", 3, "not_mastered"),
    ):
        assert (
            judge(
                [
                    record(
                        "1",
                        session=session,
                        turn="shared-turn-id",
                        date="2026-01-01",
                        assessed_at=when,
                        result=result,
                        independent="independent" if result == "met" else None,
                    )
                ],
                conditions,
                conditions=("1",),
            ).mastery
            == expected
        )


def test_replacement_version_self_report_and_scope_isolation(tmp_path):
    conditions = store(tmp_path)
    judge(
        [record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1)],
        conditions,
        conditions=("1",),
    )
    replacement = record(
        "1",
        session="s1",
        turn="t1",
        date="2026-01-01",
        assessed_at=2,
        result="not_met",
        independent=None,
    )
    assert judge([replacement], conditions, conditions=("1",)).mastery == "partially_mastered"
    conditions.add_self_report(SelfReport("kp-synthetic", "1", "I can do it", "s1", "t1", 2))
    assert (
        conditions.read_mastery("kp-synthetic", "v1", conditions=("1",)).mastery
        == "partially_mastered"
    )
    judge(
        [
            record(
                "1",
                session="s2",
                turn="t2",
                date="2026-01-02",
                assessed_at=3,
                result="not_met",
                independent=None,
                version="v2",
            )
        ],
        conditions,
        conditions=("1",),
    )
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "partially_mastered"
    assert saved_reports(conditions, "kp-synthetic")[0]["learner_quote"] == "I can do it"
    assert conditions.evidence_summary("kp-synthetic", "v1")["1"]["count"] == 1
    assert store(tmp_path, "student-2").evidence_summary("kp-synthetic", "v1") == {}


def test_condition_view_projects_attainment_counts_dates_and_no_evidence(tmp_path):
    conditions = store(tmp_path)
    conditions.replace_turn(
        [record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1)],
        conditions=("1", "2", "3"),
    )
    conditions.replace_turn(
        [
            record(
                "2",
                session="s1",
                turn="t2",
                date="2026-01-01",
                assessed_at=1,
                independent="prompted",
            )
        ],
        conditions=("1", "2", "3"),
    )
    conditions.replace_turn(
        [
            record(
                "3",
                session="s2",
                turn="t2",
                date="2026-01-03",
                assessed_at=3,
                result="not_met",
                independent=None,
            )
        ],
        conditions=("1", "2", "3"),
    )
    view = conditions._condition_view(
        "kp-synthetic",
        "v1",
        {
            "1": "Can do it alone",
            "2": "Can do it with help",
            "3": "Can correct it",
            "4": "Can explain it",
        },
    )

    assert [(row.condition_number, row.attainment) for row in view] == [
        ("1", "met_independently"),
        ("2", "met_with_help"),
        ("3", "not_met"),
        ("4", "no_evidence"),
    ]
    assert [(row.evidence_count, row.last_date) for row in view] == [
        (1, "2026-01-01"),
        (1, "2026-01-01"),
        (1, "2026-01-03"),
        (0, None),
    ]
    assert [row.condition_text for row in view] == [
        "Can do it alone",
        "Can do it with help",
        "Can correct it",
        "Can explain it",
    ]
    state = conditions.read_mastery(
        "kp-synthetic",
        "v1",
        conditions=(
            "Can do it alone",
            "Can do it with help",
            "Can correct it",
            "Can explain it",
        ),
    )
    assert state.condition_views == tuple(view)
    assert state.self_reports == ()


def test_condition_view_isolated_by_version_and_self_reports_are_not_evidence(tmp_path):
    conditions = store(tmp_path)
    conditions.replace_turn(
        [record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1)],
        conditions=("1",),
    )
    conditions.replace_turn(
        [
            record(
                "1",
                session="s2",
                turn="t2",
                date="2026-01-02",
                assessed_at=2,
                version="v2",
            )
        ],
        conditions=("1",),
    )
    conditions.add_self_report(SelfReport("kp-synthetic", "2", "I know this", "s3", "t3", 3))

    old_view = conditions._condition_view(
        "kp-synthetic", "v1", {"1": "Old condition", "2": "New condition"}
    )
    new_view = conditions._condition_view("kp-synthetic", "v2", {"1": "New version condition"})

    assert [(row.condition_number, row.condition_text, row.attainment) for row in old_view] == [
        ("1", "Old condition", "met_independently"),
        ("2", "New condition", "no_evidence"),
    ]
    assert new_view[0].attainment == "met_independently"
    assert conditions._read_self_reports("kp-synthetic") == [
        SelfReport("kp-synthetic", "2", "I know this", "s3", "t3", 3)
    ]
    state = conditions.read_mastery(
        "kp-synthetic",
        "v1",
        conditions={"1": "Old condition", "2": "New condition"},
    )
    assert state.mastery == "partially_mastered"
    assert state.condition_views == tuple(old_view)
    assert state.self_reports == (
        SelfReport("kp-synthetic", "2", "I know this", "s3", "t3", 3),
    )


def test_replacing_a_turn_keeps_records_from_other_condition_versions(tmp_path):
    conditions = store(tmp_path)
    conditions.replace_turn(
        [record("1", session="same-session", turn="same-turn", date="2026-01-01", assessed_at=1)],
        conditions=("1",),
    )
    conditions.replace_turn(
        [
            record(
                "1",
                session="same-session",
                turn="same-turn",
                date="2026-01-01",
                assessed_at=2,
                version="v2",
            )
        ],
        conditions=("1",),
    )

    assert len(conditions.records("kp-synthetic", "v1")) == 1
    assert len(conditions.records("kp-synthetic", "v2")) == 1


def test_session_deletion_removes_evidence_but_keeps_mastery(tmp_path):
    learning = LearningStore(tmp_path, scope=SessionScope("student-1", "workspace-1"))
    conditions = ConditionRecordStore(learning._db, scope=learning.scope)
    judge(
        [record("1", session="deleted", turn="t1", date="2026-01-01", assessed_at=1)],
        conditions,
        conditions=("1",),
    )
    conditions.add_self_report(SelfReport("kp-synthetic", None, "I know it", "deleted", "t1", 1))
    scope = SessionScope("student-1", "workspace-1")
    AcademicSessionCleanup(scope, lambda: learning)(deleted_event(scope, "deleted"))
    assert conditions.evidence_summary("kp-synthetic", "v1") == {}
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "partially_mastered"
    assert conditions._condition_view("kp-synthetic", "v1", {"1": "Still known"})[0].attainment == (
        "no_evidence"
    )


def test_same_turn_precedence_and_direct_turn_deletion(tmp_path):
    conditions = store(tmp_path)
    result = judge(
        [
            record(
                "1",
                session="s1",
                turn="t1",
                date="2026-01-01",
                assessed_at=1,
                result="not_met",
                independent=None,
            ),
            record(
                "1",
                session="s1",
                turn="t1",
                date="2026-01-01",
                assessed_at=1,
                independent="prompted",
            ),
            record(
                "1",
                session="s1",
                turn="t1",
                date="2026-01-01",
                assessed_at=1,
            ),
        ],
        conditions,
        conditions=(),
    )
    assert result.mastery == "partially_mastered"
    conditions.add_self_report(SelfReport("kp-synthetic", None, "claim", "s1", "t1", 1))
    conditions.delete_turns("s1", ["t1"])
    assert conditions.evidence_summary("kp-synthetic", "v1") == {}
    assert saved_reports(conditions, "kp-synthetic") == []


def test_voiding_a_turn_removes_its_evidence_but_keeps_mastery_and_other_turns(tmp_path):
    scope = SessionScope("student-1", "workspace-1")
    learning = LearningStore(tmp_path, scope=scope)
    conditions = LearningService(learning).condition_records
    for turn, when in (("t1", 1), ("t2", 2)):
        judge(
            [record("1", session="s1", turn=turn, date="2026-01-01", assessed_at=when)],
            conditions,
            conditions=("1",),
        )
        conditions.add_self_report(SelfReport("kp-synthetic", None, "claim", "s1", turn, when))
    LearningApplication(learning._db, scope=scope).void_turn(
        TurnVoided(
            event_id="void-t1",
            user_id=scope.user_id,
            workspace_id=scope.workspace_id,
            session_id="s1",
            occurred_at="2026-01-01T00:00:03Z",
            turn_ids=("t1",),
        )
    )
    assert conditions.evidence_summary("kp-synthetic", "v1") == {
        "1": {"count": 1, "dates": ["2026-01-01"]}
    }
    assert [row["turn_id"] for row in saved_reports(conditions, "kp-synthetic")] == ["t2"]
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "partially_mastered"


def test_validation_and_empty_reads_are_explicit(tmp_path):
    conditions = store(tmp_path)
    assert conditions.read_mastery("unknown", "v1").mastery == "unassessed"
    assert ConditionRecordStore._raw_mastery({}, set()) == "unassessed"
    with pytest.raises(ValueError, match="at least one"):
        conditions.replace_turn([])
    base = record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1)
    invalid = (
        record("1", session="s2", turn="t1", date="2026-01-01", assessed_at=1),
        record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1, result="bad"),
        record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1, independent=None),
        record(
            "1",
            session="s1",
            turn="t1",
            date="2026-01-01",
            assessed_at=1,
            result="not_met",
            independent="prompted",
        ),
        record("1", session="s1", turn="t1", date="2026-01-01", assessed_at=1),
    )
    for other, message in zip(
        invalid,
        ("one point", "met or not_met", "independent or prompted", "not_met", None),
        strict=True,
    ):
        if message is None:
            other = record(
                "",
                session="s1",
                turn="t1",
                date="2026-01-01",
                assessed_at=1,
            )
        with pytest.raises(ValueError, match=message or "condition number"):
            conditions.replace_turn([base, other])
    conditions.delete_session("missing")
