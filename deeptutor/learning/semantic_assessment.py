# Modified by the Gradus project, 2026.
"""Bounded semantic assessment against immutable server question contracts.

Provider output is evidence, never a transaction. The learning service checks
the question, source access and answer again before committing a decision.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Literal, Optional
import unicodedata

from pydantic import BaseModel, ConfigDict, Field

from deeptutor.learning.prompts import LearningPrompts
from deeptutor.services.jev_thresholds import JevThresholds

logger = logging.getLogger(__name__)

# Only strip known table layout tags. A generic <...> pattern also consumes
# mathematical inequalities, and Markdown characters may be math operators.
_TABLE_MARKUP = re.compile(
    r"</?(?:table|thead|tbody|tfoot|tr|td|th)(?:\s+[^<>]*)?\s*/?>", re.IGNORECASE
)
_CJK_WRAP = re.compile(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")
_FULL_WIDTH_ASCII = str.maketrans({chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)})


def _comparable(text: str) -> str:
    """Fold layout differences without erasing mathematical or word boundaries."""
    # NFC preserves subscripts/superscripts that NFKC would turn into digits.
    text = unicodedata.normalize("NFC", str(text or "")).translate(_FULL_WIDTH_ASCII)
    text = _TABLE_MARKUP.sub(" ", text)
    text = _CJK_WRAP.sub("", text)
    return " ".join(text.split())


class AssessmentUnavailable(ValueError):
    pass


class AssessmentPrompts:
    """Instruction text for the two assessment calls (loaded from the learning pack)."""

    @classmethod
    def judge_instruction(cls, has_reason: bool) -> str:
        prompts = LearningPrompts.section("semantic_assessment_judge")
        parts = [prompts["lead"]]
        if has_reason:
            parts.append(prompts["reason_note"])
        parts.append(prompts["tail"])
        return " ".join(parts)

    @classmethod
    def bind_instruction(cls, count: int) -> str:
        prompts = LearningPrompts.section("semantic_assessment_bind")
        schema = prompts["schema_single"]
        schema = schema if count == 1 else '{"contracts":[{"question_id":"...",' + schema[1:] + "]}"
        return LearningPrompts.render(prompts["instruction"], schema=schema)


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal["correct", "partial", "incorrect", "ungraded"]
    confidence: float = Field(ge=0, le=1)
    feedback: str = Field(min_length=1, max_length=2000)
    # Set only by the JEV fill-in grader: {"engine","s","jev_confidence","multiplicity"}.
    judge: Optional[dict] = None

    def receipt(self):
        final = self.result != "ungraded" and self.confidence >= JevThresholds.COUNTED_CONFIDENCE
        result = self.result if final else "ungraded"
        receipt = {
            "result": result,
            "final": final,
            "needs_clarification": not final,
            "is_correct": True if result == "correct" else False if result == "incorrect" else None,
            "feedback": self.feedback,
            "confidence": self.confidence,
        }
        if self.judge is not None:
            receipt["judge"] = self.judge
        return receipt


def fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def assessment_objective_fingerprint(progress, knowledge_point_id: str) -> str:
    """Fence grading against objective changes using the existing evidence dependency."""
    from deeptutor.learning.lesson_evidence import objective_fingerprint

    return objective_fingerprint(progress, knowledge_point_id)


def question_contract(question):
    return {
        key: getattr(question, key)
        for key in (
            "question_id",
            "knowledge_point_id",
            "module_id",
            "prompt",
            "question_type",
            "expected_answer",
            "explanation",
            "accepted_answers",
        )
    } | {"options": question.choice_map}


_BLANK_MARK = re.compile(r"_{3,}")


def _is_blank_question(question) -> bool:
    """A fill-in-the-blank: ``short`` with a ``____`` slot in the prompt (tm card convention)."""
    return question.question_type == "short" and bool(_BLANK_MARK.search(question.prompt or ""))


def exact_with_reason(question, answer):
    """Return ``(verdict, fallback_reason)``; exactly one of them is not None, except for choice rows.

    ``verdict`` is a final ``Verdict`` when the question is settled without the judge. Otherwise it is None and
    ``fallback_reason`` says why the deterministic check could not decide (``not_fill_blank`` for questions
    that never take the fill-in path).
    """
    from deeptutor.learning import fill_blank
    from deeptutor.learning.pending import resolve_choice_submission

    if not str(answer or "").strip():
        return (
            Verdict(
                result="ungraded",
                confidence=0,
                feedback="Please provide an answer before assessment.",
            ),
            None,
        )
    profile = getattr(question, "grading_profile", None) or {}
    if profile.get("gradable") is False:
        # A book exercise whose key could not be verified is posed for practice only. Comparing a choice
        # letter with an empty or prose key would record a false incorrect, so it stays ungraded.
        return (
            Verdict(
                result="ungraded",
                confidence=0,
                feedback=str(
                    profile.get("ungraded_reason")
                    or "This question has no verified answer key, so it is not scored."
                ),
            ),
            None,
        )
    if question.question_type == "choice":
        label = resolve_choice_submission(answer, question.choice_map)
        if label:
            return (
                Verdict(
                    result="correct" if label == question.expected_answer else "incorrect",
                    confidence=1,
                    feedback=question.explanation or "Checked against the stored answer key.",
                ),
                None,
            )
        return (
            Verdict(result="ungraded", confidence=0, feedback="Choose one unambiguous option."),
            None,
        )
    numeric_route = (
        profile.get("status") == "ok"
        and profile.get("route") == "numeric"
        and profile.get("deterministic") in (None, "allowed")
    )
    if not _is_blank_question(question) and not numeric_route:
        # Short and open answers always go to the semantic judge, even when they repeat the key.
        return None, "not_fill_blank"
    profile_ok = profile.get("status") == "ok"
    if profile_ok and profile.get("deterministic") == "vetoed":
        return None, "jev_vetoed"  # JEV may veto the deterministic path, never grant it
    standards = [str(question.expected_answer or ""), *map(str, question.accepted_answers or [])]
    if any(fill_blank.looks_textual(text) for text in standards):
        return None, "text_answer"  # word answers still need a semantic verdict
    require_form = fill_blank.requires_form(question.prompt) or (
        profile_ok and bool(profile.get("form_required"))
    )
    try:
        decision = fill_blank.decide(standards, str(answer), require_form=require_form)
    except Exception:
        return None, "timeout"  # infrastructure failure, not a parse failure
    if decision.verdict in ("correct", "incorrect"):
        feedback = decision.feedback
        if question.explanation:
            feedback = f"{feedback} {question.explanation}"[:2000]
        return Verdict(result=decision.verdict, confidence=1, feedback=feedback), None
    return None, decision.reason or "parse_error"


def exact_verdict(question, answer):
    return exact_with_reason(question, answer)[0]


def fallback_reason(question, answer):
    """Why the deterministic check deferred to the judge; None when it produced a verdict."""
    verdict, reason = exact_with_reason(question, answer)
    return None if verdict is not None else reason


async def exact_with_reason_async(question, answer):
    """``exact_with_reason`` off the event loop: the fill-in check may fork and wait up to its timeout."""
    return await asyncio.to_thread(exact_with_reason, question, answer)


def item_fallback_reason(reason):
    """The reason to carry on a judge item: only fill-in-the-blank items carry one."""
    return None if reason in (None, "not_fill_blank") else reason


def is_fill_blank_leaf(question) -> bool:
    """A fill-in-the-blank leaf."""
    return _is_blank_question(question)


def _leaves(questions):
    for question in questions:
        children = getattr(question, "questions", None)
        if children:
            yield from _leaves(children)
        else:
            yield question


async def route_questions(questions, *, client=None) -> None:
    """Write ``grading_profile`` on every fill-in-the-blank leaf. Never raises.

    JEV answers three yes/no questions per leaf (``det``, ``form``, ``multi``). It can only veto the deterministic
    path (``p_det < JevThresholds.ROUTE_DET_PROBABILITY``) and add a form requirement
    (``p_form >= JevThresholds.ROUTE_FORM_PROBABILITY``); the verb table still applies on its own.
    A leaf whose JEV call fails or is unconfigured gets ``{"version": 1, "status": "unavailable"}``.
    ``client`` may be caller-supplied; ``jev.call`` adds the shared data notice before invoking it.
    """
    from deeptutor.learning import fill_blank
    from deeptutor.learning import fill_blank_jev as jev

    try:
        pending = [
            leaf
            for leaf in _leaves(questions)
            if is_fill_blank_leaf(leaf)
            and (getattr(leaf, "grading_profile", None) or {}).get("status") != "ok"
        ]
        if not pending:
            return
        for leaf in pending:
            # Keep a route written by the card producer; routing only
            # adds the JEV veto/form metadata.
            leaf.grading_profile = {
                **(getattr(leaf, "grading_profile", None) or {}),
                "version": 1,
                "status": "unavailable",
            }
        client = client or jev.default_client()
        if client is None:
            return
        model = jev.model_name()

        async def route_chunk(leaves, state):
            body = {
                "model": model,
                "state": state,
                "questions": jev.route_questions_spec(len(leaves)),
            }
            try:
                response = await jev.call(client, body)
            except Exception as exc:
                logger.warning("JEV routing unavailable: %s", type(exc).__name__)
                return
            for leaf, p in zip(leaves, jev.parse_route(response, len(leaves)), strict=True):
                if p is None:
                    continue
                leaf.grading_profile = {
                    **(getattr(leaf, "grading_profile", None) or {}),
                    "version": 1,
                    "status": "ok",
                    # JEV can only veto: a missing det answer means no veto.
                    "deterministic": (
                        "vetoed"
                        if p["det"] is not None
                        and p["det"] < JevThresholds.ROUTE_DET_PROBABILITY
                        else "allowed"
                    ),
                    "form_required": bool(
                        fill_blank.requires_form(leaf.prompt)
                        or p["form"] >= JevThresholds.ROUTE_FORM_PROBABILITY
                    ),
                    "multiplicity": (
                        "multi"
                        if p["multi"] >= JevThresholds.ROUTE_MULTI_PROBABILITY
                        else "single"
                    ),
                    "p": {"det": p["det"], "form": p["form"], "multi": p["multi"]},
                    "model": model,
                }

        await jev.run_all(
            [
                asyncio.ensure_future(route_chunk(leaves, state))
                for leaves, state in jev.route_chunks(pending)
            ],
            "routing",
        )
    except Exception:
        return  # routing must never block question binding


_JEV_TEMPLATES = {"correct": "答案正确。", "partial": "答案部分正确。", "incorrect": "答案不正确。"}


def _jev_result(s: float, multiplicity: str) -> str:
    """Single answers split at ``JevThresholds.FILL_BLANK_SINGLE_CORRECT``; multi/case answers
    are three-way at ``FILL_BLANK_MULTI_INCORRECT`` / ``FILL_BLANK_MULTI_CORRECT``."""
    if multiplicity == "multi":
        return (
            "correct"
            if s >= JevThresholds.FILL_BLANK_MULTI_CORRECT
            else "incorrect"
            if s <= JevThresholds.FILL_BLANK_MULTI_INCORRECT
            else "partial"
        )
    return "correct" if s >= JevThresholds.FILL_BLANK_SINGLE_CORRECT else "incorrect"


async def _jev_grade_one(question, answer, client, model):
    from deeptutor.learning import fill_blank_jev as jev

    profile = getattr(question, "grading_profile", None) or {}
    ask_multi = profile.get("status") != "ok"
    body = jev.grade_body(question, str(answer or ""), ask_multi=ask_multi, model=model)
    if body is None:
        return None
    try:
        response = await jev.call(client, body)
    except Exception as exc:
        logger.warning("JEV grading unavailable: %s", type(exc).__name__)
        return None
    parsed = jev.parse_grade(response, ask_multi=ask_multi)
    if parsed is None:
        logger.warning("JEV grading unavailable: unusable response")
        return None
    s, confidence, multi_p = parsed
    if ask_multi:
        multiplicity = (
            "multi"
            if multi_p is not None and multi_p >= JevThresholds.ROUTE_MULTI_PROBABILITY
            else "single"
        )
    else:
        multiplicity = "multi" if profile.get("multiplicity") == "multi" else "single"
    result = _jev_result(s, multiplicity)
    feedback = _JEV_TEMPLATES[result]
    if question.explanation:
        feedback = f"{feedback} {question.explanation}"[:2000]
    return Verdict(
        result=result,
        confidence=1.0,
        feedback=feedback,
        judge={"engine": "jev", "s": s, "jev_confidence": confidence, "multiplicity": multiplicity},
    )


async def jev_grade_fill_blanks(items, *, client=None):
    """Grade fill-in answers with JEV score 3 levels. ``items``: ``[{"question", "answer"}]``.

    Returns ``{question_id: Verdict | None}``; ``None`` means JEV is unavailable for that item (not configured,
    timeout, HTTP error, malformed response, state over 4000 characters) and the caller falls back to the LLM judge.
    ``client`` may be caller-supplied; ``jev.call`` adds the shared data notice before invoking it. Never raises.
    """
    from deeptutor.learning import fill_blank_jev as jev

    ids = [item["question"].question_id for item in items]
    results = dict.fromkeys(ids)
    try:
        client = client or jev.default_client()
        if client is None:
            return results
        model = jev.model_name()
        gate = asyncio.Semaphore(jev.JEV_CONCURRENCY)

        async def one(item):
            async with gate:
                return await _jev_grade_one(item["question"], item["answer"], client, model)

        tasks = [asyncio.ensure_future(one(item)) for item in items]
        await jev.run_all(tasks, "grading")
        for qid, task in zip(ids, tasks, strict=True):
            verdict = None if task.cancelled() or task.exception() else task.result()
            results[qid] = verdict if isinstance(verdict, Verdict) else None
    except Exception:
        return dict.fromkeys(ids)
    return results


async def _request(config, instruction, payload, sources=None):
    from deeptutor.learning.lesson_evidence import _json_response
    from deeptutor.services.llm.config import get_llm_config
    from deeptutor.services.llm.factory import complete_with_config
    from deeptutor.services.llm.image_replay import deduplicate_user_images

    try:
        messages = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        if sources:
            from deeptutor.learning.lesson_evidence import image_message
            from deeptutor.services.workspace.knowledge import learning_source_access

            unique = {fingerprint(source["ref"]): source for source in sources}
            if len(unique) > 6:
                raise AssessmentUnavailable(
                    "Assessment exceeds six source pages; split the question group."
                )
            with learning_source_access(list({s["ref"]["kb_ref"] for s in unique.values()})):
                messages.append(await asyncio.to_thread(image_message, list(unique.values())))
        # A group can assess several relationships on the same pages (#1901).
        # Count actual unique pixels; retain each source label via references.
        messages = deduplicate_user_images(messages)
        image_parts = [
            part
            for message in messages
            if isinstance(message.get("content"), list)
            for part in message["content"]
            if part.get("type") == "image_url"
        ]
        if (
            len(image_parts) > 6
            or sum(len(part["image_url"]["url"]) for part in image_parts) > 16 * 1024 * 1024
        ):
            raise AssessmentUnavailable(
                "Assessment source images exceed the bounded request budget; split the group."
            )
        # The configured provider owns its request deadline and cancellation.
        # Do not impose a shorter assessment timeout on a reasoning provider.
        response = await complete_with_config(
            config=config or get_llm_config(),
            prompt="",
            max_tokens=2200,
            messages=messages,
            allow_image_fallback=False,
        )
        return _json_response(response)
    except AssessmentUnavailable:
        raise
    except Exception as exc:
        raise AssessmentUnavailable(
            "Assessment is unavailable; retry. No grade was saved."
        ) from exc


async def judge_answers(config, items):
    if not 1 <= len(items) <= 4:
        raise AssessmentUnavailable("Assessment requires one to four answered questions.")
    data = await _request(
        config,
        AssessmentPrompts.judge_instruction(
            any("fallback_reason" in item for item in items)
        ),
        items,
        sources=[
            source
            for item in items
            for source in item.get("source_evidence", {}).get("sources", [])
        ],
    )
    try:
        rows = data["verdicts"]
        if not isinstance(rows, list) or len(rows) != len(items):
            raise ValueError()
        result = {
            row["question_id"]: Verdict.model_validate(
                {k: v for k, v in row.items() if k not in ("question_id", "judge")}
            )
            for row in rows
        }
        if set(result) != {item["question_id"] for item in items}:
            raise ValueError()
        return result
    except (KeyError, TypeError, ValueError) as exc:
        raise AssessmentUnavailable(
            "Invalid assessment response; retry. No grade was saved."
        ) from exc


def _answer_body(question) -> str:
    """The correct-answer text the learner had to produce, independent of label."""
    if question.choice_map:
        body = question.choice_map.get(question.expected_answer)
        if body:
            return body
    return question.expected_answer


def _same_stem(left: str, right: str) -> bool:
    """Only layout-normalized equality is safe for automatic rejection.

    Punctuation and case can change mathematical meaning; lexical similarity
    and a matching answer are not evidence that two exercises are identical.
    """
    return bool(_comparable(left)) and _comparable(left) == _comparable(right)


def _source_identity(question) -> str:
    sources = question.source_evidence.get("sources") or []
    return json.dumps(sources, sort_keys=True, ensure_ascii=False) if sources else ""


def _prior_correct_questions(store, path_id: str) -> list:
    """Leaves the learner already answered correctly on this path.

    A source-verifiable item can be the only one that binds, so the tutor tends
    to fall back on it instead of writing a new question. Reporting the ones
    already proven correct lets :func:`bind_questions` refuse a restatement by
    comparing the new stem and answer key against them.
    """
    try:
        interactions = store.list_interactions(path_id)
    except Exception:
        return []
    correct = []
    for interaction in interactions:
        result = interaction.result or {}
        receipts = result.get("results")
        if not isinstance(receipts, list):
            receipts = [{"question_id": interaction.question.question_id, **result}]
        by_id = {
            receipt.get("question_id"): receipt for receipt in receipts if isinstance(receipt, dict)
        }
        for leaf in interaction.question.questions or [interaction.question]:
            receipt = by_id.get(leaf.question_id)
            if receipt is not None and receipt.get("is_correct") is True:
                correct.append(leaf)
    return correct


def _refuse_restatement(question, prior_correct: list) -> None:
    body = _comparable(_answer_body(question))
    if not body:
        return
    source = _source_identity(question)
    if not source:
        return
    for answered in prior_correct:
        if answered.knowledge_point_id != question.knowledge_point_id:
            continue
        if _source_identity(answered) != source:
            continue
        if _comparable(_answer_body(answered)) != body:
            continue
        if _same_stem(question.prompt, answered.prompt):
            raise AssessmentUnavailable(
                "This question restates one the learner already answered correctly "
                "for this objective and source; it is not fresh evidence. Write a different question, "
                "or move on to another step."
            )


async def bind_question(store, progress, question, config=None):
    await bind_questions(store, progress, [question], config)


async def bind_questions(store, progress, questions, config=None):
    """One bounded source check for up to four exact contracts, with shared images."""
    from deeptutor.learning.lesson_evidence import (
        LessonUnavailable,
        objective_fingerprint,
        validate_evidence,
    )

    if not 1 <= len(questions) <= 4:
        raise AssessmentUnavailable("Bind one to four questions at a time.")
    # Route fill-in-the-blank leaves first, with or without source evidence; a routing failure never blocks.
    await route_questions(questions)
    items, located = [], []
    prior_correct = None
    for question in questions:
        if (question.provenance or {}).get("source_type") == "book_exercise":
            # A book exercise is its own source. The stem came verbatim from the book and its answer from
            # registered answer material, both verified before this card existed. A lesson packet cannot support
            # an exercise that is not in the lesson, so requiring one would reject every book course.
            try:
                objective_fingerprint(progress, question.knowledge_point_id)
            except LessonUnavailable as exc:
                raise AssessmentUnavailable(str(exc)) from None
            question.source_evidence = {}
            continue
        evidence = json.loads(
            json.dumps(progress.lesson_evidence.get(question.knowledge_point_id, {}))
        )
        await asyncio.to_thread(
            validate_evidence,
            store,
            progress,
            question.knowledge_point_id,
            evidence,
            allow_partial=True,
        )
        question.source_evidence = evidence
        if not evidence:
            continue
        # A source-grounded question that restates a correct answer is not fresh
        # evidence; refuse it before spending the source check on it.
        if prior_correct is None:
            prior_correct = _prior_correct_questions(store, progress.book_id)
        if progress.current_stage != "review":
            _refuse_restatement(question, prior_correct)
        sources = [
            {
                "index": i,
                "ref": s.get("ref"),
                "text": s.get("text", ""),
                "quote": s.get("quote", ""),
                "supports": s.get("supports", ""),
            }
            for i, s in enumerate(evidence.get("sources", []))
        ]
        items.append({"question": question_contract(question), "sources": sources})
        located.extend(evidence.get("sources", []))
    if not items:
        return
    data = await _request(
        config,
        AssessmentPrompts.bind_instruction(len(items)),
        items[0] if len(items) == 1 else {"questions": items},
        sources=located,
    )
    if len(items) == 1:
        decisions = {items[0]["question"]["question_id"]: data}
    else:
        rows = data.get("contracts")
        if (
            not isinstance(rows, list)
            or len(rows) != len(items)
            or any(not isinstance(row, dict) for row in rows)
        ):
            raise AssessmentUnavailable("Invalid source contract response.")
        decisions = {row.get("question_id"): row for row in rows}
        if set(decisions) != {item["question"]["question_id"] for item in items}:
            raise AssessmentUnavailable("Source contract question ids do not match.")
    by_id = {question.question_id: question for question in questions}
    for item in items:
        question = by_id[item["question"]["question_id"]]
        _attach_support(question, item["sources"], decisions[question.question_id])


def _attach_support(question, sources, data):
    evidence = question.source_evidence
    citations = data.get("citations")
    if data.get("supported") is not True or not isinstance(citations, list) or not citations:
        raise AssessmentUnavailable(
            "The selected source does not support this exact question and answer key."
        )
    for citation in citations:
        if not isinstance(citation, dict):
            raise AssessmentUnavailable("Invalid question support citation.")
        index, quote = citation.get("index"), citation.get("quote")
        if type(index) is not int or not 0 <= index < len(sources):
            raise AssessmentUnavailable("Invalid question support citation.")
        observation = citation.get("visual_observation")
        if observation is not None:
            if (
                not isinstance(observation, str)
                or not 10 <= len(observation.strip()) <= 2000
                or not sources[index].get("ref")
            ):
                raise AssessmentUnavailable(
                    "Visual support needs an exact original source and a bounded observation."
                )
            continue
        if not isinstance(quote, str) or not quote.strip():
            raise AssessmentUnavailable("Invalid question support citation.")
        if quote not in sources[index]["text"] and quote not in sources[index]["quote"]:
            needle = _comparable(quote)
            if not needle or (
                needle not in _comparable(sources[index]["text"])
                and needle not in _comparable(sources[index]["quote"])
            ):
                raise AssessmentUnavailable("Question support quote is absent from the source.")
    # A choice label occurring somewhere on a page cannot prove the original
    # answer-key relationship. Conservatively label such questions adapted.
    exact_original = not question.choice_map and any(
        question.prompt in sources[c["index"]]["text"]
        and question.expected_answer in sources[c["index"]]["text"]
        and not c.get("visual_observation")
        for c in citations
    )
    evidence["assessment_contract"] = {
        "fingerprint": fingerprint(question_contract(question)),
        "citations": citations,
        "provenance": "original"
        if data.get("provenance") == "original" and exact_original
        else "adapted",
    }


def validate_question(store, progress, question):
    from deeptutor.learning.lesson_evidence import LessonUnavailable, validate_evidence

    if (question.provenance or {}).get("source_type") == "book_exercise":
        # Same rule on the answer path: the exercise itself is the source, so there is no lesson packet to
        # validate. The objective must still exist, and the stable exercise identity must still be present.
        from deeptutor.learning.lesson_evidence import objective_fingerprint

        objective_fingerprint(progress, question.knowledge_point_id)
        if not str(question.provenance.get("exercise_id") or ""):
            raise LessonUnavailable("A book exercise is missing its stable exercise identity.")
        return
    evidence = question.source_evidence
    binding = evidence.get("assessment_contract", {})
    if binding:
        validate_evidence(
            store, progress, question.knowledge_point_id, evidence, allow_partial=True
        )
    else:
        validate_evidence(store, progress, question.knowledge_point_id, evidence)
    if binding and binding.get("fingerprint") != fingerprint(question_contract(question)):
        raise LessonUnavailable("The question or answer key changed since source verification.")
