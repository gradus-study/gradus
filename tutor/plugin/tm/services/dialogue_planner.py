"""Per-turn goal planner with a resident teaching-wiki index and bounded page tools."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import time
from html import escape
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Literal, Mapping, Optional, Sequence, Tuple, Union, get_args

from tm.host.ports import BridgeFatalError
from tm.infra.model_gateway import STREAM_INCOMPLETE, ModelGateway
from tm.infra.prompt_registry import PromptRegistry
from tm.services.bridge import BridgeSource, BridgeSourceFormatter
from tm.services.calculation import (
    CLAIM_CODES,
    REASON_CODES,
    InvalidProblem,
    problem_from_claim,
    verify,
)
from tm.services.dialogue_arms import EffectiveArm
from tm.services.dialogue_attachments import NO_WORDS, TURN_DEGREES, AttachmentSet, refuses_pictures
from tm.services.dialogue_focus import FIELD as FOCUS_FIELD, CoursePoints, plan_schema
from tm.services.dialogue_memory import EarlierTurns, SessionMemory
from tm.services.source_identity import MaterialKind
from tm.services.transient_errors import TRANSIENT_RETRY_DELAY_SECONDS, is_transient
from tm.services.writer_budget import evidence
from tm.services.turn_model import RetrievalRequest, RequestCriteria
from tm.services.discipline import DisciplineVerdict
from tm.services.retrieval_types import VALID_TYPES

EVIDENCE_TOKENS = 12000
TOOL_NAME = "submit_plan"
PAGE_TOOL_NAME = "open_page"
CALCULATION_TOOL_NAME = "check_calculation"
SEARCH_TOOL_NAME = "search_material"
#: The page on using retrieved material. It comes with the first search result of a turn: planners
#: seldom opened it, and without it told the student how the search had gone.
MATERIAL_PAGE = "T6"
ATTACHED_PAGE_LABEL = ("Teaching wiki page on using what a search returns, or its coming back empty. It is for "
                       "you, not a source: it has no number and is not cited. It does not count towards the "
                       "pages you may open.")
ALREADY_GIVEN_PAGE = "Already given this turn, in wiki_page with the first search result. This call does not count."
EARLIER_TURN_TOOL_NAME = "read_earlier_turn"
PICTURE_TOOL_NAME = "turn_picture"
MATERIAL_KINDS = get_args(MaterialKind)
MAX_SEARCH_CHARS = 800
#: ``turn_picture`` calls per turn, failed ones included, and the seconds one may take.
MAX_PICTURE_TURNS = 6
PICTURE_TURN_SECONDS = 8.0
PLANNER_BUDGET_RESERVE_SECONDS = 10.0
#: With less than this left (at most a quarter of the budget) the planner is offered submission only.
SUBMIT_ONLY_SECONDS = 20.0
#: How long one call may bring no output before it is asked again. A call that answers nearly always
#: starts sooner; waiting longer costs more than a second try.
FIRST_OUTPUT_SECONDS = 25.0
#: The same between two pieces of output once the model writes: then they come many times a second. A
#: call that keeps writing is never cut for its length, because what it wrote would be lost whole.
STALL_SECONDS = 15.0
#: One call to a model whose answer comes in one piece, so that nothing shows whether it is at work.
#: Longer than almost every answer takes.
UNSTREAMED_CALL_SECONDS = 45.0
#: What a plan that is being written when the budget ends gets on top of it. Broken off there, the turn
#: would have no plan and the student nothing for the whole wait.
PLAN_GRACE_SECONDS = 30.0
#: Failed model calls repeated in one run: a dropped connection, a busy relay, a silent or cut-off
#: response.
MAX_CALL_RETRIES = 2
#: What stands in ``<sources>`` before the first search of a turn, and when no search can run
#: (JSON-only model, or retrieval switched off).
NOT_SEARCHED = ('<sources status="not_searched">\nNothing has been searched for yet. '
                "Call search_material if this turn needs material.\n</sources>")
SEARCH_UNAVAILABLE = ('<sources status="unavailable">\nMaterial search is unavailable this turn. Plan from '
                      "the conversation and your own knowledge; there is no source to cite.\n</sources>")
#: Tool feedback when a search breaks or runs out of time. "Plan as usual" alone made the plan
#: tell the student what a named book says without any page of it having been read.
SEARCH_FAILED = ("This search did not finish, so it says nothing about whether the material exists. "
                 "Only sources already returned this turn have been read. Plan from those and your own "
                 "knowledge; if the student asked what a particular book or file says, the reply has to "
                 "tell them it could not be looked up this time rather than report its contents.")
CALCULATION_REASON_CODES = REASON_CODES | CLAIM_CODES
NONE_MARK = "none"
SYSTEM_ASSET = "dialogue/planner/core"
INDEX_ASSET = "dialogue/planner/wiki/index"
USER_ASSET = "dialogue/planner/runtime/turn_user"
REPAIR_ASSET = "dialogue/planner/runtime/repair"
PLAN_SCHEMA: Dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {name: {"type": "string"} for name in (
        "reading", "content_notes", "shape", "question_goal", "point", "point_closed", "handoff",
        "handoff_request")},
    "required": ["reading", "content_notes", "shape", "question_goal", "point", "point_closed", "handoff"],
}
ACADEMIC_AFFAIRS = "academic_affairs"
_HANDOFFS = (NONE_MARK, ACADEMIC_AFFAIRS)
PLAN_SCHEMA["properties"]["handoff"]["enum"] = list(_HANDOFFS)
log = logging.getLogger(__name__)


def _failure_detail(detail: str) -> str:
    """Keep a model-visible failed check tied to a computed discrepancy."""
    if "difference" in detail or "counterexample" in detail:
        return detail[:400]
    return ("difference evidence unavailable from this engine; " + detail)[:400]


@dataclasses.dataclass(frozen=True)
class Violation:
    code: str
    field: str
    message: str


@dataclasses.dataclass(frozen=True)
class TurnPlan:
    """``handoff_request`` is optional: a tutoring turn has none, and a handoff without one is still a handoff."""

    reading: str
    content_notes: str
    shape: str
    question_goal: str
    point: str
    point_closed: str
    handoff: str = NONE_MARK
    handoff_request: str = ""

    @property
    def asks_question(self) -> bool:
        return self.question_goal != NONE_MARK


def _tool(protocol: str, name: str, description: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    function = {"name": name, "description": description, "parameters": parameters}
    return ({"type": "function", "function": function} if protocol == "chat"
            else {"type": "function", **function})


def tool_definition(protocol: str, course: Optional[CoursePoints] = None) -> Dict[str, Any]:
    return _tool(protocol, TOOL_NAME, "Submit this turn's plan as described in <output>.",
                 plan_schema(PLAN_SCHEMA, course))


def forced_tool_choice(protocol: str) -> Dict[str, Any]:
    return ({"type": "function", "function": {"name": TOOL_NAME}} if protocol == "chat"
            else {"type": "function", "name": TOOL_NAME})


def wiki_tool_definition(protocol: str) -> Dict[str, Any]:
    # No enum: unknown ids reach the reader and receive the available ids.
    return _tool(protocol, PAGE_TOOL_NAME, "Open a teaching wiki page by id; at most two per turn.", {
        "type": "object", "additionalProperties": False,
        "properties": {"id": {"type": "string"}}, "required": ["id"]})


def calculation_tool_definition(protocol: str) -> Dict[str, Any]:
    """One shape for every claim: a schema with an equation form and an inequality form
    made the model fill in the fields of both."""
    domain = {
        "type": ["string", "array"],
        "description": (
            "real, positive, complex, intpos, or [\"interval\", a, b] with numeric a<b"
        ),
        "items": {"type": ["string", "number"]},
        "minItems": 3,
        "maxItems": 3,
    }
    side = {"type": "string", "minLength": 1, "maxLength": 4096}
    parameters = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "lhs": {**side, "description": "The left side only, one expression."},
            "op": {"type": "string", "enum": ["=", ">", ">=", "<", "<="]},
            "rhs": {**side, "description": "The right side only, one expression."},
            "vars": {"type": "object", "maxProperties": 12, "additionalProperties": domain,
                     "description": "The range of every variable; {} when there is none."},
        },
        "required": ["lhs", "op", "rhs", "vars"],
    }
    description = (
        "Check one claim, lhs op rhs, over the declared variable ranges; the result is holds, "
        "fails or cannot tell. "
        'Example: {"lhs": "integrate(1/(x**2+b**2), x, 0, oo)", "op": "=", "rhs": "pi/(2*b)", '
        '"vars": {"b": "positive"}}. '
        "Python syntax, ** for powers; mat([[...],[...]]), mmul and mpow for "
        "matrices; det, inv; integrate(f,x,a,b); summ(f,k,a,b); limit(f,x,a[,dir]); "
        "diff(f,x[,n]); taylor(f,x,a,n); residue(f,z,a). Constants: pi, E, I, oo. "
        "The ranges affect the conclusion. For an indefinite integral, differentiate a candidate. "
        "A numerical limit can only disprove. On fails, difference "
        "is lhs−rhs, so the correct value is rhs + difference. Give exact values; check a "
        "rounded decimal with a bound, abs(expr - value) < half a unit in its last digit."
    )
    return _tool(protocol, CALCULATION_TOOL_NAME,
                 description, parameters)


def search_tool_definition(protocol: str) -> Dict[str, Any]:
    return _tool(protocol, SEARCH_TOOL_NAME,
                 "Search for a passage you need and do not have. Say which kind of material it is and "
                 "describe the passage in natural language. Asking for the same kind again brings only "
                 "passages you have not been given; an entry marked omitted did not fit, and clipped "
                 "lists entries whose end was cut off. The first result of a turn also brings wiki page "
                 f"{MATERIAL_PAGE} in wiki_page, unless you have opened it. "
                 "At most three calls per turn; skip search when no material is needed.", {
        "type": "object", "additionalProperties": False,
        "required": ["material", "content"],
        "properties": {
            "material": {"type": "string", "enum": list(MATERIAL_KINDS), "description": (
                "from_student: something of the student's own that they want to talk about, when the "
                "turn depends on its exact words, such as the question they are stuck on, a rule in their "
                "lab guide, a line in their notes, or a definition in their textbook when they sent the book itself. reference: what you look up for them: a definition or theorem as a book states "
                "it, a derivation or worked solution to check against, an exercise, a figure, the wording of "
                "a textbook they did not send, or the place in it to send them to.")},
            "content": {"type": "string", "minLength": 1, "maxLength": MAX_SEARCH_CHARS,
                        "description": "The passage you need, described so that someone who has not seen "
                                       "the conversation would recognize it."},
            "criteria": {"type": "object", "additionalProperties": False,
                         "description": "For a reference only, to narrow it; leave it out for from_student. "
                                        "Leave out content_types or discipline when you have no preference.",
                         "properties": {
                "content_types": {"type": "array", "minItems": 1, "uniqueItems": True,
                                  "items": {"enum": sorted(VALID_TYPES)}},
                "discipline": {"anyOf": [{"type": "null"}, {
                    "type": "object", "additionalProperties": False,
                    "required": ["main", "sub"], "properties": {
                        "main": {"enum": sorted(DisciplineVerdict.VALID_MAIN)},
                        "sub": {"enum": [None, *sorted(DisciplineVerdict.VALID_SUB)]}}}]},
            }},
        }})


def earlier_turn_tool_definition(protocol: str) -> Dict[str, Any]:
    return _tool(protocol, EARLIER_TURN_TOOL_NAME,
                 "Read one earlier exchange of this conversation word for word, by an archive_id shown in "
                 "<session_summary> or <missing_turn>. Use it when the plan depends on what exactly was said "
                 "then and the summary note does not settle it. A call returns up to 4000 characters of the "
                 "exchange's total_chars: its beginning, or for the <missing_turn> exchange its end. For "
                 "another part, call again with an offset. At most three calls per turn.", {
        "type": "object", "additionalProperties": False, "required": ["archive_id"],
        "properties": {"archive_id": {"type": "string"},
                       "offset": {"type": "integer", "minimum": 0}}})


def picture_tool_definition(protocol: str, labels: Sequence[str]) -> Dict[str, Any]:
    # The model names a side of what it sees; asked for clockwise degrees it mixes up the direction.
    return _tool(protocol, PICTURE_TOOL_NAME,
                 "Turn a picture upright when its writing lies sideways or upside down. The upright picture "
                 "then replaces it.", {
        "type": "object", "additionalProperties": False, "required": ["picture", "top_is_at"],
        "properties": {
            "picture": {"type": "string", "enum": list(labels)},
            "top_is_at": {"type": "string", "enum": ["left", "right", "bottom"],
                          "description": "The side of the picture where the top of the writing is now."}}})


class UnusableSearch(ValueError):
    """A search request without a usable ``material`` or ``content``; ``reasons`` hold no content."""

    def __init__(self, reasons: Sequence[str], material: str = "") -> None:
        super().__init__(", ".join(reasons))
        self.reasons, self.material = tuple(reasons), material


def parse_search_request(raw: str) -> Tuple[RetrievalRequest, Tuple[str, ...]]:
    """The request, and what had to be left out of it as ``field:reason``.

    Only ``material`` and ``content`` decide what is searched. Criteria narrow a reference, so one
    that cannot be used is dropped: a wider search is worth more to the student than none.
    A long description is cut, which the bridge would do anyway; its beginning says what is wanted.

    Raises:
        UnusableSearch: there is no telling what to search, or where.
    """
    args = parse_json_object(raw)
    if args is None:
        raise UnusableSearch(["arguments:not_json"])
    unusable: List[str] = []
    material, content = args.get("material"), args.get("content")
    if material not in MATERIAL_KINDS:
        unusable.append("material:missing" if material is None else "material:not_in_vocabulary")
        material = ""
    if content is not None and not isinstance(content, str):
        unusable.append("content:not_a_string")
    elif not (content or "").strip():
        unusable.append("content:missing")
    if unusable:
        raise UnusableSearch(unusable, material)
    repairs = ["(other):unknown_field"] if set(args) - {"material", "content", "criteria"} else []
    content = content.strip()
    if len(content) > MAX_SEARCH_CHARS:
        content = content[:MAX_SEARCH_CHARS]
        repairs.append("content:cut")
    # No book preference: the planner sees no book ids. The app already ranks the bound course's
    # books up, and prefer_document_keys on the wire would search those books alone.
    request = RetrievalRequest(content, _usable_criteria(args, repairs), material_kind=material)
    return request, tuple(dict.fromkeys(repairs))


#: Repairs that left nothing out that the model had asked for.
_HARMLESS_REPAIRS = ("empty", "repeated", "cut")


def _ignored_fields(repairs: Sequence[str]) -> List[str]:
    """The fields of a request that had no effect, for the model that wrote it."""
    pairs = (repair.rpartition(":") for repair in repairs)
    return [field for field, _, reason in pairs if reason not in _HARMLESS_REPAIRS]


def _usable_criteria(args: Mapping[str, Any], repairs: List[str]) -> RequestCriteria:
    """What can be used of ``criteria``; the rest is named in ``repairs``. No types means any type."""
    criteria = args.get("criteria", {})
    if not isinstance(criteria, dict):
        repairs.append("criteria:empty" if criteria is None else "criteria:not_an_object")
        criteria = {}
    if set(criteria) - {"content_types", "discipline"}:
        repairs.append("criteria.(other):unknown_field")
    types: List[str] = []
    asked = criteria.get("content_types")
    if isinstance(asked, list) and asked:
        if any(not isinstance(label, str) or label not in VALID_TYPES for label in asked):
            # The types left over would narrow the search more than was meant.
            repairs.append("criteria.content_types:not_in_vocabulary")
        else:
            types = list(dict.fromkeys(asked))
            if len(types) < len(asked):
                repairs.append("criteria.content_types:repeated")
    elif "content_types" in criteria:
        repairs.append("criteria.content_types:not_a_list" if asked else "criteria.content_types:empty")
    return RequestCriteria(tuple(types), (), _usable_discipline(criteria.get("discipline"), repairs))


def _usable_discipline(value: Any, repairs: List[str]) -> Optional[DisciplineVerdict]:
    if value is None:
        return None
    if not isinstance(value, dict):
        repairs.append("criteria.discipline:not_an_object")
        return None
    if set(value) - {"main", "sub"}:
        repairs.append("criteria.discipline.(other):unknown_field")
    main, sub = value.get("main"), value.get("sub")
    if not isinstance(main, str) or main not in DisciplineVerdict.VALID_MAIN:
        repairs.append("criteria.discipline.main:not_in_vocabulary")
        return None
    if sub is not None and not (main == "medical" and isinstance(sub, str)
                                and sub in DisciplineVerdict.VALID_SUB):
        repairs.append("criteria.discipline.sub:not_in_vocabulary")
        sub = None
    return DisciplineVerdict(main, "none", sub)


def wiki_pages(prompts: PromptRegistry) -> Dict[str, str]:
    """Discover all openable pages, including techniques absent from the index."""
    return {path.stem.split("-", 1)[0]: path.stem
            for path in sorted(Path(prompts.path(INDEX_ASSET)).parent.glob("*.md"))
            if path.stem != "index"}


class WikiReader:
    """Turn-wide budget; failed and repeated calls count too, including during repair.

    A page that code attaches is outside it, and so is a call that asks for that page again.
    """

    def __init__(self, prompts: PromptRegistry) -> None:
        self.prompts = prompts
        self.pages = wiki_pages(prompts)
        self.calls = 0
        self.opened: List[str] = []
        self.attached: List[str] = []

    def attach(self, page: str) -> Optional[Dict[str, str]]:
        """A page given without being asked for; it takes no call. ``None`` if the planner has it."""
        if page not in self.pages or page in self.opened or page in self.attached:
            return None
        text = self.prompts.get("dialogue/planner/wiki/" + self.pages[page])
        self.attached.append(page)
        return {"id": page, "about": ATTACHED_PAGE_LABEL, "text": text}

    def origin(self, page: str) -> str:
        """How the planner came to have ``page``: ``attached``, ``opened`` or empty."""
        return "attached" if page in self.attached else "opened" if page in self.opened else ""

    def invoke(self, raw: str) -> Dict[str, Any]:
        args = parse_json_object(raw)
        if args and set(args) == {"id"} and args["id"] in self.attached:
            return {"id": args["id"], "note": ALREADY_GIVEN_PAGE}
        self.calls += 1
        if self.calls > 2:
            return {"error": "Wiki page limit reached (two calls per turn). Submit the plan now."}
        page = args.get("id") if args else None
        if not isinstance(page, str) or page not in self.pages or set(args) != {"id"}:
            return {"error": "Unknown page id. Choose an available id.",
                    "available_ids": [page for page in self.pages if not page.startswith("T")]}
        text = self.prompts.get("dialogue/planner/wiki/" + self.pages[page])
        self.opened.append(page)
        return {"id": page, "text": text}


class CalculationChecker:
    """Turn-wide budget: ``max_calls`` checks, repeats included. A malformed claim was never
    checked, so it takes no slot; it has its own cap, since each one still costs a model call."""

    def __init__(self, *, verify_fn=verify, max_calls: int = 3, max_format_errors: int = 3) -> None:
        self.verify_fn = verify_fn
        self.max_calls = max_calls
        self.max_format_errors = max_format_errors
        self.calls = 0
        self.format_errors = 0
        self.checks: List[Dict[str, Any]] = []
        self.deadline: Optional[float] = None

    def _record(self, problem: Any, verdict: str, elapsed: float, reason_code: str = "") -> None:
        # Tool arguments and exception messages can contain student text.
        data = problem if isinstance(problem, dict) else {}
        kind = data.get("kind")
        if kind not in ("eq", "rel"):
            kind = {"=": "eq", ">": "rel", ">=": "rel", "<": "rel", "<=": "rel"}.get(str(data.get("op")))
        variables = data.get("vars")
        self.checks.append({
            "kind": kind or "unknown",
            "verdict": verdict, "reason_code": reason_code,
            "seconds": round(elapsed, 3),
            "variable_count": len(variables) if isinstance(variables, dict) else 0,
            "expression_chars": sum(len(data[key]) for key in ("lhs", "rhs", "expr")
                                    if isinstance(data.get(key), str)),
        })

    def _format_error(self, problem: Any, started: float, exc: InvalidProblem) -> Dict[str, Any]:
        self.format_errors += 1
        if self.format_errors > self.max_format_errors:
            self._record(problem, "error", time.monotonic() - started, "format_limit")
            return {"error": "No claim could be read in several calls. Submit the plan now, "
                             "relying on your derivation."}
        reason = str(exc) if str(exc) in CALCULATION_REASON_CODES else "invalid_problem"
        self._record(problem, "error", time.monotonic() - started, reason)
        advice = getattr(exc, "advice", "") or "Send lhs, op, rhs and vars."
        return {"error": f"Nothing was checked, and this call does not count. {advice} "
                         f"(reason_code: {reason})"}

    async def invoke(self, raw: str, *, deadline: Optional[float] = None) -> Dict[str, Any]:
        started = time.monotonic()
        arguments = parse_json_object(raw)
        if self.calls >= self.max_calls:
            self.calls += 1
            result = {"error": "Calculation check limit reached (three calls per turn). "
                               "Submit the plan now."}
            self._record(arguments, "error", time.monotonic() - started, "call_limit")
            return result
        try:
            problem, rewritten = problem_from_claim(arguments)
        except InvalidProblem as exc:
            return self._format_error(arguments, started, exc)
        self.calls += 1
        stop = deadline if deadline is not None else self.deadline
        remaining = stop - time.monotonic() if stop is not None else None
        available = (remaining - PLANNER_BUDGET_RESERVE_SECONDS
                     if remaining is not None else None)
        if available is not None and available <= 0:
            result = {"verdict": "cannot tell", "evidence": [
                {"engine": "coordinator", "method": "timeout", "detail": "planner budget reserved"}]}
            self._record(problem, "cannot tell", time.monotonic() - started, "planner_budget_reserved")
            return result
        try:
            # Keep ten seconds for the planner's submission. The per-engine cap
            # is five seconds, while the symbolic cascade may use eight across
            # engines; shrinking both to one engine's cap cuts off fallback work.
            verify_timeout = min(5.0, available) if available is not None else 5.0
            symbolic_budget = min(8.0, available) if available is not None else 8.0
            operation = asyncio.to_thread(
                self.verify_fn, problem, timeout_seconds=verify_timeout,
                symbolic_budget_seconds=symbolic_budget)
            if available is None:
                verified = await operation
            else:
                async with asyncio.timeout(available):
                    verified = await operation
        except InvalidProblem as exc:
            self.calls -= 1
            return self._format_error(problem, started, exc)
        except ValueError:
            reason = "value_error"
            result = {"error": f"Calculation check failed (reason_code: {reason})."}
            self._record(problem, "error", time.monotonic() - started, reason)
            return result
        except (TimeoutError, asyncio.TimeoutError):
            result = {"verdict": "cannot tell", "evidence": [
                {"engine": "coordinator", "method": "timeout", "detail": "calculation timed out"}]}
            self._record(problem, "cannot tell", time.monotonic() - started, "timeout")
            return result
        verdicts = {"成立": "holds", "不成立": "fails", "无法判断": "cannot tell"}
        evidence_rows = []
        for item in verified.evidence:
            detail = item.detail
            if (verified.verdict == "成立" and item.method == "sampling"
                    and "sampling, not a proof" not in detail):
                detail += "; sampling, not a proof"
            if verified.verdict == "不成立":
                detail = _failure_detail(detail)
            evidence_rows.append({"engine": item.engine, "method": item.method, "detail": detail})
        result = {"verdict": verdicts[verified.verdict], "evidence": evidence_rows}
        if rewritten:
            result["checked"] = rewritten
        self._record(problem, result["verdict"], time.monotonic() - started)
        return result


class MaterialSearch:
    """Turn-wide budget of ``search_material``: ``MAX_CALLS`` searches, failed ones included.

    A request that cannot be used was never searched, so it takes no search; like a malformed
    claim it has its own cap. ``notes`` keep every request that did not run as it was written.
    """

    MAX_CALLS = 3
    MAX_FORMAT_ERRORS = 3
    MAX_NOTES = 32

    def __init__(self, context: "PlannerContext") -> None:
        self._search, self._known_answer = context.search, context.known_answer
        self.calls = 0
        self.format_errors = 0
        self.notes: List[Dict[str, Any]] = []

    def _note(self, outcome: str, material: str, reasons: Sequence[str]) -> None:
        if len(self.notes) < self.MAX_NOTES:
            self.notes.append({"outcome": outcome, "material": material, "reasons": list(reasons)})

    def skip(self, raw: str, reason: str) -> None:
        """Note a call that is dropped unanswered."""
        material = (parse_json_object(raw) or {}).get("material")
        self._note("not_run", material if material in MATERIAL_KINDS else "", [reason])

    def _refuse(self, exc: UnusableSearch) -> Dict[str, Any]:
        self.format_errors += 1
        if self.format_errors > self.MAX_FORMAT_ERRORS:
            self._note("refused", exc.material, [*exc.reasons, "format_limit"])
            return {"error": "No search request could be read in several calls, so nothing was searched. "
                             "Submit the plan now."}
        self._note("refused", exc.material, exc.reasons)
        needed = {"arguments": "The arguments must be one JSON object with material and content.",
                  "material": f"material must be {' or '.join(MATERIAL_KINDS)}.",
                  "content": "content must be a non-empty string that describes the passage."}
        return {"error": "Nothing was searched, and this call does not count. "
                         + " ".join(needed[reason.partition(":")[0]] for reason in exc.reasons)}

    async def invoke(self, raw: str, *, deadline: Optional[float] = None) -> Mapping[str, Any]:
        if self._search is None:
            self.skip(raw, "search_unavailable")
            return {"error": "Material search is unavailable this turn. Plan without it."}
        try:
            request, repairs = parse_search_request(raw)
        except UnusableSearch as exc:
            return self._refuse(exc)
        if repairs:
            self._note("repaired", request.material_kind, repairs)
        result = await self._run(request, deadline)
        ignored = _ignored_fields(repairs)
        return {**result, "ignored": ignored} if ignored else result

    async def _run(self, request: RetrievalRequest, deadline: Optional[float]) -> Mapping[str, Any]:
        known = self._known_answer(request)
        if known is not None:
            code, answer = known
            self._note("answered_without_search", request.material_kind, [code])
            return answer
        self.calls += 1
        if self.calls > self.MAX_CALLS:
            self._note("refused", request.material_kind, ["call_limit"])
            return {"error": "Material search limit reached (three calls per turn). Submit the plan now."}
        seconds = 30.0
        if deadline is not None:
            seconds = min(seconds, deadline - time.monotonic() - PLANNER_BUDGET_RESERVE_SECONDS)
        if seconds <= 0:
            self._note("refused", request.material_kind, ["no_time_left"])
            return {"error": SEARCH_FAILED}
        try:
            async with asyncio.timeout(seconds):
                return await self._search(request)
        except BridgeFatalError:
            # A contract mismatch ends the whole turn; it is never a failed search.
            raise
        except Exception:
            return {"error": SEARCH_FAILED}


class PictureTurner:
    """Turn-wide budget of ``turn_picture``; refused and failed calls count too."""

    def __init__(self, attachments: Optional[AttachmentSet]) -> None:
        self._attachments = attachments
        self.calls = 0

    def labels(self) -> Tuple[str, ...]:
        """The pictures that may still be turned; empty when the tool is not to be offered."""
        if self._attachments is None or self.calls >= MAX_PICTURE_TURNS:
            return ()
        return tuple(picture.label for picture in self._attachments.pictures)

    async def invoke(self, raw: str, *, deadline: Optional[float] = None) -> Tuple[bool, Dict[str, Any]]:
        """Whether a picture was replaced, and otherwise what to tell the model."""
        labels = self.labels()
        self.calls += 1
        if not labels:
            return False, {"error": "No picture can be turned any more this turn. Plan with what you can read."}
        args = parse_json_object(raw)
        if (not args or set(args) != {"picture", "top_is_at"} or args["picture"] not in labels
                or args["top_is_at"] not in tuple(TURN_DEGREES)):
            return False, {"error": f"Nothing was turned. picture is one of {', '.join(labels)}; top_is_at is "
                                    "left, right or bottom, the side where the top of the writing is now."}
        seconds = PICTURE_TURN_SECONDS
        if deadline is not None:
            seconds = min(seconds, deadline - time.monotonic() - PLANNER_BUDGET_RESERVE_SECONDS)
        if seconds > 0 and await self._attachments.turn(args["picture"], args["top_is_at"], timeout=seconds):
            return True, {}
        return False, {"error": "The picture could not be turned this time; it is shown as before. Read it as "
                                "it lies, and rely only on what you can make out."}


_NOTHING = ("", NONE_MARK, "无", "n/a")
_END_MARKS = " \t\r\n.,;:!?。，、；：！？"
_QUOTES = "`'\"‘’“”"


def says_nothing(text: str) -> bool:
    """Whether a field holds no words of its own: blank, ``None.``, ``n/a``, ``无。``."""
    return text.strip().lower().rstrip(_END_MARKS) in _NOTHING


def validate_plan(raw: Any) -> Union[TurnPlan, List[Violation]]:
    """Validate the transport shape only; teaching choices are not code-enforced."""
    if not isinstance(raw, Mapping):
        return [Violation("not_an_object", "(root)", "Submit one JSON object with the plan.")]
    errors = []
    for name in PLAN_SCHEMA["required"]:
        if name not in raw:
            errors.append(Violation("missing_field", name, "This field is required."))
        elif not isinstance(raw[name], str):
            errors.append(Violation("wrong_type", name, "Must be a string."))
    for name in raw:
        if name not in PLAN_SCHEMA["properties"]:
            errors.append(Violation("unknown_field", str(name), "Not a field of the plan."))
    handoff = _handoff_named(raw.get("handoff"))
    if isinstance(raw.get("handoff"), str) and not handoff:
        errors.append(Violation("invalid_value", "handoff", "Use none or academic_affairs."))
    if errors:
        return errors
    values = {name: raw[name].strip() for name in PLAN_SCHEMA["required"]}
    values["handoff"] = handoff
    for name in ("content_notes", "shape", "question_goal", "point_closed"):
        if says_nothing(values[name]):
            values[name] = NONE_MARK
    # Never a violation: dialogue_turn.handoff_request has other words for what the student asks.
    asked = raw.get("handoff_request")
    asked = asked.strip() if isinstance(asked, str) else ""
    return TurnPlan(**values, handoff_request="" if says_nothing(asked) else asked)


#: Fields whose usual value is ``none``: a plan that lacks one still says what to teach.
_SPARE_FIELDS = ("question_goal", "point_closed", "handoff")


def complete_plan(raw: Any) -> Optional[TurnPlan]:
    """An invalid submission as a plan, if its teaching part is whole; otherwise ``None``.

    Unknown fields are dropped and a missing or invalid :data:`_SPARE_FIELDS` entry becomes
    ``none``. Nothing is made up for the reading, content notes, shape or point of a turn that
    teaches; a handed-over turn teaches nothing, so it needs none of them.
    """
    if not isinstance(raw, Mapping):
        return None
    fields = {name: raw[name] for name in PLAN_SCHEMA["properties"] if name in raw}
    # When it is unclear whose a turn is, the tutor keeps it.
    fields["handoff"] = handoff = _handoff_named(fields.get("handoff")) or NONE_MARK
    spare = _SPARE_FIELDS if handoff == NONE_MARK else PLAN_SCHEMA["required"]
    invalid = validate_plan(fields)
    if not isinstance(invalid, TurnPlan):
        for violation in invalid:
            if violation.field in spare:
                fields[violation.field] = NONE_MARK
        invalid = validate_plan(fields)
    if not isinstance(invalid, TurnPlan) or (
            invalid.handoff == NONE_MARK
            and says_nothing(invalid.point) and invalid.content_notes == NONE_MARK):
        return None
    return invalid


def _handoff_named(value: Any) -> str:
    """The handoff a loosely written value names (``"`Academic affairs`."``); empty when it names none."""
    if not isinstance(value, str):
        return ""
    word = re.sub(r"[\s_-]+", "_", value.lower().strip(_END_MARKS + _QUOTES))
    return word if word in _HANDOFFS else ""


Mode = Literal["responses_tools", "chat_tools", "json"]
FailureReason = Literal["model_unavailable", "call_failed", "timeout", "invalid_plan"]


@dataclasses.dataclass(frozen=True)
class PlannerContext:
    gateway: ModelGateway
    prompts: PromptRegistry
    default_model: str = ""
    call_timeout: float = 240.0
    budget_seconds: Optional[float] = None
    sources: Sequence[BridgeSource] = ()
    evidence_tokens: int = EVIDENCE_TOKENS
    wiki: Optional[WikiReader] = None
    calculation: Optional[CalculationChecker] = None
    calculation_enabled: bool = True
    student_information: str = ""
    reply_language: str = ""
    notation: str = ""
    search: Optional[Callable[[RetrievalRequest], Awaitable[Mapping[str, Any]]]] = None
    #: A code for the log and the answer to a request that needs no search, ``None`` when it does.
    #: It costs no search call.
    known_answer: Callable[[RetrievalRequest], Optional[Tuple[str, Mapping[str, Any]]]] = lambda request: None
    memory: SessionMemory = SessionMemory()
    earlier_turns: Optional[EarlierTurns] = None
    #: The points of the student's course this turn may report; ``None`` without a course.
    course: Optional[CoursePoints] = None
    #: What the student attached; its pictures go with the first message.
    attachments: Optional[AttachmentSet] = None


@dataclasses.dataclass(frozen=True)
class PlannerResult:
    """``completed_after`` names the failure after which :func:`complete_plan` supplied the plan.

    ``turn_focus`` is what the planner declared with this plan, unchecked: a bad declaration is
    never worth another model call. ``t6`` says how the planner came to have :data:`MATERIAL_PAGE`,
    which ``wiki_opened`` lists only when the planner opened it.
    """

    plan: TurnPlan
    model: str
    mode: Mode
    attempts: int
    usage: Dict[str, int]
    latency_seconds: float
    raw: Tuple[Any, ...]
    violations: Tuple[Violation, ...] = ()
    input_chars: int = 0
    wiki_opened: Tuple[str, ...] = ()
    t6: str = ""
    calculation_checks: Tuple[Mapping[str, Any], ...] = ()
    search_notes: Tuple[Mapping[str, Any], ...] = ()
    violations_first: Tuple[str, ...] = ()
    violations_last: Tuple[str, ...] = ()
    keys_first: Tuple[str, ...] = ()
    keys_last: Tuple[str, ...] = ()
    completed_after: str = ""
    turn_focus: Any = None


@dataclasses.dataclass(frozen=True)
class PlannerFailure:
    reason: FailureReason
    detail: str
    model: str
    mode: Optional[Mode]
    attempts: int
    usage: Dict[str, int]
    latency_seconds: float
    raw: Tuple[Any, ...] = ()
    violations: Tuple[Violation, ...] = ()
    input_chars: int = 0
    wiki_opened: Tuple[str, ...] = ()
    t6: str = ""
    calculation_checks: Tuple[Mapping[str, Any], ...] = ()
    search_notes: Tuple[Mapping[str, Any], ...] = ()
    violations_first: Tuple[str, ...] = ()
    violations_last: Tuple[str, ...] = ()
    keys_first: Tuple[str, ...] = ()
    keys_last: Tuple[str, ...] = ()


class _CallError(Exception):
    def __init__(self, reason: FailureReason, detail: str, *, retry: bool = False) -> None:
        super().__init__(detail)
        self.reason, self.detail, self.retry = reason, detail, retry


async def run_planner(arm: EffectiveArm, history: Sequence[Mapping[str, Any]], user_text: str,
                      context: PlannerContext) -> Union[PlannerResult, PlannerFailure]:
    """Resident core/index, optional pages, then one submission and one schema repair.

    When the tool budget is spent or time runs short, submission is the only tool left. A call
    that failed in passing is repeated, at most :data:`MAX_CALL_RETRIES` times in the run.
    When no valid plan comes, the latest submission :func:`complete_plan` accepts is used.

    A picture the model has turned upright replaces the one in the first message, and what the
    model made of it as it lay is dropped; search results stay. Kept, that reasoning went on and
    could use up the whole output. When the pictures are refused, the run goes on without them.
    """
    started = time.monotonic()
    usage: Dict[str, int] = {}
    raws: List[Any] = []
    model_id = arm.planner_model or context.default_model
    registry = context.gateway.registry
    mode: Optional[Mode] = None
    attempts = input_chars = 0
    wiki = context.wiki if context.wiki is not None else WikiReader(context.prompts)
    calculation = (context.calculation if context.calculation is not None
                   else CalculationChecker()) if context.calculation_enabled else None
    if calculation is not None:
        calculation.deadline = (started + context.budget_seconds
                                if context.budget_seconds and context.budget_seconds > 0 else None)
    searcher = MaterialSearch(context)
    diagnostics: Dict[str, Tuple[str, ...]] = {}
    first_violations: List[Violation] = []
    completed: Optional[TurnPlan] = None
    completed_focus: Any = None

    def fields() -> Dict[str, Any]:
        return dict(model=model_id, mode=mode, attempts=attempts, usage=usage,
                    latency_seconds=round(time.monotonic() - started, 3), raw=tuple(raws),
                    input_chars=input_chars, wiki_opened=tuple(wiki.opened),
                    t6=wiki.origin(MATERIAL_PAGE),
                    calculation_checks=tuple(calculation.checks) if calculation else (),
                    search_notes=tuple(searcher.notes), **diagnostics)

    def failure(reason: FailureReason, detail: str,
                violations: Sequence[Violation] = ()) -> Union[PlannerResult, PlannerFailure]:
        if completed is not None:
            log.warning("planner_plan_completed after=%s", reason)
            return PlannerResult(plan=completed, violations=tuple(first_violations),
                                 completed_after=reason, turn_focus=completed_focus, **fields())
        return PlannerFailure(reason=reason, detail=detail, violations=tuple(violations), **fields())

    base, key, model, protocol = registry.provider_of(model_id) if model_id else ("",) * 4
    if not base or not model:
        return failure("model_unavailable", "planner model not registered")
    mode = ("json" if not registry.supports_tools(model_id)
            else "chat_tools" if protocol == "chat" else "responses_tools")
    # The approved sample uses a double-brace slot; do not format its JSON or LaTeX.
    system = context.prompts.get(SYSTEM_ASSET).replace(
        "{{wiki_index}}", context.prompts.get(INDEX_ASSET))
    if mode == "json":
        system += "\n\n" + context.prompts.get("dialogue/planner/runtime/json_mode").strip()
    can_search = mode != "json" and context.search is not None
    can_read = mode != "json" and context.earlier_turns is not None
    # The caller's list grows with every search; the first message keeps what it began with.
    context = dataclasses.replace(context, sources=tuple(context.sources))
    turner = PictureTurner(context.attachments if mode != "json" else None)

    def first_message() -> Dict[str, Any]:
        text = _user_message(context.prompts, history, user_text, context, can_search=can_search,
                             can_read=can_read)
        return {"role": "user", "content": (context.attachments.parts(text, protocol)
                                            if context.attachments is not None else text)}

    opening = first_message()
    input_chars = len(system) + len(_message_text(opening["content"]))
    call = _Caller(context, registry.gen_for_model(model_id), base, key, model, protocol,
                   mode, started, turner)
    conversation: List[Dict[str, Any]] = [opening]
    # Spans of the conversation that rest on a picture as it lay and hold no tool result.
    stale: List[Tuple[int, int]] = []
    unconfirmed = False  # pictures were left out, and no call has succeeded since
    invalid_attempts = 0
    auxiliary_calls_used = 0
    call_retries = 0
    asked_at_once = False
    # Pages, checks and malformed checks with one refusal each, searches and unusable requests
    # with one refusal or one answer that needed no search, and the attached page asked for once more.
    auxiliary_limit = (2 + (calculation.max_calls + calculation.max_format_errors + 1
                            if calculation else 3) + 1
                       + searcher.MAX_CALLS + searcher.MAX_FORMAT_ERRORS + 1
                       + (1 if can_search else 0)
                       + (4 if can_read else 0)
                       + (MAX_PICTURE_TURNS + 1 if turner.labels() else 0))
    # Page/check/search exchanges (including refusals) have their own budget.
    # Always leave two submission attempts, even after all auxiliary calls.
    try:
        while invalid_attempts < 2:
            submit_only = auxiliary_calls_used >= auxiliary_limit or call.short_of_time()
            attempts += 1
            try:
                reply = await call(system, conversation, submit_only=submit_only)
            except _CallError as exc:
                last = not exc.retry or call_retries >= MAX_CALL_RETRIES
                if (exc.reason == "call_failed" and context.attachments is not None
                        and context.attachments.pictures and call.can_retry()
                        and (refuses_pictures(exc.detail)
                             or last and not exc.detail.startswith("HTTP 429"))):
                    # A relay may also answer a picture with a 404, a 500 or a broken stream.
                    context.attachments.hide_pictures("refused")
                    unconfirmed = True
                    conversation[0] = first_message()
                    continue
                if last or not call.can_retry():
                    if unconfirmed:
                        # It fails without them too, so they were not the reason.
                        context.attachments.show_pictures()
                    return failure(exc.reason, exc.detail)
                call_retries += 1
                log.warning("planner_call_retry reason=%s retry=%d",
                            exc.detail if exc.reason == "timeout" else exc.reason, call_retries)
                if exc.detail == STREAM_INCOMPLETE and not asked_at_once:
                    # The provider broke off, the relay is not busy: the pause would help nobody.
                    asked_at_once = True
                else:
                    await asyncio.sleep(TRANSIENT_RETRY_DELAY_SECONDS)
                continue
            finally:
                _add_usage(usage, context.gateway.take_usage())
            if unconfirmed:
                log.warning("planner_pictures_refused")
                unconfirmed = False
            raws.append(reply.parsed if reply.parsed is not None else reply.text)
            page_calls = [c for c in reply.calls
                          if (c.get("function") or {}).get("name") == PAGE_TOOL_NAME]
            calculation_calls = [c for c in reply.calls
                                 if (c.get("function") or {}).get("name") == CALCULATION_TOOL_NAME]
            search_calls = [c for c in reply.calls
                            if (c.get("function") or {}).get("name") == SEARCH_TOOL_NAME]
            earlier_calls = [c for c in reply.calls
                             if (c.get("function") or {}).get("name") == EARLIER_TURN_TOOL_NAME]
            picture_calls = [c for c in reply.calls
                             if (c.get("function") or {}).get("name") == PICTURE_TOOL_NAME]
            auxiliary_calls = page_calls + calculation_calls + search_calls + earlier_calls + picture_calls
            over_limit = auxiliary_calls_used + len(auxiliary_calls) > auxiliary_limit
            if submit_only or over_limit:
                for c in search_calls:
                    searcher.skip(str(c["function"].get("arguments") or ""),
                                  "tool_limit" if over_limit else "short_of_time")
            if submit_only:
                # Nothing but submission was offered: a call to anything else is an invalid plan.
                page_calls = calculation_calls = search_calls = earlier_calls = auxiliary_calls = []
                picture_calls = []
            elif over_limit:
                auxiliary_calls_used = auxiliary_limit
                if reply.parsed is None:
                    conversation = reply.replay(conversation, {})
                    continue
                page_calls = calculation_calls = search_calls = earlier_calls = auxiliary_calls = []
                picture_calls = []
            auxiliary_calls_used += len(auxiliary_calls)
            results = {}
            for c in page_calls:
                result = wiki.invoke(str(c["function"].get("arguments") or ""))
                results[str(c.get("id") or "")] = json.dumps(result, ensure_ascii=False)
            for c in calculation_calls:
                result = (await calculation.invoke(
                    str(c["function"].get("arguments") or ""), deadline=calculation.deadline)
                    if calculation is not None else {
                        "error": "Calculation checks are unavailable this turn; continue from your derivation."})
                encoded = json.dumps(result, ensure_ascii=False)
                for call_id in (c.get("id"), c.get("call_id")):
                    if call_id:
                        results[str(call_id)] = encoded
            for c in earlier_calls:
                result = (await context.earlier_turns.read(
                    str(c["function"].get("arguments") or ""),
                    started + context.budget_seconds - PLANNER_BUDGET_RESERVE_SECONDS
                    if context.budget_seconds and context.budget_seconds > 0 else None)
                    if context.earlier_turns is not None else
                    {"error": "Earlier turns cannot be read this turn; plan from the conversation."})
                encoded = json.dumps(result, ensure_ascii=False)
                for call_id in (c.get("id"), c.get("call_id")):
                    if call_id:
                        results[str(call_id)] = encoded
            for c in search_calls:
                result = await searcher.invoke(
                    str(c["function"].get("arguments") or ""),
                    deadline=started + context.budget_seconds
                    if context.budget_seconds and context.budget_seconds > 0 else None)
                # Whatever came back: an empty or failed search is what the page is needed for most.
                page = wiki.attach(MATERIAL_PAGE) if can_search else None
                if page is not None:
                    result = {**result, "wiki_page": page}
                encoded = json.dumps(result, ensure_ascii=False)
                for call_id in (c.get("id"), c.get("call_id")):
                    if call_id:
                        results[str(call_id)] = encoded
            turned = False
            for c in picture_calls:
                replaced, result = await turner.invoke(
                    str(c["function"].get("arguments") or ""),
                    deadline=started + context.budget_seconds
                    if context.budget_seconds and context.budget_seconds > 0 else None)
                turned = turned or replaced
                for call_id in (c.get("id"), c.get("call_id")):
                    if call_id:
                        results[str(call_id)] = json.dumps(result, ensure_ascii=False)
            if turned:
                # An earlier plan was made from the picture as it lay; it stays only for the case
                # that no other comes.
                conversation = [first_message()] + [
                    item for i, item in enumerate(conversation)
                    if i and not any(start <= i < end for start, end in stale)]
                stale = []
                rest = reply.only({PAGE_TOOL_NAME, CALCULATION_TOOL_NAME, SEARCH_TOOL_NAME,
                                   EARLIER_TURN_TOOL_NAME})
                if rest is not None:
                    conversation = rest.replay(conversation, results)
                continue
            if reply.parsed is None and auxiliary_calls and len(auxiliary_calls) == len(reply.calls):
                before = len(conversation)
                conversation = reply.replay(conversation, results)
                if len(picture_calls) == len(reply.calls):
                    stale.append((before, len(conversation)))
                continue
            submitted, focus = _split_focus(reply.parsed, context.course)
            outcome = (validate_plan(submitted) if submitted is not None
                       else [reply.parse_error])
            violations = (() if isinstance(outcome, TurnPlan) else tuple(sorted({
                f"{v.code}:{_diagnostic_field(v.field)}" for v in outcome})[:32]))
            keys = (tuple(sorted({_diagnostic_field(name) for name in reply.parsed})[:32])
                    if reply.parsed else ())
            if "violations_first" not in diagnostics:
                diagnostics.update(violations_first=violations, keys_first=keys)
            diagnostics.update(violations_last=violations, keys_last=keys)
            if isinstance(outcome, TurnPlan):
                return PlannerResult(plan=outcome, violations=tuple(first_violations),
                                     turn_focus=focus, **fields())
            whole = complete_plan(submitted)
            if whole is not None:
                completed, completed_focus = whole, focus
            invalid_attempts += 1
            if not first_violations:
                first_violations = list(outcome)
            repair = context.prompts.render(REPAIR_ASSET, errors=_error_lines(outcome))
            before = len(conversation)
            conversation = (reply.replay(conversation, results, default=repair) if results
                            else reply.repair_conversation(conversation, repair))
            if not results:
                stale.append((before, len(conversation)))
        return failure("invalid_plan", "submission_limit", first_violations)
    finally:
        # Only known ids, never page prose, plan text or supplied unknown ids.
        log.info("planner_wiki_opened ids=%s", ",".join(wiki.opened))
        if calculation is not None:
            for check in calculation.checks:
                log.info("planner_calculation_check %s", json.dumps(check, sort_keys=True))


def _split_focus(parsed: Optional[Dict[str, Any]],
                 course: Optional[CoursePoints]) -> Tuple[Optional[Dict[str, Any]], Any]:
    """The plan's own fields, and the course report when this turn asked for one."""
    if parsed is None or course is None:
        return parsed, None
    return {k: v for k, v in parsed.items() if k != FOCUS_FIELD}, parsed.get(FOCUS_FIELD)


@dataclasses.dataclass
class _Reply:
    mode: Mode
    text: str
    parsed: Optional[Dict[str, Any]]
    parse_error: Violation
    output_items: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    assistant: Optional[Dict[str, Any]] = None
    calls: List[Mapping[str, Any]] = dataclasses.field(default_factory=list)

    def replay(self, conversation: List[Dict[str, Any]], results: Dict[str, str], *,
               default: str = "Unknown tool. Submit the plan.") -> List[Dict[str, Any]]:
        if self.mode == "responses_tools":
            return conversation + self.output_items + [
                {"type": "function_call_output", "call_id": item["call_id"],
                 "output": results.get(str(item["call_id"]), default)}
                for item in self.output_items
                if item.get("type") == "function_call" and item.get("call_id")]
        if self.mode == "chat_tools" and self.assistant is not None:
            return conversation + [self.assistant] + [
                {"role": "tool", "tool_call_id": c["id"],
                 "content": results.get(str(c["id"]), default)}
                for c in self.calls if c.get("id")]
        follow = [{"role": "assistant", "content": self.text}] if self.text.strip() else []
        return conversation + follow + [{"role": "user", "content": default}]

    def only(self, names: "set[str]") -> Optional["_Reply"]:
        """This reply with nothing but its calls to ``names``; ``None`` when there are none."""
        calls = [c for c in self.calls if (c.get("function") or {}).get("name") in names]
        if not calls:
            return None
        ids = {str(c.get("id")) for c in calls}
        # Without the reasoning item it followed, a stored item id would point at nothing.
        items = [{k: v for k, v in item.items() if k != "id"} for item in self.output_items
                 if item.get("type") == "function_call" and str(item.get("call_id")) in ids]
        assistant = {"role": "assistant", "content": None, "tool_calls": calls} if self.assistant else None
        return dataclasses.replace(self, calls=calls, output_items=items, assistant=assistant)

    def repair_conversation(self, conversation: List[Dict[str, Any]],
                            repair: str) -> List[Dict[str, Any]]:
        # Relays require a result for every replayed call id, including unknown tools.
        if self.calls:
            return self.replay(conversation, {}, default=repair)
        follow = (list(self.output_items) if self.mode == "responses_tools" else
                  [{"role": "assistant", "content": self.text}] if self.text.strip() else [])
        return conversation + follow + [{"role": "user", "content": repair}]


class _Caller:
    def __init__(self, context: PlannerContext, gen: Dict[str, Any], base: str, key: str,
                 model: str, protocol: str, mode: Mode, started: float,
                 turner: PictureTurner) -> None:
        self._gateway = context.gateway
        self._call_timeout = float(context.call_timeout)
        self._calculation_enabled = context.calculation_enabled
        self._search_enabled = context.search is not None
        self._earlier_turns_enabled = context.earlier_turns is not None
        self._course = context.course
        self._turner = turner
        budget = context.budget_seconds
        self._budget = budget if budget is not None and budget > 0 else None
        self._deadline = started + self._budget if self._budget is not None else None
        self._gen, self._args, self._protocol, self.mode = gen, (base, key, model), protocol, mode
        self._max_tokens = int(gen.get("max_tokens") or 16000)
        temperature = gen.get("temperature")
        self._temperature = float(temperature if temperature is not None else 0.2)

    def _remaining(self) -> float:
        return float("inf") if self._deadline is None else self._deadline - time.monotonic()

    def short_of_time(self) -> bool:
        return self._budget is not None and self._remaining() < min(SUBMIT_ONLY_SECONDS,
                                                                    self._budget / 4)

    def can_retry(self) -> bool:
        """Whether a repeated call would still have time to answer after the pause."""
        return self._remaining() - TRANSIENT_RETRY_DELAY_SECONDS >= PLANNER_BUDGET_RESERVE_SECONDS

    async def __call__(self, system: str, conversation: List[Dict[str, Any]], *,
                       submit_only: bool = False) -> _Reply:
        """Ask the model once. A plan that is being written when the budget ends has :data:`PLAN_GRACE_SECONDS`."""
        left = self._remaining()
        if left <= 0:
            raise _CallError("timeout", "out_of_time")
        streamed = self.mode == "responses_tools"
        silence = min(self._call_timeout, FIRST_OUTPUT_SECONDS if streamed else UNSTREAMED_CALL_SECONDS)
        if self._budget is not None:
            # Two thirds of a short budget at most, so that one silent call leaves time to ask again.
            silence = min(silence, self._budget * 2 / 3)
        clock = asyncio.get_running_loop().time
        end, writing, planning = clock() + left, False, False

        def on_output(name: str) -> None:
            nonlocal writing, planning
            writing, planning = writing or bool(name), planning or name == TOOL_NAME
            latest = end + PLAN_GRACE_SECONDS if planning else end
            timer.reschedule(min(clock() + (STALL_SECONDS if writing else silence), latest))

        try:
            async with asyncio.timeout(min(silence, left)) as timer:
                return await self._send(system, conversation, self._call_timeout if streamed else min(silence, left),
                                        submit_only, on_output)
        except TimeoutError as exc:
            why = "out_of_time" if clock() >= end else "stalled" if writing else "no_output"
            raise _CallError("timeout", why, retry=True) from exc

    def _tools(self, protocol: str, submit_only: bool) -> List[Dict[str, Any]]:
        if submit_only:
            return [tool_definition(protocol, self._course)]
        tools = [tool_definition(protocol, self._course), wiki_tool_definition(protocol)]
        if self._search_enabled:
            tools.append(search_tool_definition(protocol))
        if self._calculation_enabled:
            tools.append(calculation_tool_definition(protocol))
        if self._earlier_turns_enabled:
            tools.append(earlier_turn_tool_definition(protocol))
        if labels := self._turner.labels():
            tools.append(picture_tool_definition(protocol, labels))
        return tools

    async def _send(self, system: str, conversation: List[Dict[str, Any]],
                    timeout: float, submit_only: bool,
                    on_output: Callable[[str], None]) -> _Reply:
        sizes = (self._max_tokens, self._temperature, timeout, self._gen)
        if self.mode == "responses_tools":
            reply, error = await self._gateway.responses_tools(
                *self._args, conversation, *sizes, instructions=system,
                tools=self._tools("responses", submit_only),
                tool_choice="required", parallel_tool_calls=False, on_output=on_output)
            _raise_on(error)
            if reply.get("broke_off"):
                log.warning("planner_reply_broke_off calls=%d", len(reply["tool_calls"]))
            return _tool_reply(self.mode, reply.get("tool_calls") or [],
                               _output_text(reply.get("output") or []),
                               output_items=list(reply.get("output") or []))
        messages = [{"role": "system", "content": system}, *conversation]
        if self.mode == "chat_tools":
            message, error = await self._gateway.chat_tools(
                *self._args, messages, *sizes,
                tools=self._tools("chat", submit_only),
                tool_choice="required", parallel_tool_calls=False)
            _raise_on(error)
            return _tool_reply(self.mode, message.get("tool_calls") or [],
                               _message_text(message.get("content")), assistant=message)
        send = self._gateway.chat if self._protocol == "chat" else self._gateway.responses
        text, error = await send(*self._args, messages, *sizes)
        _raise_on(error)
        return _Reply("json", text, parse_json_object(text), _NOT_JSON)


_NOT_JSON = Violation("not_json", "(root)", "Return the plan as one JSON object and nothing else.")
_NO_CALL = Violation("no_tool_call", "(root)", f"Submit the plan by calling {TOOL_NAME}.")
_BAD_ARGUMENTS = Violation("arguments_not_json", "(root)",
                           f"The {TOOL_NAME} arguments must be one JSON object.")


def _raise_on(error: Optional[str]) -> None:
    if error:
        detail = str(error)[:200]
        # A cut-off, failed or unparseable response has no plan in it; asking again usually brings
        # one. A filtered one (``content_filtered``) would only be filtered again.
        raise _CallError("call_failed", detail, retry=is_transient(detail) or detail.startswith(
            ("tool_response_incomplete", "output_too_long", "JSONDecodeError")))


def _tool_reply(mode: Mode, calls: List[Mapping[str, Any]], text: str, *,
                output_items: Optional[List[Dict[str, Any]]] = None,
                assistant: Optional[Dict[str, Any]] = None) -> _Reply:
    plans = [c for c in calls if (c.get("function") or {}).get("name") == TOOL_NAME]
    if plans:
        raw = str((plans[0].get("function") or {}).get("arguments") or "")
        parsed, error = parse_json_object(raw), _BAD_ARGUMENTS
    else:
        raw, parsed, error = text, parse_json_object(text) if text.strip() else None, _NO_CALL
    return _Reply(mode, raw, parsed, error, output_items=output_items or [],
                  assistant=assistant, calls=calls)


def _output_text(items: Sequence[Mapping[str, Any]]) -> str:
    return "".join(str(part.get("text") or "") for item in items
                   if item.get("type") == "message" for part in item.get("content") or []
                   if isinstance(part, Mapping) and part.get("type") == "output_text")


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content
                       if isinstance(part, Mapping) and part.get("type") in ("text", "output_text"))
    return ""


_FENCE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```\s*$", re.S)
_MISREAD = re.compile(r"[\t\n\r\x08\x0c](?=[A-Za-z])|[\x08\x0c]")
_KEPT_ESCAPE = re.compile(r'\\(?:\\|"|/|u[0-9A-Fa-f]{4}|[bfnrt](?![A-Za-z]))|\\')


def parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Tolerate fenced JSON and model-written single-backslash LaTeX, not old plan fields."""
    body = (text or "").strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    body = body[start:end + 1]
    parsed = _loads(body)
    if parsed is None or _has_misread(parsed):
        repaired = _loads(_KEPT_ESCAPE.sub(_double_lone, body))
        if repaired is not None:
            parsed = repaired
    return parsed


def _has_misread(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_MISREAD.search(value))
    if isinstance(value, dict):
        return any(_has_misread(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_misread(item) for item in value)
    return False


def _double_lone(match: "re.Match[str]") -> str:
    return "\\\\" if match.group(0) == "\\" else match.group(0)


def _loads(body: str) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _user_message(prompts: PromptRegistry, history: Sequence[Mapping[str, Any]], user_text: str,
                  context: PlannerContext, *, can_search: bool = True, can_read: bool = False) -> str:
    lines = []
    for message in history:
        label = {"user": "Student: ", "assistant": "Tutor: "}.get(str(message.get("role") or ""))
        text = _message_text(message.get("content")).strip()
        if label and text:
            lines.append(label + text)
    words = str(user_text or "").strip()
    if not words and context.attachments:
        words = NO_WORDS
    lines.append("Student (latest): " + words)
    items = [source for source in context.sources if source is not None]
    if items:
        sources, *_ = evidence([BridgeSourceFormatter.format(item) for item in items],
                               items, context.evidence_tokens)
    else:
        sources = NOT_SEARCHED if can_search else SEARCH_UNAVAILABLE
    prefix = context.student_information + "\n" if context.student_information else ""
    if context.reply_language:
        prefix += "<reply_language>" + escape(context.reply_language) + "</reply_language>\n"
    if context.notation:
        prefix += context.notation + "\n"
    if context.course is not None:
        prefix += context.course.prompt(prompts) + "\n"
    memory = context.memory.for_planner(can_read=can_read)
    if memory:
        prefix += memory + "\n"
    attached = context.attachments.text_block(can_search=can_search) if context.attachments else ""
    if attached:
        prefix += attached + "\n"
    return prefix + prompts.render(
        USER_ASSET, conversation="\n\n".join(lines), sources=sources + "\n\n").rstrip("\n")


def _error_lines(violations: Sequence[Violation]) -> str:
    return "\n".join(f"- {v.field}: {v.message}" for v in violations)


def _diagnostic_field(name: str) -> str:
    return name if name == "(root)" or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) else "(other)"


def _add_usage(total: Dict[str, int], usage: Optional[Mapping[str, Any]]) -> None:
    for name, value in (usage or {}).items():
        if isinstance(value, int) and not isinstance(value, bool):
            total[name] = total.get(name, 0) + value
