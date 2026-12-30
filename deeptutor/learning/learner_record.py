"""Build the optional per-turn learner summary and its final readable pointers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from deeptutor.learning.condition_pair_repository import ConditionRef
from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.recent_conversations import RecentConversation
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef
from deeptutor.services.session.ports import session_reader


@dataclass(frozen=True)
class BuiltLearnerRecord:
    summary: dict[str, Any]
    entries: tuple[TurnRecordRef, ...]


class LearnerRecordBuilder:
    """Read facts and saved condition references without matching or changing mastery."""

    def __init__(self, store: Any, records: Any) -> None:
        self._store = store
        self._records = records
        self._sources: dict[str, list[dict[str, Any]]] = {}
        self._trait_checks: dict[str, bool] = {}
        self._report_times: dict[str, float] = {}
        self._related_refs: dict[str, ConditionRef] = {}

    @staticmethod
    def _date(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, UTC).date().isoformat()

    async def build(
        self, *, snapshot: dict[str, Any] | None, course_name: str | None, session_id: str
    ) -> BuiltLearnerRecord:
        value, entries = await asyncio.to_thread(self._facts, snapshot, course_name)
        live = await self._live_sources()
        self._filter_sources(value, live)
        await asyncio.to_thread(self._finalize_related, value, entries)
        retained = {
            row["ref"] for section in ("mastery", "traits") for row in value[section]
        }
        entries = [row for row in entries if row.ref in retained]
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

    async def _live_sources(self) -> set[tuple[str, str]]:
        """Independently verify every source, not just the five recent conversations."""
        pairs = {
            (row["session_id"], turn)
            for rows in self._sources.values()
            for row in rows
            for turn in row["turn_ids"]
        }
        if not pairs:
            return set()
        reader = await asyncio.to_thread(session_reader)
        sessions = sorted({session for session, _ in pairs})
        live = set()
        for start in range(0, len(sessions), 1000):
            summaries = await reader.get_session_summaries(sessions[start:start + 1000])
            for summary in summaries:
                session = summary["id"]
                if "deleted_at" not in summary or summary["deleted_at"] is not None:
                    continue
                messages = await reader.get_messages(session)
                students = {
                    str((message.get("metadata") or {}).get("turn_id") or "")
                    for message in messages if message["role"] == "user"
                }
                turns = {
                    str((message.get("metadata") or {}).get("turn_id") or "")
                    for message in messages if message["role"] in {"user", "assistant"}
                }
                for turn_id in turns:
                    if (session, turn_id) not in pairs:
                        continue
                    turn = await reader.get_turn(turn_id)
                    if turn is None or turn["session_id"] != session:
                        continue
                    if turn_id in students:
                        live.add((session, turn_id))
                        continue
                    # Regeneration reuses a question tagged with its original turn ID.
                    for message in messages:
                        if message["role"] != "assistant" or (
                            message.get("metadata") or {}
                        ).get("turn_id") != turn_id:
                            continue
                        branch = await reader.get_messages_for_context(
                            session, leaf_message_id=message["id"]
                        )
                        if any(row["role"] == "user" for row in branch):
                            live.add((session, turn_id))
                            break
        return live

    def _filter_sources(self, value: dict[str, Any], live: set[tuple[str, str]]) -> None:
        sources = {
            ref: [
                row for row in rows
                if any((row["session_id"], turn) in live for turn in row["turn_ids"])
            ]
            for ref, rows in self._sources.items()
        }
        traits = []
        for trait in value["traits"]:
            evidence = [row for row in sources[trait["ref"]] if not row["excluded"]]
            if not any(row["role"] != "counterexample" for row in evidence):
                continue
            stuck = {row["session_id"] for row in evidence if row["role"] == "support_stuck"}
            worked = {row["session_id"] for row in evidence if row["role"] == "support_worked"}
            trait["confidence"] = (
                "confirmed" if self._trait_checks[trait["ref"]]
                and any(a != b for a in stuck for b in worked)
                and not any(row["role"] == "counterexample" for row in evidence) else "weak"
            )
            traits.append(trait)
        value["traits"] = traits
        reports = [row for row in value["self_reports"] if sources[row["ref"]]]
        reports.sort(key=lambda row: self._report_times[row["ref"]], reverse=True)
        value["truncated"] |= len(reports) > 30
        value["self_reports"] = [
            {**row, "ref": f"s{index}"} for index, row in enumerate(reports[:30], 1)
        ]
        mastery = []
        related_count = 0
        for point in value["mastery"]:
            ref = point["ref"]
            if point["scope"] == "related":
                evidence = sources[ref]
                if not evidence or related_count == 3:
                    continue
                related_count += 1
                condition = point["conditions"][0]
                latest = ConditionRecordStore._latest_by_condition(evidence)[condition["condition_id"]]
                condition.update(
                    attainment=ConditionRecordStore._attainment(latest),
                    evidence_count=len(evidence),
                    last_date=max(row["turn_date"] for row in evidence),
                )
            elif ref in sources:
                mistakes = sorted(sources[ref], key=lambda row: row["at"], reverse=True)
                value["truncated"] |= len(mistakes) > 20
                point["unresolved_misconceptions"] = [
                    {"text": row["text"], "date": row["date"]} for row in mistakes[:20]
                ]
            mastery.append(point)
        value["mastery"] = mastery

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
            self._sources[ref] = trait["evidence"]
            self._trait_checks[ref] = trait["counterexample_searched"]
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
            if ready and scope == "current":
                self._collect_misconceptions(ref, kp.id, version or "", progress)
            value["mastery"].append(
                {
                    "ref": ref,
                    "scope": scope,
                    "course_name": course_name,
                    "knowledge_point_name": point["name"],
                    "status": point["mastery"]["status"] if ready else "unassessed",
                    "conditions": point["conditions"] if ready and scope == "current" else [],
                    "unresolved_misconceptions": [],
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
                report_ref = f"s{len(value['self_reports']) + 1}"
                self._sources[report_ref] = [
                    {"session_id": report.session_id, "turn_ids": [report.turn_id]}
                ]
                self._report_times[report_ref] = report.reported_at
                value["self_reports"].append(
                    {
                        "ref": report_ref,
                        "text": report.learner_quote,
                        "source": kp.name,
                        "date": self._date(report.reported_at),
                        "provenance": "learner_self_report",
                        "is_evidence": False,
                    }
                )
        current = snapshot["current"]
        if current is not None:
            self._related(value, progress.book_id, current["kp_id"])
        return value, entries

    def _related(self, value: dict[str, Any], path_id: str, kp_id: str) -> None:
        for row, evidence in self._store._application.read_related_conditions(path_id, kp_id):
            source = row.reference
            # Candidate keys are not issued refs: most will fail visibility or the cap.
            ref = f"related-{len(self._related_refs)}"
            self._related_refs[ref] = source
            self._sources[ref] = [{**item, "turn_ids": [item["turn_id"]]} for item in evidence]
            value["mastery"].append(
                {
                    "ref": ref,
                    "scope": "related",
                    "course_name": row.course_name,
                    "knowledge_point_name": row.knowledge_point_name,
                    "status": "unassessed",
                    "conditions": [
                        {
                            "condition_id": source.condition_id,
                            "text": row.condition_text,
                            "attainment": row.attainment,
                            "evidence_count": row.evidence_count,
                            "last_date": row.last_date,
                        }
                    ],
                    "unresolved_misconceptions": [],
                    "is_reference_only": True,
                }
            )

    def _finalize_related(self, value: dict[str, Any], entries: list[TurnRecordRef]) -> None:
        for index, point in enumerate(value["mastery"], 1):
            if point["scope"] != "related":
                continue
            source = self._related_refs[point["ref"]]
            mastery = self._records.read_mastery(source.kp_id, source.conditions_version).mastery
            ref = f"m{index}"
            point["ref"] = ref
            point["status"] = "partial" if mastery == "partially_mastered" else mastery
            entries.append(
                TurnRecordRef(
                    ref=ref,
                    kind="mastery",
                    path_id=source.path_id,
                    kp_id=source.kp_id,
                    conditions_version=source.conditions_version,
                    condition_id=source.condition_id,
                )
            )

    def _collect_misconceptions(
        self, ref: str, kp_id: str, version: str, progress: Any
    ) -> None:
        misconceptions = self._records.open_misconceptions(kp_id, version)
        if not misconceptions:
            return
        records = self._records.records(kp_id, version)
        times = {
            (row["session_id"], row["turn_id"]): row["occurred_at"]
            for row in progress._point_records
            if row["kp_id"] == kp_id
        }
        times.update(
            {
                (row.session_id, row.turn_id): row.turn_at
                for row in records
            }
        )
        dates = {
            (row.session_id, row.turn_id): row.turn_date
            for row in records
        }
        self._sources[ref] = [
            {
                **row, "turn_ids": [row["turn_id"]], "at": times[(row["session_id"], row["turn_id"])],
                "date": dates.get(
                    (row["session_id"], row["turn_id"]),
                    self._date(times[(row["session_id"], row["turn_id"])]),
                ),
            } for row in misconceptions
            if (row["session_id"], row["turn_id"]) in times
        ]
