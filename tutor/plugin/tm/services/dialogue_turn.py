"""Run one dialogue tutoring turn on the live path.

The dialogue planner retrieves material through a bounded tool loop, builds a
turn plan, and gives that plan plus the same material to the writer. The writer's
reply is checked for transport and citation problems, then returned for the normal
rendering and delivery path. A turn that fails returns a :class:`DialogueFailure`, whose fixed
message is all the student gets; cancellation propagates.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import pathlib
import re
import time
import traceback
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    MutableMapping,
    NoReturn,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from ..host.ports import BridgeFatalError
from ..infra.registry import model_has_vision
from . import book_figures, citation_sources, presentation, turn_outcome, turn_points
from .bridge import (
    ALL_GIVEN_WHOLE,
    NO_FILE_SEARCHED,
    BridgeFigure,
    BridgeSource,
    BridgeSourceFormatter,
    search_limits,
)
from .citation_marks import citation_marks
from .citation_sources import split_sources
from .conversation_context import ContextBudget, TokenEstimate, history_math
from .dialogue_arms import EffectiveArm, resolve_arm
from .dialogue_attachments import NO_WORDS, AttachmentRef, AttachmentSet
from .dialogue_checks import Finding, metrics, restore_entities, run_checks
from .dialogue_focus import CoursePoints, FocusRejected
from .dialogue_memory import EarlierTurns, SessionMemory, strip_archive_ids
from .dialogue_planner import (
    PLAN_GRACE_SECONDS,
    SEARCH_FAILED,
    CalculationChecker,
    PlannerContext,
    PlannerFailure,
    PlannerResult,
    WikiReader,
    run_planner,
)
from .dialogue_writer import (
    EVIDENCE_TOKENS,
    CourseNotation,
    WriterContext,
    WriterFailure,
    WriterMessages,
    WriterResult,
    build_writer_messages,
    course_notation,
    failure_code,
    plan_source_ids,
    plan_text,
    write_turn,
)
from .math_delimiters import (
    log_delimiter_stats,
    normalize_double_delimiters,
    repair_display_mismatches,
)
from .notation_first_use import NotationPromptSections
from .teaching_plan import NONE_MARK, TurnPlan
from .turn_boundary import split_session_summary
from .turn_model import RetrievalRequest
from .turn_points import POINTS_ROLE
from .writer_budget import budget_sources, evidence, single_web_source_rows

#: The query sent to the bridge is cut there anyway (``bridge.retrieve``).
MAX_QUERY_CHARS = 800

#: Rendered citation markup in stored tutor replies (``citation_sources.render_citations``): the
#: ``:cite[N]{loc=…}`` directives and the ``:::references[…]`` container up to its ``:::``.
_STORED_CITE = re.compile(r'(?<![:\\])[ \t]*:cite\[[^\]\n]*\](?:\{[^}\n]*\})?')
_STORED_REFERENCES = re.compile(r"\n?:::references\[.*?(?:\n:::[ \t]*(?=\n|$)|\Z)", re.S)

#: Free-text error strings from the gateway or a model are cut to this length in the turn
#: log (they are diagnostics; keys are already redacted by the gateway).
MAX_ERROR_CHARS = 80

#: Logged reason of a turn whose settings name a model the registry does not have.
MODEL_NOT_REGISTERED = "model_not_registered"
#: Fallback total for the turn's writer calls when ``writer_call_timeout_seconds`` is off.
WRITER_BUDGET_SECONDS = 240.0
#: One dialogue turn, planning to finished text. A turn normally takes 15 to 45 seconds; the app
#: gives up on a turn after 600. The time the planner waits for its tools and a plan finished in its grace
#: make the turn that much longer.
TURN_BUDGET_SECONDS = 180.0
#: Part of it the planner leaves to the writer.
WRITER_RESERVE_SECONDS = 60.0

#: The ``sources`` of a search whose matches the planner already has in full.
ALL_SHOWN = ("Nothing new: every match was already given to you by an earlier call this turn. "
             "Their ids are in already_shown.")
#: The answer to a request whose matches the planner already has. It is about these words only:
#: other words may match a passage that was never given.
NO_MORE = {
    kind: f"Nothing more for this request: {matches} has been given to you. Ask again only for a different "
          "passage, in words or a language that its text would use; otherwise plan with what you have."
    for kind, matches in (("from_student", "every passage of the student's that matches it"),
                          ("reference", "every reference that matches it"))}
#: The same after a search that did not look at everything: another request may still find more.
NOTHING_NEW = ("Nothing new: what this search could match was already given to you, but it did not cover "
               "everything; notes says what it missed. "
               "Ask again only for a different passage, or if notes says how; otherwise plan with what "
               "you have.")
#: What the planner reads of a search that did not finish.
UNFINISHED, = search_limits(["部分检索不可用:"])


def _request_key(request: RetrievalRequest) -> str:
    """The same for a request repeated in the same words."""
    fields = dataclasses.asdict(request) | {"content": " ".join(request.content.casefold().split())}
    return json.dumps(fields, sort_keys=True, ensure_ascii=False, default=str)


def nothing_found(limits: Sequence[str], *, files_sent: bool) -> str:
    """What an empty search for something of the student's means when no sent file could be searched.

    Args:
        limits: the notes the planner reads beside it.
        files_sent: whether the student sent files or pictures, which the planner then has.
    """
    told = ("What could be read of the files and pictures they sent is with the conversation, and "
            "<attachments> marks what could not; " if files_sent else "They sent no file or picture; ")
    # Only these limits are about the other material. A sent file that was not read is marked in <attachments>.
    gap = any(limit == UNFINISHED or "the student's own material" in limit for limit in limits)
    told += ("nothing matched in the part of their other material that was searched, and notes says what was "
             "not. " if gap else "no passage of their other material matched. ")
    ask = "Ask the student for the passage only if the turn cannot go on without its exact words."
    if UNFINISHED in limits:
        return f"{told}Request it once more, unless you already have. After that: {ask[0].lower()}{ask[1:]}"
    return (f"{told}{ask} Request it again only in different words, or another language, that the text itself "
            "would use.")


@dataclasses.dataclass(frozen=True)
class TurnInputs:
    """What the pipe has decided about the turn before retrieval.

    Attributes:
        messages: the request's chat messages, the student's latest message last.
        user_text: the student's latest message as the pipe read it (JSON for list
            content); the turn itself reads ``TurnMessage.text`` from ``messages``.
        uid: the account id the experiment lists accounts by.
        user_valves: per-user valves (``None`` in service mode).
        model_in: the request's model field (the writer pick honours a registered one).
        discipline: the turn's discipline.
        contract: the turn contract (request fields, notation snapshot).
        attachments: the photos and files of the conversation, by reference, newest first.
        earlier_turns: the points of earlier turns, oldest first; for the planner only.
        handoff_allowed: whether the backend will start academic affairs if this turn is handed off.
    """

    messages: Sequence[Mapping[str, Any]]
    user_text: str
    uid: str
    user_valves: Any
    model_in: str
    discipline: str
    contract: MutableMapping[str, Any]
    attachments: Sequence[AttachmentRef] = ()
    earlier_turns: Sequence[turn_points.EarlierTurn] = ()
    handoff_allowed: bool = False


@dataclasses.dataclass(frozen=True)
class DialogueReply:
    """A delivered dialogue turn: the rendered text the pipe streams, then :func:`finish`.

    ``focus`` is the turn's ``turn_focus`` event data; ``None`` without a course or a usable report.
    ``attachment_notes`` tell the student what of the files just sent was not read; they are not
    part of ``text``. ``points`` is the ``turn_points`` event data.
    """

    text: str
    arm: EffectiveArm
    focus: Optional[Mapping[str, Any]] = None
    attachment_notes: Tuple[str, ...] = ()
    points: Optional[Mapping[str, Any]] = None


@dataclasses.dataclass(frozen=True)
class DialogueHandoff:
    """The turn is academic affairs' work: ``request`` says what the student asks for, ready to send.

    There are no notes on unread attachments: academic affairs reads them itself.
    """

    request: str


#: The longest ``request`` of ``tm.stream_event.v10``.
MAX_HANDOFF_REQUEST_CHARS = 800


def handoff_request(plan: TurnPlan, latest: str) -> Tuple[str, str]:
    """What the student asks for, in 1 to 800 characters, and where the words are from.

    The plan's own words for it, else the student's message. Academic affairs reads the conversation
    too, so weaker words cost less than failing the turn.
    """
    for origin, text in (("plan", plan.handoff_request), ("student", latest)):
        if text and text.strip():
            break
    else:
        origin, text = "fixed", "See the student's latest message."
    words = " ".join(text.split())
    if len(words) > MAX_HANDOFF_REQUEST_CHARS:
        words = words[:MAX_HANDOFF_REQUEST_CHARS - 1] + "…"
    return words, origin


@dataclasses.dataclass(frozen=True)
class DialogueFailure:
    """The turn failed: ``code`` is the key of the student's message in ``FAILURE_REPLIES``.

    ``reason`` is the cause to log when it has no code of its own.
    """

    code: str
    reason: str = ""


async def run(owner: Any, inputs: TurnInputs,
              emitter: Any) -> Union[DialogueReply, DialogueHandoff, DialogueFailure]:
    """Plan and write one dialogue turn.

    Args:
        owner: the ``Pipe`` (valves, gateway, logging, status events, retrieval, citations).
        inputs: the turn as decided before retrieval.
        emitter: the status/event emitter.

    Returns:
        The reply to stream, or the failure to report (its reason is in the ``dialogue_turn``
        record), or the handoff when the planner gives the turn to academic affairs: nothing is
        written then.

    Raises:
        asyncio.CancelledError: the turn was aborted.
        BridgeFatalError: the retrieval contract is incompatible; the whole turn ends in error.
    """
    arm = resolve_arm(owner.valves, inputs.uid)
    turn = _Turn(owner, inputs, arm, emitter)
    outcome: Union[DialogueReply, DialogueHandoff, DialogueFailure]
    try:
        outcome = await turn.run()
    except asyncio.CancelledError:
        turn.record["cancelled"] = True
        raise
    except BridgeFatalError as exc:
        turn.record["fatal"] = exc.code
        raise
    except Exception as exc:  # noqa: BLE001 - reported as a failed turn; CancelledError is not an Exception.
        turn.record["failed"] = "exception"
        turn.record["error"] = type(exc).__name__
        # Not the message: it can quote the student.
        owner._log("warning", "dialogue_turn_exception", err=type(exc).__name__, frame=_raised_at(exc))
        outcome = DialogueFailure("turn_failed")
    finally:
        turn.record["total_latency"] = round(time.monotonic() - turn.started, 3)
        failed = turn.record.get("failed") or turn.record.get("fatal")
        owner._log("warning" if failed else "info", "dialogue_turn",
                   **turn.record)
    return outcome


def _raised_at(exc: BaseException) -> str:
    """``file.py:line`` of the innermost frame in this service's own code."""
    root = str(pathlib.Path(__file__).resolve().parents[2])
    frames = [f"{pathlib.Path(frame.f_code.co_filename).name}:{line}"
              for frame, line in traceback.walk_tb(exc.__traceback__)
              if frame.f_code.co_filename.startswith(root)]
    return frames[-1] if frames else "-"


async def finish(owner: Any, emitter: Any, reply: DialogueReply) -> None:
    """After the text: the ``sources`` event for its citations, the turn's points, then its ``turn_focus``.

    Only a reply that was streamed to its end gets here, so an undelivered turn reports nothing.
    No ``move_executed`` (the dialogue plan is not a planner step) and no notation events
    (the dialogue plan lists no ``new_notation``).
    """
    await citation_sources.emit(emitter, owner)
    await turn_points.emit(emitter, reply.points)
    if reply.focus is not None:
        await owner._turn_focus.emit_data(emitter, reply.focus)


# ── conversation ───────────────────────────────────────────────────────────────────


def conversation(messages: Sequence[Mapping[str, Any]]) -> Tuple[List[Dict[str, str]], str]:
    """The history before the student's latest message, and that message's text.

    Text is ``TurnMessage.text``: the text parts of list content, never image data. System
    rows are left out: the session summary reaches the prompts through
    :class:`~.dialogue_memory.SessionMemory`, never as conversation. The app's pointer to an
    exchange it could not fit is not a student message either. Tutor replies lose their rendered citation markup
    (:func:`strip_citation_markup`). The latest student message is taken by position, so an
    image-only message (no text) is still the latest one; an earlier one reads ``NO_WORDS``. A turn that failed leaves a
    student message with no tutor reply; trailing student messages are merged into the
    latest one, and consecutive student messages inside the history are merged, so the
    writer and planner never see two student turns in a row.

    Returns:
        ``(history, latest)``: history as ``{"role", "content"}`` dicts, oldest first;
        ``latest`` is ``""`` when the student's messages since the last reply have no text.
    """
    history, latest, _places = _placed_conversation(messages)
    return history, latest


def _placed_conversation(messages: Sequence[Mapping[str, Any]],
                         ) -> Tuple[List[Dict[str, str]], str, Dict[int, int]]:
    """:func:`conversation`, and where each tutor reply of the history is in ``messages``."""
    _summary, rest = split_session_summary(messages)
    places = iter([index for index, message in enumerate(messages) if message.get("role") == "assistant"])
    rows: List[Dict[str, Any]] = []
    for message in rest:
        if message.role not in ("user", "assistant"):
            continue
        text = history_math(message.text)
        if message.role == "assistant":
            text = strip_citation_markup(text)
        rows.append({"role": message.role, "content": text.strip(),
                     "place": next(places, None) if message.role == "assistant" else None})
    latest: List[str] = []
    while rows and rows[-1]["role"] == "user":
        latest.insert(0, rows.pop()["content"])
    # A student row without text was a picture on its own; the tutor's reply to it must not stand alone.
    rows = [row if row["content"] or row["role"] != "user" else {**row, "content": NO_WORDS}
            for row in rows]
    rows = [row for row in rows if row["content"]]
    history: List[Dict[str, str]] = []
    replies: Dict[int, int] = {}
    for row in rows:
        if history and history[-1]["role"] == row["role"] == "user":
            history[-1]["content"] += "\n\n" + row["content"]
        else:
            history.append({"role": row["role"], "content": row["content"]})
            if row["place"] is not None:
                replies[len(history) - 1] = row["place"]
    return history, "\n\n".join(text for text in latest if text), replies


def planner_history(messages: Sequence[Mapping[str, Any]], earlier: Sequence[turn_points.EarlierTurn], *,
                    can_read: bool) -> List[Dict[str, str]]:
    """The history as the planner reads it: earlier turns by the points they were written from.

    Points stand in place of the reply, except that the last reply stays beside its points: the student goes on
    from its words, and only they show what the writer made of the points. It is the last one in the
    conversation, however many questions after it were never answered. A turn without points keeps its reply. Turns listed without a place are older than everything in ``messages``.
    """
    history, _latest, places = _placed_conversation(messages)
    by_place = {turn.reply_index: turn for turn in earlier if turn.reply_index is not None}
    last_reply = max(places, default=None)
    rows: List[Dict[str, str]] = []
    for turn in earlier:
        if turn.reply_index is None:
            rows.append({"role": "user", "content": history_math(turn.student).strip() or NO_WORDS})
            rows.append({"role": POINTS_ROLE, "content": turn_points.for_planner(turn, can_read=can_read)})
    for index, row in enumerate(history):
        turn = by_place.get(places[index]) if index in places else None
        if turn is not None:
            rows.append({"role": POINTS_ROLE, "content": turn_points.for_planner(turn, can_read=can_read)})
        if turn is None or index == last_reply:
            rows.append(row)
    return rows


def history_budget(latest: str, window: int, evidence_tokens: int) -> int:
    """Tokens left for earlier turns, summarised or not, under the 60 % context guard."""
    return (int(window * ContextBudget.SHARE) - ContextBudget.PROMPT_RESERVE_TOKENS
            - int(evidence_tokens) - TokenEstimate.of(latest))


def fit_memory(memory: SessionMemory, budget: int) -> SessionMemory:
    """The summary whole or not at all; the recent turns keep at least half of the budget."""
    tokens = TokenEstimate.of(memory.for_planner(can_read=True))
    return memory if tokens <= budget // 2 else memory.without_notes()


def fit_history(history: List[Dict[str, str]], latest: str, window: int,
                evidence_tokens: int, memory_tokens: int = 0) -> List[Dict[str, str]]:
    """Drop the oldest messages until the conversation fits the 60 % context guard.

    The guard is ``ContextBudget``'s (60 % of the smaller context window, minus the prompt
    reserve); the dialogue writer's evidence budget and the session summary
    are reserved as well.
    """
    budget = history_budget(latest, window, evidence_tokens) - memory_tokens
    kept = list(history)
    total = sum(TokenEstimate.of(row["content"]) for row in kept)
    while kept and total > budget:
        total -= TokenEstimate.of(kept.pop(0)["content"])
    return kept


def fit_planner_history(rows: List[Dict[str, str]], budget: int) -> List[Dict[str, str]]:
    """Drop the oldest turns whole until the rest fits; of the last one, the reply goes before its points."""
    turns: List[List[Dict[str, str]]] = []
    for row in rows:
        if row["role"] == "user" or not turns:
            turns.append([])
        turns[-1].append(row)
    sizes = [sum(TokenEstimate.of(row["content"]) for row in turn) for turn in turns]
    while len(turns) > 1 and sum(sizes) > budget:
        del turns[0], sizes[0]
    kept = [row for turn in turns for row in turn]
    if sum(sizes) > budget and any(row["role"] == POINTS_ROLE for row in kept):
        kept = [row for row in kept if row["role"] != "assistant"]
    return kept if sum(TokenEstimate.of(row["content"]) for row in kept) <= budget else []


# ── fixture selection and citations ────────────────────────────────────────────────


def _first_student_message(messages: Sequence[Any]) -> str:
    """Read the first student's text for stable, session-wide fixture selection."""
    for message in messages:
        role = message.get("role") if isinstance(message, Mapping) else getattr(message, "role", None)
        if role != "user":
            continue
        text = message.get("text") if isinstance(message, Mapping) else getattr(message, "text", None)
        if isinstance(text, str):
            return text
        content = message.get("content") if isinstance(message, Mapping) else None
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text") or "") for part in content
                if isinstance(part, Mapping) and isinstance(part.get("text"), str)
            )
    return ""


def handout_citations(reply: str, source_ids: Sequence[int], *, plan: str = "",
                      student: str = "") -> Tuple[str, int]:
    """``[N]`` → ``[c:N]`` for ids the writer saw; other cited ids are removed.

    Brackets that do not cite (:func:`citation_marks`: intervals, lists, code, math) are left
    alone. Returns the text and how many ids were removed.
    """
    allowed = frozenset(int(number) for number in source_ids or ())
    removed = 0
    out: List[str] = []
    cursor = 0
    for mark in citation_marks(reply, allowed, plan=plan, student=student):
        kept = [number for number in mark.ids if number in allowed]
        removed += len(mark.ids) - len(kept)
        out += [reply[cursor:mark.start],
                "[c:" + ",".join(map(str, kept)) + "]" if kept else ""]
        cursor = mark.end
    return "".join(out) + reply[cursor:], removed


def strip_citation_markup(text: str) -> str:
    """A stored tutor reply without its rendered citations and reference list, its figures in words.

    The app stores the tutor's reply as streamed, with ``:cite[N]`` directives, figures with their
    addresses and the ``:::references[…]`` container; the dialogue prompts must neither read them
    as content nor copy them into a new reply.
    """
    text = book_figures.figures_as_words(_STORED_REFERENCES.sub("", text))
    return _STORED_CITE.sub("", text).rstrip()


# ── the turn ───────────────────────────────────────────────────────────────────────


class _Failed(Exception):
    """The turn stops here (reason already recorded); the fields are :class:`DialogueFailure`'s."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


class _SearchTurn:
    """One planner search's place in line: what it found is taken into the turn after the searches begun before it.

    Its event is set once it has ended and every search begun before it has its event set, so a search that
    fails or is stopped lets the next one go only when the earlier ones are in too.
    """

    def __init__(self, before: "Optional[_SearchTurn]") -> None:
        self.before, self.after = before, None
        self.ended = False
        self.taken = asyncio.Event()
        if before is not None:
            before.after = self

    async def wait(self) -> None:
        """Until the searches begun before this one are in."""
        if self.before is not None:
            await self.before.taken.wait()

    def end(self) -> None:
        """This search is in or will not be; let the next ones go that wait only for it."""
        self.ended = True
        turn: Optional[_SearchTurn] = self
        while turn is not None and turn.ended and (turn.before is None or turn.before.taken.is_set()):
            turn.taken.set()
            turn = turn.after


class _Turn:
    """State of one dialogue turn; ``record`` becomes the ``dialogue_turn`` log record."""

    def __init__(self, owner: Any, inputs: TurnInputs, arm: EffectiveArm, emitter: Any) -> None:
        self.owner = owner
        self.inputs = inputs
        self.arm = arm
        self.emitter = emitter
        self.started = time.monotonic()
        self.valves = owner.valves
        self.gateway = getattr(owner, "_llm", None)
        # Set at the start of _run, inside the failure guard (both may raise on a bad setup).
        self.prompts: Any = None
        self.items: List[BridgeSource] = []
        # Ids of ``items`` whose whole text the planner has already been given this turn.
        self.shown: set[int] = set()
        #: Book figures the searches of this turn returned, by the id the models know them by.
        self.figures: Dict[str, BridgeFigure] = {}
        # Kinds of material of which nothing is left that the planner has not been given.
        #: Requests that a complete search had nothing more for.
        self.exhausted: set[str] = set()
        # Whether a search of this turn looked into the student's files, with or without a match.
        self.files_searched = False
        self.record_searches: List[Dict[str, Any]] = []
        # The search begun last, so that the next one is taken into the turn after it.
        self.last_search: Optional[_SearchTurn] = None
        self.memory = SessionMemory()
        self.attachments = AttachmentSet()
        self.course: Optional[CoursePoints] = None
        self.declared_focus: Any = None
        self.earlier_history = False
        self.earlier_turns: Optional[EarlierTurns] = None
        self.learner_records = None
        self.writer_id = ""
        self.writer_deadline: Optional[float] = None
        self.planner_overrun = 0.0
        self.record: Dict[str, Any] = {
            "arm": arm.arm or "-",
            "planner_model": arm.planner_model or "-",
            "jev": arm.jev, "writer_model": arm.writer_model or "-",
        }

    async def run(self) -> Union[DialogueReply, DialogueHandoff, DialogueFailure]:
        try:
            return await self._run()
        except _Failed as failed:
            return DialogueFailure(failed.code, failed.reason)
        finally:
            if self.attachments:
                self.record["attachments"] = self.attachments.record()

    async def _run(self) -> Union[DialogueReply, DialogueHandoff]:
        owner, inputs = self.owner, self.inputs
        self.prompts = owner._prompt_registry()
        from .learner_records import LearnerRecords

        if isinstance(inputs.contract.get("_learner_record"), Mapping):
            self.learner_records = LearnerRecords(owner, inputs.contract["_learner_record"])
        self.writer_id = owner._writer_id(inputs.user_valves, inputs.model_in, inputs.discipline)
        focus = getattr(owner, "_turn_focus", None)
        self.course = CoursePoints.from_view(focus.view) if focus is not None else None
        history, latest = conversation(inputs.messages)
        if not latest and not any(ref.turns_ago == 0 for ref in inputs.attachments):
            # Nothing to plan from.
            self._fail("empty_message", "empty_message")
        self._require_registered_models()
        if inputs.attachments:
            await self._load_attachments()
        window = self._context_window()
        evidence_tokens = int(getattr(self.valves, "writer_evidence_max_tokens", EVIDENCE_TOKENS))
        # Both models get this besides the conversation: the sources and what the student attached.
        material_tokens = evidence_tokens + self.attachments.tokens()
        memory = SessionMemory.read(inputs.messages)
        self.memory = fit_memory(memory, history_budget(latest, window, material_tokens))
        memory_tokens = TokenEstimate.of(self.memory.for_planner(can_read=True))
        history = fit_history(history, latest, window, material_tokens, memory_tokens)
        self.earlier_history = memory.earlier_turns or any(
            turn.reply_index is None for turn in inputs.earlier_turns)
        if memory.unread_chars:
            owner._log("warning", "session_summary_unreadable", chars=memory.unread_chars)
        if memory.notes or memory.missing:
            self.record["session_summary"] = {
                "notes": len(self.memory.notes), "tokens": memory_tokens,
                "dropped": self.memory != memory, "missing_turn": bool(memory.missing)}
        if inputs.earlier_turns:
            self.memory = self.memory.opening(turn.archive_id for turn in inputs.earlier_turns)
        if self._can_read_earlier_turns():
            self.earlier_turns = EarlierTurns(owner, self.memory)
            self.record["earlier_turns_read"] = self.earlier_turns.reads
        self.record["history_messages"] = len(history)
        planner_rows = history
        if inputs.earlier_turns:
            planner_rows = fit_planner_history(
                planner_history(inputs.messages, inputs.earlier_turns, can_read=self.earlier_turns is not None),
                history_budget(latest, window, material_tokens) - memory_tokens)
            self.record["earlier_points"] = {
                "listed": len(inputs.earlier_turns),
                "shown": sum(row["role"] == POINTS_ROLE for row in planner_rows),
                "tokens": sum(TokenEstimate.of(row["content"]) for row in planner_rows)}

        owner._bundle_meta = {}
        self.record["retrieval"] = {"mode": self.arm.retrieval, "kept": 0, "latency": 0.0}
        if self.arm.retrieval != "off" and not self._search_enabled():
            self.record["retrieval"]["skipped"] = "disabled"
            await owner._emit(self.emitter, "④ 检索 → 跳过（未启用）", stage="retrieval")
        self.record["searches"] = self.record_searches
        plan = await self._plan(planner_rows, latest, self.items, evidence_tokens)
        if plan.handoff != NONE_MARK:
            request, origin = handoff_request(plan, latest)
            self.record["handoff"] = {"to": plan.handoff, "request_from": origin, "chars": len(request)}
            # Not "delivered": whether the student got an answer is for academic affairs to say.
            owner._log("info", "turn_outcome", outcome="handed_over", reason=plan.handoff, hard=[],
                       path="dialogue")
            return DialogueHandoff(request)
        items = self.items

        notation = self._notation()
        from .about_me import student_information
        # Only what the plan names reaches the writer, so whether a figure is shown is the planner's choice.
        named = book_figures.figure_ids(plan.said())
        figures = {fid: self.figures[fid] for fid in named if fid in self.figures}
        request = build_writer_messages(
            plan, history, latest, items, notation, self.arm, prompts=self.prompts,
            reply_language=str(getattr(owner, "_turn_language", "") or ""),
            evidence_tokens=evidence_tokens,
            first_use=self._first_use(plan),
            session_summary=self.memory.for_writer(), earlier_turns=self.earlier_history,
            student_information=student_information(
                inputs.contract, str(getattr(self.valves, "runtime_dir", "") or "")),
            attachments=self.attachments,
            picture_protocol=self._picture_protocol(self.arm.writer_model or self.writer_id),
            figures=book_figures.figures_block(figures))
        self.record["sources_sent"] = request.source_count
        self.record["source_ids"] = len(request.source_ids)
        cited = {number for number in plan_source_ids(plan) if number <= len(items)}
        self.record["cited_omitted"] = len(cited - set(request.source_ids))
        self.record["cited_clipped"] = len(cited & set(request.clipped_ids))

        reply = await self._write(request, "writer", lambda text: not book_figures.place_figures(
            text, figures, named=named).text.strip())
        reply = await self._post_write(plan, history, latest, request, notation, reply)
        language = getattr(owner, "_turn_language", "")
        placed = self._place_figures(reply, figures, named)
        text, removed = handout_citations(placed.text, request.source_ids,
                                          plan=plan_text(plan), student=latest)
        if removed:
            self.record["citations_removed"] = removed
        text = book_figures.cite_figures(text, self._number_figures(placed.captions))
        text = owner._render_citations(text, inputs.discipline)
        text = book_figures.render_figures(text, placed, figures, given=request.source_ids,
                                           english=presentation.answer_english(language, text))
        text = presentation.localize_notes(text, presentation.answer_english(language, text))
        text = presentation.normalize(text)
        if not text.strip():
            self._fail("empty_after_render", "empty_body")
        owner._turn_failure_reason = ""
        # The line delivered-turn counts are made from.
        owner._log("info", "turn_outcome", outcome="delivered", reason="body_ready", hard=[],
                   path="dialogue")
        await owner._emit(self.emitter, "⑦ 发出…", stage="output")
        await turn_outcome.delivery_status(owner, {"ok": True}, self.emitter)
        return DialogueReply(text=text, arm=self.arm, focus=self._focus(),
                             points=turn_points.event_data(plan, items),
                             attachment_notes=self._attachment_notes(text))

    def _place_figures(self, reply: str, figures: Mapping[str, BridgeFigure],
                       named: Sequence[str]) -> book_figures.PlacedFigures:
        placed = book_figures.place_figures(reply, figures, named=named)
        if self.figures or placed.removed:
            self.record["figures"] = {"found": len(self.figures), "planned": len(named),
                                      "shown": len(placed.captions), "removed": list(placed.removed)}
        if placed.removed:
            self.owner._log("warning", "reply_pictures_removed", reasons=list(placed.removed))
        return placed

    def _number_figures(self, shown: Iterable[str]) -> Dict[str, int]:
        """Number the books of the shown figures after the turn's sources, so that they can be cited."""
        bundle, numbers = self.owner._bundle_meta, {}
        for fid in shown:
            numbers[fid] = max(bundle, default=0) + 1
            bundle[numbers[fid]] = book_figures.figure_source(self.figures[fid])
        return numbers

    def _focus(self) -> Optional[Dict[str, Any]]:
        """This turn's ``turn_focus`` event data, from what the planner declared with its plan."""
        if self.course is None:
            return {"event_type": "turn_focus", "kp_id": None,
                    "payload": {"points": [], "navigation": "none"}}
        try:
            data = self.course.event(
                self.declared_focus,
                english=str(getattr(self.owner, "_turn_language", "") or "").lower().startswith("en"),
                # The end of the reply may be missing: a stream without a finish mark, or a first
                # draft that looked unfinished and went out because the retry gave nothing better.
                cut_off=bool(self.record["writer"].get("finish_missing")
                             or self.record["writer"].get("retry_problem")))
        except Exception as exc:  # noqa: BLE001 - the report must never cost the student the reply
            code = str(exc) if isinstance(exc, FocusRejected) else type(exc).__name__
            self.record["turn_focus"] = {"rejected": code}
            self.owner._log("warning", "turn_focus_rejected", reason=code)
            return None
        self.record["turn_focus"] = {
            "points": [f"{point['relation']}:{point['coverage']}" for point in data["payload"]["points"]],
            "navigation": data["payload"]["navigation"]}
        return data

    def _fail(self, reason: str, code: str) -> NoReturn:
        self.record["failed"] = reason
        raise _Failed(code)

    def _require_registered_models(self) -> None:
        """Stop before any paid planning when a model this turn may call is not registered.

        Startup refuses such settings, but the valves and the registry are read again every turn.
        """
        models = {"planner": self._planner_model(), "writer": self.arm.writer_model or self.writer_id}
        missing = {role: model for role, model in models.items()
                   if not self.owner._reg.is_registered(model)}
        if missing:
            self.record["unregistered_models"] = missing
            self.record["failed"] = MODEL_NOT_REGISTERED
            raise _Failed("turn_failed", MODEL_NOT_REGISTERED)

    # ── attachments ──

    async def _load_attachments(self) -> None:
        owner = self.owner
        owner._check_cancelled()
        await owner._stage(self.emitter, "📎 查看你发的图片和文件…", "retrieval")
        self.attachments = AttachmentSet(self.inputs.attachments,
                                         getattr(owner, "_bridge_port", lambda: None)())
        await owner._await_with_heartbeat(self.attachments.load(), self.emitter, "④ 读取附件")
        if self.attachments.pictures and not self._picture_protocol(self._planner_model()):
            # A plan made without the pictures says nothing about them, so the writer gets none either.
            self.attachments.hide_pictures("planner_no_vision")

    def _picture_protocol(self, model_id: str) -> str:
        """The protocol to send a model pictures with; empty when it takes none."""
        _base, _key, model, protocol = self.owner._reg_obj.provider_of(model_id)
        capabilities = str(getattr(self.valves, "model_capabilities_path", "") or "")
        return protocol if model_has_vision(capabilities, model) else ""

    def _attachment_notes(self, text: str) -> Tuple[str, ...]:
        if not self.attachments:
            return ()
        language = str(getattr(self.owner, "_turn_language", "") or "")
        return self.attachments.student_notes(
            english=presentation.answer_english(language, text),
            searched=self.files_searched)

    # ── planning ──

    async def _plan(self, history: List[Dict[str, str]], latest: str, items: List[Any],
                    evidence_tokens: int) -> TurnPlan:
        owner = self.owner
        await owner._emit(self.emitter, "⑤ 对话规划…", stage="planning")
        await owner._stage(self.emitter, "📝 设计这节课的知识框架…", "planning")
        owner._check_cancelled()
        context = dataclasses.replace(self._planner_context(),
                                      sources=items, evidence_tokens=evidence_tokens)
        began = time.monotonic()
        first = await owner._await_with_heartbeat(
            run_planner(self.arm, history, latest, context),
            self.emitter, "⑤ 对话规划仍在进行")
        # Neither waiting for the planner's tools nor a plan finished in its grace may cost the writer its time.
        waited = first.tool_wait_seconds
        self.planner_overrun = waited + min(PLAN_GRACE_SECONDS,
                                            max(0.0, time.monotonic() - began - context.budget_seconds - waited))
        self._log_plan("plan", first)
        if isinstance(first, PlannerFailure):
            self._fail("planner:" + first.reason, "planning_failed")
        self.declared_focus = first.turn_focus
        # Archive ids are the planner's handles; in a point the writer could copy one to the student.
        return first.plan.with_text(strip_archive_ids)

    def _can_read_earlier_turns(self) -> bool:
        port = getattr(self.owner, "_bridge_port", lambda: None)()
        return bool(self.memory.archive_ids) and callable(getattr(port, "session_source", None))

    def _context_window(self) -> int:
        """The smaller context window of the models this arm actually calls.

        As ``conversation_context.context_window``, but with the arm's planner and writer
        models instead of the registry defaults; an unknown model counts as 128K.
        """
        planner = self._planner_model()
        writer = self.arm.writer_model or self.writer_id
        windows = []
        for model in filter(None, (planner, self._second_model(), writer)):
            try:
                windows.append(ContextBudget.window(self.owner._reg_obj.resolve_model(model)))
            except Exception:  # noqa: BLE001 - an unknown model uses the 128K default
                windows.append(ContextBudget.DEFAULT_WINDOW)
        return min(windows)

    def _planner_model(self) -> str:
        return self.arm.planner_model or self.owner._planner_id(self.inputs.user_valves, "simple")

    def _second_model(self) -> str:
        """An arm that sets its own planner is there to be measured, so nothing else answers for it."""
        return "" if self.arm.planner_model else str(getattr(self.valves, "planner_second_model", "") or "")

    def _turn_remaining(self) -> float:
        return self.started + TURN_BUDGET_SECONDS + self.planner_overrun - time.monotonic()

    def _planner_budget(self) -> float:
        """What the turn has left, less the writer's share.

        The turn has no other way to an answer, so the planner gets all of it; one plan in a
        hundred takes nearly that long.
        """
        return max(1e-3, self._turn_remaining() - WRITER_RESERVE_SECONDS)

    def _planner_context(self) -> PlannerContext:
        from .about_me import student_information
        return PlannerContext(
            gateway=self.gateway, prompts=self.prompts,
            default_model=self.owner._planner_id(self.inputs.user_valves, "simple"),
            second_model=self._second_model(),
            call_timeout=float(getattr(self.valves, "request_timeout", 240.0)),
            budget_seconds=self._planner_budget(),
            wiki=WikiReader(self.prompts),
            search=self._search_material if self._search_enabled() else None,
            known_answer=self._known_answer,
            memory=self.memory, earlier_turns=self.earlier_turns, course=self.course,
            learner_records=self.learner_records,
            attachments=self.attachments, may_hand_off=self.inputs.handoff_allowed,
            calculation=CalculationChecker(),
            calculation_enabled=bool(getattr(self.valves, "planner_calculation_check", True)),
            reply_language=str(getattr(self.owner, "_turn_language", "") or ""),
            notation=self._notation().table,
            student_information=student_information(
                self.inputs.contract, str(getattr(self.valves, "runtime_dir", "") or "")))

    def _log_plan(self, key: str, outcome: Any) -> None:
        fields: Dict[str, Any] = {"model": outcome.model, "mode": outcome.mode,
                                  "attempts": outcome.attempts,
                                  "latency": outcome.latency_seconds,
                                  "tool_wait": outcome.tool_wait_seconds,
                                  "input_chars": outcome.input_chars,
                                  "wiki_opened": list(outcome.wiki_opened),
                                  "t6": outcome.t6 or None,
                                  "calculation_checks": list(outcome.calculation_checks),
                                  "search_notes": list(outcome.search_notes),
                                  "revisions": list(outcome.revisions),
                                  "claim_runs": list(outcome.claim_runs),
                                  "second_requests": list(outcome.second_requests)}
        if isinstance(outcome, PlannerResult):
            plan = outcome.plan
            fields.update(completed_after=outcome.completed_after or None,
                          gist_used=outcome.gist_used,
                          points=len(plan.points), asks=plan.asks_question,
                          point_closed=bool(plan.point_closed))
        else:
            fields.update(failed=outcome.reason, detail=str(outcome.detail)[:MAX_ERROR_CHARS])
        self.record[key] = fields
        self._usage("planner", "dialogue_planner", outcome.model, outcome.usage,
                    outcome.attempts)

    # ── retrieval ──

    def _search_enabled(self) -> bool:
        """Whether the planner is offered material search; ``off`` is the experiment control."""
        return (self.arm.retrieval != "off"
                and (self.arm.retrieval == "fixture"
                     or bool(getattr(self.valves, "enable_retrieval", True))))

    def _known_answer(self, request: RetrievalRequest) -> Optional[Tuple[str, Mapping[str, Any]]]:
        """What a search would come back with, where that is known without running it, and why."""
        if _request_key(request) in self.exhausted:
            return "no_more", {"sources": NO_MORE[request.material_kind]}
        return None

    def _given_ids(self) -> List[str]:
        """Chunk ids a search leaves out: those of the passages the planner has in full.

        A passage the evidence budget cut can come back whole, and a web page dropped for being the
        only evidence can come back next to another source.
        """
        return [chunk_id for i, item in enumerate(self.items, 1) if i in self.shown
                for chunk_id in item.given_ids]

    def _new_figures(self, searched: Mapping[str, Any]) -> Dict[str, BridgeFigure]:
        """The figures of the search that just ended that this turn did not have, under their new ids."""
        known = {figure.asset_id for figure in self.figures.values()}
        fresh: Dict[str, BridgeFigure] = {}
        for figure in searched.get("_retrieval_figures", ()):
            if figure.asset_id not in known:
                fresh[f"fig-{len(self.figures) + len(fresh) + 1}"] = figure
        self.figures.update(fresh)
        return fresh

    async def _search_material(self, request: RetrievalRequest) -> Mapping[str, Any]:
        """Run one planner search and return the material that is new to the planner.

        Earlier results stay in the planner's conversation, so each search spends a whole
        evidence budget on its own sources. Ids run through the turn and never change; a
        repeated match is named by id, and one the budget cut before is sent again.

        Searches of one planner reply run at the same time. What one search found is kept apart from the
        others' until it is read here, and it is taken into the turn in the order the searches began:
        ids, what counts as shown and which answer carries a passage's text are as if they had run one
        after another, whichever ends first.
        """
        started = time.monotonic()
        entry: Dict[str, Any] = {"request": dataclasses.asdict(request), "count": 0}
        self.record_searches.append(entry)
        self.record.setdefault("retrieval", {"mode": self.arm.retrieval})
        searched: Dict[str, Any] = {}
        place = self.last_search = _SearchTurn(self.last_search)
        try:
            items = await self._retrieve_material(request, searched)
            failed = searched.get("_retrieval_error") or self.record["retrieval"].get("error")
            await place.wait()
            items = self._without_single_web(items, searched)
            limits = searched.get("_retrieval_limits")
            noted: Dict[str, Any] = {"notes": limits} if limits else {}
            if new_figures := self._new_figures(searched):
                entry["figures"] = len(new_figures)
                noted["figures"] = book_figures.figures_block(new_figures)
            ids = {item.identity: i for i, item in enumerate(self.items, 1)}
            fresh: List[int] = []
            repeated: List[int] = []
            for item in items:
                identity = item.identity
                if identity in ids:
                    repeated.append(ids[identity])
                    continue
                self.items.append(item)
                ids[identity] = len(self.items)
                fresh.append(len(self.items))
            entry["count"] = len(items)
            entry["source_ids"] = sorted({*fresh, *repeated})
            if self.items:
                self.owner._number_bundle(
                    [BridgeSourceFormatter.format(item) for item in self.items], items=self.items)
            self.record["retrieval"]["kept"] = len(self.items)
            if failed:
                entry["error"] = "retrieval_failed"
                return {"error": SEARCH_FAILED, **noted}
            if (request.material_kind == "from_student"
                    and not {ALL_GIVEN_WHOLE, NO_FILE_SEARCHED} & set(limits or ())):
                self.files_searched = True
            no_more = searched.get("_no_more_sources")
            if no_more:
                entry["no_more"] = no_more
                if no_more == "so_far":
                    return {"sources": NOTHING_NEW, **noted}
                self.exhausted.add(_request_key(request))
                return {"sources": NO_MORE[request.material_kind], **noted}
            if request.material_kind == "from_student" and not items and not self.attachments.searchable:
                return {"sources": nothing_found(limits or (), files_sent=bool(self.attachments)), **noted}
            already_shown = [i for i in dict.fromkeys(repeated)
                             if i in self.shown and i not in fresh]
            pending = [i for i in dict.fromkeys([*fresh, *repeated]) if i not in self.shown]
            block = budget_sources(
                [BridgeSourceFormatter.format(item) for item in self.items], self.items,
                int(getattr(self.valves, "writer_evidence_max_tokens", EVIDENCE_TOKENS)),
                first=pending, only=pending)
            self.shown.update(set(pending) - {*block.omitted, *block.clipped})
            entry["omitted"], entry["clipped"] = len(block.omitted), len(block.clipped)
            result: Dict[str, Any] = {"sources": block.xml, "omitted": len(block.omitted)}
            if block.clipped:
                result["clipped"] = list(block.clipped)
            if already_shown:
                result["already_shown"] = already_shown
                if not pending:
                    # An empty <sources> would read as "nothing matched".
                    result["sources"] = ALL_SHOWN
            return {**result, **noted}
        except asyncio.CancelledError:
            entry["error"] = "interrupted"
            raise
        except BridgeFatalError as exc:
            entry["error"] = exc.code
            raise
        except Exception as exc:  # A failed search is tool feedback, not a failed turn.
            entry["error"] = type(exc).__name__
            self.record["retrieval"]["error"] = type(exc).__name__
            return {"error": SEARCH_FAILED}
        finally:
            place.end()
            entry["latency"] = round(time.monotonic() - started, 3)
            self.record["retrieval"]["latency"] = round(
                sum(row.get("latency", 0) for row in self.record_searches), 3)

    async def _retrieve_material(self, request: RetrievalRequest, searched: Dict[str, Any]) -> List[Any]:
        """The material found for ``request``; what else the search left for the planner goes into ``searched``."""
        owner, contract = self.owner, self.inputs.contract
        if self.arm.retrieval == "fixture":
            owner._check_cancelled()
            await owner._emit(self.emitter, "④ 检索…", stage="retrieval")
            await owner._stage(self.emitter, "🔍 载入实验材料…", "retrieval")
            try:
                scenario_index, items = self._load_fixture_sources()
                if scenario_index is None:
                    owner._log("info", "fixture_miss", set=self.arm.fixture_set)
                await owner._emit(
                    self.emitter, f"④ 检索 → 实验材料 {len(items)} 条", stage="retrieval")
                # Set last: a search that runs beside this one sets its own.
                self.record["retrieval"] = {
                    "mode": "fixture", "set": self.arm.fixture_set,
                    "scenario_index": scenario_index, "count": len(items),
                }
                return items
            except Exception as exc:  # noqa: BLE001 - bad fixture data must not stop a turn.
                owner._bundle_meta = {}
                owner._log("warning", "dialogue_fixture_failed", set=self.arm.fixture_set,
                           err=type(exc).__name__)
                self.record["retrieval"] = {
                    "mode": "fixture", "set": self.arm.fixture_set,
                    "scenario_index": None, "count": 0, "error": type(exc).__name__,
                }
                return []
        owner._check_cancelled()
        await owner._emit(self.emitter, "④ 检索…", stage="retrieval")
        await owner._stage(self.emitter, "🔍 查找你的资料…" if request.material_kind == "from_student"
                           else "🔍 查找知识库与参考来源…", "retrieval")
        requests = (request,)
        if self.arm.retrieval == "unrelated":
            requests = tuple(dataclasses.replace(
                request, content=self.arm.unrelated_query.strip()[:MAX_QUERY_CHARS])
                for request in requests)
        sources, note = await owner._bridge_retrieve(
            request.content, self.emitter, searched, requests=requests, given_ids=self._given_ids(),
            given_assets=[figure.asset_id for figure in self.figures.values()])
        # The turn keeps the failure of the search that ended last, as it did when they ran one by one.
        if code := searched.get("_retrieval_error"):
            contract["_retrieval_error"] = code
        else:
            contract.pop("_retrieval_error", None)
        await owner._emit(self.emitter, f"④ 检索 → {note}", stage="retrieval")
        owner._check_cancelled()
        main, inspire = split_sources(list(sources or []))
        kept_sources: List[str] = []
        items: List[Any] = []
        for source in main:
            item = owner._bridge_item_for(source)
            if item is not None:
                kept_sources.append(source)
                items.append(item)
        info: Dict[str, Any] = {"sources": len(sources or []), "inspire": len(inspire),
                                "unmapped": len(main) - len(items)}
        if self.arm.retrieval == "unrelated":
            info["mode"] = "unrelated"
        info["kept"] = len(items)
        searched["_sources"], searched["_info"] = kept_sources, info
        self.record["retrieval"] = info
        return items

    def _without_single_web(self, items: List[Any], searched: Dict[str, Any]) -> List[Any]:
        """The rows of a search, none when a mastery-path turn would have only one web page.

        Before the evidence budget: a mastery-path turn whose usable rows are all one web page gets no
        sources. What earlier searches of the turn gave counts too: they are left out of this one, so its
        rows alone do not show what the turn has. It runs when the searches begun before this one are in.
        """
        info = searched.get("_info")
        if info is not None:
            self.record["retrieval"] = info
        kept_sources, contract = searched.get("_sources"), self.inputs.contract
        if not items or kept_sources is None or contract.get("workspace_mode") != "mastery_path":
            return items
        given = [BridgeSourceFormatter.format(item) for item in self.items]
        retained: List[str] = []
        limit = int(getattr(self.valves, "writer_evidence_max_tokens", EVIDENCE_TOKENS))
        evidence(kept_sources, items, limit, retained_sources=retained)
        web_rows = single_web_source_rows(
            [*given, *kept_sources], [*self.items, *items], [*given, *retained])
        if not web_rows:
            return items
        if not contract.get("_single_web_source_drop_logged"):
            self.owner._log("info", "single_web_source_dropped", web_rows=web_rows, web_sources=1)
            contract["_single_web_source_drop_logged"] = True
        info.update(single_web_dropped=web_rows, kept=0)
        return []

    def _load_fixture_sources(self) -> Tuple[Optional[int], List[BridgeSource]]:
        """Load the first scenario matching this session's first student message."""
        fixture_dir = pathlib.Path(
            os.environ.get("TM_DIALOGUE_FIXTURE_DIR")
            or (pathlib.Path(__file__).resolve().parents[2] / "runtime" / "fixtures" / "dialogue")
        )
        path = fixture_dir / f"{self.arm.fixture_set}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or set(payload) != {"scenarios"}:
            raise ValueError("fixture root must contain only scenarios")
        scenarios = payload["scenarios"]
        if not isinstance(scenarios, list):
            raise ValueError("fixture scenarios must be a list")
        first_student = _first_student_message(self.inputs.messages).casefold()
        selected_index: Optional[int] = None
        selected: Any = None
        for index, scenario in enumerate(scenarios):
            if not isinstance(scenario, dict) or set(scenario) != {"match", "sources"}:
                raise ValueError("invalid fixture scenario")
            matches = scenario["match"]
            if (not isinstance(matches, list)
                    or any(not isinstance(value, str) or not value for value in matches)):
                raise ValueError("fixture match must be a list of non-empty strings")
            rows = scenario["sources"]
            if not isinstance(rows, list):
                raise ValueError("fixture sources must be a list")
            if selected_index is None and any(value.casefold() in first_student
                                               for value in matches):
                selected_index, selected = index, rows
        # Validate every scenario before using any source, so a malformed file always fails
        # closed even when its malformed row would not have matched this session.
        for scenario in scenarios:
            for row in scenario["sources"]:
                if (not isinstance(row, dict)
                        or set(row) != {"title", "page", "section", "text"}
                        or not isinstance(row["title"], str)
                        or not isinstance(row["text"], str)
                        or not row["text"].strip()
                        or not isinstance(row["section"], str)
                        or (row["page"] is not None and
                            (isinstance(row["page"], bool)
                             or not isinstance(row["page"], (int, str))))):
                    raise ValueError("invalid fixture source")
        if selected_index is None:
            return None, []
        items = []
        for number, row in enumerate(selected, 1):
            chunk_id = f"fx-{self.arm.fixture_set}-{number}"
            page = row["page"]
            items.append(BridgeSource(
                title=row["title"], locator_kind="section" if row["section"] else "page",
                page=page, section=row["section"] or None, chunk_type="text",
                score=None, chunk_id=chunk_id, block_ids=(), text=row["text"],
                source_identity="public_reference", material_role="none",
                page_index=page if type(page) is int else None,
                document_key=f"fixture:{self.arm.fixture_set}",
            ))
        return selected_index, items

    # ── writer ──

    def _notation(self) -> CourseNotation:
        if not bool(getattr(self.valves, "inject_global_notation", True)):
            return CourseNotation()
        contract = self.inputs.contract
        context = f"{contract.get('course') or ''}\n{contract.get('topic') or ''}"
        return course_notation(str(getattr(self.valves, "runtime_dir", "") or ""),
                               self.inputs.discipline, context)

    def _first_use(self, plan: TurnPlan) -> str:
        """Recap of symbols the student met in earlier sessions that this plan uses."""
        if not bool(getattr(self.valves, "notation_first_use", True)):
            return ""
        try:
            return NotationPromptSections.sections(
                self.inputs.contract.get("notation"), plan.said(),
                runtime_dir=str(getattr(self.valves, "runtime_dir", "") or ""))
        except Exception as exc:  # noqa: BLE001 - an optional addition must not fail the turn
            self.owner._log("warning", "dialogue_first_use_skipped", err=type(exc).__name__)
            return ""

    def _writer_budget(self) -> float:
        """Seconds left for the writer: every call of the turn, its own retry included.

        The ``writer_call_timeout_seconds`` valve (default 240 s; 0 is no limit of its own), within what the turn has left.
        """
        if self.writer_deadline is None:
            try:
                total = float(getattr(self.valves, "writer_call_timeout_seconds",
                                      WRITER_BUDGET_SECONDS))
            except (TypeError, ValueError):
                total = WRITER_BUDGET_SECONDS
            left = self._turn_remaining()
            self.writer_deadline = time.monotonic() + (min(total, left) if total > 0 else left)
        return max(0.0, self.writer_deadline - time.monotonic())

    def _writer_context(self, shows_nothing: Callable[[str], bool]) -> WriterContext:
        valves = self.valves
        # At least a moment: write_turn takes 0 for "no budget", not for "spent".
        budget = max(1e-3, self._writer_budget())
        return WriterContext(
            budget_seconds=budget, shows_nothing=shows_nothing,
            gateway=self.gateway, default_model=self.writer_id,
            generation=self.owner._writer_gen(self.inputs.discipline),
            request_timeout=float(getattr(valves, "request_timeout", 240.0)),
            first_token_timeout=float(getattr(valves, "writer_first_token_timeout_seconds", 30.0)),
            stall_timeout=float(getattr(valves, "writer_stall_timeout_seconds", 45.0)),
            call_timeout=float(getattr(valves, "writer_call_timeout_seconds", 240.0)))

    async def _write(self, request: WriterMessages, key: str,
                     shows_nothing: Callable[[str], bool]) -> str:
        """Run the writer once; a failure ends the turn."""
        owner = self.owner
        owner._check_cancelled()
        model = self.arm.writer_model or self.writer_id
        await owner._emit(self.emitter, f"⑥ 写作器 {model}…", stage="writing")
        await owner._stage(self.emitter, "✍️ 正在撰写讲解内容…", "writing")
        result = await owner._await_with_progress(
            write_turn(self.arm, request, self._writer_context(shows_nothing)), self.emitter,
            "✍️ 正在撰写讲解内容", stage="writing")
        owner._check_cancelled()
        fields: Dict[str, Any] = {"model": result.model, "attempts": result.attempts,
                                  "retry_reason": result.retry_reason,
                                  "latency": result.latency_seconds}
        if isinstance(result, WriterResult):
            fields.update(first_text_seconds=result.first_text_seconds,
                          open_ending_delivered=result.open_ending_delivered or None)
            if result.retry_problem:
                fields["retry_problem"] = result.retry_problem[:MAX_ERROR_CHARS]
        else:
            fields.update(failed=result.reason, detail=str(result.detail)[:MAX_ERROR_CHARS])
        if result.pictures_refused:
            fields["pictures_refused"] = True
        if result.finish_missing:
            fields["finish_missing"] = result.finish_missing
            owner._log("warning", "stream_finish_missing", role="writer", mid=result.model,
                       count=result.finish_missing, delivered=isinstance(result, WriterResult))
        self.record[key] = fields
        self._usage("writer", "dialogue_writer", result.model, result.usage, result.attempts)
        if isinstance(result, WriterFailure):
            self._fail("writer:" + result.reason, failure_code(result))
        return result.text

    async def _post_write(self, plan: TurnPlan, history: List[Dict[str, str]], latest: str,
                          request: WriterMessages, notation: CourseNotation, reply: str) -> str:
        def checked(text: str) -> List[Finding]:
            return run_checks(plan, text, history=history, user_text=latest,
                              source_ids=request.source_ids, table_writings=notation.writings)

        reply = restore_entities(reply)
        # Normalize escaped delimiters first so the conservative display repair sees final
        # writer markup; logging carries counts and hashes only, never the reply.
        reply, _ = normalize_double_delimiters(reply)
        log_delimiter_stats(self.owner._log, "writer_math", reply, stage="dialogue_repair_before")
        reply, repaired = repair_display_mismatches(reply)
        log_delimiter_stats(self.owner._log, "writer_math", reply, stage="dialogue_repair_after",
                            repaired=repaired)
        findings = checked(reply)
        self.record["checks"] = _findings(findings)
        self.record["final_checks"] = _findings(findings)
        self.record["metrics"] = metrics(plan, reply, history=history, user_text=latest,
                                         table_writings=notation.writings)
        return reply

    def _usage(self, role: str, call: str, model: str, usage: Mapping[str, Any],
               attempts: int) -> None:
        # Token counts summed over the call's attempts.
        self.owner._log("info", "llm_usage", role=role, mid=model, call=call,
                        prompt_tokens=(usage or {}).get("prompt_tokens"),
                        completion_tokens=(usage or {}).get("completion_tokens"),
                        reasoning_tokens=(usage or {}).get("reasoning_tokens"),
                        usage=bool(usage), attempts=attempts)


def _findings(findings: Sequence[Finding]) -> List[str]:
    """Findings as ``check:code(detail)``; details are counts and limits only."""
    return [f"{f.check}:{f.code}" + (f"({f.detail})" if f.detail else "") for f in findings]



__all__ = [
    "DialogueFailure",
    "DialogueHandoff",
    "DialogueReply",
    "TurnInputs",
    "conversation",
    "finish",
    "fit_history",
    "handout_citations",
    "run",
]
