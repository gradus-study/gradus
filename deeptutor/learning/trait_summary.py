"""Summarize learning traits using only source turns actually read in this call."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import html
import json
import logging
import re
from typing import Any

from deeptutor.access.account import get_current_user
from deeptutor.learning.application import LearningApplication
from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.earlier_turns import EarlierTurn
from deeptutor.learning.learner_record_sources import LearnerRecordSources, RecordSourceUnavailable
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.prompts import LearningPrompts, strip_source_comments
from deeptutor.learning.trait_store import (
    CounterexampleInput,
    TraitEvidenceInput,
    TraitInput,
    TraitStore,
    TraitSummaryBatch,
)
from deeptutor.runtime.agentic import LLMClientConfig, build_completion_kwargs, build_openai_client
from deeptutor.runtime.agentic.messages import assistant_message_with_tool_calls
from deeptutor.runtime.agentic.tool_call_stream import ToolCallAccumulator
from deeptutor.services.llm import get_llm_config
from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.ports import session_source_reader
from deeptutor.services.workspace.context import current_workspace_id

logger = logging.getLogger(__name__)

TRAIT_SUMMARY_TOOL_ROUNDS = 4
TRAIT_SUMMARY_RECORD_LIMIT = 80
READ_EARLIER_TURN_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_earlier_turn",
        "description": "Read an indexed student's turn and its tutor reply.",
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


class TraitSummarizer:
    """Run one private summary and isolate each proposed storage action."""

    def __init__(self, database: LearningDatabase, *, user_id: str) -> None:
        # Traits deliberately belong to a student, not a workspace.
        self._store = TraitStore(database, scope=SessionScope(user_id, ""))
        self._database = database
        self._user_id = user_id

    async def summarize(self, batch: TraitSummaryBatch) -> bool:
        """Return false on a failed model/JSON response; invalid actions are skipped."""
        try:
            sources = await self._source_reader()
            context = self._store.summary_context(record_limit=TRAIT_SUMMARY_RECORD_LIMIT)
            seen: dict[tuple[str, str], EarlierTurn] = {}
            allowed = {(batch.session_id, row["turn_id"]) for row in batch.turns}
            for row in batch.turns:
                turn = await sources.turn(batch.session_id, row["turn_id"])
                if turn is None:
                    # A known-invalid input discards the whole batch, not just its evidence.
                    return True
                seen[(batch.session_id, row["turn_id"])] = replace(turn, turn_at=row["turn_at"])
            context, context_sources = await self._live_context(context, sources)
            for trait in context["traits"]:
                for evidence in trait["evidence"]:
                    allowed.update(
                        (evidence["session_id"], turn_id) for turn_id in evidence["turn_ids"]
                    )
            allowed.update((row["session_id"], row["turn_id"]) for row in context["index"])
            session = await sources.live_session(batch.session_id)
            prompts = LearningPrompts.section("learning_trait_summary", "en")
            system = strip_source_comments(prompts["system"])
            user = strip_source_comments(prompts["user"]).format(
                existing_traits="\n".join(self._render_trait(row) for row in context["traits"]),
                removed_traits="\n".join(self._render("trait", row) for row in context["removals"]),
                conversation_summary=html.escape(
                    str((session or {}).get("compressed_summary") or "")
                ),
                turns="\n".join(self._render_turn(turn) for turn in seen.values()),
                record_index="\n".join(
                    self._render(
                        "entry",
                        {
                            "session_id": row["session_id"],
                            "turn_id": row["turn_id"],
                            "date": self._date(row["occurred_at"]),
                            "knowledge_point": "; ".join(row["knowledge_points"]),
                            "note": "; ".join(row["notes"]),
                        },
                    )
                    for row in context["index"]
                ),
            )
            text = await asyncio.wait_for(
                self._call_model(system, user, allowed, seen), timeout=300
            )
            fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text.strip(), re.DOTALL)
            data = json.loads(fenced[1] if fenced else text)
            if not isinstance(data, dict) or any(
                not isinstance(data.get(key), list)
                for key in ("new_traits", "counterexamples", "confirmed_alternatives")
            ):
                raise ValueError("Trait summary must contain three action lists")
            data.setdefault("supporting_evidence", [])
            if not isinstance(data["supporting_evidence"], list):
                raise ValueError("Trait supporting evidence must be an action list")
            # All actions depend on the inputs, including alternative confirmations.
            # Keep the complete opened-source history for the transactional source fence.
            final_sources = await self._source_reader()
            for key, opened in {**context_sources, **seen}.items():
                live = await final_sources.turn(*key)
                if live is None or (
                    live.student_message != opened.student_message
                    or live.tutor_reply != opened.tutor_reply
                ):
                    return True
        except Exception:
            # A provider or source failure must leave the durable batch retryable.
            logger.warning("Could not read learning trait summary")
            return False
        if not ObjectiveConditions.enabled():
            return False
        now = max(row["turn_at"] for row in batch.turns)
        existing_ids = {row["id"] for row in context["traits"]}
        verified_evidence_ids = {
            item["id"] for trait in context["traits"] for item in trait["evidence"]
        }
        summary_sources = (
            {(batch.session_id, row["turn_id"]) for row in batch.turns}
            | set(context_sources)
            | set(seen)
        )
        for action in (
            "new_traits",
            "supporting_evidence",
            "counterexamples",
            "confirmed_alternatives",
        ):
            for raw in data[action]:
                try:
                    if not isinstance(raw, dict):
                        raise ValueError("Trait action must be an object")
                    item = dict(raw)
                    if action != "new_traits" and item.get("trait_id") not in existing_ids:
                        raise ValueError("Trait was not in the supplied context")
                    if action == "confirmed_alternatives":
                        if type(item.get("alternative_index")) is not int:
                            raise ValueError("Alternative index must be an integer")
                        self._store.confirm_alternative(
                            item["trait_id"],
                            item["alternative_index"],
                            now=now,
                            summary_sources=summary_sources,
                            verified_evidence_ids=verified_evidence_ids,
                        )
                    else:
                        item["evidence"] = self._evidence(
                            item.get("evidence"), seen, counterexample=action == "counterexamples"
                        )
                        if action == "new_traits":
                            self._store.create(
                                TraitInput.model_validate(item),
                                now=now,
                                summary_sources=summary_sources,
                                verified_evidence_ids=verified_evidence_ids,
                            )
                        elif action == "supporting_evidence":
                            if not item["evidence"]:
                                continue
                            self._store.add_support(
                                item["trait_id"],
                                [
                                    TraitEvidenceInput.model_validate(row)
                                    for row in item["evidence"]
                                ],
                                now=now,
                                summary_sources=summary_sources,
                                verified_evidence_ids=verified_evidence_ids,
                            )
                        else:
                            evidence = [
                                CounterexampleInput.model_validate(row) for row in item["evidence"]
                            ]
                            self._store.submit_counterexample(
                                item["trait_id"],
                                evidence,
                                clue=item.get("clue"),
                                narrowed_situation=item.get("narrowed_situation"),
                                now=now,
                                summary_sources=summary_sources,
                                verified_evidence_ids=verified_evidence_ids,
                            )
                except Exception:
                    # A rejected action must not suppress other independent changes.
                    logger.warning(
                        "Could not apply learning trait %s action", action, exc_info=True
                    )
        return True

    async def _live_context(
        self, context: dict[str, Any], sources: LearnerRecordSources
    ) -> tuple[dict[str, Any], dict[tuple[str, str], EarlierTurn]]:
        """Filter cached context before rendering; verification is not an evidence opening."""
        verified = {}
        traits = []
        for trait in context["traits"]:
            evidence = []
            trait_sources = {}
            for item in trait["evidence"]:
                if item["excluded"] or not item["turn_ids"]:
                    continue
                turns = {}
                for turn_id in item["turn_ids"]:
                    turn = await sources.turn(item["session_id"], turn_id)
                    if turn is None:
                        break
                    turns[turn_id] = turn
                else:
                    quoted = turns.get(item["quote_turn_id"])
                    if item["learner_quote"] and (
                        quoted is None or item["learner_quote"] not in quoted.student_message
                    ):
                        continue
                    evidence.append(item)
                    trait_sources.update(
                        ((item["session_id"], turn_id), turn) for turn_id, turn in turns.items()
                    )
            if any(item["role"] != "counterexample" for item in evidence):
                traits.append(
                    {
                        **trait,
                        "evidence": evidence,
                        "confidence": TraitStore.evidence_confidence(
                            evidence,
                            counterexample_searched=trait["counterexample_searched"],
                        ),
                        "last_supported_at": max(
                            item["occurred_at"]
                            for item in evidence
                            if item["role"] != "counterexample"
                        ),
                    }
                )
                verified.update(trait_sources)
        index = []
        for row in context["index"]:
            turn = await sources.turn(row["session_id"], row["turn_id"])
            if turn is not None:
                index.append(row)
                verified[(row["session_id"], row["turn_id"])] = turn
        return {**context, "traits": traits, "index": index}, verified

    def _evidence(
        self,
        entries: Any,
        seen: dict[tuple[str, str], EarlierTurn],
        *,
        counterexample: bool,
    ) -> list[dict[str, Any]]:
        accepted = []
        if not isinstance(entries, list):
            return accepted
        for raw in entries:
            if not isinstance(raw, dict):
                continue
            row = dict(raw)
            session_id = row.get("session_id")
            turn_ids = row.get("turn_ids")
            if not isinstance(session_id, str) or not isinstance(turn_ids, list) or not turn_ids:
                continue
            if any(not isinstance(t, str) or (session_id, t) not in seen for t in turn_ids):
                continue
            quote, quote_id = row.get("learner_quote"), row.get("quote_turn_id")
            source = seen.get((session_id, quote_id)) if isinstance(quote_id, str) else None
            if (
                source is None
                or quote_id not in turn_ids
                or not isinstance(quote, str)
                or not quote
                or len(quote) > 200
                or "\n" in quote
                or "\r" in quote
                or quote not in source.student_message
            ):
                row["learner_quote"] = row["quote_turn_id"] = None
            row["source"] = "conversation"
            row["occurred_at"] = seen[(session_id, turn_ids[0])].turn_at
            if counterexample:
                row["role"] = "counterexample"
            accepted.append(row)
        return accepted

    async def _call_model(
        self,
        system: str,
        user: str,
        allowed: set[tuple[str, str]],
        seen: dict[tuple[str, str], EarlierTurn],
    ) -> str:
        with task_llm_scope(TaskKind.LEARNING_TRAIT_SUMMARY) as config:
            config = config or get_llm_config()
            if not str(config.model or "").strip():
                raise ValueError("No learning trait summary model configured")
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
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]
            rounds = 0
            while True:
                response = await client.chat.completions.create(
                    model=config.model,
                    messages=messages,
                    tools=[READ_EARLIER_TURN_SCHEMA],
                    tool_choice="auto",
                    stream=True,
                    **build_completion_kwargs(
                        temperature=float(getattr(config, "temperature", 0.2) or 0.2),
                        model=config.model,
                        binding=client_config.binding,
                        reasoning_effort=client_config.reasoning_effort,
                        max_tokens=int(getattr(config, "max_tokens", None) or 6000),
                    ),
                )
                parts = []
                accumulator = ToolCallAccumulator()
                try:
                    async for chunk in response:
                        choices = getattr(chunk, "choices", None) or []
                        if not choices:
                            continue
                        if getattr(choices[0], "finish_reason", None) == "length":
                            raise ValueError("Trait summary was truncated")
                        delta = getattr(choices[0], "delta", None)
                        if delta is None:
                            continue
                        if getattr(delta, "content", None):
                            parts.append(delta.content)
                        for call in getattr(delta, "tool_calls", None) or []:
                            accumulator.feed(call)
                finally:
                    closer = getattr(response, "close", None)
                    if callable(closer):
                        result = closer()
                        if asyncio.iscoroutine(result):
                            await result
                text = "".join(parts)
                calls = accumulator.collected()
                if not calls:
                    return text
                if rounds >= TRAIT_SUMMARY_TOOL_ROUNDS:
                    raise ValueError("Too many trait summary tool rounds")
                rounds += 1
                messages.append(assistant_message_with_tool_calls(text, calls))
                for call in calls:
                    messages.append(await self._read_call(call, allowed, seen))

    async def _read_call(
        self,
        call: dict[str, Any],
        allowed: set[tuple[str, str]],
        seen: dict[tuple[str, str], EarlierTurn],
    ) -> dict[str, Any]:
        payload = "unavailable"
        try:
            arguments = json.loads(call.get("arguments") or "{}")
            if call.get("name") != "read_earlier_turn" or not isinstance(arguments, dict):
                raise ValueError("Unknown tool")
            key = (arguments.get("session_id"), arguments.get("turn_id"))
            if not all(isinstance(part, str) for part in key) or key not in allowed:
                raise ValueError("Turn not in the supplied index")
            turn = await self._read_turn(*key)
            if turn is not None:
                opened = seen.get(key)
                if opened is None or (
                    opened.student_message == turn.student_message
                    and opened.tutor_reply == turn.tutor_reply
                ):
                    seen.setdefault(key, turn)
                    payload = self._render_turn(seen[key])
        except (ValueError, TypeError, RecordSourceUnavailable):
            pass
        return {"role": "tool", "tool_call_id": str(call.get("id") or ""), "content": payload}

    async def _read_turn(self, session_id: str, turn_id: str) -> EarlierTurn | None:
        try:
            # Each opening must recheck the owner, branch and revocation receipts.
            return await (await self._source_reader()).turn(session_id, turn_id)
        except Exception:
            # Unknown availability must remain retryable, distinct from a proven missing source.
            raise RecordSourceUnavailable from None

    async def _source_reader(self) -> LearnerRecordSources:
        user = get_current_user()
        if user.id != self._user_id:
            raise ValueError("Trait summary owner does not match the active account")
        application = LearningApplication(
            self._database, scope=SessionScope(user.id, current_workspace_id())
        )
        reader = await asyncio.to_thread(session_source_reader)
        return LearnerRecordSources(reader, application.record_detail_live_turns)

    def _render_trait(self, trait: dict[str, Any]) -> str:
        fields = {key: value for key, value in trait.items() if key != "alternatives"}
        fields["alternatives"] = "\n".join(
            f"[{index}] {text}" for index, text in enumerate(trait["alternatives"])
        )
        return self._render("trait", fields)

    def _render_turn(self, turn: EarlierTurn) -> str:
        return self._render(
            "turn",
            {
                "session_id": turn.session_id,
                "turn_id": turn.turn_id,
                "date": self._date(turn.turn_at),
                "student": turn.student_message,
                "tutor": turn.tutor_reply,
            },
        )

    def _render(self, tag: str, fields: dict[str, Any]) -> str:
        parts = []
        for key, value in fields.items():
            text = (
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (list, dict))
                else str(value)
            )
            parts.append(f"<{key}>{html.escape(text, quote=True)}</{key}>")
        return f"<{tag}>" + "".join(parts) + f"</{tag}>"

    def _date(self, timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()
