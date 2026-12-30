"""Judge one learning turn against its knowledge points' objective conditions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import html
import json
import time
from typing import Any, Callable, Sequence

from deeptutor.learning.condition_store import (
    ConditionRecord,
    ConditionRecordStore,
    SelfReport,
)
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.earlier_turns import EarlierTurn, EarlierTurnReader
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.prompts import LearningPrompts, strip_source_comments
from deeptutor.learning.service import LearningService
from deeptutor.runtime.agentic import LLMClientConfig, build_completion_kwargs, build_openai_client
from deeptutor.runtime.agentic.messages import assistant_message_with_tool_calls
from deeptutor.runtime.agentic.tool_call_stream import ToolCallAccumulator
from deeptutor.services.llm import get_llm_config
from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope

READ_TURN_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_turn",
        "description": "Read a student's earlier turn and the tutor reply before it.",
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "turn_id": {"type": "string"},
            },
            "required": ["session_id", "turn_id"],
            "additionalProperties": False,
        },
    },
}


class JudgementError(RuntimeError):
    """Base class for a failed judgment that must not persist evidence."""


class JudgementFormatError(JudgementError):
    """The provider response was missing or malformed."""


class JudgementTimeoutError(JudgementError):
    """The model did not finish within the configured deadline."""


class TooManyToolRoundsError(JudgementError):
    """The model requested a fifth round of earlier-turn reads."""


class JudgementModelError(JudgementError):
    """The configured provider could not complete the judgment."""


@dataclass(frozen=True)
class PointJudgementOutcome:
    knowledge_point_id: str
    status: str
    mastery_before: str
    mastery_after: str
    accepted_entries: int
    rejected_entries: int
    calibration: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class JudgementOutcome:
    points: tuple[PointJudgementOutcome, ...]
    tool_rounds: int
    revised_earlier_turn: bool
    starting_characters: int
    elapsed_seconds: float
    estimated_tokens: int
    usage_source: str
    cost_usd: float | None = None


@dataclass
class _ModelResult:
    text: str
    read_turns: dict[tuple[str, str], EarlierTurn]
    tool_rounds: int
    estimated_tokens: int
    cost_usd: float | None = None


class MasteryJudge:
    """Run a private, non-streaming judgment and persist only verified evidence."""

    def __init__(
        self,
        learning: LearningService,
        *,
        clock: Callable[[], float] = time.time,
        timeout: float = 300.0,
        max_tokens: int = 6000,
    ) -> None:
        self._learning = learning
        self._clock = clock
        self._timeout = timeout
        self._max_tokens = max_tokens
        self.measurements: dict[str, Any] = {}

    async def judge_turn(
        self,
        *,
        path_id: str,
        session_id: str,
        turn_id: str,
        kp_ids: Sequence[str],
    ) -> JudgementOutcome:
        started = time.monotonic()
        if not ObjectiveConditions.enabled():
            return JudgementOutcome((), 0, False, 0, time.monotonic() - started, 0, "disabled")
        current = await EarlierTurnReader.read_for_judgement(session_id, turn_id)
        if current is None:
            raise JudgementFormatError("Current turn is unavailable")
        progress = self._learning._store._application.learning_job_progress(path_id)
        if progress is None:
            raise JudgementFormatError("Learning path is unavailable")
        requested = set(str(item) for item in kp_ids)
        points = [
            (module, point)
            for module in progress.modules
            for point in module.knowledge_points
            if point.id in requested
        ]
        if len(points) != len(requested):
            raise JudgementFormatError("A requested knowledge point is unavailable")

        course = CourseStore(self._learning._store).course_for_path(path_id)
        course_name = course.canonical_name if course else ""
        store = self._learning.condition_records
        state_before = {
            point.id: store.read_mastery(
                point.id,
                point.objective_conditions_version or "",
                conditions=[str(index) for index in range(1, len(point.objective_conditions) + 1)],
            )
            for _, point in points
            if point.objective_conditions
        }
        missing = [point.id for _, point in points if not point.objective_conditions]
        ready = [(module, point) for module, point in points if point.objective_conditions]
        if not ready:
            outcomes = tuple(
                PointJudgementOutcome(
                    item, "missing_conditions", "unassessed", "unassessed", 0, 0, ()
                )
                for item in missing
            )
            return JudgementOutcome(
                outcomes, 0, False, 0, time.monotonic() - started, 0, "estimated_tokens"
            )

        points_xml = self._render_points(ready, course_name, path_id, store)
        turn_xml = self._render_turn(current)
        prompts = LearningPrompts.section("mastery_judgement", "en")
        system = strip_source_comments(str(prompts["system"]))
        user = str(prompts["user"]).format(points=points_xml, turn=turn_xml)
        starting_chars = len(system) + len(user)
        self.measurements = {"starting_characters": starting_chars}
        try:
            result = await asyncio.wait_for(
                self._call_model(system, user, current, ready, store, path_id),
                timeout=self._timeout,
            )
        except TimeoutError as exc:
            raise JudgementTimeoutError("Mastery judgment timed out") from exc
        except JudgementError:
            raise
        except Exception as exc:
            raise JudgementModelError("Mastery judgment provider failed") from exc
        if not ObjectiveConditions.enabled():
            return JudgementOutcome((), 0, False, 0, time.monotonic() - started, 0, "disabled")
        parsed = self._parse_output(
            result.text,
            {point.id: len(point.objective_conditions) for _, point in ready},
        )
        rejected: dict[str, int] = {point.id: 0 for _, point in ready}
        accepted: dict[str, int] = {point.id: 0 for _, point in ready}
        revised = False
        outcomes: list[PointJudgementOutcome] = []
        now = self._clock()

        for module, point in ready:
            kp_id = point.id
            version = point.objective_conditions_version or ""
            condition_numbers = [
                str(index) for index in range(1, len(point.objective_conditions) + 1)
            ]
            records = store.records(kp_id, version)
            similarity_application = self._learning._store._application
            evidenced_before = similarity_application.condition_evidence_numbers(
                path_id, kp_id, version
            )
            calibration_before = self._condition_statuses(records, point.objective_conditions)
            raw_point = next(item for item in parsed["points"] if item["kp_id"] == kp_id)
            existing_ideas = {
                str(item["text"]) for item in store.open_misconceptions(kp_id, version)
            }
            if {str(item["text"]) for item in raw_point["open_misconceptions"]} != existing_ideas:
                raise JudgementFormatError("Open misconception list is incomplete")
            point_records: list[ConditionRecord] = []
            for entry in raw_point["criteria"]:
                if entry["verdict"] == "no_evidence":
                    if entry.get("turn_id") is not None or entry.get("session_id") is not None:
                        source_key = (
                            str(entry.get("session_id") or ""),
                            str(entry.get("turn_id") or ""),
                        )
                        if not all(source_key) or source_key not in result.read_turns:
                            rejected[kp_id] += 1
                            continue
                        store.replace_condition(
                            None,
                            knowledge_point_id=kp_id,
                            conditions_version=version,
                            condition_number=str(entry["index"]),
                            session_id=source_key[0],
                            turn_id=source_key[1],
                            conditions=condition_numbers,
                            now=now,
                            judgement_source=(session_id, turn_id),
                        )
                        revised = True
                    continue
                source_key = (
                    session_id if entry["session_id"] is None else str(entry["session_id"]),
                    turn_id if entry["turn_id"] is None else str(entry["turn_id"]),
                )
                source_turn = (
                    current
                    if source_key == (session_id, turn_id)
                    else result.read_turns.get(source_key)
                )
                quote = entry["quote"]
                if (
                    source_turn is None
                    or not isinstance(quote, str)
                    or not quote
                    or quote not in source_turn.student_message
                ):
                    rejected[kp_id] += 1
                    continue
                number = str(entry["index"])
                condition = point.objective_conditions[entry["index"] - 1]
                record = self._make_record(
                    kp_id, version, number, condition, entry, quote, source_turn, now
                )
                if source_key == (session_id, turn_id):
                    point_records.append(record)
                else:
                    store.replace_condition(
                        record,
                        knowledge_point_id=kp_id,
                        conditions_version=version,
                        condition_number=number,
                        session_id=source_key[0],
                        turn_id=source_key[1],
                        conditions=condition_numbers,
                        now=now,
                        judgement_source=(session_id, turn_id),
                    )
                    revised = True
                accepted[kp_id] += 1

            store.replace_turn(
                point_records,
                conditions=condition_numbers,
                now=now,
                knowledge_point_id=kp_id,
                conditions_version=version,
                session_id=session_id,
                turn_id=turn_id,
            )
            if evidenced_before is not None:
                evidenced_after = similarity_application.condition_evidence_numbers(
                    path_id, kp_id, version
                )
                if evidenced_after is not None:
                    similarity_application.record_first_condition_evidence(
                        path_id, kp_id, version, evidenced_after - evidenced_before
                    )
            for report in parsed["self_reports"]:
                if (
                    report["kp_id"] == kp_id
                    and report["quote"] in current.student_message
                    and (
                        report["index"] is None
                        or 1 <= report["index"] <= len(point.objective_conditions)
                    )
                ):
                    store.add_self_report(
                        SelfReport(
                            kp_id,
                            str(report["index"]) if report["index"] is not None else None,
                            report["quote"],
                            session_id,
                            turn_id,
                            now,
                        )
                    )
            for entry in raw_point["criteria"]:
                idea = entry.get("misconception")
                if entry["verdict"] == "not_met" and isinstance(idea, str) and idea.strip():
                    quote = entry["quote"]
                    if isinstance(quote, str) and quote in current.student_message:
                        store.record_misconception(
                            knowledge_point_id=kp_id,
                            conditions_version=version,
                            text=idea.strip(),
                            session_id=session_id,
                            turn_id=turn_id,
                        )
            open_texts = {item["text"] for item in store.open_misconceptions(kp_id, version)}
            for idea in raw_point["open_misconceptions"]:
                if idea["status"] == "corrected" and idea["text"] in open_texts:
                    store.correct_misconception(
                        knowledge_point_id=kp_id,
                        conditions_version=version,
                        text=idea["text"],
                        corrected_at=now,
                        corrected_session_id=session_id,
                        corrected_turn_id=turn_id,
                    )
            for entry in raw_point["criteria"]:
                if entry["verdict"] == "met" and entry.get("corrects") in open_texts:
                    store.correct_misconception(
                        knowledge_point_id=kp_id,
                        conditions_version=version,
                        text=entry["corrects"],
                        corrected_at=now,
                        corrected_session_id=session_id,
                        corrected_turn_id=turn_id,
                    )
            after = store.read_mastery(kp_id, version, conditions=condition_numbers)
            calibration = tuple(
                {
                    "index": index,
                    "before": calibration_before[index],
                    "this_turn": self._turn_result(raw_point["criteria"], index),
                    "prediction_missed": calibration_before[index] == "met"
                    and self._turn_result(raw_point["criteria"], index) == "not_met",
                }
                for index in range(1, len(point.objective_conditions) + 1)
            )
            outcomes.append(
                PointJudgementOutcome(
                    kp_id,
                    "judged",
                    state_before[kp_id].mastery,
                    after.mastery,
                    accepted[kp_id],
                    rejected[kp_id],
                    calibration,
                )
            )
        outcomes.extend(
            PointJudgementOutcome(item, "missing_conditions", "unassessed", "unassessed", 0, 0, ())
            for item in missing
        )
        return JudgementOutcome(
            tuple(outcomes),
            result.tool_rounds,
            revised,
            starting_chars,
            time.monotonic() - started,
            result.estimated_tokens,
            "estimated_tokens",
            result.cost_usd,
        )

    async def _call_model(
        self,
        system: str,
        user: str,
        current: EarlierTurn,
        points: list[tuple[Any, Any]],
        store: ConditionRecordStore,
        path_id: str,
    ) -> _ModelResult:
        with task_llm_scope(TaskKind.MASTERY_JUDGEMENT) as config:
            config = config or get_llm_config()
            if not str(config.model or "").strip():
                raise JudgementModelError("No model configured for mastery judgment")
            client_config = LLMClientConfig(
                binding=getattr(config, "binding", None) or "openai",
                model=config.model,
                api_key=getattr(config, "api_key", None),
                base_url=getattr(config, "base_url", None),
                api_version=getattr(config, "api_version", None),
                extra_headers=getattr(config, "extra_headers", None) or None,
                reasoning_effort=getattr(config, "reasoning_effort", None),
                wire_api=getattr(config, "wire_api", None) or "auto",
                api_format=getattr(config, "api_format", None) or "auto",
            )
            client = build_openai_client(client_config)
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]
            read_turns: dict[tuple[str, str], EarlierTurn] = {}
            tool_rounds = 0
            text = ""
            input_chars = 0
            output_chars = 0
            cost_usd: float | None = 0.0
            while True:
                input_chars += len(json.dumps(messages, ensure_ascii=False))
                self.measurements["estimated_tokens"] = max(
                    1, (input_chars + output_chars + 3) // 4
                )
                response = await client.chat.completions.create(
                    model=config.model,
                    messages=messages,
                    tools=[READ_TURN_SCHEMA],
                    tool_choice="auto",
                    stream=True,
                    **build_completion_kwargs(
                        temperature=float(getattr(config, "temperature", 0.2) or 0.2),
                        model=config.model,
                        binding=client_config.binding,
                        reasoning_effort=client_config.reasoning_effort,
                        max_tokens=int(getattr(config, "max_tokens", None) or self._max_tokens),
                    ),
                )
                text_parts: list[str] = []
                accumulator = ToolCallAccumulator()
                final_usage = None
                truncated = False
                try:
                    async for chunk in response:
                        final_usage = getattr(chunk, "usage", None) or final_usage
                        choices = getattr(chunk, "choices", None) or []
                        if not choices:
                            continue
                        truncated |= getattr(choices[0], "finish_reason", None) == "length"
                        delta = getattr(choices[0], "delta", None)
                        if delta is None:
                            continue
                        content = getattr(delta, "content", None)
                        if content:
                            text_parts.append(str(content))
                            output_chars += len(str(content))
                            self.measurements["estimated_tokens"] = max(
                                1, (input_chars + output_chars + 3) // 4
                            )
                        for call in getattr(delta, "tool_calls", None) or []:
                            accumulator.feed(call)
                finally:
                    closer = getattr(response, "close", None)
                    if callable(closer):
                        close_result = closer()
                        if asyncio.iscoroutine(close_result):
                            await close_result
                text = "".join(text_parts)
                calls = accumulator.collected()
                reported_cost = getattr(final_usage, "cost", None)
                cost_usd = (
                    cost_usd + float(reported_cost)
                    if cost_usd is not None and isinstance(reported_cost, (int, float))
                    else None
                )
                self.measurements["cost_usd"] = cost_usd
                if truncated:
                    raise JudgementFormatError("Model judgment was truncated")
                if not calls:
                    if not text.strip():
                        raise JudgementFormatError("Model returned an empty judgment")
                    break
                tool_rounds += 1
                self.measurements["tool_rounds"] = tool_rounds
                if tool_rounds > 4:
                    raise TooManyToolRoundsError("Model requested more than four read rounds")
                messages.append(assistant_message_with_tool_calls(text, calls))
                replies = await asyncio.gather(
                    *(
                        self._read_call(
                            call,
                            current,
                            self._allowed_turns(path_id, points, store),
                            read_turns,
                        )
                        for call in calls
                    )
                )
                messages.extend(replies)
            estimated_tokens = max(1, (input_chars + output_chars + 3) // 4)
            return _ModelResult(text, read_turns, tool_rounds, estimated_tokens, cost_usd)

    async def _read_call(
        self,
        call: dict[str, Any],
        current: EarlierTurn,
        allowed: set[tuple[str, str]],
        read_turns: dict[tuple[str, str], EarlierTurn],
    ) -> dict[str, Any]:
        name = call.get("name")
        call_id = str(call.get("id") or "")
        try:
            arguments = json.loads(call.get("arguments") or "{}")
            if name != "read_turn" or not isinstance(arguments, dict):
                raise ValueError("unknown tool")
            session_id, turn_id = (
                str(arguments.get("session_id") or ""),
                str(arguments.get("turn_id") or ""),
            )
            if not session_id or not turn_id:
                raise ValueError("missing turn identifier")
            if (session_id, turn_id) == (current.session_id, current.turn_id):
                turn = current
            else:
                if (session_id, turn_id) not in allowed:
                    raise ValueError("turn is not listed in the learning record")
                turn = await EarlierTurnReader.read_for_judgement(session_id, turn_id)
            if turn is None:
                raise ValueError("turn is unavailable")
            read_turns[(session_id, turn_id)] = turn
            payload = {
                "session_id": session_id,
                "turn_id": turn_id,
                "student": turn.student_message,
                "tutor": turn.tutor_reply,
            }
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            payload = {"error": str(exc)}
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(payload, ensure_ascii=False),
        }

    def _render_points(
        self,
        points: list[tuple[Any, Any]],
        course_name: str,
        path_id: str,
        store: ConditionRecordStore,
    ) -> str:
        rendered: list[str] = []
        for module, point in points:
            version = point.objective_conditions_version or ""
            records = store.records(point.id, version)
            history = self._learning_records(path_id, point.id)
            criteria = "\n".join(
                f'<criterion index="{index}">{self._xml(condition)}</criterion>'
                for index, condition in enumerate(point.objective_conditions, 1)
            )
            summary = "".join(
                f'<criterion_summary index="{self._xml(number)}" count="{item["count"]}" '
                f'dates="{self._xml(", ".join(item["dates"]))}" />'
                for number, item in store.evidence_summary(point.id, version).items()
            )
            record_text = "\n".join(
                "<entry>"
                f"<index>{self._xml(row.condition_number)}</index>"
                f"<verdict>{self._xml(row.result)}</verdict>"
                f"<independent>{self._xml(row.independent or '')}</independent>"
                f"<session_id>{self._xml(row.session_id)}</session_id>"
                f"<turn_id>{self._xml(row.turn_id)}</turn_id>"
                f"<date>{self._xml(row.turn_date)}</date>"
                f"<evidence>{self._xml(row.evidence_description)}</evidence>"
                "</entry>"
                for row in records
            )
            misconception_text = "\n".join(
                "<idea>"
                f"<text>{self._xml(item['text'])}</text>"
                f"<session_id>{self._xml(item['session_id'])}</session_id>"
                f"<turn_id>{self._xml(item['turn_id'])}</turn_id>"
                "</idea>"
                for item in store.open_misconceptions(point.id, version)
            )
            learning_text = "\n".join(
                "<entry>"
                f"<session_id>{self._xml(row.get('session_id'))}</session_id>"
                f"<turn_id>{self._xml(row.get('turn_id'))}</turn_id>"
                f"<date>{self._xml(self._date(row.get('occurred_at')))}</date>"
                f"<student>{self._xml(row.get('learner_said') or '')}</student>"
                f"<tutor>{self._xml(row.get('taught') or '')}</tutor>"
                "</entry>"
                for row in history
                if row.get("entry_type") == "teaching_turn"
            )
            rendered.append(
                f'<point kp_id="{self._xml(point.id)}">'
                f"<knowledge_point><id>{self._xml(point.id)}</id>"
                f"<name>{self._xml(point.name)}</name><course>{self._xml(course_name)}</course>"
                f"<learning_goal>{self._xml(point.learning_objective or '')}</learning_goal>"
                f"<condition_owner>{self._xml(point.name)}</condition_owner></knowledge_point>"
                f"<criteria>{criteria}</criteria><record>{summary}{record_text}</record>"
                f"<open_misconceptions>{misconception_text}</open_misconceptions>"
                f"<learning_record>{learning_text}</learning_record></point>"
            )
        return "<points>\n" + "\n".join(rendered) + "\n</points>"

    def _render_turn(self, turn: EarlierTurn) -> str:
        tutor = turn.tutor_reply if turn.tutor_reply else "(empty)"
        student = turn.student_message or "(empty)"
        return (
            "<turn>"
            f"<session_id>{self._xml(turn.session_id)}</session_id>"
            f"<turn_id>{self._xml(turn.turn_id)}</turn_id>"
            f"<date>{self._xml(self._date(turn.turn_at))}</date>"
            f"<tutor>{self._xml(tutor)}</tutor>"
            f"<student>{self._xml(student)}</student>"
            "</turn>"
        )

    def _learning_records(self, path_id: str, point_id: str) -> list[dict[str, Any]]:
        off_course_rows = self._learning._store._application.read_off_course_point_records(
            path_id, point_id
        )
        if off_course_rows:
            return off_course_rows
        course = CourseStore(self._learning._store).course_for_path(path_id)
        if course is None:
            return []
        page_entries: list[tuple[dict[str, Any], ...]] = []
        before = None
        while True:
            page = self._learning.read_point_learning_record(
                course.course_id, point_id, before=before, limit=100
            )
            page_entries.append(page.entries)
            if page.next_before is None:
                break
            before = page.next_before
        return [entry for batch in reversed(page_entries) for entry in batch]

    def _allowed_turns(
        self, path_id: str, points: list[tuple[Any, Any]], store: ConditionRecordStore
    ) -> set[tuple[str, str]]:
        allowed: set[tuple[str, str]] = set()
        for _, point in points:
            allowed.update(
                (row.session_id, row.turn_id)
                for row in store.records(point.id, point.objective_conditions_version or "")
            )
            for row in self._learning_records(path_id, point.id):
                allowed.add((str(row["session_id"]), str(row["turn_id"])))
        return allowed

    def _parse_output(self, text: str, kp_counts: dict[str, int]) -> dict[str, Any]:
        try:
            data = json.loads(text)
        except (TypeError, json.JSONDecodeError) as exc:
            raise JudgementFormatError("Model output is not JSON") from exc
        if not isinstance(data, dict) or not isinstance(data.get("points"), list):
            raise JudgementFormatError("Model output has no points list")
        returned = [item.get("kp_id") for item in data["points"] if isinstance(item, dict)]
        kp_ids = list(kp_counts)
        if returned != kp_ids or len(set(returned)) != len(kp_ids):
            raise JudgementFormatError("Model output must contain every point exactly once")
        if not isinstance(data.get("self_reports"), list):
            raise JudgementFormatError("Model output has no self_reports list")
        for point in data["points"]:
            criteria = point.get("criteria")
            misconceptions = point.get("open_misconceptions")
            if not isinstance(criteria, list) or not isinstance(misconceptions, list):
                raise JudgementFormatError("Point output is incomplete")
            seen: set[int] = set()
            for entry in criteria:
                if not isinstance(entry, dict) or type(entry.get("index")) is not int:
                    raise JudgementFormatError("Criterion output is malformed")
                if not 1 <= entry["index"] <= kp_counts[point["kp_id"]]:
                    raise JudgementFormatError("Criterion index is out of range")
                seen.add(entry["index"])
                if entry.get("verdict") not in {"met", "not_met", "no_evidence"}:
                    raise JudgementFormatError("Unknown criterion verdict")
                if entry.get("verdict") == "met" and type(entry.get("independent")) is not bool:
                    raise JudgementFormatError("Met criteria require an independent boolean")
                if entry.get("session_id") is not None and not isinstance(entry["session_id"], str):
                    raise JudgementFormatError("Invalid session_id")
                if entry.get("turn_id") is not None and not isinstance(entry["turn_id"], str):
                    raise JudgementFormatError("Invalid turn_id")
                if entry.get("verdict") != "no_evidence" and not all(
                    isinstance(entry.get(key), str) and entry[key].strip()
                    for key in ("quote", "evidence", "next_check")
                ):
                    raise JudgementFormatError("Evidence fields are incomplete")
                if entry.get("verdict") == "no_evidence" and any(
                    entry.get(key) is not None for key in ("quote", "evidence", "next_check")
                ):
                    raise JudgementFormatError("No-evidence entries must have null evidence fields")
                if entry.get("verdict") == "not_met" and entry.get("independent") is not None:
                    raise JudgementFormatError("Not-met entries cannot be independent")
                if entry.get("verdict") == "no_evidence" and entry.get("independent") is not None:
                    raise JudgementFormatError("No-evidence entries cannot be independent")
                if (
                    entry.get("verdict") != "no_evidence"
                    and entry.get("session_id") is not None
                    and entry.get("turn_id") is None
                ):
                    raise JudgementFormatError("Earlier-turn evidence needs both identifiers")
                if (
                    entry.get("verdict") != "no_evidence"
                    and entry.get("turn_id") is not None
                    and entry.get("session_id") is None
                ):
                    raise JudgementFormatError("Earlier-turn evidence needs both identifiers")
            if seen != set(range(1, kp_counts[point["kp_id"]] + 1)):
                raise JudgementFormatError("Model output is missing a criterion")
            for idea in misconceptions:
                if (
                    not isinstance(idea, dict)
                    or not isinstance(idea.get("text"), str)
                    or idea.get("status") not in {"corrected", "still_present", "no_evidence"}
                ):
                    raise JudgementFormatError("Misconception status is malformed")
            for report in data["self_reports"]:
                if (
                    not isinstance(report, dict)
                    or not all(isinstance(report.get(key), str) for key in ("kp_id", "quote"))
                    or "index" not in report
                ):
                    raise JudgementFormatError("Self-report is malformed")
                if report["kp_id"] not in kp_counts or (
                    report.get("index") is not None
                    and (
                        type(report["index"]) is not int
                        or not 1 <= report["index"] <= kp_counts[report["kp_id"]]
                    )
                ):
                    raise JudgementFormatError("Self-report point or index is invalid")
        return data

    def _make_record(
        self,
        kp_id: str,
        version: str,
        number: str,
        condition: str,
        entry: dict[str, Any],
        quote: str,
        turn: EarlierTurn,
        assessed_at: float,
    ) -> ConditionRecord:
        verdict = entry["verdict"]
        return ConditionRecord(
            kp_id,
            version,
            number,
            condition,
            verdict,
            ("independent" if entry["independent"] else "prompted") if verdict == "met" else None,
            quote,
            entry["evidence"],
            turn.session_id,
            turn.turn_id,
            self._date(turn.turn_at),
            turn.turn_at,
            assessed_at,
            entry["next_check"],
            entry.get("misconception") if verdict == "not_met" else None,
        )

    @staticmethod
    def _condition_statuses(
        records: list[ConditionRecord], conditions: list[str]
    ) -> dict[int, str]:
        latest: dict[str, ConditionRecord] = {}
        for row in records:
            latest[row.condition_number] = row
        return {
            index: (
                "met"
                if latest.get(str(index)) and latest[str(index)].result == "met"
                else "not_met"
                if latest.get(str(index))
                else "no_evidence"
            )
            for index in range(1, len(conditions) + 1)
        }

    @staticmethod
    def _turn_result(entries: list[dict[str, Any]], index: int) -> str:
        matching = [row["verdict"] for row in entries if row["index"] == index]
        if "not_met" in matching:
            return "not_met"
        if "met" in matching:
            return "met"
        return "no_evidence"

    @staticmethod
    def _xml(value: Any) -> str:
        return html.escape(str(value or ""), quote=True)

    @staticmethod
    def _date(timestamp: Any) -> str:
        try:
            return datetime.fromtimestamp(float(timestamp)).date().isoformat()
        except (TypeError, ValueError, OSError):
            return ""


__all__ = [
    "JudgementError",
    "JudgementFormatError",
    "JudgementModelError",
    "JudgementOutcome",
    "JudgementTimeoutError",
    "MasteryJudge",
    "PointJudgementOutcome",
    "TooManyToolRoundsError",
]
