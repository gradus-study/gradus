"""JEV client, request builders and response parsers for fill-in-the-blank routing and grading.

Pure helpers: no ``Verdict`` here (``semantic_assessment`` maps scores to verdicts). A *client* is an async callable
``client(body: dict) -> dict`` returning the JEV response JSON. The default client uses shared JEV settings
and transport (``DEEPTUTOR_CHEAP_FIRST_JEV_URL`` / ``_MODEL`` / ``_API_KEY_ENV``); the key is read
from the environment only while a request is being sent and is never logged or stored.

Request limits (decided by the coding subagent): each physical request has an 8 s HTTP timeout and at most 2 attempts
(one retry on timeout, transport error, 429 or 5xx, after 0.3 s) inside a hard 10 s ``asyncio.wait_for``; routing sends
one request per chunk of at most four questions, chunks run concurrently; grading sends one request per answer; at
most four requests per call and eight per process are in flight; a whole call has a 15 s deadline after which
unfinished items count as unavailable. State fields that carry free text are JSON string literals, so a newline in an
answer cannot forge a label line.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import math
from typing import Any
import weakref

from deeptutor.learning.prompts import LearningPrompts, PromptValue
from deeptutor.services.jev.config import DEFAULT_JEV_MODEL
from deeptutor.services.jev_thresholds import JevThresholds

logger = logging.getLogger(__name__)

STATE_CHARS = 4000
ROUTE_BATCH = 4
JEV_TIMEOUT_S = 8.0
JEV_ATTEMPTS = 2
JEV_CONCURRENCY = 4
JEV_GLOBAL_CONCURRENCY = 8  # process-wide in-flight requests
CALL_TIMEOUT_S = 10.0  # total time of one physical request, retries included
OVERALL_TIMEOUT_S = 15.0  # one deadline for a whole route_questions / jev_grade_fill_blanks call
MAX_ANSWER_CHARS = 1000  # a longer student answer is not sent to JEV (LLM judge instead)
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_MODEL = DEFAULT_JEV_MODEL

Client = Callable[[dict], Awaitable[dict]]


class JevPrompts:
    """The fill-in-the-blank JEV request text (loaded from the learning pack)."""

    SHARED = "jev_shared"
    ROUTE = "fill_blank_jev_route"
    GRADE = "fill_blank_jev_grade"
    GRADE_INSTRUCTIONS = PromptValue((GRADE, "instructions"))
    GRADE_CRITERIA = PromptValue((GRADE, "criteria"), kind="list")
    FORM_QUESTION = PromptValue((SHARED, "form_question"))
    MULTI_QUESTION = PromptValue((SHARED, "multi_question"))
    PREFIX = PromptValue((SHARED, "prefix"))
    DATA_NOTE = PromptValue((ROUTE, "data_note"))

    @classmethod
    def section(cls, name: str) -> dict[str, Any]:
        return LearningPrompts.section(name)

    @classmethod
    def text(cls, section: str, key: str) -> str:
        return LearningPrompts.text((section, key))

    @classmethod
    def state_limit(cls) -> int:
        """Builder room left after ``call`` adds the shared state notice."""
        from deeptutor.services.jev.prompt_pack import (
            JevPrompts as SharedJevPrompts,
        )

        return SharedJevPrompts.state_budget(STATE_CHARS)


def jev_config():
    """Shared JEV settings, or None when unavailable or malformed."""
    try:
        from deeptutor.services.jev.config import JevConfig
    except ImportError:
        logger.warning("JEV config unavailable: shared config cannot be imported", exc_info=True)
        return None
    try:
        return JevConfig.from_env()
    except Exception as exc:
        logger.warning("JEV config unavailable: %s", type(exc).__name__)
        return None


def model_name() -> str:
    config = jev_config()
    return (config.jev_model if config is not None else "") or DEFAULT_MODEL


def default_client() -> Client | None:
    """A client bound to shared JEV settings, or None when JEV is not configured."""
    config = jev_config()
    if config is None or not config.is_configured():
        return None

    async def client(body: dict) -> dict:
        from deeptutor.services.jev.client import (
            JevClient,
            JevTransportError,
        )

        try:
            async with JevClient(
                config.jev_url,
                config.jev_api_key(),  # read now, never stored or logged
                timeout=JEV_TIMEOUT_S,
            ) as http:
                posted = await http.post(
                    body,
                    attempts=JEV_ATTEMPTS,
                    retry_delays=(0.3,),
                    attempt_timeout=JEV_TIMEOUT_S + 1,
                )
        except JevTransportError as exc:
            raise RuntimeError("JEV unavailable") from exc
        response = posted.response
        if response.status_code in _RETRY_STATUSES:
            raise RuntimeError("JEV unavailable")
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"JEV HTTP {response.status_code}")
        return response.json()

    return client


_semaphores: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _global_gate() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    gate = _semaphores.get(loop)
    if gate is None:
        gate = _semaphores[loop] = asyncio.Semaphore(JEV_GLOBAL_CONCURRENCY)
    return gate


async def call(client: Client, body: dict) -> dict:
    """One physical request under the process-wide limit and the hard total timeout.

    The shared data-not-instruction notice is applied here, before the client
    is invoked, so a client injected by a caller cannot bypass it.
    """
    from deeptutor.services.jev.prompt_pack import (
        JevPrompts as SharedJevPrompts,
    )

    async with _global_gate():
        return await asyncio.wait_for(
            client(SharedJevPrompts.with_state_notice(body)),
            CALL_TIMEOUT_S,
        )


async def run_all(tasks: list, label: str) -> None:
    """Run tasks concurrently under one overall deadline; unfinished tasks are cancelled and drained."""
    if not tasks:
        return
    _done, pending = await asyncio.wait(tasks, timeout=OVERALL_TIMEOUT_S)
    if pending:
        logger.warning("JEV %s: deadline reached, %d request(s) abandoned", label, len(pending))
        for task in pending:
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _number(value: Any) -> float | None:
    """A real JSON number (not bool, not string, finite), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _probability(answer: Any) -> float | None:
    """``answer["noul"]`` as a probability in [0, 1], else None (strings, bools, NaN and out-of-range are invalid)."""
    if not isinstance(answer, dict):
        return None
    number = _number(answer.get("noul"))
    return number if number is not None and 0.0 <= number <= 1.0 else None


def _answers(response: Any) -> dict | None:
    if not isinstance(response, dict):
        return None
    answers = response.get("answers")
    return answers if isinstance(answers, dict) else None


# --- routing ---------------------------------------------------------------------------------------


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _accepted(question) -> list[str]:
    return [str(a) for a in (question.accepted_answers or []) if str(a)]


def route_block(index: int, question) -> str:
    prompts = JevPrompts.section(JevPrompts.ROUTE)
    lines = [
        LearningPrompts.render(JevPrompts.PREFIX, index=index),
        LearningPrompts.render(prompts["question"], prompt=question.prompt),
        LearningPrompts.render(
            prompts["expected"],
            expected=_dumps(str(question.expected_answer)),
        ),
    ]
    accepted = _accepted(question)
    if accepted:
        lines.append(LearningPrompts.render(prompts["accepted"], accepted=_dumps(accepted)))
    return "\n".join(lines)


def route_chunks(leaves: list) -> list[tuple[list, str]]:
    """Group leaves into requests of at most four whose state fits ``STATE_CHARS``.

    The builder leaves room below ``STATE_CHARS`` for the notice ``call``
    prepends before any client sees the body. Returns ``(leaves, state)``
    pairs. A leaf whose own block cannot fit is left out (it stays unrouted).
    """
    chunks: list[tuple[list, str]] = []
    current: list = []
    data_note = JevPrompts.DATA_NOTE
    for leaf in leaves:
        solo = data_note + "\n" + route_block(1, leaf)
        if len(solo) > JevPrompts.state_limit():
            continue
        trial = [*current, leaf]
        state = data_note + "\n" + "\n".join(route_block(i, q) for i, q in enumerate(trial, 1))
        if current and (len(trial) > ROUTE_BATCH or len(state) > JevPrompts.state_limit()):
            chunks.append((current, _route_state(current)))
            current = [leaf]
        else:
            current = trial
    if current:
        chunks.append((current, _route_state(current)))
    return chunks


def _route_state(leaves: list) -> str:
    return (
        JevPrompts.DATA_NOTE + "\n" + "\n".join(route_block(i, q) for i, q in enumerate(leaves, 1))
    )


def route_questions_spec(count: int) -> dict[str, dict[str, str]]:
    prompts = JevPrompts.section(JevPrompts.ROUTE)
    spec: dict[str, dict[str, str]] = {}
    for n in range(1, count + 1):
        prefix = LearningPrompts.render(JevPrompts.PREFIX, index=n)
        spec[f"det{n}"] = {
            "type": "noul",
            "instructions": LearningPrompts.render(prompts["det_question"], prefix=prefix),
        }
        spec[f"form{n}"] = {
            "type": "noul",
            # a single-leaf request (the usual case) carries the pinned text; several leaves are told apart by 题n
            "instructions": LearningPrompts.render(
                JevPrompts.FORM_QUESTION,
                prefix="" if count == 1 else prefix,
            ),
        }
        spec[f"multi{n}"] = {
            "type": "noul",
            "instructions": LearningPrompts.render(
                JevPrompts.MULTI_QUESTION,
                prefix=prefix,
            ),
        }
    return spec


def parse_route(response: Any, count: int) -> list[dict[str, float | None] | None]:
    """Per-leaf probabilities. ``det`` may be None (missing: no veto); a missing ``form`` or ``multi`` makes the
    leaf None (profile unavailable). Invalid values (strings, bools, NaN, outside [0, 1]) count as missing."""
    answers = _answers(response)
    if answers is None:
        return [None] * count
    result: list[dict[str, float | None] | None] = []
    for n in range(1, count + 1):
        values = {
            kind: _probability(answers.get(f"{kind}{n}")) for kind in ("det", "form", "multi")
        }
        result.append(None if values["form"] is None or values["multi"] is None else values)
    return result


# --- grading ---------------------------------------------------------------------------------------


def grade_state(question, answer: str) -> str:
    prompts = JevPrompts.section(JevPrompts.GRADE)
    lines = [
        prompts["note"],
        LearningPrompts.render(prompts["question"], prompt=question.prompt),
        LearningPrompts.render(
            prompts["expected"],
            expected=_dumps(str(question.expected_answer)),
        ),
    ]
    accepted = _accepted(question)
    if accepted:
        lines.append(LearningPrompts.render(prompts["accepted"], accepted=_dumps(accepted)))
    lines.append(LearningPrompts.render(prompts["answer"], answer=_dumps(answer)))
    return "\n".join(lines)


def grade_body(question, answer: str, *, ask_multi: bool, model: str) -> dict | None:
    if not answer.strip() or len(answer) > MAX_ANSWER_CHARS:
        return None
    state = grade_state(question, answer)
    if len(state) > JevPrompts.state_limit():
        return None
    prompts = JevPrompts.section(JevPrompts.GRADE)
    questions: dict[str, dict[str, Any]] = {
        "fb1": {
            "type": "score",
            "instructions": prompts["instructions"],
            "criteria": list(prompts["criteria"]),
        }
    }
    if ask_multi:
        questions["multi1"] = {
            "type": "noul",
            "instructions": LearningPrompts.render(
                JevPrompts.MULTI_QUESTION,
                prefix="",
            ),
        }
    return {"model": model, "state": state, "questions": questions}


def parse_grade(response: Any, *, ask_multi: bool):
    """``(s, jev_confidence, multi_probability)`` from a grading response, or None when the score is unusable.

    Any other key in the reply (for example a stray ``style1``) is ignored.
    """
    answers = _answers(response)
    if answers is None:
        return None
    answer = answers.get("fb1")
    if not isinstance(answer, dict):
        return None
    value = _number(answer.get("score"))
    if value is None or not 0.0 <= value <= 2.0:
        return None  # not a real number in [0, 2]: never clamped, never judged
    s = value / 2
    probabilities = answer.get("probabilities")
    if isinstance(probabilities, dict):
        levels = {str(k): _number(v) for k, v in probabilities.items()}
        if all(levels.get(k) is not None for k in ("0", "1", "2")):
            top = max(("0", "1", "2"), key=lambda k: levels[k])
            if (top == "0" and s >= JevThresholds.FILL_BLANK_CONTRADICTION_HIGH) or (
                top == "2" and s <= JevThresholds.FILL_BLANK_CONTRADICTION_LOW
            ):
                return None  # the score contradicts its own distribution by two levels
    confidence = _number(answer.get("confidence"))
    multi = _probability(answers.get("multi1")) if ask_multi else None
    return s, confidence, multi
