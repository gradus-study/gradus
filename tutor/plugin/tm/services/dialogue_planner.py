"""Per-turn goal planner with a resident teaching-wiki index and bounded page tools."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from html import escape
import json
import logging
from pathlib import Path
import re
import time
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
    get_args,
)

from tm.host.ports import BridgeFatalError
from tm.infra.model_gateway import STREAM_INCOMPLETE, ModelGateway
from tm.infra.model_json import Arguments, read_arguments
from tm.infra.prompt_registry import PromptRegistry
from tm.services.bridge import BridgeSource, BridgeSourceFormatter
from tm.services.calculation import (
    CLAIM_CODES,
    REASON_CODES,
    InvalidClaim,
    InvalidProblem,
    problem_from_claim,
    verify,
)
from tm.services.dialogue_arms import EffectiveArm
from tm.services.dialogue_attachments import NO_WORDS, TURN_DEGREES, AttachmentSet, refuses_pictures
from tm.services.dialogue_focus import FIELD as FOCUS_FIELD
from tm.services.dialogue_focus import CoursePoints, plan_schema
from tm.services.dialogue_memory import EarlierTurns, SessionMemory
from tm.services.discipline import DisciplineVerdict
from tm.services.learner_records import LearnerRecords
from tm.services.plan_claims import CHECK_POOL, CLAIM_SECONDS, ClaimRunner
from tm.services.plan_drafting import FILL, OUTLINE, SUBMIT, TOOL_NAMES, PlanDrafting
from tm.services.retrieval_types import VALID_TYPES
from tm.services.source_identity import MaterialKind
from tm.services.teaching_plan import (
    FILL_SCHEMA,
    NAMES_TO_WRITE,
    NAMES_WRITTEN,
    OUTLINE_SCHEMA,
    SUBMIT_FIELD,
    Given,
    TurnPlan,
    schema_to_write,
)
from tm.services.transient_errors import TRANSIENT_RETRY_DELAY_SECONDS, is_transient
from tm.services.turn_model import RequestCriteria, RetrievalRequest
from tm.services.turn_points import POINTS_ROLE
from tm.services.writer_budget import evidence

EVIDENCE_TOKENS = 12000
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
LEARNER_RECORD_TOOL_NAME = "read_learner_record"
PICTURE_TOOL_NAME = "turn_picture"
MATERIAL_KINDS = get_args(MaterialKind)
MAX_SEARCH_CHARS = 800
#: ``turn_picture`` calls per turn, failed ones included, and the seconds one may take.
MAX_PICTURE_TURNS = 6
PICTURE_TURN_SECONDS = 8.0
PLANNER_BUDGET_RESERVE_SECONDS = 10.0
#: How long one ``search_material`` call may take. On a cold start the server checks the whole vector index as it
#: loads it, and a search then took more than 30 seconds; the limit is raised for now, with the project lead's
#: approval. A search that runs out of it is sent once more, in what time is left; it counts as one search.
SEARCH_SECONDS = 60.0
#: The planner's budget is the models' time: waiting for its tools (searches, pages, checks, earlier turns,
#: pictures) moves the end on, up to this many seconds in a run. It holds three searches of 30 seconds that
#: each ran in a reply of their own, or one at its full :data:`SEARCH_SECONDS` and another; searches of one
#: reply run at once. A run whose tools wait longer spends
#: its budget on them too, so budget and this together are the longest a run can take, its plan's grace aside.
TOOL_WAIT_SECONDS = 90.0
#: With less than this left (at most a quarter of the budget) a usable draft is taken as it is, and a
#: planner without one is offered only the tools that write and submit it.
SUBMIT_ONLY_SECONDS = 20.0
#: How long a call may bring no output before the same request is sent once more beside it. The first of the two
#: to bring output is used and the other is stopped. Of 485 answers measured in December 2026, half began
#: within 4.1 seconds and nine in ten within 9.9; one in six began after 8. Output is the first piece of reasoning,
#: text or a tool call, never the headers or a status event.
SECOND_REQUEST_SECONDS = 8.0
#: How long one call, both its requests together, may bring no output before it is asked again. A call that
#: answers nearly always starts sooner; waiting longer costs more than another try.
FIRST_OUTPUT_SECONDS = 25.0
#: The same between two pieces of output once the model writes: then they come many times a second. A
#: call that keeps writing is never cut for its length, because what it wrote would be lost whole.
STALL_SECONDS = 15.0
#: Both for the last try, which has no other after it. About one call in seventy needs more than the usual
#: wait and still answers; cutting the same slow request off every time would leave the turn without a plan.
LAST_FIRST_OUTPUT_SECONDS = 45.0
LAST_STALL_SECONDS = 30.0
#: One call to a model whose answer comes in one piece, so that nothing shows whether it is at work.
#: Longer than almost every answer takes.
UNSTREAMED_CALL_SECONDS = 45.0
#: What a plan that is being written when the budget ends gets on top of it, its claims included. Broken
#: off there, the turn would have no plan and the student nothing for the whole wait.
PLAN_GRACE_SECONDS = 30.0
#: Replies of one run that get no nearer to a plan: they call no tool on offer, fill or submit without an
#: outline, or submit again an outline of which they fill nothing. At this many the run ends with what it has.
MAX_IDLE_REPLIES = 2
#: Replies of one run whose changes to the plan could not be read or done, none of them. They count apart from
#: the idle ones: told where the mistake is, a model mostly puts it right, but not always the first time.
MAX_UNREAD_REPLIES = 4
#: Failed model calls repeated in one run: a dropped connection, a busy relay, a silent or cut-off
#: response.
MAX_CALL_RETRIES = 2
#: Replies of one run that are asked to begin with a search. Left to choose, planners often searched nothing for a
#: definition the student's textbook states, and then taught it from memory. A first reply without a search is
#: dropped and asked for again; when the second has none either, the run goes on with it.
SEARCH_FIRST_REPLIES = 2
#: Providers and models that refused a ``tool_choice`` naming the search. They are then offered the search alone,
#: with a call required, for as long as the process runs.
_NAMED_CHOICE_REFUSED: "set[Tuple[str, str]]" = set()
#: What stands in ``<sources>`` before the first search of a turn, and when no search can run
#: (JSON-only model, or retrieval switched off).
NOT_SEARCHED = ('<sources status="not_searched">\nNothing has been searched for yet this turn. '
                "The turn begins with a search_material call for what this turn most depends on.\n</sources>")
SEARCH_UNAVAILABLE = ('<sources status="unavailable">\nMaterial search is unavailable this turn. Plan from '
                      "the conversation and your own knowledge; there is no source to cite.\n</sources>")
#: Tool feedback when a search breaks or runs out of time. "Plan as usual" alone made the plan
#: tell the student what a named book says without any page of it having been read.
SEARCH_FAILED = ("This search did not finish, so it says nothing about whether the material exists. "
                 "Only sources already returned this turn have been read. Plan from those and your own "
                 "knowledge; if the student asked what a particular book or file says, the reply has to "
                 "tell them it could not be looked up this time rather than report its contents.")
CALCULATION_REASON_CODES = REASON_CODES | CLAIM_CODES
SYSTEM_ASSET = "dialogue/planner/core"
INDEX_ASSET = "dialogue/planner/wiki/index"
USER_ASSET = "dialogue/planner/runtime/turn_user"
#: What the core and the JSON-only mode say about passing a turn on, each in place of its slot. A turn that
#: may not be passed on gets neither, so nothing in its prompt points the planner at academic affairs.
HANDOFF_SLOTS = (("{{handoff}}", "dialogue/planner/handoff"),
                 ("{{handoff_field}}", "dialogue/planner/runtime/json_handoff"))
log = logging.getLogger(__name__)


def with_handoff(prompts: PromptRegistry, text: str, may_hand_off: bool) -> str:
    """``text`` with its handoff slots filled, or taken out with the blank lines before them."""
    for slot, asset in HANDOFF_SLOTS:
        if may_hand_off:
            text = text.replace(slot, prompts.get(asset).strip())
        else:
            text = re.sub(r"\n*" + re.escape(slot), "", text)
    return text


def _failure_detail(detail: str) -> str:
    """Keep a model-visible failed check tied to a computed discrepancy."""
    if "difference" in detail or "counterexample" in detail:
        return detail[:400]
    return ("difference evidence unavailable from this engine; " + detail)[:400]


def _tool(protocol: str, name: str, description: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
    function = {"name": name, "description": description, "parameters": parameters}
    return ({"type": "function", "function": function} if protocol == "chat"
            else {"type": "function", **function})


def _parameters(definition: Callable[..., Dict[str, Any]], *args: Any) -> Dict[str, Any]:
    """The schema of the arguments of the tool that ``definition`` describes."""
    return definition("responses", *args)["parameters"]


#: Said of a tool whose fields have a letter before their name (:func:`~tm.services.teaching_plan.schema_to_write`).
_LETTERS = (" The letters in front of {names} only set the order to write these fields in; the instructions and "
            "results name them without the letters.")


def _plan_schema(base: Mapping[str, Any], course: Optional[CoursePoints], may_hand_off: bool,
                 *, required: bool = True) -> Dict[str, Any]:
    schema = plan_schema(base, course, required=required)
    if not may_hand_off:
        schema["properties"]["handoff"] = {
            "type": "string",
            "enum": ["none"],
            "description": "none: this turn is taught here.",
        }
        schema["properties"].pop("handoff_request", None)
    return schema


def outline_tool_definition(protocol: str, course: Optional[CoursePoints] = None, *,
                            may_hand_off: bool) -> Dict[str, Any]:
    handoff_note = (" With handoff academic_affairs, student and points may be [], nothing is checked, and "
                    "submit_plan hands it in." if may_hand_off else "")
    return _tool(protocol, OUTLINE,
                 "Write the outline of this turn's plan in English, whole: every item in one sentence, with the items it "
                 "follows from. It replaces everything "
                 "written so far; to change part of a plan, use fill_plan. The result lists the outline; read it "
                 "there as a whole, then fill it with fill_plan. What there is none of is null or [], not a word for"
                 " it." + handoff_note + _LETTERS.format(names="a_student, b_question and c_points"),
                 schema_to_write(_plan_schema(OUTLINE_SCHEMA, course, may_hand_off)))


def fill_tool_definition(protocol: str, course: Optional[CoursePoints] = None, *,
                         may_hand_off: bool) -> Dict[str, Any]:
    return _tool(protocol, FILL,
                 "Fill the items of the outline in English: the notes of every point and of the question, line by "
                 "line, each line with its basis and run, all in one call. Items about the student need no filling. The same "
                 "call changes the outline where filling shows that it does not hold: gist or from of an"
                 " item, or the action add, delete or move. Only the cells given are replaced, and notes whose lines"
                 " have their number in line change only these lines, so one line can be put right alone; entries "
                 "are applied in order, and ids stay as they are. The result is the whole plan, with what the "
                 "program found: whether each claim in run holds, fails (difference is lhs−rhs), cannot be told or "
                 "could not be read, whether each basis is made of its labels and what it cites and from names "
                 "exists, and, when a gist or from changed, which filled items still have the notes from before, "
                 "their own or one resting on that gist. Of a point the writer reads only the notes, so a change of "
                 "its gist alone does not reach it. Only claims that changed are calculated again. Set submit to "
                 "true when this call completes the plan and you do not need to see it again: without a problem the "
                 "plan is handed in and planning ends, and with one it comes back as from submit_plan. Leave submit "
                 "out when you want to read the whole plan or the results of the claims before you decide. In an "
                 "item null is a cell not given. "
                 + ("shape and point_closed are taken away by null."
                    if not may_hand_off else
                    "shape, point_closed and handoff_request are taken away by null.")
                 + _LETTERS.format(names="a_note, b_basis and c_run")
                 + (f" After changing or deleting points, see whether {FOCUS_FIELD} still says what this turn "
                    "explains; when it does not, give it here again, whole." if course else ""),
                 schema_to_write(_plan_schema(FILL_SCHEMA, course, may_hand_off, required=False)))


def submit_tool_definition(protocol: str) -> Dict[str, Any]:
    return _tool(protocol, SUBMIT,
                 "Hand in the current plan as it was last shown to you and end planning; it takes no arguments. A "
                 "plan completed by a fill_plan call is handed in by that call with submit true instead. Both are "
                 "refused while a point or the question is not filled, a claim fails, a basis is not made of its "
                 "labels, a citation or a from points to nothing, an id is used twice, "
                 "an item about the student has an empty gist, or there is nothing to teach or ask, and when a"
                 " change made in the same reply was not carried out or not all of it. Held back once for a change "
                 "of gist or from in the same reply when an item it touches keeps the notes from before: look at "
                 "those items, then submit. A claim that cannot be told does not hold it back.",
                 {"type": "object", "additionalProperties": False, "properties": {}})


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
            "real, positive, complex, intpos, or [\"interval\", a, b] with numeric a<b; a may be \"-oo\", "
            "b \"oo\", and the ends are left out unless a fourth item includes them: \"(]\", \"[)\" or \"[]\""
        ),
        "items": {"type": ["string", "number"]},
        "minItems": 3,
        "maxItems": 4,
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
                 "At most three calls per turn; the first reply of each turn is a search, and whether to "
                 "search again, or to use what came back at all, is your call.", {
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


def learner_record_tool_definition(protocol: str) -> Dict[str, Any]:
    return _tool(protocol, LEARNER_RECORD_TOOL_NAME,
                 "Open one row of this turn's <learner_record> by its ref. An m ref returns each condition "
                 "with the student's quoted words as evidence, their dates and the conversation they came "
                 "from. A t ref returns the full trait with its evidence. A c ref returns that conversation "
                 "turn by turn (the student's words and a short summary of the tutor's reply), 20 turns per "
                 "page starting at page 1, with has_more. Self-reports have no detail to open. Only refs "
                 "printed in this turn's record open; others, or records the student has since deleted, "
                 "return not found. A failed call does not stop the turn. At most three calls per turn, "
                 "counted apart from read_earlier_turn; failed calls, repeats and each further page count.", {
        "type": "object", "additionalProperties": False, "required": ["ref"],
        "properties": {"ref": {"type": "string", "pattern": r"^[mtc][0-9]{1,3}$"},
                       "page": {"type": "integer", "minimum": 1}}})


def earlier_turn_tool_definition(protocol: str) -> Dict[str, Any]:
    return _tool(protocol, EARLIER_TURN_TOOL_NAME,
                 "Read one earlier exchange of this conversation word for word, by an archive_id shown in "
                 "<session_summary>, <earlier_points> or <missing_turn>. Use it when the plan depends on what "
                 "exactly was said then and the summary note or the points do not settle it. A call returns up to 4000 characters of the "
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
    """A search request without a usable ``material`` or ``content``.

    ``reasons`` hold no content; ``advice`` is for the model only, as it may quote the request.
    """

    def __init__(self, reasons: Sequence[str], material: str = "", advice: str = "") -> None:
        super().__init__(", ".join(reasons))
        self.reasons, self.material, self.advice = tuple(reasons), material, advice


def parse_search_request(raw: str) -> Tuple[RetrievalRequest, Tuple[str, ...]]:
    """The request, and what had to be left out of it as ``field:reason``.

    Only ``material`` and ``content`` decide what is searched. Criteria narrow a reference, so one
    that cannot be used is dropped: a wider search is worth more to the student than none.
    A long description is cut, which the bridge would do anyway; its beginning says what is wanted.

    Raises:
        UnusableSearch: there is no telling what to search, or where.
    """
    read = read_arguments(raw, _parameters(search_tool_definition))
    args = read.value
    if args is None:
        raise UnusableSearch(["arguments:not_json"], advice=read.problem)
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
    # books up, and prefer_document_ids on the wire would search those books alone.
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
        read = read_arguments(raw)
        args = read.value
        if args and set(args) == {"id"} and args["id"] in self.attached:
            return {"id": args["id"], "note": ALREADY_GIVEN_PAGE}
        self.calls += 1
        if self.calls > 2:
            return {"error": "Wiki page limit reached (two calls per turn). Submit the plan now."}
        page = args.get("id") if args else None
        if not isinstance(page, str) or page not in self.pages or set(args) != {"id"}:
            return {"error": f"{read.problem or 'Unknown page id.'} Choose an available id.",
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
        read = read_arguments(raw, _parameters(calculation_tool_definition))
        arguments = read.value
        if self.calls >= self.max_calls:
            self.calls += 1
            result = {"error": "Calculation check limit reached (three calls per turn). "
                               "Submit the plan now."}
            self._record(arguments, "error", time.monotonic() - started, "call_limit")
            return result
        try:
            if read.problem:
                raise InvalidClaim("problem_type", read.problem)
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

        def check() -> Any:
            # Keep ten seconds for the planner's submission. The per-engine cap
            # is five seconds, while the symbolic cascade may use eight across
            # engines; shrinking both to one engine's cap cuts off fallback work.
            left = stop - time.monotonic() - PLANNER_BUDGET_RESERVE_SECONDS if stop is not None else float("inf")
            if left <= 0:
                raise TimeoutError
            return self.verify_fn(problem, timeout_seconds=min(5.0, left), symbolic_budget_seconds=min(8.0, left))

        try:
            async with asyncio.timeout(available):
                # It may wait there for a slot, and is taken out when its time is up before it got one.
                verified = await asyncio.get_running_loop().run_in_executor(CHECK_POOL, check)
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
        #: Whether the planner has asked for a search this turn, whatever came of it: one answered without
        #: searching, refused as unusable or past the limit counts too, unlike :attr:`calls`.
        self.requested = False

    def _note(self, outcome: str, material: str, reasons: Sequence[str]) -> None:
        if len(self.notes) < self.MAX_NOTES:
            self.notes.append({"outcome": outcome, "material": material, "reasons": list(reasons)})

    def skip(self, raw: str, reason: str) -> None:
        """Note a call that is dropped unanswered."""
        material = (read_arguments(raw).value or {}).get("material")
        self._note("not_run", material if material in MATERIAL_KINDS else "", [reason])

    def _refuse(self, exc: UnusableSearch) -> Dict[str, Any]:
        self.format_errors += 1
        if self.format_errors > self.MAX_FORMAT_ERRORS:
            self._note("refused", exc.material, [*exc.reasons, "format_limit"])
            return {"error": "No search request could be read in several calls, so nothing was searched. "
                             "Submit the plan now."}
        self._note("refused", exc.material, exc.reasons)
        needed = {"arguments": f"{exc.advice} It needs material and content.",
                  "material": f"material must be {' or '.join(MATERIAL_KINDS)}.",
                  "content": "content must be a non-empty string that describes the passage."}
        return {"error": "Nothing was searched, and this call does not count. "
                         + " ".join(needed[reason.partition(":")[0]] for reason in exc.reasons)}

    async def invoke(self, raw: str, *, deadline: Optional[float] = None) -> Mapping[str, Any]:
        self.requested = True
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
        for attempt in range(2):
            seconds = SEARCH_SECONDS
            if deadline is not None:
                seconds = min(seconds, deadline - time.monotonic() - PLANNER_BUDGET_RESERVE_SECONDS)
            if seconds <= 0:
                if not attempt:
                    self._note("refused", request.material_kind, ["no_time_left"])
                return {"error": SEARCH_FAILED}
            try:
                async with asyncio.timeout(seconds):
                    return await self._search(request)
            except BridgeFatalError:
                # A contract mismatch ends the whole turn; it is never a failed search.
                raise
            except TimeoutError:
                if not attempt:
                    self._note("retried", request.material_kind, ["timeout"])
            except Exception:
                return {"error": SEARCH_FAILED}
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
        read = read_arguments(raw)
        if read.problem:
            return False, {"error": f"Nothing was turned. {read.problem}"}
        args = read.value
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


Mode = Literal["responses_tools", "chat_tools", "json"]
FailureReason = Literal["model_unavailable", "call_failed", "timeout", "invalid_plan"]


@dataclasses.dataclass(frozen=True)
class PlannerContext:
    gateway: ModelGateway
    prompts: PromptRegistry
    default_model: str = ""
    call_timeout: float = 240.0
    #: Seconds for the model calls of the run; waiting for tools is not counted (:data:`TOOL_WAIT_SECONDS`).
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
    learner_records: Optional["LearnerRecords"] = None
    #: The points of the student's course this turn may report; ``None`` without a course.
    course: Optional[CoursePoints] = None
    #: What the student attached; its pictures go with the first message.
    attachments: Optional[AttachmentSet] = None
    #: The registered model a second request goes to (:data:`SECOND_REQUEST_SECONDS`). Empty, or one that cannot
    #: stream tool calls, means the planner's own.
    second_model: str = ""
    #: Whether this turn may be passed on to academic affairs; the request says so (``handoff_allowed``).
    may_hand_off: bool = False


@dataclasses.dataclass(frozen=True)
class PlannerResult:
    """``completed_after`` is empty for a submitted plan, else why the last usable draft was taken:
    ``revision_limit``, ``revision_time``, ``same_draft``, ``not_filled``, ``unreadable``, ``no_plan_call``,
    ``tool_limit``, ``short_of_time`` or the :data:`FailureReason` of a model call.

    ``gist_used`` counts the points that were never filled and so have only their sentence of the outline.

    ``revisions`` and ``claim_runs`` hold counts, times and kinds of result only
    (:class:`~tm.services.plan_drafting.PlanDrafting`, :class:`~tm.services.plan_claims.ClaimRunner`).
    ``turn_focus`` is what the planner declared with this plan, unchecked: a bad declaration is
    never worth another model call. ``t6`` says how the planner came to have :data:`MATERIAL_PAGE`,
    which ``wiki_opened`` lists only when the planner opened it.
    ``second_requests`` has a row for each call that was sent twice. ``usage`` adds up both requests as far as the
    provider said what they used; it does not for one that was stopped, whose row says ``unknown``.
    ``tool_wait_seconds`` is the waiting for tools that the budget was moved on by (:data:`TOOL_WAIT_SECONDS`).
    """

    plan: TurnPlan
    model: str
    mode: Mode
    attempts: int
    usage: Dict[str, int]
    latency_seconds: float
    raw: Tuple[Any, ...]
    input_chars: int = 0
    wiki_opened: Tuple[str, ...] = ()
    t6: str = ""
    calculation_checks: Tuple[Mapping[str, Any], ...] = ()
    search_notes: Tuple[Mapping[str, Any], ...] = ()
    revisions: Tuple[Mapping[str, Any], ...] = ()
    claim_runs: Tuple[Mapping[str, Any], ...] = ()
    second_requests: Tuple[Mapping[str, Any], ...] = ()
    completed_after: str = ""
    gist_used: int = 0
    turn_focus: Any = None
    tool_wait_seconds: float = 0.0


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
    input_chars: int = 0
    wiki_opened: Tuple[str, ...] = ()
    t6: str = ""
    calculation_checks: Tuple[Mapping[str, Any], ...] = ()
    search_notes: Tuple[Mapping[str, Any], ...] = ()
    revisions: Tuple[Mapping[str, Any], ...] = ()
    claim_runs: Tuple[Mapping[str, Any], ...] = ()
    second_requests: Tuple[Mapping[str, Any], ...] = ()
    tool_wait_seconds: float = 0.0


class _Clock:
    """A run's budget, spent by its model calls; the time its tools take is added on (:data:`TOOL_WAIT_SECONDS`)."""

    def __init__(self, started: float, budget: Optional[float]) -> None:
        self._started = started
        self.budget = budget if budget is not None and budget > 0 else None
        self._waited = 0.0

    def waited(self) -> float:
        """The seconds of waiting for tools that the budget has been moved on by."""
        return min(self._waited, TOOL_WAIT_SECONDS)

    def end(self) -> Optional[float]:
        """When the models' time is up; ``None`` without a budget."""
        return None if self.budget is None else self._started + self.budget + self.waited()

    def limit(self) -> Optional[float]:
        """The latest a run ends, however long its tools take; what the tools themselves are held to."""
        return None if self.budget is None else self._started + self.budget + TOOL_WAIT_SECONDS

    @contextlib.contextmanager
    def tools(self) -> Any:
        """Count what the block waits for as the tools', not the models'."""
        began = time.monotonic()
        try:
            yield
        finally:
            self._waited += time.monotonic() - began


async def _together(*jobs: Awaitable[Any]) -> List[Any]:
    """The results of ``jobs`` run at the same time, in their order.

    The first that raises stops the others, and its exception goes on as it would have alone.
    """
    tasks = [asyncio.ensure_future(job) for job in jobs]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class _CallError(Exception):
    def __init__(self, reason: FailureReason, detail: str, *, retry: bool = False,
                 pictures_refused: bool = False) -> None:
        super().__init__(detail)
        self.reason, self.detail, self.retry = reason, detail, retry
        self.pictures_refused = pictures_refused


async def run_planner(arm: EffectiveArm, history: Sequence[Mapping[str, Any]], user_text: str,
                      context: PlannerContext) -> Union[PlannerResult, PlannerFailure]:
    """Resident core/index, optional pages, then a plan that is outlined, filled and submitted.

    When the tool budget is spent or time runs short, a usable draft is taken as it is; without one
    only the plan tools are left. A call that failed in passing is repeated, at most
    :data:`MAX_CALL_RETRIES` times in the run. When no plan is submitted, the last usable draft
    stands in for it, whatever ended the run.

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
    clock = _Clock(started, context.budget_seconds)
    # What tools may use, whatever the models have left: the rest is kept for the call that ends the plan.
    limit = clock.limit()
    tools_end = limit - PLANNER_BUDGET_RESERVE_SECONDS if limit is not None else None
    if calculation is not None:
        calculation.deadline = limit
    searcher = MaterialSearch(context)
    claims = ClaimRunner(verify_fn=calculation.verify_fn if calculation else verify,
                         enabled=calculation is not None)
    drafting = PlanDrafting(claims, has_course=context.course is not None,
                            may_hand_off=context.may_hand_off)
    second_requests: List[Dict[str, Any]] = []
    unconfirmed = False  # pictures were left out, and no call has succeeded since

    def fields() -> Dict[str, Any]:
        return dict(model=model_id, mode=mode, attempts=attempts, usage=usage,
                    latency_seconds=round(time.monotonic() - started, 3), raw=tuple(raws),
                    input_chars=input_chars, wiki_opened=tuple(wiki.opened),
                    t6=wiki.origin(MATERIAL_PAGE),
                    calculation_checks=tuple(calculation.checks) if calculation else (),
                    search_notes=tuple(searcher.notes),
                    revisions=tuple(drafting.revisions), claim_runs=tuple(claims.runs),
                    second_requests=tuple(second_requests), tool_wait_seconds=round(clock.waited(), 3))

    def failure(reason: FailureReason, detail: str) -> Union[PlannerResult, PlannerFailure]:
        """The run ends without a submitted plan: the best draft, or the failure when there is none."""
        if unconfirmed:
            # It fails without the pictures too, so they were not the reason.
            context.attachments.show_pictures()
        best = drafting.best()
        if best is None:
            return PlannerFailure(reason=reason, detail=detail, **fields())
        why = detail if reason == "invalid_plan" else reason
        plan, focus = best
        stand_ins = sum(item.stand_in for item in plan.items)
        log.warning("planner_plan_completed after=%s gist_used=%d", why, stand_ins)
        return PlannerResult(plan=plan, completed_after=why, gist_used=stand_ins, turn_focus=focus, **fields())

    base, key, model, protocol = registry.provider_of(model_id) if model_id else ("",) * 4
    if not base or not model:
        return failure("model_unavailable", "planner model not registered")
    mode = ("json" if not registry.supports_tools(model_id)
            else "chat_tools" if protocol == "chat" else "responses_tools")
    # The approved sample uses a double-brace slot; do not format its JSON or LaTeX.
    system = with_handoff(context.prompts, context.prompts.get(SYSTEM_ASSET).replace(
        "{{wiki_index}}", context.prompts.get(INDEX_ASSET)), context.may_hand_off)
    if mode == "json":
        system += "\n\n" + with_handoff(
            context.prompts, context.prompts.get("dialogue/planner/runtime/json_mode").strip(), context.may_hand_off)
    can_search = mode != "json" and context.search is not None
    can_read = mode != "json" and context.earlier_turns is not None
    can_read_records = mode != "json" and context.learner_records is not None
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
    shown = _shown_sources(_message_text(opening["content"]) if context.sources else "")
    planner = _Model(model_id, (base, key, model), registry.gen_for_model(model_id))
    second = planner
    if context.second_model and registry.is_registered(context.second_model) and registry.supports_tools(context.second_model):
        *address, second_protocol = registry.provider_of(context.second_model)
        if second_protocol == "responses":
            second = _Model(context.second_model, tuple(address), registry.gen_for_model(context.second_model))
    call = _Caller(context, planner, second, protocol, mode, clock, turner, usage, second_requests)
    conversation: List[Dict[str, Any]] = [opening]
    # Spans of the conversation that rest on a picture as it lay and hold no tool result.
    stale: List[Tuple[int, int]] = []
    idle_replies = unread_replies = 0
    auxiliary_calls_used = 0
    call_retries = 0
    asked_at_once = False
    search_first_replies = 0
    # Pages, checks and malformed checks with one refusal each, searches and unusable requests
    # with one refusal or one answer that needed no search, and the attached page asked for once more.
    auxiliary_limit = (2 + (calculation.max_calls + calculation.max_format_errors + 1
                            if calculation else 3) + 1
                       + searcher.MAX_CALLS + searcher.MAX_FORMAT_ERRORS + 1
                       + (1 if can_search else 0)
                       + (4 if can_read else 0)
                       + (4 if can_read_records else 0)
                       + (MAX_PICTURE_TURNS + 1 if turner.labels() else 0))
    # Page/check/search exchanges (including refusals) have their own budget, apart from the plan's.
    try:
        while True:
            if why := drafting.over():
                return failure("invalid_plan", why)
            tools_used_up = auxiliary_calls_used >= auxiliary_limit
            plan_only = tools_used_up or call.short_of_time()
            if plan_only and drafting.usable():
                # Another call could only submit this draft, or change it with no time to check it.
                return failure("invalid_plan", "tool_limit" if tools_used_up else "short_of_time")
            attempts += 1
            search_first = (can_search and not plan_only and not searcher.requested
                            and search_first_replies < SEARCH_FIRST_REPLIES)
            try:
                reply = await call(system, conversation, plan_only=plan_only,
                                   within=drafting.seconds_left(),
                                   last_try=call_retries >= MAX_CALL_RETRIES, search_first=search_first)
            except _CallError as exc:
                if drafting.usable() and drafting.over():
                    return failure(exc.reason, exc.detail)
                last = not exc.retry or call_retries >= MAX_CALL_RETRIES
                if (exc.reason == "call_failed" and context.attachments is not None
                        and context.attachments.pictures and call.can_retry()
                        and (exc.pictures_refused
                             or last and not exc.detail.startswith("HTTP 429"))):
                    # A relay may also answer a picture with a 404, a 500 or a broken stream.
                    context.attachments.hide_pictures("refused")
                    unconfirmed = True
                    conversation[0] = first_message()
                    continue
                if last or not call.can_retry():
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
            if unconfirmed:
                log.warning("planner_pictures_refused")
                unconfirmed = False
            if search_first:
                search_first_replies += 1
                if not any((c.get("function") or {}).get("name") == SEARCH_TOOL_NAME for c in reply.calls):
                    log.warning("planner_search_first_missed reply=%d", search_first_replies)
                    if search_first_replies < SEARCH_FIRST_REPLIES:
                        # Nothing of it is used: a plan made before any search is the one this is to prevent.
                        continue
            plan_calls = reply.plan_calls(context.course)
            raws.append([args for _id, _name, args in plan_calls] if plan_calls else reply.text)
            # A citation counts only for what the planner had when it wrote this reply.
            given = Given(frozenset(shown), frozenset([*wiki.opened, *wiki.attached]))
            page_calls = [c for c in reply.calls
                          if (c.get("function") or {}).get("name") == PAGE_TOOL_NAME]
            calculation_calls = [c for c in reply.calls
                                 if (c.get("function") or {}).get("name") == CALCULATION_TOOL_NAME]
            search_calls = [c for c in reply.calls
                            if (c.get("function") or {}).get("name") == SEARCH_TOOL_NAME]
            earlier_calls = [c for c in reply.calls
                             if (c.get("function") or {}).get("name") == EARLIER_TURN_TOOL_NAME]
            record_calls = [c for c in reply.calls
                            if (c.get("function") or {}).get("name") == LEARNER_RECORD_TOOL_NAME]
            picture_calls = [c for c in reply.calls
                             if (c.get("function") or {}).get("name") == PICTURE_TOOL_NAME]
            auxiliary_calls = page_calls + calculation_calls + search_calls + earlier_calls + picture_calls + record_calls
            over_limit = auxiliary_calls_used + len(auxiliary_calls) > auxiliary_limit
            if plan_only or over_limit:
                for c in search_calls:
                    searcher.skip(str(c["function"].get("arguments") or ""),
                                  "tool_limit" if over_limit else "short_of_time")
            if plan_only:
                # Only the plan tools were offered: a call to anything else counts as none.
                page_calls = calculation_calls = search_calls = earlier_calls = auxiliary_calls = []
                picture_calls = []
                record_calls = []
            elif over_limit:
                auxiliary_calls_used = auxiliary_limit
                if not plan_calls:
                    conversation = reply.replay(conversation, {})
                    continue
                page_calls = calculation_calls = search_calls = earlier_calls = auxiliary_calls = []
                picture_calls = []
                record_calls = []
            auxiliary_calls_used += len(auxiliary_calls)
            results = {}

            def record(c: Mapping[str, Any], result: Any) -> None:
                encoded = json.dumps(result, ensure_ascii=False)
                for call_id in (c.get("id"), c.get("call_id")):
                    if call_id:
                        results[str(call_id)] = encoded

            def arguments(c: Mapping[str, Any]) -> str:
                return str(c["function"].get("arguments") or "")

            async def check(c: Mapping[str, Any]) -> Dict[str, Any]:
                if calculation is None:
                    return {"error": "Calculation checks are unavailable this turn; continue from your derivation."}
                return await calculation.invoke(arguments(c), deadline=calculation.deadline)

            async def read_all() -> List[Dict[str, Any]]:
                # One after another: a read counts against the next and fetches what it may reuse.
                if context.earlier_turns is None:
                    return [{"error": "Earlier turns cannot be read this turn; plan from the conversation."}
                            for _c in earlier_calls]
                return [await context.earlier_turns.read(arguments(c), tools_end) for c in earlier_calls]

            async def turn_all() -> List[Tuple[bool, Dict[str, Any]]]:
                # One after another: a second turn of a picture starts from the first.
                return [await turner.invoke(arguments(c), deadline=limit) for c in picture_calls]

            async def read_records() -> List[Dict[str, Any]]:
                if not can_read_records:
                    return [{"error": "Learner record reading is unavailable."} for _c in record_calls]
                return [
                    await context.learner_records.read(arguments(c), tools_end)
                    for c in record_calls
                ]

            with clock.tools():
                for c in page_calls:
                    results[str(c.get("id") or "")] = json.dumps(wiki.invoke(arguments(c)), ensure_ascii=False)
                # The calls of one reply wait together, so a reply with two searches waits for the slower.
                *done, read, turns, records = await _together(
                    *(check(c) for c in calculation_calls),
                    *(searcher.invoke(arguments(c), deadline=limit) for c in search_calls),
                    read_all(), turn_all(), read_records())
            for c, result in zip(calculation_calls, done):
                record(c, result)
            for c, result in zip(earlier_calls, read):
                record(c, result)
            for c, result in zip(record_calls, records):
                record(c, result)
            for c, result in zip(search_calls, done[len(calculation_calls):]):
                shown |= _shown_sources(result.get("sources"))
                # Whatever came back: an empty or failed search is what the page is needed for most.
                page = wiki.attach(MATERIAL_PAGE) if can_search else None
                record(c, {**result, "wiki_page": page} if page is not None else result)
            turned = False
            for c, (replaced, result) in zip(picture_calls, turns):
                turned = turned or replaced
                record(c, result)
            if turned:
                # An earlier plan was made from the picture as it lay; it stays only for the case
                # that no other comes.
                conversation = [first_message()] + [
                    item for i, item in enumerate(conversation)
                    if i and not any(start <= i < end for start, end in stale)]
                stale = []
                drafting.forget()
                rest = reply.only({PAGE_TOOL_NAME, CALCULATION_TOOL_NAME, SEARCH_TOOL_NAME,
                                   EARLIER_TURN_TOOL_NAME, LEARNER_RECORD_TOOL_NAME})
                if rest is not None:
                    conversation = rest.replay(conversation, results)
                continue
            before = len(conversation)
            if not plan_calls and auxiliary_calls:
                conversation = reply.replay(conversation, results)
                if len(picture_calls) == len(reply.calls):
                    stale.append((before, len(conversation)))
                continue
            # Filling or submitting nothing gets no nearer to a plan than calling nothing.
            idle = not plan_calls or not drafting.has_draft() and all(name != OUTLINE for _id, name, _args in plan_calls)
            if mode == "json" and not plan_calls and "{" in reply.text:
                # A plan was meant, and the answer says where it cannot be read.
                unread_replies += 1
                if unread_replies >= MAX_UNREAD_REPLIES:
                    return failure("invalid_plan", "unreadable")
            elif idle:
                idle_replies += 1
                if idle_replies >= MAX_IDLE_REPLIES:
                    return failure("invalid_plan", "no_plan_call")
            if not plan_calls:
                conversation = reply.answer(
                    conversation, _NOT_JSON.format(problem=reply.problem(context.course)) if mode == "json" else _NO_CALL)
                stale.append((before, len(conversation)))
                continue
            drafting.begin_reply([name for _id, name, _args in plan_calls], whole=mode == "json")
            may_wait = auxiliary_calls_used < auxiliary_limit and not call.short_of_time()
            texts = []
            for call_id, name, args in plan_calls:
                # A plan that was being written when the budget ended is still checked once.
                ends = clock.end()
                text, submitted = await drafting.handle(name, args, given,
                                                        ends + PLAN_GRACE_SECONDS if ends is not None else None,
                                                        may_wait=may_wait)
                if submitted:
                    plan, focus = drafting.best()
                    return PlannerResult(plan=plan, turn_focus=focus, **fields())
                texts.append(text)
                results[call_id] = text
            if drafting.unread():
                if not idle:
                    unread_replies += 1
                    if unread_replies >= MAX_UNREAD_REPLIES:
                        return failure("invalid_plan", "unreadable")
            elif drafting.stalled():
                idle_replies += 1
                if idle_replies >= MAX_IDLE_REPLIES:
                    return failure("invalid_plan", "not_filled")
            if reply.wrote_text():
                texts += [_AGAIN_AS_JSON] if mode == "json" else []
                conversation = reply.answer(conversation, "\n".join(texts))
            else:
                conversation = reply.replay(conversation, results)
            if len(plan_calls) == len(reply.calls) or not reply.calls:
                stale.append((before, len(conversation)))
    finally:
        # Only known ids, never page prose, plan text or supplied unknown ids.
        log.info("planner_wiki_opened ids=%s", ",".join(wiki.opened))
        if calculation is not None:
            for check in calculation.checks:
                log.info("planner_calculation_check %s", json.dumps(check, sort_keys=True))
        for revision in drafting.revisions:
            log.info("planner_plan_revision %s", json.dumps(revision, sort_keys=True))
        for claim_run in claims.runs:
            log.info("planner_claims %s", json.dumps(claim_run, sort_keys=True))
        for row in second_requests:
            log.info("planner_second_request %s", json.dumps(row, sort_keys=True))


#: A source whose text was given; an omitted one is only named.
_GIVEN_SOURCE = re.compile(r'<source id="(\d+)"(?! status="omitted")')


def _shown_sources(xml: Any) -> "set[int]":
    return {int(number) for number in _GIVEN_SOURCE.findall(xml)} if isinstance(xml, str) else set()


#: ``(call id, tool name, arguments)``; a text instead of the arguments says why they cannot be read.
_PlanCall = Tuple[str, str, Union[Dict[str, Any], str]]


@dataclasses.dataclass
class _Reply:
    mode: Mode
    text: str
    #: Whether the plan may pass the turn on; its schema allows ``handoff: none`` only when not.
    may_hand_off: bool
    output_items: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    assistant: Optional[Dict[str, Any]] = None
    calls: List[Mapping[str, Any]] = dataclasses.field(default_factory=list)

    def wrote_text(self) -> bool:
        """Whether the plan, if any, is in the text: the model has no tools or did not use them."""
        return not self.calls

    def _read_text(self, course: Optional[CoursePoints]) -> Arguments:
        return read_arguments(self.text, {"type": "object", "required": ["outline"], "properties": {
            "outline": _plan_schema(OUTLINE_SCHEMA, course, self.may_hand_off),
            "fill": _plan_schema(FILL_SCHEMA, course, self.may_hand_off, required=False)}}, NAMES_WRITTEN)

    def problem(self, course: Optional[CoursePoints] = None) -> str:
        """Why no plan could be read in the text."""
        return self._read_text(course).problem or "Nothing could be read."

    def plan_calls(self, course: Optional[CoursePoints] = None) -> List[_PlanCall]:
        """The calls to the plan tools as ``(call id, name, arguments)``, in order.

        Arguments that cannot be read are replaced by what to tell the model about them.

        A plan written out as JSON instead counts as outlined, filled and submitted: ``outline`` and ``fill``
        hold what the two tools take, or everything stands in one object (:func:`_calls_of_text`).
        """
        if self.wrote_text():
            plan = self._read_text(course).value
            if plan is None or self.mode != "json" and not set(plan) & {"outline", "fill", "points", "handoff"}:
                return []
            return _calls_of_text(plan)
        schemas = {OUTLINE: _plan_schema(OUTLINE_SCHEMA, course, self.may_hand_off),
                   FILL: _plan_schema(FILL_SCHEMA, course, self.may_hand_off, required=False),
                   SUBMIT: _parameters(submit_tool_definition)}
        found = []
        for call in self.calls:
            function = call.get("function") or {}
            if function.get("name") in TOOL_NAMES:
                read = read_arguments(str(function.get("arguments") or ""), schemas[function["name"]],
                                      NAMES_WRITTEN)
                found.append((str(call.get("id") or call.get("call_id") or ""), str(function["name"]),
                              read.problem if read.value is None else read.value))
        return found

    def replay(self, conversation: List[Dict[str, Any]], results: Dict[str, str], *,
               default: str = "Unknown tool. Write and submit the plan.") -> List[Dict[str, Any]]:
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

    def answer(self, conversation: List[Dict[str, Any]], words: str) -> List[Dict[str, Any]]:
        """The conversation with this reply and one answer to all of it."""
        # Relays require a result for every replayed call id, including unknown tools.
        if self.calls:
            return self.replay(conversation, {}, default=words)
        follow = (list(self.output_items) if self.mode == "responses_tools" else
                  [{"role": "assistant", "content": self.text}] if self.text.strip() else [])
        return conversation + follow + [{"role": "user", "content": words}]


def _calls_of_text(plan: Mapping[str, Any]) -> List[_PlanCall]:
    """The calls a plan written out as one JSON object stands for.

    What belongs in the outline may stand beside it. A plan that has only ``fill`` fills the outline that is
    there already; :func:`~tm.services.teaching_plan.fill_plan` says what of a filling can be read.
    """
    outline, fill = plan.get("outline"), plan.get("fill")
    beside = {name: value for name, value in plan.items() if name not in ("outline", "fill")}
    calls: List[_PlanCall] = []
    if isinstance(outline, Mapping):
        given = {name: value for name, value in outline.items() if value is not None}
        calls.append(("", OUTLINE, {**beside, **given}))
    elif outline is not None:
        calls.append(("", OUTLINE, "outline must be one JSON object."))
    elif beside or fill is None:
        calls.append(("", OUTLINE, beside))
    if isinstance(fill, Mapping) and any(value not in (None, [], {}) for value in fill.values()):
        calls.append(("", FILL, {name: value for name, value in fill.items() if name != SUBMIT_FIELD}))
    elif fill and not isinstance(fill, Mapping):
        calls.append(("", FILL, {"items": fill}))
    return [*calls, ("", SUBMIT, {})]


@dataclasses.dataclass(frozen=True)
class _Model:
    id: str
    #: Base URL, key and the provider's name for the model.
    address: Tuple[str, ...]
    gen: Dict[str, Any]


@dataclasses.dataclass(eq=False)
class _Request:
    model: _Model
    sent: float
    task: "Optional[asyncio.Task[_Reply]]" = None
    first_output_seconds: Optional[float] = None
    usage: Optional[Dict[str, int]] = None

    def logged(self) -> Dict[str, Any]:
        return {"model": self.model.id, "first_output_seconds": self.first_output_seconds,
                "usage": self.usage or "unknown"}


class _Caller:
    def __init__(self, context: PlannerContext, planner: _Model, second: _Model, protocol: str, mode: Mode,
                 clock: _Clock, turner: PictureTurner, usage: Dict[str, int],
                 second_requests: List[Dict[str, Any]]) -> None:
        """``usage`` and ``second_requests`` are added to with each call."""
        self._gateway = context.gateway
        self._call_timeout = float(context.call_timeout)
        self._calculation_enabled = context.calculation_enabled
        self._search_enabled = context.search is not None
        self._earlier_turns_enabled = context.earlier_turns is not None
        self._learner_records_enabled = context.learner_records is not None
        self._course = context.course
        self._may_hand_off = context.may_hand_off
        self._turner = turner
        self._clock = clock
        self._budget = clock.budget
        self._planner, self._second, self._protocol, self.mode = planner, second, protocol, mode
        self._usage, self._second_requests = usage, second_requests

    def _remaining(self) -> float:
        end = self._clock.end()
        return float("inf") if end is None else end - time.monotonic()

    def short_of_time(self) -> bool:
        return self._budget is not None and self._remaining() < min(SUBMIT_ONLY_SECONDS,
                                                                    self._budget / 4)

    def can_retry(self) -> bool:
        """Whether a repeated call would still have time to answer after the pause."""
        return self._remaining() - TRANSIENT_RETRY_DELAY_SECONDS >= PLANNER_BUDGET_RESERVE_SECONDS

    async def __call__(self, system: str, conversation: List[Dict[str, Any]], *,
                       plan_only: bool = False, within: float = float("inf"),
                       last_try: bool = False, search_first: bool = False) -> _Reply:
        """Ask the model once, with a second request when the first brings nothing (:data:`SECOND_REQUEST_SECONDS`).

        Only a stream shows whether anything comes, so a model that answers in one piece is sent one request.
        However the call ends, no request is left running.

        Args:
            within: seconds after which no answer is wanted any more. Like the end of the budget, it leaves
                a plan that is being written by then its :data:`PLAN_GRACE_SECONDS`.
            last_try: a failure would not be followed by another call, so a slow answer is waited for longer.
            search_first: the reply has to be a search (:meth:`_send`).
        """
        left = min(within, self._remaining())
        if left <= 0:
            raise _CallError("timeout", "out_of_time")
        streamed = self.mode == "responses_tools"
        first, stall = ((LAST_FIRST_OUTPUT_SECONDS, LAST_STALL_SECONDS) if last_try
                        else (FIRST_OUTPUT_SECONDS, STALL_SECONDS))
        silence = min(self._call_timeout, first if streamed else UNSTREAMED_CALL_SECONDS)
        if self._budget is not None:
            # Two thirds of a short budget at most, so that one silent call leaves time to ask again.
            silence = min(silence, self._budget * 2 / 3)
        clock = asyncio.get_running_loop().time
        end, writing, planning = clock() + left, False, False
        arrived: List[Dict[str, Any]] = []

        requests: List[_Request] = []
        winner: Optional[_Request] = None

        def choose(request: _Request) -> None:
            nonlocal winner
            if request.first_output_seconds is None:
                request.first_output_seconds = round(clock() - request.sent, 3)
            if winner is None:
                winner = request
                for other in requests:
                    if other is not request:
                        other.task.cancel()

        async def ask(request: _Request) -> _Reply:
            def on_output(name: str) -> None:
                nonlocal writing, planning
                choose(request)
                if request is not winner or timer.expired():
                    return
                writing, planning = writing or bool(name), planning or name in TOOL_NAMES
                latest = end + PLAN_GRACE_SECONDS - CLAIM_SECONDS if planning else end
                timer.reschedule(min(clock() + (stall if writing else silence), latest))

            try:
                return await self._send(request.model, system, conversation,
                                        self._call_timeout if streamed else min(silence, left),
                                        plan_only, on_output, arrived.append, search_first=search_first)
            finally:
                # Each task has its own copy of the context the gateway keeps the usage in.
                request.usage = self._gateway.take_usage()

        def send(model: _Model) -> "asyncio.Task[_Reply]":
            request = _Request(model, clock())
            requests.append(request)
            request.task = asyncio.create_task(ask(request))
            return request.task

        async def answer() -> _Reply:
            """The reply of the request that wins; when none does, how the planner's own ended."""
            waiting = {send(self._planner)}
            if streamed:
                await asyncio.wait(waiting, timeout=SECOND_REQUEST_SECONDS)
                if winner is None and not requests[0].task.done():
                    waiting.add(send(self._second))
            while True:
                done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                ended = [request for request in requests if request.task in done]
                for request in ended:
                    if winner is None and not request.task.cancelled() and request.task.exception() is None:
                        choose(request)
                    if request is winner:
                        return request.task.result()
                if not waiting:
                    return requests[0].task.result()

        try:
            try:
                async with asyncio.timeout(min(silence, left)) as timer:
                    return await answer()
            finally:
                for request in requests:
                    request.task.cancel()
                await asyncio.gather(*(request.task for request in requests), return_exceptions=True)
                for request in requests:
                    _add_usage(self._usage, request.usage)
                if len(requests) > 1:
                    self._second_requests.append({
                        "won": requests.index(winner) + 1 if winner else None,
                        "requests": [request.logged() for request in requests]})
        except TimeoutError as exc:
            why = "out_of_time" if clock() >= end else "stalled" if writing else "no_output"
            if arrived:
                return self._streamed_reply(arrived[0], why)
            raise _CallError("timeout", why, retry=True) from exc

    def _tools(self, protocol: str, plan_only: bool) -> List[Dict[str, Any]]:
        tools = [outline_tool_definition(protocol, self._course, may_hand_off=self._may_hand_off),
                 fill_tool_definition(protocol, self._course, may_hand_off=self._may_hand_off),
                 submit_tool_definition(protocol)]
        if plan_only:
            return tools
        tools.append(wiki_tool_definition(protocol))
        if self._search_enabled:
            tools.append(search_tool_definition(protocol))
        if self._calculation_enabled:
            tools.append(calculation_tool_definition(protocol))
        if self._earlier_turns_enabled:
            tools.append(earlier_turn_tool_definition(protocol))
        if self._learner_records_enabled:
            tools.append(learner_record_tool_definition(protocol))
        if labels := self._turner.labels():
            tools.append(picture_tool_definition(protocol, labels))
        return tools

    def _streamed_reply(self, reply: Mapping[str, Any], why: str) -> _Reply:
        """The reply of a stream. One that did not come to its end holds the calls that did, and ``why`` is logged."""
        if reply.get("broke_off"):
            log.warning("planner_reply_broke_off reason=%s calls=%d", why, len(reply["tool_calls"]))
        items = list(reply.get("output") or [])
        if self._second.address != self._planner.address:
            # Another provider cannot read this one's reasoning, nor find an item by its id.
            items = [{key: value for key, value in item.items() if key != "id"} for item in items
                     if item.get("type") != "reasoning"]
        return _Reply(self.mode, _output_text(items), may_hand_off=self._may_hand_off,
                      calls=list(reply.get("tool_calls") or []), output_items=items)

    def _choice(self, model: _Model, protocol: str, plan_only: bool,
                search_first: bool) -> Tuple[List[Dict[str, Any]], Any]:
        """The tools and ``tool_choice`` of a request.

        A reply that has to be a search names it in ``tool_choice``; a model that refused that is offered the
        search alone instead (:data:`_NAMED_CHOICE_REFUSED`).
        """
        if not search_first:
            return self._tools(protocol, plan_only), "required"
        if _named_choice_refused(model):
            return [search_tool_definition(protocol)], "required"
        named = ({"type": "function", "name": SEARCH_TOOL_NAME} if protocol == "responses"
                 else {"type": "function", "function": {"name": SEARCH_TOOL_NAME}})
        return self._tools(protocol, plan_only), named

    async def _send(self, model: _Model, system: str, conversation: List[Dict[str, Any]],
                    timeout: float, plan_only: bool,
                    on_output: Callable[[str], None],
                    on_cancelled: Callable[[Dict[str, Any]], None], *, search_first: bool = False) -> _Reply:
        """One request; when it names the search and the provider refuses that, again with the search alone."""
        temperature = model.gen.get("temperature")
        sizes = (int(model.gen.get("max_tokens") or 16000), float(temperature if temperature is not None else 0.2),
                 timeout, model.gen)
        if self.mode == "responses_tools":
            while True:
                tools, choice = self._choice(model, "responses", plan_only, search_first)
                reply, error = await self._gateway.responses_tools(
                    *model.address, conversation, *sizes, instructions=system, tools=tools,
                    tool_choice=choice, parallel_tool_calls=True, on_output=on_output,
                    on_cancelled=on_cancelled, aliases=NAMES_TO_WRITE)
                if not (choice != "required" and _refuses_named_choice(error)):
                    break
                _refuse_named_choice(model)
            _raise_on(error)
            return self._streamed_reply(reply, "broke_off")
        messages = [{"role": "system", "content": system}, *conversation]
        if self.mode == "chat_tools":
            while True:
                tools, choice = self._choice(model, "chat", plan_only, search_first)
                message, error = await self._gateway.chat_tools(
                    *model.address, messages, *sizes, tools=tools, tool_choice=choice, parallel_tool_calls=True)
                if not (choice != "required" and _refuses_named_choice(error)):
                    break
                _refuse_named_choice(model)
            _raise_on(error)
            return _Reply(self.mode, _message_text(message.get("content")), may_hand_off=self._may_hand_off,
                          calls=list(message.get("tool_calls") or []), assistant=message)
        send = self._gateway.chat if self._protocol == "chat" else self._gateway.responses
        text, error = await send(*model.address, messages, *sizes)
        _raise_on(error)
        return _Reply("json", text, may_hand_off=self._may_hand_off)


_JSON_FORM = ('{"outline": {"student": [], "question": null, "points": [{"id", "gist", "from"}], ...}, '
              '"fill": {"items": [{"id", "notes": [{"note", "basis", "run"}]}]}}')
_NOT_JSON = "{problem} Return the plan as one JSON object and nothing else: " + _JSON_FORM.replace(
    "{", "{{").replace("}", "}}")
_AGAIN_AS_JSON = ("Return the whole plan again as one JSON object, with these problems corrected. What is said of "
                  f"{OUTLINE} and {FILL} is meant for its parts outline and fill: {_JSON_FORM}")
_NO_CALL = (f"No plan was received. Outline it with {OUTLINE}, fill it with {FILL} and hand it in, with {SUBMIT_FIELD} true "
            f"or {SUBMIT}; "
            "text outside a call is not read.")


def _named_choice_refused(model: _Model) -> bool:
    return (model.address[0], model.address[2]) in _NAMED_CHOICE_REFUSED


def _refuse_named_choice(model: _Model) -> None:
    _NAMED_CHOICE_REFUSED.add((model.address[0], model.address[2]))
    log.warning("planner_named_tool_choice_refused model=%s", model.id)


def _refuses_named_choice(error: Optional[str]) -> bool:
    """Whether a provider would not be told which tool to call; a choice it could not read is our mistake."""
    text = str(error or "").lower()
    return (text.startswith("http 400") and ("tool_choice" in text or "tool choice" in text)
            and "missing field" not in text and "failed to deserialize" not in text)


def _raise_on(error: Optional[str]) -> None:
    if error:
        raw = str(error)[:200]
        # Providers may echo the entire planner input, including private learner records.
        # Only local classifications leave this boundary; the body is used for retry decisions.
        status = re.match(r"^HTTP ([1-5][0-9]{2})(?=:|$)", raw)
        detail = f"HTTP {status[1]}" if status else "model_error"
        for category in (STREAM_INCOMPLETE, "tool_response_incomplete", "output_too_long",
                         "JSONDecodeError", "content_filtered"):
            if raw.startswith(category):
                detail = category
                break
        # A cut-off, failed or unparseable response has no plan in it; asking again usually brings
        # one. A filtered one (``content_filtered``) would only be filtered again.
        raise _CallError("call_failed", detail, retry=is_transient(raw) or raw.startswith(
            ("tool_response_incomplete", "output_too_long", "JSONDecodeError")),
            pictures_refused=refuses_pictures(raw))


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



#: What stands before each kind of history row; the points of an earlier turn carry their own tag.
_SPEAKERS = {"user": "Student: ", "assistant": "Tutor: ", POINTS_ROLE: ""}
#: The tags this message is built from. Written in the conversation they would pass for the program's; any other
#: ``<`` is the student's mathematics or code.
_OWN_TAG = re.compile(r"<(?=/?(?:sources|earlier_points|missing_turn|session_summary|attachments|student_information"
                      r"|about_me|reply_language|notation_context|course_points|turn_focus|learner_record)\b"
                      r"|source\s+id\b|/source\b)", re.I)


def _user_message(prompts: PromptRegistry, history: Sequence[Mapping[str, Any]], user_text: str,
                  context: PlannerContext, *, can_search: bool = True, can_read: bool = False) -> str:
    lines = []
    for message in history:
        label = _SPEAKERS.get(str(message.get("role") or ""))
        text = _message_text(message.get("content")).strip()
        if label is not None and text:
            lines.append(label + (text if message.get("role") == POINTS_ROLE else _OWN_TAG.sub("&lt;", text)))
    words = _OWN_TAG.sub("&lt;", str(user_text or "").strip())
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
        USER_ASSET, conversation="\n\n".join(lines), sources=sources + "\n\n",
        learner_record=(context.learner_records.prompt() + "\n\n"
                        if context.learner_records is not None else "")).rstrip("\n")


def _add_usage(total: Dict[str, int], usage: Optional[Mapping[str, Any]]) -> None:
    for name, value in (usage or {}).items():
        if isinstance(value, int) and not isinstance(value, bool):
            total[name] = total.get(name, 0) + value
