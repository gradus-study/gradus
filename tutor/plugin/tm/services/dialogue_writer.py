"""Per-turn dialogue writer: message building and one streamed writer call.

Dialogue tutoring writes one reply per turn from the
planner's :class:`~tm.services.teaching_plan.TurnPlan`. This module owns:

* :func:`build_writer_messages` (pure): the system prompt ``dialogue/writer/core``, the
  reply language, default voice card, the ``<notation_context>`` facts,
  the ``<turn_plan>`` block and the ``<sources>`` block, followed by the
  conversation and the student's latest message. The layout follows the local experiment
  the decisions were drawn from: everything the writer reads about this turn sits in the
  system message, the conversation follows as chat turns.
* :func:`course_notation`: the global notation table section and its writings for one
  discipline, built by ``notation.py``.
* :func:`write_turn`: one streamed call through :class:`~tm.infra.model_gateway.ModelGateway`
  for ``arm.writer_model`` at the lowest reasoning effort, with one retry for an empty,
  cut-off or timed-out reply. It never raises for model trouble: it returns
  a :class:`WriterFailure` and the caller falls back.

``dialogue_turn`` calls this module on dialogue turns. Transport checks and metrics live in
``dialogue_checks``.
"""

from __future__ import annotations

import asyncio
import dataclasses
from html import escape
import re
import time
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from tm.infra.model_gateway import ModelGateway
from tm.infra.prompt_registry import PromptRegistry
from tm.services import turn_outcome, writer_truncation
from tm.services.bridge import BridgeSource, BridgeSourceFormatter
from tm.services.dialogue_arms import EffectiveArm
from tm.services.dialogue_attachments import (
    NO_WORDS,
    AttachmentSet,
    refuses_pictures,
    without_pictures,
)
from tm.services.notation import NotationConvention
from tm.services.teaching_plan import NONE_MARK, PlanItem, TurnPlan, cited_materials
from tm.services.transient_errors import TRANSIENT_RETRY_DELAY_SECONDS, is_transient
from tm.services.writer_budget import budget_sources

SYSTEM_ASSET = "dialogue/writer/core"
PLAN_ASSET = "dialogue/writer/runtime/turn_plan"
NOTATION_ASSET = "dialogue/writer/runtime/notation_context"
NOTATION_FIRST_TURN_ASSET = "dialogue/writer/runtime/notation_first_turn"
DEFAULT_VOICE_ASSET = "dialogue/writer/voice/default"

#: Writers run at the lowest effort the gateway honours: ``minimal`` on both protocols
#: (``none`` is not recognised and falls back to the default thinking; see the registry's
#: ``apply_gen_responses``). Models whose thinking cannot be switched off (MiniMax-M4)
#: still think least at this level.
WRITER_EFFORT = "minimal"

#: The gateway's error for a call that reached ``max_tokens`` (thinking included).
OUTPUT_TOO_LONG = "output_too_long"
#: Default evidence budget: the ``writer_evidence_max_tokens`` default.
EVIDENCE_TOKENS = 12000

_MAX_SESSION_SYMBOLS = 25
_MAX_STUDENT_WRITINGS = 15


@dataclasses.dataclass(frozen=True)
class CourseNotation:
    """The global notation table for one turn.

    Attributes:
        table: the table section ``notation.py`` renders for the discipline, header
            included; empty when the table is off or missing.
        writings: every LaTeX writing in the selected entries (global form, overrides and
            variants), used by check C7 to tell table symbols from new ones.
    """

    table: str = ""
    writings: FrozenSet[str] = frozenset()


@dataclasses.dataclass(frozen=True)
class WriterMessages:
    """The writer request for one turn.

    Attributes:
        messages: ``system`` first, then the conversation as ``user`` / ``assistant`` turns,
            then the student's latest message, which carries the attached pictures.
        system: the system message text (also ``messages[0]["content"]``).
        sources: the ``<sources>`` XML sent, or ``""`` when the turn had none.
        source_count: how many sources were numbered.
        source_ids: the ids whose text reached the writer; ids the evidence budget omitted
            are left out, so a ``[N]`` outside this set cites nothing the writer saw.
        clipped_ids: those of ``source_ids`` whose text the budget cut short.
        session_symbols: the math already used in the conversation, the student's latest
            message included, as listed to the writer.
        student_writings: the student's plain-text writings, as listed to the writer.
    """

    messages: Tuple[Dict[str, Any], ...]
    system: str
    sources: str = ""
    source_count: int = 0
    source_ids: Tuple[int, ...] = ()
    clipped_ids: Tuple[int, ...] = ()
    session_symbols: Tuple[str, ...] = ()
    student_writings: Tuple[str, ...] = ()


def build_writer_messages(plan: TurnPlan, history: Sequence[Mapping[str, Any]], user_text: str,
                          sources: Sequence[BridgeSource], notation: CourseNotation,
                          arm: EffectiveArm, *, prompts: Optional[PromptRegistry] = None,
                          reply_language: str = "",
                          evidence_tokens: int = EVIDENCE_TOKENS,
                          first_use: str = "", student_information: str = "",
                          session_summary: str = "", earlier_turns: bool = False,
                          attachments: Optional[AttachmentSet] = None,
                          picture_protocol: str = "", figures: str = "") -> WriterMessages:
    """The writer messages for this turn's plan. Pure apart from reading prompt assets.

    Args:
        plan: the validated goal plan.
        history: earlier messages, oldest first, as ``{"role", "content"}`` mappings; only
            ``user`` (student) and ``assistant`` (tutor) turns with text are kept. The caller
            trims it to the context budget.
        user_text: the student's latest message.
        sources: this turn's retrieved course material in retrieval order; ids are their
            1-based positions. Empty means no ``<sources>`` block.
        notation: the course notation table for the turn (see :func:`course_notation`).
        arm: the turn's arm. Every arm shares one writer prompt today; the parameter keeps
            the signature stable when arms start to differ.
        prompts: where the prompt assets are read; the packaged runtime by default.
        reply_language: the raw account language code, shared with the planner; empty
            omits the tag so the writer follows the student's latest message.
        evidence_tokens: budget for the ``<sources>`` block
            (``writer_budget``); sources the plan cites are kept first.
        first_use: the first-use segments (``notation_first_use``: symbols the student
            met in earlier sessions that this turn's plan uses), placed right after the
            ``<notation_context>`` block; empty adds nothing.
        student_information: the already escaped About-me block, prepended to the first
            user message without adding a conversation turn.
        session_summary: the notes on turns no longer in ``history``
            (``SessionMemory.for_writer``); empty adds nothing.
        earlier_turns: the conversation began before ``history``, so this is not its first
            turn and "none" can only speak for the turns shown.
        attachments: what the student attached, as the planner saw it last; the text of files
            follows the sources, the pictures go with the latest message.
        picture_protocol: the writer model's registry protocol; empty for a model that takes no
            pictures, which then writes from the plan alone.
        figures: the ``<figures>`` block of the book figures the plan names; empty adds nothing.

    Returns:
        The :class:`WriterMessages` for :func:`write_turn`.

    """
    del arm  # One writer prompt for every arm; see Args.
    registry = prompts or PromptRegistry()
    turns = _conversation(history)
    session = session_symbols(turns, user_text)
    writings = student_writings(turns, user_text)
    parts = [registry.get(SYSTEM_ASSET).strip()]
    if reply_language:
        parts.append("<reply_language>" + escape(reply_language) + "</reply_language>")
    parts.append("<voice_card>\n" + voice_card("default", prompts=registry) + "\n</voice_card>")
    xml, count, clipped = _sources_xml(sources, evidence_tokens, first=plan_source_ids(plan))
    parts.append(_notation_block(registry, notation, session, writings,
                                 earlier_turns=earlier_turns,
                                 first_turn=not turns and not earlier_turns))
    if first_use.strip():
        parts.append(first_use.strip())
    if session_summary:
        parts.append(session_summary)
    parts.append(_plan_block(registry, plan))
    if count:
        parts.append(xml)
    if figures:
        parts.append(figures)
    attached = attachments.text_block(can_search=False) if attachments else ""
    if attached:
        parts.append(attached)
    system = "\n\n".join(parts)
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}]
    messages += [{"role": role, "content": text} for role, text in turns]
    words = str(user_text or "").strip()
    messages.append({"role": "user", "content": words or (NO_WORDS if attachments else "")})
    if student_information:
        first_user = next(message for message in messages if message["role"] == "user")
        first_user["content"] = student_information + "\n\n" + first_user["content"]
    if attachments and picture_protocol:
        # Last: from here on the content may be a list of parts, which text cannot be added to.
        messages[-1]["content"] = attachments.parts(messages[-1]["content"], picture_protocol)
    return WriterMessages(messages=tuple(messages), system=system, sources=xml if count else "",
                          source_count=count, source_ids=_kept_ids(xml), clipped_ids=clipped,
                          session_symbols=session,
                          student_writings=writings)


def voice_card(persona_id: str, *, prompts: Optional[PromptRegistry] = None) -> str:
    """Resolve a voice by id; selection is deferred, so every id uses the default."""
    del persona_id
    return (prompts or PromptRegistry()).get(DEFAULT_VOICE_ASSET).strip()


def course_notation(runtime_dir: str, discipline: str, context: str = "") -> CourseNotation:
    """The global notation table section for ``discipline``.

    Args:
        runtime_dir: the runtime directory (``valves.runtime_dir``); empty uses the packaged
            table.
        discipline: the turn's discipline.
        context: course and topic text used to pick focus areas.

    Returns:
        The rendered section and its writings; empty when the table is missing or broken
        (``notation.py`` logs that once).
    """
    convention = NotationConvention(runtime_dir)
    table = convention.table()
    if table is None:
        return CourseNotation()
    text = convention.prompt(discipline, context)
    if not text:
        return CourseNotation()
    writings = set()
    for entry in table.select(discipline, context):
        writings.add(entry.latex_global)
        writings.update(entry.overrides.values())
        writings.update(entry.variant_latex())
    return CourseNotation(table=text, writings=frozenset(w for w in writings if w))


# ── notation facts ─────────────────────────────────────────────────────

_MATH = re.compile(r"\$\$(.+?)\$\$|\$([^$]+)\$", re.S)
_ASCII_SYMBOL = re.compile(r"(?<![A-Za-z])([A-Za-zΔωπ][A-Za-z0-9_Δωπ\[\]\-+/]{0,7})(?![A-Za-z])")
#: A token of letters only longer than this is a word ("filter", "DFT"), not a symbol.
_MAX_BARE_LETTERS = 2
#: Two-letter words students type that are not notation.
_NOT_NOTATION = frozenset({"ok", "is", "if", "of", "to", "in", "on", "or", "an", "as", "at",
                           "be", "by", "it", "no", "so", "up", "we", "my", "me"})
_NUMERIC_MATH = re.compile(r"[0-9.\\,\s]+")


def math_segments(text: str) -> List[str]:
    """The bodies of ``$…$`` and ``$$…$$`` spans in ``text``, stripped, in order."""
    return [(display or inline).strip() for display, inline in _MATH.findall(text or "")]


def session_symbols(turns: Sequence[Tuple[str, str]], user_text: str = "") -> Tuple[str, ...]:
    """Short math spans already written in the conversation, first use first.

    ``user_text`` (the student's latest message) counts too: a symbol the student opens
    with is one the writer should keep. Purely numeric spans and spans longer than 14
    characters (whole formulas rather than symbols) are left out, as in the experiment this
    list was tuned on.
    """
    seen: List[str] = []
    for text in [text for _role, text in turns] + [str(user_text or "")]:
        for segment in math_segments(text):
            if (len(segment) <= 14 and not _NUMERIC_MATH.fullmatch(segment)
                    and segment not in seen):
                seen.append(segment)
    return tuple(seen[:_MAX_SESSION_SYMBOLS])


def student_writings(turns: Sequence[Tuple[str, str]], user_text: str) -> Tuple[str, ...]:
    """Symbol-like plain-text tokens the student wrote (``fs``, ``X[k]``, ``N``), first use first.

    Tokens of letters only are kept up to two letters (``fs``, ``N``), so English words and
    abbreviations (``filter``, ``DFT``) are not listed; tokens with digits, brackets or
    underscores (``x1``, ``X[k]``, ``f_s``) are kept up to six characters.
    """
    texts = [text for role, text in turns if role == "user"] + [str(user_text or "")]
    found: List[str] = []
    for text in texts:
        for token in _ASCII_SYMBOL.findall(_MATH.sub(" ", text)):
            if token.isalpha() and len(token) > _MAX_BARE_LETTERS:
                continue
            if (len(token) <= 6 and not token.isdigit() and token.lower() not in _NOT_NOTATION
                    and token not in found):
                found.append(token)
    return tuple(found[:_MAX_STUDENT_WRITINGS])


def _notation_block(registry: PromptRegistry, notation: CourseNotation,
                    session: Sequence[str], writings: Sequence[str], *, first_turn: bool,
                    earlier_turns: bool = False) -> str:
    if session:
        session_text = "、".join(f"${symbol}$" for symbol in session)
    elif first_turn:
        session_text = registry.get(NOTATION_FIRST_TURN_ASSET).strip()
    else:
        session_text = "none in the turns shown here" if earlier_turns else NONE_MARK
    table = notation.table.strip()
    return registry.render(NOTATION_ASSET, course_table=table + "\n" if table else "",
                           session=session_text,
                           student="、".join(writings) or NONE_MARK).strip()


# ── plan and sources ───────────────────────────────────────────────────────────────


def _plan_rows(plan: TurnPlan) -> Dict[str, str]:
    """The rows the writer reads.

    The gist of a point, what a line or an assumption about the student rests on and how it is verified stay with
    the planner: words like "a guess" in them would find their way into the reply.
    """
    return {"reading": "".join(f"\n- {item.gist}" for item in plan.student),
            "shape": plan.shape,
            "content": "".join(f"\n{item.id}.{_listed(item)}" for item in plan.points),
            "question": _question(plan.question) if plan.question else "",
            "point_closed": plan.point_closed}


def _listed(item: PlanItem) -> str:
    """The notes of an item, each on a line of its own; the further rows of a table are set in under the first."""
    return "".join("\n- " + line.note.replace("\n", "\n  ") for line in item.notes if line.note)


def _question(item: PlanItem) -> str:
    return _listed(item) if len(item.notes) > 1 else item.text


def _plan_block(registry: PromptRegistry, plan: TurnPlan) -> str:
    rows = [f"{name}: {escape(value, quote=False)}" for name, value in _plan_rows(plan).items()
            if value]
    return registry.render(PLAN_ASSET, rows="\n".join(rows)).strip()


#: ``[3]``, ``[1, 2]`` as the planner core asks for; ``[3]–[5]``, ``[3-5]`` and ``source 3`` are
#: tolerated.
_RANGE_MARK = r"\s*(?:[-‐‑–—~～至到]|to|through)\s*"
_PLAN_RANGE = re.compile(r"\[(\d+)\]" + _RANGE_MARK + r"\[(\d+)\]", re.I)
_PLAN_ENTRY = r"\d+(?:" + _RANGE_MARK + r"\d+)?"
_PLAN_SOURCE = re.compile(
    rf"\[({_PLAN_ENTRY}(?:\s*[,，、]\s*{_PLAN_ENTRY})*)\]|\bsources?\s+(\d+)", re.I)
#: A wider span is not a citation range (a turn holds at most three searches of ten sources).
_MAX_RANGE = 50


def plan_text(plan: TurnPlan) -> str:
    """What the writer reads of the plan, the points first."""
    return "\n".join(filter(None, [plan.said(), plan.shape, plan.point_closed, plan.reading()]))


def plan_source_ids(plan: TurnPlan) -> Tuple[int, ...]:
    """The source ids the plan cites: those the writer reads first, then those only a basis names.

    Only a budget priority: a bracket that is an interval or an index merely moves an id up.
    """
    text = _PLAN_RANGE.sub(r"[\1-\2]", plan_text(plan))
    ids: List[int] = []
    for match in _PLAN_SOURCE.finditer(text):
        for entry in re.split(r"[,，、]", match.group(1) or match.group(2)):
            ends = [int(number) for number in re.findall(r"\d+", entry)]
            within = 0 <= ends[-1] - ends[0] <= _MAX_RANGE
            ids += range(ends[0], ends[-1] + 1) if within else ends
    return tuple(dict.fromkeys([*ids, *cited_materials(plan)]))


def _sources_xml(sources: Sequence[BridgeSource], limit: int, *,
                 first: Sequence[int] = ()) -> Tuple[str, int, Tuple[int, ...]]:
    """The writer's budgeted block, how many sources it was made from, and the ids it cut short."""
    items = [source for source in sources or () if source is not None]
    if not items:
        return "", 0, ()
    # What the plan cites is kept before the rest when the budget runs short.
    texts = [BridgeSourceFormatter.format(item) for item in items]
    block = budget_sources(texts, items, int(limit), first=first)
    return block.xml, len(items), block.clipped


_KEPT_SOURCE = re.compile(r'<source id="(\d+)"(?! status="omitted")')


def _kept_ids(xml: str) -> Tuple[int, ...]:
    return tuple(int(number) for number in _KEPT_SOURCE.findall(xml or ""))


def _conversation(history: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
    turns = []
    for message in history or ():
        role = str(message.get("role") or "")
        text = message_text(message.get("content")).strip()
        if role in ("user", "assistant") and text:
            turns.append((role, text))
    return turns


def message_text(content: Any) -> str:
    """The text of a chat message ``content``: a string, or the ``text`` of its parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text") or "") for part in content
                       if isinstance(part, Mapping) and isinstance(part.get("text"), str))
    return ""


# ── the writer call ────────────────────────────────────────────────────────────────

FailureReason = Literal["model_unavailable", "call_failed", "timeout", "empty_reply",
                        "truncated"]

#: Gateway error codes of its local stream deadlines (``StreamWatchdog``).
_TIMEOUT_ERRORS = frozenset({"first_text_timeout", "first_token_timeout", "stall",
                             "slow_stream", "call_timeout"})

#: A retry that gets less time than this is not started: a finished draft is delivered instead.
MIN_RETRY_SECONDS = 10.0


@dataclasses.dataclass(frozen=True)
class WriterContext:
    """What one writer call needs besides the arm and the messages.

    Attributes:
        gateway: the model gateway; its ``registry`` resolves the model and generation.
        default_model: registry id used when the arm leaves ``writer_model`` empty (the
            caller's usual writer pick).
        generation: the writer generation name (``Pipe._writer_gen(discipline)``); its
            sampling and output budget apply, its effort is replaced by
            :data:`WRITER_EFFORT`.
        request_timeout: per-read HTTP timeout in seconds (``request_timeout`` valve).
        first_token_timeout / stall_timeout / call_timeout: the stream deadlines
            from the ``writer_*`` valves, in seconds; ``<= 0`` disables one. The non-streamed
            retry keeps only ``call_timeout``.
        budget_seconds: total budget for every attempt of the turn, retry included;
            ``None`` or ``<= 0`` means none.
        max_tokens / temperature: used when the generation does not set them.
        shows_nothing: whether a reply has nothing the student would see; it counts as empty.
    """

    gateway: ModelGateway
    default_model: str = ""
    generation: str = "gen_reason"
    request_timeout: float = 240.0
    first_token_timeout: float = 30.0
    stall_timeout: float = 45.0
    call_timeout: float = 240.0
    budget_seconds: Optional[float] = None
    max_tokens: int = 2200
    temperature: float = 0.5
    shows_nothing: Callable[[str], bool] = lambda text: not text


@dataclasses.dataclass(frozen=True)
class WriterResult:
    """The writer's reply for one turn.

    Attributes:
        text: the reply, stripped; never empty.
        model: the registry id that was called.
        attempts: model calls made (2 after a retry).
        usage: token counts summed over the attempts (gateway ``take_usage`` keys).
        latency_seconds: wall time of the whole run.
        first_text_seconds: time to the first answer text of the last attempt, when the
            gateway reported it.
        retry_reason: why the first attempt was retried (``empty_reply``, a truncation
            signal such as ``low_visible_ratio``, or a stream deadline code); ``None``
            without a retry.
        open_ending_delivered: a draft flagged only by ``open_ending`` was delivered: the
            retry was flagged the same (the longer usable one is taken) or gave
            nothing better.
        retry_problem: why the retry gave nothing better, when the first draft was delivered.
        finish_missing: attempts whose stream ended normally without a finish mark; their
            text is used all the same.
        pictures_refused: the pictures were refused and the reply was written without them.
    """

    text: str
    model: str
    attempts: int
    usage: Dict[str, int]
    latency_seconds: float
    first_text_seconds: Optional[float] = None
    retry_reason: Optional[str] = None
    open_ending_delivered: bool = False
    retry_problem: Optional[str] = None
    finish_missing: int = 0
    pictures_refused: bool = False


@dataclasses.dataclass(frozen=True)
class WriterFailure:
    """No reply; the turn fails and the student gets a fixed message.

    Attributes:
        reason: ``model_unavailable`` (no model id or not registered), ``call_failed`` (the
            gateway returned an error), ``timeout`` (a stream deadline or the budget ran
            out), ``empty_reply`` (empty after the one retry) or ``truncated`` (the body
            was cut off after the one retry).
        detail: the gateway error string (keys already redacted), the truncation signal or
            a fixed description.
        Other attributes as on :class:`WriterResult`.
    """

    reason: FailureReason
    detail: str
    model: str
    attempts: int
    usage: Dict[str, int]
    latency_seconds: float
    retry_reason: Optional[str] = None
    finish_missing: int = 0
    pictures_refused: bool = False


def failure_code(failure: WriterFailure) -> str:
    """The key in ``FAILURE_REPLIES`` of the student's message for a writer failure."""
    if failure.reason in ("timeout", "model_unavailable"):
        return "writer_unavailable:" + ("timeout" if failure.reason == "timeout" else "upstream")
    if failure.reason == "call_failed" and failure.detail != OUTPUT_TOO_LONG:
        return turn_outcome.writer_failure_reason(failure.detail)
    return "empty_body"


async def write_turn(arm: EffectiveArm, request: WriterMessages,
                     context: WriterContext) -> Union[WriterResult, WriterFailure]:
    """Stream the writer reply for ``request`` with the arm's writer model.

    The model is ``arm.writer_model`` or ``context.default_model``; its registry ``protocol``
    picks Chat Completions or Responses (MiniMax-M4's entry must say ``chat``: the
    Responses path does not apply its effort). The first call streams through the gateway
    with the first-text, stall and call deadlines and returns the whole reply.

    One retry, non-streamed, follows an attempt whose reply cannot be delivered: an empty
    reply, a body the completeness checks mark as partial
    (``writer_truncation``: a gateway truncation code, ``low_visible_ratio`` or
    ``open_ending``), or a stream deadline (first text, stall, slow stream, call time).
    A non-streamed retry works around relays that drop streamed text.
    A first attempt that fails for a passing reason (:func:`is_transient`: a dropped connection,
    a read timeout, HTTP 429 or 5xx) is retried once after a short pause. One that used up the
    output limit is asked again with the same messages and limit: the limit is far above a normal
    reply, so reaching it is a run that went astray, not a reply that needs more room. Other
    gateway errors and the overall budget are not retried. A draft flagged only by ``open_ending`` is usable if
    its stream had a finish mark and it does not stop inside a formula or code block. A usable
    first draft is delivered (``open_ending_delivered``) when the retry has the same flag and is
    not usable or not longer, or ends in any other problem, or has no time to run. Other signals
    fail closed.

    When the pictures are refused, or calls with them keep failing, the turn is asked for once more
    without them, beside the retry above: the plan already holds what the planner read from them.

    Args:
        arm: the turn's effective arm.
        request: the messages from :func:`build_writer_messages`.
        context: gateway, generation and deadlines.

    Returns:
        :class:`WriterResult`, or :class:`WriterFailure` for any model trouble.
    """
    started = time.monotonic()
    model_id = arm.writer_model or context.default_model
    usage: Dict[str, int] = {}
    attempts = 0
    retry_reason: Optional[str] = None
    open_ending_draft: Optional[str] = None
    finish_missing = 0
    refused = 0  # attempts made before the pictures were left out; 0 as long as they are sent

    def failure(reason: FailureReason, detail: str) -> WriterFailure:
        return WriterFailure(reason=reason, detail=detail, model=model_id, attempts=attempts,
                             usage=usage, latency_seconds=round(time.monotonic() - started, 3),
                             retry_reason=retry_reason, finish_missing=finish_missing,
                             pictures_refused=False)

    def result(text: str, **flags: Any) -> WriterResult:
        return WriterResult(text=text, model=model_id, attempts=attempts, usage=usage,
                            latency_seconds=round(time.monotonic() - started, 3),
                            first_text_seconds=_first_text_seconds(context.gateway),
                            retry_reason=retry_reason, finish_missing=finish_missing,
                            pictures_refused=bool(refused), **flags)

    def give_up(reason: FailureReason, detail: str) -> Union[WriterResult, WriterFailure]:
        if open_ending_draft is None:
            return failure(reason, detail)
        return result(open_ending_draft, open_ending_delivered=True,
                      retry_problem=f"{reason}: {detail}")

    registry = context.gateway.registry
    base, key, model, protocol = registry.provider_of(model_id) if model_id else ("",) * 4
    if not base or not model:
        return failure("model_unavailable", "writer model not registered")
    try:
        gen = {**registry.gen(context.generation), "effort": WRITER_EFFORT}
        max_tokens = int(gen.get("max_tokens") or context.max_tokens)
        temperature = gen.get("temperature")
        temperature = float(temperature if temperature is not None else context.temperature)
    except (TypeError, ValueError) as exc:
        return failure("model_unavailable", f"writer generation invalid: {type(exc).__name__}")
    send = context.gateway.chat if protocol == "chat" else context.gateway.responses
    deadlines = {name: float(seconds) for name, seconds in (
        ("first_token_timeout", context.first_token_timeout),
        ("stall_timeout", context.stall_timeout),
        ("call_timeout", context.call_timeout)) if seconds and seconds > 0}
    budget = context.budget_seconds
    deadline = started + budget if budget is not None and budget > 0 else None
    messages = [dict(message) for message in request.messages]
    while True:  # at most two attempts with the pictures and two without; the last always returns
        timeout = None if deadline is None else deadline - time.monotonic()
        if timeout is not None and (timeout <= 0 or (
                open_ending_draft is not None and timeout < MIN_RETRY_SECONDS)):
            return give_up("timeout", "writer budget exhausted")
        stream = attempts == refused
        call_deadlines = deadlines if stream else {
            name: value for name, value in deadlines.items() if name == "call_timeout"}
        attempts += 1
        # The gateway applies this context variable over ``gen``; writers keep WRITER_EFFORT.
        effort_token = ModelGateway.planner_effort.set(None)
        call_usage: Optional[Mapping[str, Any]] = None
        try:
            async with asyncio.timeout(timeout):
                text, error = await send(base, key, model, messages, max_tokens, temperature,
                                         float(context.request_timeout), gen, stream=stream,
                                         **call_deadlines)
        except TimeoutError:
            return give_up("timeout", "writer budget exhausted" if deadline is not None
                           else "writer call timed out")
        except Exception as exc:  # noqa: BLE001 - model trouble returns a typed failure.
            text, error = "", type(exc).__name__
        finally:
            ModelGateway.planner_effort.reset(effort_token)
            call_usage = context.gateway.take_usage()
            _add_usage(usage, call_usage)
        text = str(text or "").strip()
        if not error and context.shows_nothing(text):
            text = ""
        usage_fields = _usage_fields(context.gateway)
        finish_missing += bool(text and not error and usage_fields.get("terminal_event") == "none")
        problem = _undeliverable(text, error, call_usage, usage_fields)
        if problem is None:
            return result(text)
        reason, detail = problem
        transient = is_transient(detail)
        last = attempts - refused >= 2 or (reason == "call_failed" and not transient
                                           and detail != OUTPUT_TOO_LONG)
        if (reason == "call_failed" and open_ending_draft is None
                and (refuses_pictures(detail) or last and not detail.startswith("HTTP 429"))
                and any(isinstance(message["content"], list) for message in messages)):
            refused = attempts
            messages = [{**message, "content": without_pictures(message["content"])}
                        for message in messages]
            continue
        # Only the missing full stop may be the model's own way to end: without a finish mark, or
        # inside a formula or code block, the draft was cut off.
        usable = (detail == "open_ending" and usage_fields.get("terminal_event") != "none"
                  and not writer_truncation.stops_midway(text))
        if usable and retry_reason == "open_ending":
            # An ending the rule reads as cut off on both drafts is more likely
            # how the model ends than a relay cut; deliver the longer usable draft.
            return result(max((open_ending_draft or "", text), key=len), open_ending_delivered=True)
        if last:
            return give_up(reason, detail)
        if reason == "call_failed" and transient:
            await asyncio.sleep(TRANSIENT_RETRY_DELAY_SECONDS)
        if usable:
            open_ending_draft = text
        retry_reason = detail.split(":", 1)[0] if reason == "call_failed" else detail


def _undeliverable(text: str, error: Any, usage: Optional[Mapping[str, Any]],
                   fields: Mapping[str, Any]) -> Optional[Tuple[FailureReason, str]]:
    """Why an attempt's reply cannot be delivered, or ``None`` when it can."""
    signal = writer_truncation.gateway_signal(error)
    if signal:
        return "truncated", signal
    if error:
        code = str(error)
        if code in _TIMEOUT_ERRORS:
            return "timeout", code
        return "call_failed", code[:200]
    if not text:
        return "empty_reply", "empty_reply"
    signal = (writer_truncation.ratio_signal(usage, fields)
              or writer_truncation.open_ending_signal(text))
    if signal:
        return "truncated", signal
    return None


def _usage_fields(gateway: Any) -> Mapping[str, Any]:
    fields = getattr(gateway, "usage_log_fields", None)
    if not callable(fields):
        return {}
    try:
        return dict(fields() or {})
    except Exception:  # noqa: BLE001 - without fields the ratio check stays silent
        return {}


def _first_text_seconds(gateway: Any) -> Optional[float]:
    fields = getattr(gateway, "usage_log_fields", None)
    if not callable(fields):
        return None
    try:
        value = (fields() or {}).get("first_text_seconds")
    except Exception:  # noqa: BLE001 - timing is diagnostic only
        return None
    return round(float(value), 3) if isinstance(value, (int, float)) else None


def _add_usage(total: Dict[str, int], usage: Optional[Mapping[str, Any]]) -> None:
    for name, value in (usage or {}).items():
        if isinstance(value, int) and not isinstance(value, bool):
            total[name] = total.get(name, 0) + value


__all__ = [
    "CourseNotation",
    "EVIDENCE_TOKENS",
    "WRITER_EFFORT",
    "WriterContext",
    "WriterFailure",
    "WriterMessages",
    "WriterResult",
    "build_writer_messages",
    "course_notation",
    "failure_code",
    "math_segments",
    "message_text",
    "plan_source_ids",
    "plan_text",
    "session_symbols",
    "student_writings",
    "voice_card",
    "write_turn",
]
