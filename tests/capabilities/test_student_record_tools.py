"""Real scoped records and tools; the student can remove facts but cannot set a level."""

import asyncio
from dataclasses import replace
import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest
import pytest_asyncio

from deeptutor.adapters.tm_service.snapshot import MasterySnapshotBuilder
from deeptutor.capabilities.academic.reading import AcademicToolRegistry
from deeptutor.capabilities.academic.student_records import (
    DeleteLearningTraitTool,
    DeleteRecordEvidenceTool,
    ReadStudentRecordsTool,
)
from deeptutor.learning.condition_store import ConditionRecordStore, SelfReport
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.trait_store import TraitStore
from deeptutor.multi_user.paths import user_context
from deeptutor.services.session import get_session_store
from tests.adapters.test_tm_outline_snapshot import _kp, _progress
from tests.capabilities.test_academic_agent import _call, _model, _run, _say, _tool_text  # noqa: F401
from tests.learning.test_condition_records import record
from tests.learning.test_trait_store import counterexample, draft, observation

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def records(make_user, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    with user_context(make_user("record-owner")):
        learning = LearningStore()
        point = _kp("kp-synthetic")
        point.objective_conditions = ["Synthetic condition 1", "Synthetic condition 2"]
        point.objective_conditions_status = "ok"
        point.objective_conditions_version = "v1"
        learning.save(_progress(point))
        from deeptutor.learning.course_store import CourseStore

        course, _, _ = CourseStore(learning).create_course(
            canonical_name="Synthetic course",
            discipline="math",
            adopt_path_id="p1",
            session_id="current",
            user_id=learning.scope.user_id,
        )
        sessions = get_session_store()
        for session in ("source-a", "source-b"):
            await sessions.create_session(session_id=session, title=f"Synthetic {session}")
            await sessions.begin_turn(session, "tm_mastery", turn_id=session)
            await sessions.add_message(
                session,
                "user",
                "Synthetic quote 1; Synthetic quote 2; 我会了",
                metadata={"turn_id": session},
            )
            message = await sessions.add_message(
                session,
                "assistant",
                "A synthetic explanation.",
                metadata={"turn_id": session},
            )
            await sessions.link_turn_message(session, message)
            assert await sessions.transition_turn(session, "completed")
        service = LearningService(learning)
        for n, session in enumerate(("source-a", "source-b"), 1):
            service.condition_records.replace_turn(
                [
                    record(number, session=session, turn=session, date="2026-12-01", assessed_at=n)
                    for number in ("1", "2")
                ],
                conditions=("1", "2"),
            )
        traits = TraitStore(learning._db, scope=learning.scope)
        evidence = [
            observation(
                session,
                role,
                turn_ids=[session],
                quote_turn_id=session,
                learner_quote="Synthetic quote 1",
            )
            for session, role in (("source-a", "support_stuck"), ("source-b", "support_worked"))
        ]
        saved = traits.create(draft(*evidence), now=3)
        yield SimpleNamespace(
            learning=learning,
            service=service,
            traits=traits,
            saved=saved,
            course=course,
            sessions=sessions,
        )


async def read(records):
    result = await ReadStudentRecordsTool().execute(
        course_id=records.course.course_id, kp_id="kp-synthetic"
    )
    assert result.success, result.content
    return result, json.loads(result.content)


async def test_historical_versions_remain_readable_removable_without_entering_current_level(
    records,
):
    with records.learning.transaction("p1") as tx:
        point = tx.progress.modules[0].knowledge_points[0]
        point.objective_conditions_version = "v2"
        point.objective_conditions = ["A rewritten condition"]
        tx.touch()
    result, payload = await read(records)
    assert payload["mastery"]["mastery"] == "unassessed"
    assert payload["mastery"]["evidence"] == []
    assert len(payload["mastery"]["historical_versions"]) == 1
    old = payload["mastery"]["historical_versions"][0]
    assert old["conditions_version"] == "v1"
    assert old["counts_toward_current_mastery"] is False
    assert len(old["evidence"]) == 4
    entry = old["evidence"][0]["evidence_id"]
    assert entry in result.versions
    assert (await DeleteRecordEvidenceTool().execute(evidence_id=entry)).success
    _, reread = await read(records)
    assert len(reread["mastery"]["historical_versions"][0]["evidence"]) == 3
    assert reread["mastery"]["mastery"] == "unassessed"


@pytest.mark.parametrize("bound_course", [False, True], ids=["unbound", "bound"])
async def test_own_temporary_point_is_discoverable_readable_and_removable(
    records, make_user, bound_course
):
    learning = records.learning
    with learning._db.transaction() as conn:
        repo = PathRepository(conn)
        path = repo.ensure_off_course(
            user_id=learning.scope.user_id,
            workspace_id=learning.scope.workspace_id,
            now=1,
        )
        progress = repo.load(path, project=False)
        source = repo.load("p1", project=False)
        progress.modules = source.modules
        progress.modules[0].knowledge_points[0].id = "temporary-kp"
        repo.save(progress, expected_revision=progress.version, now=2)
        TeachingRepository(conn).append_point(
            entry_key="temporary-source",
            user_id=learning.scope.user_id,
            workspace_id=learning.scope.workspace_id,
            course_id=records.course.course_id if bound_course else None,
            path_id=path,
            kp_id="temporary-kp",
            entry_type="teaching_turn",
            session_id="source-a",
            turn_id="source-a",
            source_ref="source-a",
            relation="teach",
            coverage="partial",
            learner_said="Synthetic observation",
            taught="Synthetic explanation",
            origin="native",
            occurred_at=1,
            created_at=1,
        )
    conditions = records.service.condition_records
    conditions.replace_turn(
        [
            replace(
                record("1", session="source-a", turn="source-a", date="2026-12-01", assessed_at=1),
                knowledge_point_id="temporary-kp",
            )
        ],
        conditions=("1", "2"),
    )
    listing = await ReadStudentRecordsTool().execute()
    assert {
        "path_id": path,
        "kp_id": "temporary-kp",
        "name": source.modules[0].knowledge_points[0].name,
    } in (json.loads(listing.content)["temporary_points"])
    opened = await ReadStudentRecordsTool().execute(path_id=path, kp_id="temporary-kp")
    assert opened.success, opened.content
    mastery = json.loads(opened.content)["mastery"]
    assert mastery["mastery"] == "partially_mastered"
    entry = mastery["evidence"][0]["evidence_id"]
    assert entry in opened.versions
    with user_context(make_user("temporary-foreign")):
        foreign = await ReadStudentRecordsTool().execute(path_id=path, kp_id="temporary-kp")
        assert not foreign.success
        assert (await DeleteRecordEvidenceTool().execute(evidence_id=entry)).success is False
    assert (await DeleteRecordEvidenceTool().execute(evidence_id=entry)).success
    reopened = await ReadStudentRecordsTool().execute(path_id=path, kp_id="temporary-kp")
    assert json.loads(reopened.content)["mastery"]["evidence"] == []
    assert json.loads(reopened.content)["mastery"]["mastery"] == "partially_mastered"


async def test_old_library_is_upgraded_before_first_student_removal(records):
    learning = records.learning
    with learning._db.transaction() as conn:
        conn.execute("DROP TABLE condition_evidence_exclusions")
        conn.execute("DROP TABLE learning_trait_evidence_exclusions")
    learning._db._initialized = False
    # The actual tool factory must migrate before it enters its deletion transaction.
    entry = records.saved["evidence"][0]["id"]
    assert (await DeleteRecordEvidenceTool().execute(evidence_id=f"trait:{entry}")).success
    with learning._db.connect() as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM learning_trait_evidence_exclusions").fetchone()[0]
            == 1
        )
    assert (await DeleteLearningTraitTool().execute(trait_id=records.saved["id"])).success


async def test_record_source_checks_only_fetch_target_turns(records, monkeypatch):
    for i in range(6):
        turn = f"irrelevant-{i}"
        await records.sessions.begin_turn("source-a", "tm_mastery", turn_id=turn)
        await records.sessions.add_message(
            "source-a",
            "user",
            "Another synthetic answer",
            metadata={"turn_id": turn},
        )
        message = await records.sessions.add_message(
            "source-a",
            "assistant",
            "Another explanation",
            metadata={"turn_id": turn},
        )
        await records.sessions.link_turn_message(turn, message)
        assert await records.sessions.transition_turn(turn, "completed")
    from deeptutor.services.session.ports import session_source_reader

    reader = session_source_reader()
    original = reader.get_turn
    checked = []

    async def get_turn(turn_id):
        checked.append(turn_id)
        return await original(turn_id)

    monkeypatch.setattr(reader, "get_turn", get_turn)
    monkeypatch.setattr("deeptutor.learning.student_records.session_source_reader", lambda: reader)
    _, payload = await read(records)
    assert len(payload["mastery"]["evidence"]) == 4
    assert set(checked) == {"source-a", "source-b"}
    assert len(checked) == 2


async def test_read_shows_current_mastery_evidence_dates_future_checks_and_removed_reasons(records):
    removed = records.traits.create(
        draft(
            observation(
                "source-a",
                turn_ids=["source-a"],
                quote_turn_id="source-a",
                learner_quote="Synthetic quote 1",
            )
        ),
        now=4,
    )
    records.traits.confirm_alternative(removed["id"], 0, now=5)
    _, payload = await read(records)
    assert payload["interpretation"] == "tentative"
    assert [t["id"] for t in payload["traits"]] == [records.saved["id"]]
    assert payload["traits"][0]["confidence"] == "confirmed"
    assert len(payload["traits"][0]["evidence"]) == 2
    mastery = payload["mastery"]
    assert mastery["mastery"] == "mastered"
    assert mastery["conditions_version"] == "v1"
    assert len(mastery["condition_views"]) == 2
    assert len(mastery["evidence"]) == 4
    assert mastery["evidence"][0]["learner_quote"] == "Synthetic quote 1"
    assert mastery["evidence"][0]["turn_date"] == "2026-12-01"
    assert mastery["evidence"][0]["next_check"] == "Use a new synthetic example"
    assert payload["removed_traits"][0]["reason"] == "alternative_confirmed"
    assert payload["removed_traits"][0]["removed_at"] == 5
    assert payload["removed_traits"][0]["sessions"][0]["source_available"]
    assert "user_id" not in json.dumps(payload)


async def test_registry_requires_the_exact_item_from_a_previous_round(records):
    registry = AcademicToolRegistry()
    for tool in (ReadStudentRecordsTool(), DeleteLearningTraitTool(), DeleteRecordEvidenceTool()):
        registry.register(tool)
    name = "delete_learning_trait"
    assert not (await registry.execute(name, trait_id=records.saved["id"])).success
    registry.begin_round()
    assert (await registry.execute("read_student_records")).success
    assert not (await registry.execute(name, trait_id=records.saved["id"])).success
    registry.begin_round()
    assert not (await registry.execute(name, trait_id="unknown")).success
    assert (await registry.execute(name, trait_id=records.saved["id"])).success
    assert not (await registry.execute(name, trait_id=records.saved["id"])).success
    assert records.traits.read(records.saved["id"]) is None


async def test_evidence_deletion_requires_reading_that_specific_point(records):
    registry = AcademicToolRegistry()
    registry.register(ReadStudentRecordsTool())
    registry.register(DeleteRecordEvidenceTool())
    item = records.service.condition_records.student_evidence("kp-synthetic", "v1")[0]
    identity = f"condition:{item['id']}"
    registry.begin_round()
    assert (await registry.execute("read_student_records")).success
    registry.begin_round()
    assert not (await registry.execute("delete_record_evidence", evidence_id=identity)).success
    assert (
        await registry.execute(
            "read_student_records", course_id=records.course.course_id, kp_id="kp-synthetic"
        )
    ).success
    registry.begin_round()
    assert (await registry.execute("delete_record_evidence", evidence_id=identity)).success


@pytest.mark.parametrize("mutation", ["recycled", "failed", "changed_quote"])
async def test_live_source_recheck_hides_stale_evidence_without_changing_level(records, mutation):
    # Prepare a stale cached record without invoking academic cleanup: reads must recheck the owner.
    with records.sessions._connect() as conn:
        if mutation == "recycled":
            conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='source-a'")
        elif mutation == "failed":
            conn.execute("UPDATE turns SET status='failed' WHERE id='source-a'")
        else:
            conn.execute(
                "UPDATE messages SET content='Changed synthetic answer' "
                "WHERE session_id='source-a' AND role='user'"
            )
    _, payload = await read(records)
    [trait] = payload["traits"]
    assert trait["confidence"] == "weak"
    assert {item["session_id"] for item in trait["evidence"]} == {"source-b"}
    assert {item["session_id"] for item in payload["mastery"]["evidence"]} == {"source-b"}
    assert [item["evidence_count"] for item in payload["mastery"]["condition_views"]] == [1, 1]
    assert payload["mastery"]["mastery"] == "mastered"


async def test_no_live_support_hides_trait_and_missing_point_is_unavailable(records):
    with records.sessions._connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1")
    _, payload = await read(records)
    assert payload["traits"] == []
    assert payload["mastery"]["evidence"] == []
    assert [item["attainment"] for item in payload["mastery"]["condition_views"]] == [
        "no_evidence",
        "no_evidence",
    ]
    missing = await ReadStudentRecordsTool().execute(
        course_id=records.course.course_id, kp_id="unknown"
    )
    assert not missing.success and missing.content == "The student record is unavailable."


async def test_trait_evidence_removal_persists_and_disappears_from_next_summary(records):
    identity = f"trait:{records.saved['evidence'][0]['id']}"
    assert (await DeleteRecordEvidenceTool().execute(evidence_id=identity)).success
    reopened = LearningService.for_point_learning_reads()
    [trait] = (await reopened.student_records.read())["traits"]
    assert trait["confidence"] == "weak"
    assert len(trait["evidence"]) == 1
    assert trait["evidence"][0]["evidence_id"] != identity
    summary = await reopened.build_learner_record(
        snapshot=None, course_name=None, session_id="current"
    )
    assert summary.summary["traits"][0]["confidence"] == "weak"
    assert (
        await DeleteRecordEvidenceTool().execute(evidence_id=trait["evidence"][0]["evidence_id"])
    ).success
    summary = await LearningService.for_point_learning_reads().build_learner_record(
        snapshot=None, course_name=None, session_id="current"
    )
    assert summary.summary["traits"] == []


async def test_trait_delete_removes_next_summary_and_persisted_body_even_when_switch_off(
    records,
    monkeypatch,
):
    before = await records.service.build_learner_record(
        snapshot=None, course_name=None, session_id="current"
    )
    assert len(before.summary["traits"]) == 1
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    result = await DeleteLearningTraitTool().execute(trait_id=records.saved["id"])
    assert json.loads(result.content)["status"] == "deleted"
    reopened = LearningService.for_point_learning_reads()
    assert (await reopened.student_records.read())["traits"] == []
    after = await reopened.build_learner_record(
        snapshot=None, course_name=None, session_id="current"
    )
    assert after.summary["traits"] == []
    assert reopened.condition_records.read_mastery("kp-synthetic", "v1").mastery == "mastered"


async def test_evidence_delete_changes_next_snapshot_not_level_and_does_not_delete_transcript(
    records,
    monkeypatch,
):
    _, payload = await read(records)
    item = payload["mastery"]["evidence"][0]
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    result = await DeleteRecordEvidenceTool().execute(evidence_id=item["evidence_id"])
    assert json.loads(result.content)["status"] == "deleted"
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    _, payload = await read(records)
    assert len(payload["mastery"]["evidence"]) == 3
    assert payload["mastery"]["mastery"] == "mastered"
    snapshot = MasterySnapshotBuilder(records.learning).build("p1")
    assert snapshot["current"]["mastery"]["status"] == "mastered"
    assert snapshot["current"]["conditions"][0]["evidence_count"] == 1
    summary = await records.service.build_learner_record(
        snapshot=snapshot, course_name="Synthetic course", session_id="current"
    )
    assert summary.summary["mastery"][0]["conditions"][0]["evidence_count"] == 1
    assert len(await records.sessions.get_messages("source-a")) == 2


async def test_other_account_cannot_read_or_remove_owner_records(records, make_user):
    _, owned = await read(records)
    with user_context(make_user("foreign-reader")):
        LearningStore()
        listing = await ReadStudentRecordsTool().execute()
        assert json.loads(listing.content)["traits"] == []
        foreign_course = await ReadStudentRecordsTool().execute(
            course_id=records.course.course_id, kp_id="kp-synthetic"
        )
        # No foreign course facts, even if the account has no learning database yet.
        assert records.saved["statement"] not in foreign_course.content
        for key, value, tool in [
            ("trait_id", records.saved["id"], DeleteLearningTraitTool()),
            (
                "evidence_id",
                owned["mastery"]["evidence"][0]["evidence_id"],
                DeleteRecordEvidenceTool(),
            ),
        ]:
            result = await tool.execute(**{key: value})
            missing = await tool.execute(
                **{key: "condition:999999" if key == "evidence_id" else "missing"}
            )
            assert not result.success and not missing.success
            assert json.loads(result.content)["status"] == json.loads(missing.content)["status"]
    assert records.traits.read(records.saved["id"]) is not None
    assert len(records.service.condition_records.records("kp-synthetic", "v1")) == 4


async def test_empty_account_reads_and_removals_do_not_create_a_learning_database(make_user):
    with user_context(make_user("empty-records")):
        service = LearningService.for_point_learning_reads()
        assert not service.store.db_path.is_file()
        result = await ReadStudentRecordsTool().execute()
        assert json.loads(result.content) == {
            "temporary_points": [],
            "interpretation": "tentative",
            "traits": [],
            "removed_traits": [],
            "mastery": None,
        }
        for kwargs, tool in [
            ({"trait_id": "missing"}, DeleteLearningTraitTool()),
            ({"evidence_id": "trait:1"}, DeleteRecordEvidenceTool()),
        ]:
            assert not (await tool.execute(**kwargs)).success
        assert not service.store.db_path.is_file()


async def test_i_know_it_self_report_never_changes_mastery(records, monkeypatch):
    before = records.service.condition_records.read_mastery("kp-synthetic", "v1")
    records.service.condition_records.add_self_report(
        SelfReport("kp-synthetic", None, "我会了", "source-a", "source-a", 4)
    )
    client, _, _ = await _run(
        monkeypatch,
        [
            _call("read_student_records", course_id=records.course.course_id, kp_id="kp-synthetic"),
            _say("目前的判断仍要看实际表现。"),
        ],
    )
    shown = json.loads(_tool_text(client))
    assert shown["mastery"]["self_reports"][0]["learner_quote"] == "我会了"
    assert shown["mastery"]["mastery"] == before.mastery
    after = records.service.condition_records.read_mastery("kp-synthetic", "v1")
    assert after == replace(before, self_reports=after.self_reports)
    names = {tool["function"]["name"] for tool in client.calls[0]["tools"]}
    assert not names & {"set_mastery", "delete_mastery", "mastery_grade"}


@pytest.mark.parametrize("kwargs", [{"course_id": "x"}, {"kp_id": "x"}])
async def test_read_rejects_half_point_identity(kwargs):
    result = await ReadStudentRecordsTool().execute(**kwargs)
    assert not result.success and "both" in result.content


@pytest.mark.parametrize("identity", ["", "unknown", "condition:-1", "condition:" + "9" * 30])
async def test_malformed_evidence_ids_are_fixed_not_found(records, identity):
    result = await DeleteRecordEvidenceTool().execute(evidence_id=identity)
    assert not result.success
    assert json.loads(result.content)["status"] == "not_found"


async def test_reads_and_deletes_do_not_run_synchronous_database_work_on_loop(records, monkeypatch):
    loop_thread = threading.get_ident()
    original = ConditionRecordStore.student_evidence
    original_delete = ConditionRecordStore.delete_evidence_by_student

    def checked(self, *args):
        assert threading.get_ident() != loop_thread
        return original(self, *args)

    monkeypatch.setattr(ConditionRecordStore, "student_evidence", checked)

    def checked_delete(self, *args):
        assert threading.get_ident() != loop_thread
        return original_delete(self, *args)

    monkeypatch.setattr(ConditionRecordStore, "delete_evidence_by_student", checked_delete)
    _, payload = await read(records)
    result = await DeleteRecordEvidenceTool().execute(
        evidence_id=payload["mastery"]["evidence"][0]["evidence_id"]
    )
    assert result.success


async def test_failed_read_or_delete_does_not_leak_exception_or_claim_success(records, monkeypatch):
    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("SYNTHETIC_PRIVATE_EXCEPTION")

    monkeypatch.setattr(TraitStore, "list_traits", fail)
    result = await ReadStudentRecordsTool().execute()
    assert not result.success and "SYNTHETIC_PRIVATE" not in result.content
    monkeypatch.setattr(TraitStore, "delete_by_student", fail)
    result = await DeleteLearningTraitTool().execute(trait_id=records.saved["id"])
    assert not result.success and "SYNTHETIC_PRIVATE" not in result.content
