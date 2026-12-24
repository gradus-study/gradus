"""Verifiable-only planning for the one-way point-record content migration."""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
from typing import Any

from deeptutor.learning.learning_ingest import IngestRequest, LearningEventValidator
from deeptutor.services.session.ports import SessionReadPort


class PointMigrationPlanner:
    @staticmethod
    async def plan(
        sources: list[dict[str, Any]],
        paths: dict[str, Any],
        turns: dict[tuple[str, str], Any],
        readers: Mapping[str, SessionReadPort],
        user_id: str,
        revocations: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        report: dict[str, Any] = {"accepted": [], "preserved": [], "conflicts": []}
        accepted: dict[tuple[str, str, str], dict[str, Any]] = {}
        revocation_sessions = {r["change"]["session_id"] for r in revocations or []}
        sessions = {session for session, _ in turns} | revocation_sessions
        session_rows = {
            session: {workspace: await reader.get_session(session)
                      for workspace, reader in readers.items()}
            for session in sorted(sessions)
        }
        report["session_workspaces"] = {
            session: [workspace for workspace, row in rows.items() if row is not None]
            for session, rows in session_rows.items()
        }
        verified: dict[tuple[str, str], list[str]] = {}
        for session, turn in turns:
            matches = []
            for workspace, reader in readers.items():
                original = await reader.get_turn(turn)
                session_row = session_rows[session][workspace]
                if (original and session_row and original.get("session_id") == session
                        and original.get("status") == "completed"
                        and not session_row.get("deleted_at")):
                    matches.append(workspace)
            verified[(session, turn)] = matches
            if len(matches) > 1:
                report["conflicts"].append({"reason": "ambiguous_original_workspace",
                    "session_id": session, "turn_id": turn, "workspaces": matches})
        for session, holders in report["session_workspaces"].items():
            if len(holders) > 1 and (session in revocation_sessions or any(
                context["status"] != "active" or context.get("deleted")
                for (s, _), context in turns.items() if s == session
            )):
                report["conflicts"].append({"reason": "ambiguous_revocation_workspace",
                    "session_id": session, "workspaces": holders})
        for admission in revocations or []:
            session = admission["change"]["session_id"]
            holders = report["session_workspaces"][session]
            if len(holders) == 1 and holders != [admission["workspace_id"]]:
                report["conflicts"].append({"reason": "revocation_workspace_mismatch",
                    "session_id": session, "admission_id": admission["admission_id"],
                    "workspace_id": admission["workspace_id"], "workspaces": holders})
        for source in sources:
            value = source["value"]
            path = paths.get(source["path_id"])
            reason = "missing_fields"
            if not isinstance(value, dict):
                report["preserved"].append({"reason": "missing_fields", "source": source})
                continue
            delivery = value.get("delivery") or {}
            session = value.get("session_id") or delivery.get("session_id") or ""
            turn = value.get("turn_id") or delivery.get("turn_id") or ""
            ref = (session, turn)
            context = turns.get(ref)
            if path and context and turn and session and not value.get("voided"):
                if context["status"] != "active" or context.get("deleted"):
                    reason = "revoked"
                elif (
                    context["course_id"] != path["course_id"]
                    or context["path_id"] != source["path_id"]
                ):
                    reason = "course_mismatch"
                elif not verified[ref]:
                    reason = "unverifiable_original"
                elif len(verified[ref]) > 1:
                    reason = "ambiguous_original_workspace"
                elif source["kp_id"] not in path["kp_ids"]:
                    reason = "outline_removed"
                else:
                    point = {
                        "kp_id": source["kp_id"],
                        "relation": value.get("relation")
                        or value.get("mode")
                        or ("teach" if source["field"] == "explained_objectives" else None),
                        "coverage": value.get("coverage"),
                        "learner_said": value.get("learner_said"),
                        "taught": value.get("taught") or value.get("explanation_quote"),
                    }
                    req = IngestRequest(
                        session_id=session,
                        turn_id=turn,
                        course_id=path["course_id"],
                        learner_message="",
                        user_id=user_id,
                        workspace_id=verified[ref][0],
                        candidate_kp_ids=frozenset(path["kp_ids"]),
                    )
                    valid = LearningEventValidator(req, None)._focus_valid(
                        {"kp_id": point["kp_id"]}, {"points": [point], "navigation": "continue"}
                    )
                    if valid:
                        timestamps = delivery.get("event_timestamp_range") or []
                        delivered = delivery.get(
                            "delivered_at", delivery.get("content_delivered_at")
                        )
                        if (
                            delivered is None
                            and isinstance(timestamps, list)
                            and timestamps
                            and all(
                                isinstance(t, (int, float))
                                and not isinstance(t, bool)
                                and math.isfinite(t)
                                for t in timestamps
                            )
                        ):
                            delivered = max(timestamps)
                        if (
                            not isinstance(delivered, (int, float))
                            or isinstance(delivered, bool)
                            or not math.isfinite(delivered)
                        ):
                            delivered = None
                        record = {
                            **point,
                            "workspace_id": verified[ref][0],
                            "path_id": source["path_id"],
                            "course_id": path["course_id"],
                            "session_id": session,
                            "turn_id": turn,
                            "message_id": context.get("message_id") or None,
                            "occurred_at": context["created_at"],
                            "delivered_at": delivered,
                            "delivery_ref_json": json.dumps(
                                delivery.get("delivery_ref", delivery), ensure_ascii=False
                            )
                            if delivery
                            else None,
                            "source_event_id": value.get("source_event_id"),
                        }
                        key = (session, turn, point["kp_id"])
                        if key in accepted and any(
                            accepted[key][k] != record[k]
                            for k in (
                                "relation",
                                "coverage",
                                "learner_said",
                                "taught",
                                "course_id",
                                "path_id",
                            )
                        ):
                            report["conflicts"].append(source)
                        else:
                            existing = accepted.setdefault(key, record)
                            if (
                                existing["delivered_at"] is None
                                and record["delivered_at"] is not None
                            ):
                                existing["delivered_at"] = record["delivered_at"]
                                existing["delivery_ref_json"] = record["delivery_ref_json"]
                        continue
            elif value.get("voided"):
                reason = "revoked"
            elif not context or not session or not turn:
                reason = "missing_original_reference"
            report["preserved"].append({"reason": reason, "source": source})
        report["accepted"] = list(accepted.values())
        return report
