"""Student-owned readings and immediate removals, without model calls or level edits."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from deeptutor.learning.condition_store import ConditionRecord, ConditionRecordStore
from deeptutor.learning.learner_record_sources import LearnerRecordSources
from deeptutor.learning.point_learning import PointLearningUnavailable
from deeptutor.learning.trait_store import TraitStore
from deeptutor.services.session.ports import session_source_reader

if TYPE_CHECKING:
    from deeptutor.learning.storage import LearningStore


class StudentRecords:
    """Use the installed account only; synchronous persistence stays off the event loop."""

    def __init__(self, store: LearningStore) -> None:
        self._store = store
        self._traits = TraitStore(store._db, scope=store.scope)
        self._conditions = ConditionRecordStore(store._db, scope=store.scope)

    async def read(
        self, *, course_id: str = "", kp_id: str = "", path_id: str = ""
    ) -> dict[str, Any]:
        payload = await asyncio.to_thread(self._read, course_id, kp_id, path_id)
        if not payload["traits"] and not payload["removed_traits"] and payload["mastery"] is None:
            return payload
        targets: dict[str, set[str]] = {}
        for trait in payload["traits"]:
            for item in trait["evidence"]:
                targets.setdefault(item["session_id"], set()).update(item["turn_ids"])
        masteries = (
            [payload["mastery"], *payload["mastery"]["historical_versions"]]
            if payload["mastery"] is not None
            else []
        )
        for mastery in masteries:
            for item in [*mastery["evidence"], *mastery["self_reports"]]:
                targets.setdefault(item["session_id"], set()).add(item["turn_id"])
        sources = LearnerRecordSources(
            await asyncio.to_thread(session_source_reader),
            self._store._application.record_detail_live_turns,
            target_turn_ids=targets,
        )
        for trait in payload["traits"]:
            live = []
            for item in trait["evidence"]:
                source = await sources.session(item["session_id"])
                rows = source[1] if source else []
                ids = set().union(*(row["turn_ids"] for row in rows))
                if not set(item["turn_ids"]) <= ids:
                    continue
                quote = item.get("learner_quote")
                if quote and not any(
                    item["quote_turn_id"] in row["turn_ids"] and quote in row["learner_quote"]
                    for row in rows
                ):
                    continue
                live.append(item)
            trait["evidence"] = live
            support = [
                item for item in live if item["role"] != "counterexample" and not item["excluded"]
            ]
            trait["last_supported_at"] = max(
                (item["occurred_at"] for item in support), default=None
            )
            trait["confidence"] = TraitStore.evidence_confidence(
                [item for item in live if not item["excluded"]],
                counterexample_searched=trait["counterexample_searched"],
            )
        payload["traits"] = [
            trait for trait in payload["traits"] if trait["last_supported_at"] is not None
        ]
        for mastery in masteries:
            live = []
            for item in mastery["evidence"]:
                source = await sources.turn(item["session_id"], item["turn_id"])
                if source is not None and item["learner_quote"] in source.student_message:
                    live.append(item)
            mastery["evidence"] = live
            records = [
                ConditionRecord(
                    **{field: item[field] for field in ConditionRecord.__dataclass_fields__}
                )
                for item in live
            ]
            attainments = ConditionRecordStore.condition_attainments(records)
            for condition in mastery["condition_views"]:
                number = condition["condition_number"]
                entries = [item for item in live if item["condition_number"] == number]
                condition.update(
                    attainment=attainments.get(number, "no_evidence"),
                    evidence_count=len(entries),
                    last_date=max((item["turn_date"] for item in entries), default=None),
                )
            live_reports = []
            for report in mastery["self_reports"]:
                source = await sources.turn(report["session_id"], report["turn_id"])
                if source is not None and report["learner_quote"] in source.student_message:
                    live_reports.append(report)
            mastery["self_reports"] = live_reports
        for removed in payload["removed_traits"]:
            for session in removed["sessions"]:
                source = await sources.live_session(session["session_id"])
                session["source_available"] = source is not None
        return payload

    def _read(self, course_id: str, kp_id: str, path_id: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "interpretation": "tentative",
            "traits": [],
            "removed_traits": [],
            "mastery": None,
            "temporary_points": [],
        }
        if not self._store._db.db_path.is_file():
            if course_id or path_id or kp_id:
                raise PointLearningUnavailable("Knowledge point unavailable")
            return payload
        payload["temporary_points"] = self._store._application.student_record_temporary_points()
        payload["traits"] = self._traits.list_traits()
        payload["removed_traits"] = self._traits.list_removals()
        for trait in payload["traits"]:
            trait.pop("user_id", None)
            for item in trait["evidence"]:
                item.pop("user_id", None)
                item["evidence_id"] = f"trait:{item.pop('id')}"
        for removed in payload["removed_traits"]:
            removed.pop("user_id", None)
        if (course_id or path_id) and kp_id:
            if path_id:
                if not any(
                    p["path_id"] == path_id and p["kp_id"] == kp_id
                    for p in payload["temporary_points"]
                ):
                    raise PointLearningUnavailable("Knowledge point unavailable")
                progress = self._store._application.student_record_temporary_progress(path_id)
            else:
                progress, _ = self._store._application.read_point_records(
                    course_id,
                    [kp_id],
                    user_id=self._store.scope.user_id,
                    workspace_id=self._store.scope.workspace_id,
                )
            point = next(
                (
                    point
                    for module in progress.modules
                    for point in module.knowledge_points
                    if point.id == kp_id
                ),
                None,
            )
            if point is None:
                raise PointLearningUnavailable("Knowledge point unavailable")
            version = point.objective_conditions_version or ""
            conditions = (
                point.objective_conditions if point.objective_conditions_status == "ok" else []
            )
            state = self._conditions.read_mastery(kp_id, version, conditions=conditions)
            evidence = self._conditions.student_evidence(kp_id, version) if conditions else []
            for item in evidence:
                item.pop("user_id")
                item.pop("workspace_id")
                item["evidence_id"] = f"condition:{item.pop('id')}"
            payload["mastery"] = {
                **asdict(state),
                "condition_views": [asdict(view) for view in state.condition_views],
                "course_id": course_id,
                "name": point.name,
                "evidence": evidence,
                "historical_versions": [],
            }
            for old_version in self._conditions.student_versions(kp_id):
                if old_version == version:
                    continue
                old_evidence = self._conditions.student_evidence(kp_id, old_version)
                for item in old_evidence:
                    item.pop("user_id")
                    item.pop("workspace_id")
                    item["evidence_id"] = f"condition:{item.pop('id')}"
                payload["mastery"]["historical_versions"].append(
                    {
                        "conditions_version": old_version,
                        "counts_toward_current_mastery": False,
                        "evidence": old_evidence,
                        "condition_views": [],
                        "self_reports": [],
                    }
                )
        return payload

    def delete_trait(self, trait_id: str, *, now: float) -> bool:
        if not self._store._db.db_path.is_file():
            return False
        return self._traits.delete_by_student(trait_id, now=now)

    def delete_evidence(self, evidence_id: str, *, now: float) -> bool:
        kind, _, number = evidence_id.partition(":")
        if kind not in {"trait", "condition"} or not number.isascii() or not number.isdecimal():
            return False
        if len(number) > 18 or not self._store._db.db_path.is_file():
            return False
        if kind == "trait":
            return self._traits.delete_evidence_by_student(int(number), now=now)
        return self._conditions.delete_evidence_by_student(int(number))
