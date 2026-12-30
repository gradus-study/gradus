"""Build the optional per-turn learner summary and its final readable pointers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from deeptutor.learning.recent_conversations import RecentConversation
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef


@dataclass(frozen=True)
class BuiltLearnerRecord:
    summary: dict[str, Any]
    entries: tuple[TurnRecordRef, ...]


class LearnerRecordBuilder:
    """Read facts only; related-condition matching is deliberately a separate reader."""

    def __init__(self, store: Any, records: Any) -> None:
        self._store = store
        self._records = records

    @staticmethod
    def _date(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, UTC).date().isoformat()

    async def build(
        self, *, snapshot: dict[str, Any] | None, course_name: str | None, session_id: str
    ) -> BuiltLearnerRecord:
        value, entries = await asyncio.to_thread(self._facts, snapshot, course_name)
        conversations = await RecentConversation.read_recent_conversations(
            current_session_id=session_id
        )
        for index, row in enumerate(conversations, 1):
            ref = f"c{index}"
            value["conversations"].append(
                {
                    "ref": ref,
                    "date": row.date,
                    "course_name": row.course_name,
                    "title": row.title,
                    "turn_count": row.turn_count,
                }
            )
            entries.append(
                TurnRecordRef(ref=ref, kind="conversation", source_session_id=row.session_id)
            )
        return BuiltLearnerRecord(value, tuple(entries))

    def _facts(
        self, snapshot: dict[str, Any] | None, course_name: str | None
    ) -> tuple[dict[str, Any], list[TurnRecordRef]]:
        value: dict[str, Any] = {
            "schema": "deeptutor.learner_record.v1",
            "mastery": [],
            "self_reports": [],
            "traits": [],
            "conversations": [],
            "truncated": False,
        }
        entries: list[TurnRecordRef] = []
        traits = (
            TraitStore(self._store._db, scope=self._store.scope).list_traits()
            if self._store.db_path.exists() else []
        )
        for index, trait in enumerate(traits, 1):
            ref = f"t{index}"
            value["traits"].append(
                {
                    "ref": ref,
                    "situation": trait["situation"],
                    "how_to_use": trait["tutor_use"],
                    "confidence": trait["confidence"],
                }
            )
            entries.append(TurnRecordRef(ref=ref, kind="trait", trait_id=trait["id"]))
        if snapshot is None or snapshot["status"] != "ready":
            return value, entries
        progress = self._store.load(snapshot["path_id"])
        if progress is None or progress.version != snapshot["path_revision"]:
            raise ValueError("Summary outline changed")
        points = {kp.id: kp for module in progress.modules for kp in module.knowledge_points}
        selected = [
            ("current", snapshot["current"]),
            *(("prerequisite", row) for row in snapshot["prerequisites"]),
            ("previous", snapshot["previous"]),
        ]
        reports_seen: set[tuple[str, str, str, str]] = set()
        self_reports: dict[str, Any] = {}
        for scope, point in selected:
            if point is None:
                continue
            kp = points[point["kp_id"]]
            version = kp.objective_conditions_version
            ready = kp.objective_conditions_status == "ok" and bool(version)
            if kp.id not in self_reports:
                self_reports[kp.id] = self._records.read_self_reports(kp.id)
            ref = f"m{len(value['mastery']) + 1}"
            value["mastery"].append(
                {
                    "ref": ref,
                    "scope": scope,
                    "course_name": course_name,
                    "knowledge_point_name": point["name"],
                    "status": point["mastery"]["status"] if ready else "unassessed",
                    "conditions": point["conditions"] if ready and scope == "current" else [],
                    "unresolved_misconceptions": (
                        self._misconceptions(kp.id, version or "", progress)
                        if ready and scope == "current" else []
                    ),
                    "is_reference_only": None,
                }
            )
            if ready:
                entries.append(
                    TurnRecordRef(
                        ref=ref, kind="mastery", path_id=progress.book_id, kp_id=kp.id,
                        conditions_version=version,
                    )
                )
            for report in self_reports[kp.id]:
                key = (kp.id, report.session_id, report.turn_id, report.learner_quote)
                if key in reports_seen:
                    continue
                reports_seen.add(key)
                value["self_reports"].append(
                    {
                        "ref": f"s{len(value['self_reports']) + 1}",
                        "text": report.learner_quote,
                        "source": kp.name,
                        "date": self._date(report.reported_at),
                        "provenance": "learner_self_report",
                        "is_evidence": False,
                    }
                )
        return value, entries

    def _misconceptions(self, kp_id: str, version: str, progress: Any) -> list[dict[str, str]]:
        misconceptions = self._records.open_misconceptions(kp_id, version)
        if not misconceptions:
            return []
        dates = {
            (row["session_id"], row["turn_id"]): self._date(row["occurred_at"])
            for row in progress._point_records
            if row["kp_id"] == kp_id
        }
        dates.update(
            {
                (row.session_id, row.turn_id): row.turn_date
                for row in self._records.records(kp_id, version)
            }
        )
        return [
            {"text": row["text"], "date": dates[(row["session_id"], row["turn_id"])]}
            for row in misconceptions
        ]

