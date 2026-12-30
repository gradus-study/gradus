"""Cursor projection of accepted point facts and scoped source revocations."""

from __future__ import annotations

from collections.abc import Iterable
import json
import sqlite3
from typing import Any

from deeptutor.learning.models import DeferredObjective, LearningProgress
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.teaching_repository import TeachingRepository


class TurnFocusProjection:
    @staticmethod
    def derive_cursor(progress: LearningProgress) -> str:
        """Derive the course cursor from surviving turn facts.

        Facts follow turn creation order, independently of delivery order; the latest
        qualifying turn wins. A backward jump overrides earlier completions, and a later
        complete main-explanation turn overrides that jump. A jump selects its target
        directly; "next" and a complete main explanation select the following point in
        outline order. Within a turn, navigation wins over completion; multiple complete
        main explanations select the point after the furthest explained point.

        With no qualifying facts the cursor is the first point. An empty outline returns
        no cursor (the empty string). Advancing past the end clamps to the final point.
        QA-only turns never move the cursor. Equal turn timestamps use the turn row's
        creation sequence, then session_id and turn_id. Imported facts without a surviving
        turn row use occurred_at and sequence zero. Unknown points are ignored.
        The store accepts one navigation per turn; replay keeps the first accepted fact.
        """
        ids = [
            kp.id
            for module in sorted(progress.modules, key=lambda item: item.order)
            for kp in module.knowledge_points
        ]
        if not ids:
            return ""
        locations = {kp_id: index for index, kp_id in enumerate(ids)}
        facts_by_turn: dict[tuple[float, int, str, str], list[dict[str, Any]]] = {}
        for record in progress._point_records:
            kp_id = str(record.get("kp_id") or "")
            entry_type = record.get("entry_type")
            if entry_type == "navigation" and kp_id in locations:
                kind = record.get("navigation")
                if kind in ("next", "jump"):
                    qualifies = True
                else:
                    qualifies = False
            elif (
                entry_type == "teaching_turn"
                and record.get("relation") == "teach"
                and record.get("coverage") == "complete"
                and kp_id in locations
            ):
                qualifies = True
            else:
                qualifies = False
            if qualifies:
                key = (
                    float(record.get("turn_created_at", record["occurred_at"])),
                    int(record.get("turn_order") or 0),
                    str(record.get("session_id") or ""),
                    str(record["turn_id"]),
                )
                facts_by_turn.setdefault(key, []).append(record)
        cursor = ids[0]
        for _, records in sorted(facts_by_turn.items()):
            navigations = [r for r in records if r.get("entry_type") == "navigation"]
            if navigations:
                fact = navigations[-1]
                index = locations[str(fact["kp_id"])]
                if fact["navigation"] == "next":
                    index = min(index + 1, len(ids) - 1)
                cursor = ids[index]
                continue
            furthest = max(locations[str(r["kp_id"])] for r in records)
            cursor = ids[min(furthest + 1, len(ids) - 1)]
        return cursor

    @classmethod
    def project_cursor(cls, progress: LearningProgress) -> None:
        """Populate legacy in-memory cursor fields from point facts for existing readers."""
        for kp_id, previous in progress._navigation_deferred_before.items():
            if previous is None:
                progress.deferred_objectives.pop(kp_id, None)
            else:
                progress.deferred_objectives[kp_id] = previous
        progress._navigation_deferred_before = {}
        ids = {point.id for module in progress.modules for point in module.knowledge_points}
        for record in progress._point_records:
            if record["entry_type"] != "navigation" or record["navigation"] != "next":
                continue
            kp_id = record["kp_id"]
            if kp_id not in ids:
                continue
            if kp_id not in progress._navigation_deferred_before:
                progress._navigation_deferred_before[kp_id] = progress.deferred_objectives.get(
                    kp_id
                )
            progress.deferred_objectives[kp_id] = DeferredObjective(
                knowledge_point_id=kp_id,
                note=record.get("note") or "next",
                created_at=record["occurred_at"],
            )
        cursor = cls.derive_cursor(progress)
        for module in sorted(progress.modules, key=lambda item: item.order):
            for index, point in enumerate(module.knowledge_points):
                if point.id == cursor:
                    progress.current_module_id = module.id
                    progress.current_kp_index = index
                    return
        progress.current_module_id = ""
        progress.current_kp_index = 0

    @classmethod
    def apply(
        cls,
        conn: sqlite3.Connection,
        *,
        user_id: str,
        workspace_id: str,
        path_id: str,
        session_id: str,
        turn_id: str,
        points: list[dict[str, Any]],
        navigation: str,
        now: float,
        changed: bool = True,
    ) -> str:
        repo = TeachingRepository(conn)
        progress = PathRepository(conn).load(path_id, user_id=user_id, workspace_id=workspace_id)
        if progress is None:
            return "ignored"
        # Only the first main item can navigate, even if it disappeared from the outline.
        main = next((p for p in points if p["relation"] == "teach"), None)
        if main and main["kp_id"] not in {
            kp.id for module in progress.modules for kp in module.knowledge_points
        }:
            main = None
        if main:
            turn = repo.point_turn_context(session_id, turn_id)
            if turn is not None and navigation in ("next", "return", "new_topic"):
                changed |= repo.append_navigation(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    course_id=turn["course_id"],
                    path_id=path_id,
                    kp_id=main["kp_id"],
                    session_id=session_id,
                    turn_id=turn_id,
                    navigation="next" if navigation == "next" else "jump",
                    occurred_at=turn["created_at"],
                    created_at=now,
                )
        if not changed:
            return "ignored"
        repo.project_points(progress, user_id=user_id, workspace_id=workspace_id)
        cls._save(
            conn,
            path_id=path_id,
            progress=progress,
            revision=progress.version,
            now=now,
            event_type="progress.turn_focus",
            session_id=session_id,
            turn_id=turn_id,
            record={"point": main, "navigation": navigation},
        )
        return "teach" if main else "qa"

    @staticmethod
    def _save(
        conn: sqlite3.Connection,
        *,
        path_id: str,
        progress: LearningProgress,
        revision: int,
        now: float,
        event_type: str,
        record: dict[str, Any],
        session_id: str,
        turn_id: str,
    ) -> None:
        repo = PathRepository(conn)
        cursor = repo.focus_save_update_paths(
            (
                repo._progress_payload(progress, revision + 1, now),
                revision + 1,
                now,
                path_id,
                revision,
            )
        )
        if cursor.rowcount != 1:
            raise sqlite3.OperationalError("Point cursor revision conflict")
        repo.focus_save_insert_events(
            (
                path_id,
                revision + 1,
                event_type,
                json.dumps(record, ensure_ascii=False),
                session_id,
                turn_id,
                now,
            )
        )

    @classmethod
    def revoke(
        cls,
        conn: sqlite3.Connection,
        *,
        turn_ids: Iterable[str],
        now: float,
        session_id: str,
        user_id: str,
        workspace_id: str,
        message_ids: Iterable[str] = (),
        change_event_id: str = "",
    ) -> list[str]:
        user, workspace = user_id, workspace_id
        repo = TeachingRepository(conn)
        paths, turns = repo.revoke_points(
            user_id=user,
            workspace_id=workspace,
            session_id=session_id,
            turn_ids=turn_ids,
            message_ids=message_ids,
            change_event_id=change_event_id,
            now=now,
        )
        from deeptutor.learning.condition_store import ConditionRecordStore

        removed = PathRepository(conn).prune_off_course(
            user_id=user, workspace_id=workspace, now=now
        )
        ConditionRecordStore.delete_points_in(
            conn, user_id=user, workspace_id=workspace, point_ids=removed
        )
        for path_id in paths:
            stored = PathRepository(conn).load(path_id, project=False)
            if stored is None or stored.off_course:
                continue
            progress = PathRepository(conn).load(path_id, user_id=user, workspace_id=workspace)
            cls._save(
                conn,
                path_id=path_id,
                progress=progress,
                revision=progress.version,
                now=now,
                event_type="progress.turn_focus_revoked",
                record={"turns": sorted(turns)},
                session_id=session_id,
                turn_id="",
            )
        from deeptutor.learning.record_cleanup import RecordCleanup
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        TurnRecordRepository(conn).revoke_turns(user_id=user, session_id=session_id, turn_ids=turns)
        RecordCleanup(conn).prune_sources(user_id=user)
        return sorted(paths)


apply_turn_focus = TurnFocusProjection.apply
revoke_turn_focus = TurnFocusProjection.revoke
