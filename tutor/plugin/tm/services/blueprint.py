"""``tm.blueprint.v2``: the pydantic models behind the published contract file.

No planner produces a blueprint any more. The models stay because ``service/tm_service/contracts.py`` loads
this file by path to export ``contracts/tm.blueprint.v2.json``; it therefore imports pydantic and the standard library
only. ``CheckField`` and ``PlannerReaderPolicy`` are also read by ``sp_messages.BlueprintXml``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from typing_extensions import Annotated

ID_PATTERN = r"^[a-z0-9_]{1,24}$"
MAX_STEPS = 40
MAX_NEW_NOTATION = 5
MAX_TABLE_ROWS = 30
MAX_TABLE_CELL_CHARS = 120
MAX_NOTATION_TEXT_CHARS = 200

StepKind = Literal[
    "motivation", "definition", "example", "example_pos", "example_neg", "application", "review",
    "misconception_fix", "check", "summary", "worked_example", "structure_recap", "other",
    "map", "proof_idea", "proof", "look_back", "compute", "conjecture", "prove",
    "problem", "assumptions", "solve", "verify", "revise", "overview", "detail", "data_def", "signature",
    "examples", "implementation", "complexity", "picture", "equation", "assess",
    "orient", "form", "relations", "structure", "neurovascular", "clinical_link", "normal", "perturbation",
    "chain", "pico", "appraise", "apply",
]
NoMotivationReason = Literal["notation", "review", "follow_up", "none"]
BlueprintMode = Literal["standard", "explore_first"]
ReaderLevel = Literal["novice", "proficient"]

Id = Annotated[StrictStr, Field(pattern=ID_PATTERN)]
#: Non-blank text (a pattern, so the JSON Schema carries the same rule as the model).
Text = Annotated[StrictStr, Field(pattern=r"\S")]


class ReaderPlan(BaseModel):
    """The four consequences of ``reader_level`` the writer must follow.

    The planner chooses the level from the learner digest; this object makes the corresponding
    teaching constraints explicit in the blueprint instead of asking the writer to infer them.
    """

    model_config = ConfigDict(extra="forbid")

    step_granularity: Literal["fine", "coarse"]
    formula_symbols: Literal["each", "key_only"]
    term_gloss: Literal["full_sentence", "parenthetical"]
    worked_example: Literal["reason_each_step", "fade_reasons"]


class PlannerReaderPolicy:
    """What each ``reader_level`` means for the writer."""

    LEVELS = ("novice", "proficient")
    DEFAULT = "novice"
    PLANS = {
        "novice": {
            "step_granularity": "fine",
            "formula_symbols": "each",
            "term_gloss": "full_sentence",
            "worked_example": "reason_each_step",
        },
        "proficient": {
            "step_granularity": "coarse",
            "formula_symbols": "key_only",
            "term_gloss": "parenthetical",
            "worked_example": "fade_reasons",
        },
    }

    @classmethod
    def normalize_level(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        return text if text in cls.LEVELS else cls.DEFAULT

    @classmethod
    def for_level(cls, level: Any) -> ReaderPlan:
        return ReaderPlan(**cls.PLANS[cls.normalize_level(level)])


class SubobjectRules:
    """Which step kinds carry which sub-object (contract 1.4).

    ``required``: the kinds that must carry it; ``allowed``: the kinds that may (``None`` = every kind). Any other
    kind must not carry it at all. ``closes`` is the only nullable one (``null`` = the lesson closes nothing).
    """

    #: key -> (kinds that must carry it, kinds that may carry it or None for all kinds)
    TABLE: Dict[str, Tuple[Tuple[str, ...], Optional[Tuple[str, ...]]]] = {
        "closes": (("summary",), ("summary",)),
        "verify": (("verify",), ("verify",)),
        "revise": (("revise",), ("revise",)),
        "assess": (("assess",), ("assess",)),
        "chain": (("chain",), ("chain",)),
        "disease_script": ((), ("structure",)),
        "pico": (("pico",), ("pico",)),
        "appraise": (("appraise",), ("appraise",)),
        "picture_refs": (("equation",), ("equation",)),
        # Design steps that evaluate against the metrics: the contract names no kind, so any kind may carry it.
        "evaluation_refs": ((), None),
    }
    NULLABLE = frozenset({"closes"})

    @classmethod
    def schema_rules(cls) -> List[Dict[str, Any]]:
        """The ``allOf`` if/then entries that express the table in JSON Schema (draft 2020-12)."""
        rules: List[Dict[str, Any]] = []
        for key, (required, allowed) in cls.TABLE.items():
            if required:
                then: Dict[str, Any] = {"required": [key]}
                if key not in cls.NULLABLE:
                    then["properties"] = {key: {"not": {"type": "null"}}}
                rules.append({"if": {"properties": {"kind": {"enum": list(required)}}, "required": ["kind"]},
                              "then": then})
            if allowed is not None:
                rules.append({"if": {"properties": {"kind": {"not": {"enum": list(allowed)}}},
                                     "required": ["kind"]},
                              "then": {"properties": {key: False}}})
        return rules


class VerifySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["common_sense", "data", "dimension", "limit_case", "sensitivity"]


class ReviseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: Id


class AssessSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: ``special_case``: evaluate the result at a case whose answer is known; the 4th check value
    #: beside ``unit`` / ``magnitude`` / ``limit``.
    checks: List[Literal["unit", "magnitude", "limit", "special_case"]] = Field(min_length=1)


class ChainLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cause: Text
    effect: Text


class DiseaseScript(BaseModel):
    model_config = ConfigDict(extra="forbid")

    predisposition: Text
    mechanism: Text
    presentation: Text
    diagnosis_clues: Text
    prevention: Optional[Text] = None


class PicoSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    p: Text
    i: Text
    c: Text
    o: Text


class AppraiseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    validity: Text
    importance: Text
    applicability: Text


class Assumption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Id
    text: Text


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Id
    text: Text


class TableSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Optional title the planner chose; the writer renders it from the step's ``<table>``.
    title: Optional[Text] = None
    #: At most 8: the writer keeps only 8 headers.
    columns: List[Text] = Field(min_length=1, max_length=8)
    #: The planner's table body, one list per row with one cell per column. Absent for a table the
    #: writer fills from its columns alone.
    rows: Optional[List[List[Annotated[StrictStr, Field(max_length=MAX_TABLE_CELL_CHARS)]]]] = Field(default=None, min_length=1, max_length=MAX_TABLE_ROWS)


class CheckSpec(BaseModel):
    """The gradable question that ends a production turn: ``{type, goal}``; ``null`` means none."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["recall", "apply", "transfer"]
    goal: StrictStr


class FigureSpec(BaseModel):
    """A textbook figure the step depends on (``steps[].figure``)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["spatial", "process", "curve", "structure"]
    shows: Text


class CheckField:
    """Reads ``Blueprint.check``: a :class:`CheckSpec` / ``{type, goal}`` dict, or ``None`` (no question)."""

    @staticmethod
    def is_object(check: Any) -> bool:
        return isinstance(check, (CheckSpec, dict))

    @staticmethod
    def object_goal(check: Any) -> str:
        """The ``goal`` of an object-shaped check (empty when absent or not a string)."""
        goal = check.goal if isinstance(check, CheckSpec) else (check or {}).get("goal")
        return goal if isinstance(goal, str) else ""

    @staticmethod
    def object_type(check: Any) -> str:
        kind = check.type if isinstance(check, CheckSpec) else (check or {}).get("type")
        return kind if isinstance(kind, str) else ""


class HeadingLeaf(BaseModel):
    """A level-2 heading intent: a parallel part of one sub-question."""

    model_config = ConfigDict(extra="forbid")

    title: Text
    steps: List[Id] = Field(min_length=1)


class HeadingNode(BaseModel):
    """A level-1 heading intent plus optional level-2 parts.

    ``heading_tree`` itself must hold at least two nodes: headings are all-or-none, and a single
    sub-question gets no heading.
    """

    model_config = ConfigDict(extra="forbid")

    title: Text
    steps: List[Id] = Field(min_length=1)
    children: Optional[List[HeadingLeaf]] = Field(default=None, min_length=2, max_length=8)


class NewNotationItem(BaseModel):
    """One symbol or term the planner says this turn introduces for the first time.

    The shape is the event payload minus ``norm_key`` (the tutor computes that). It is optional
    on the blueprint; validation only runs for items that are present.
    """

    model_config = ConfigDict(extra="forbid")

    notation_kind: Literal["symbol", "term"]
    symbol: Optional[Annotated[StrictStr, Field(max_length=MAX_NOTATION_TEXT_CHARS)]] = None
    meaning: Optional[Annotated[StrictStr, Field(max_length=MAX_NOTATION_TEXT_CHARS)]] = None
    term_zh: Optional[Annotated[StrictStr, Field(max_length=MAX_NOTATION_TEXT_CHARS)]] = None
    term_en: Optional[Annotated[StrictStr, Field(max_length=MAX_NOTATION_TEXT_CHARS)]] = None

    @model_validator(mode="after")
    def _required_names_are_present(self) -> "NewNotationItem":
        if self.notation_kind == "symbol":
            if not str(self.symbol or "").strip():
                raise PydanticCustomError("notation_symbol_missing", "symbol is required for symbol items")
        elif not (str(self.term_zh or "").strip() or str(self.term_en or "").strip()):
            raise PydanticCustomError("notation_term_missing", "term_zh or term_en is required for term items")
        return self


class BlueprintStep(BaseModel):
    """One teaching point: ``{id, kind, text, refs, move}`` plus the sub-object its ``kind`` calls for.

    ``move`` and ``move_subtype`` are optional in the wire schema so that a planner reply written before the
    teaching-move tags existed still validates. The planner prompt requires both where they apply, and
    ``move_engine.normalize_step_moves`` fills a missing or unknown tag with ``explain_concept`` or, for a
    production turn, puts that move on the final step only. A malformed subtype is dropped, never invented.
    """

    model_config = ConfigDict(extra="forbid", json_schema_extra={"allOf": SubobjectRules.schema_rules()})

    id: Id
    kind: StepKind
    text: Text
    #: SOURCE_BUNDLE numbers; ``[]`` when the step cites nothing.
    refs: List[StrictInt]
    #: Teaching move this step performs (``d44.v1`` / ``d44.v2``). Optional in the schema; normalised before the
    #: writer sees it.
    move: Optional[Annotated[StrictStr, Field(max_length=64)]] = None
    #: Move subtype, legal only for ``explain_concept`` and ``explain_method``.
    move_subtype: Optional[Annotated[StrictStr, Field(max_length=64)]] = None
    closes: Optional[StrictStr] = None
    verify: Optional[VerifySpec] = None
    revise: Optional[ReviseSpec] = None
    assess: Optional[AssessSpec] = None
    chain: Optional[List[ChainLink]] = Field(default=None, min_length=3, max_length=12)
    disease_script: Optional[DiseaseScript] = None
    pico: Optional[PicoSpec] = None
    appraise: Optional[AppraiseSpec] = None
    picture_refs: Optional[List[StrictStr]] = Field(default=None, min_length=1)
    evaluation_refs: Optional[List[StrictStr]] = None
    #: LaTeX relations this step teaches; the writer renders each as a standalone display line.
    key_formulas: Optional[List[Text]] = Field(default=None, max_length=8)
    #: Teach/qa dual mode: whether the step teaches a knowledge point or answers a question.
    relation: Optional[Literal["teach", "qa"]] = None
    #: Kinds of answer a qa step gives; selects the writer's type notes.
    qa_types: Optional[List[Literal["causal", "purpose_procedure", "concept", "judge_check",
                                    "quantity_estimate"]]] = Field(default=None, min_length=1, max_length=3)
    #: How the writer lays the step out; absent means prose.
    form: Optional[Literal["list", "steps", "table"]] = None
    #: A textbook figure this step needs (replaces the separate figure-trigger guess).
    figure: Optional[FigureSpec] = None

    @field_validator("move", "move_subtype", mode="before")
    @classmethod
    def _coerce_move_tag(cls, value: Any) -> Any:
        """A structurally broken tag (non-string, or absurdly long) becomes "no tag" so the move engine's
        fallback replaces it, instead of failing the whole blueprint before normalisation can run."""
        if isinstance(value, str) and len(value) <= 64:
            return value
        return None

    @model_validator(mode="after")
    def _subobject_matches_kind(self) -> "BlueprintStep":
        for key, (required, allowed) in SubobjectRules.TABLE.items():
            present = key in self.model_fields_set and (key in SubobjectRules.NULLABLE
                                                        or getattr(self, key) is not None)
            if self.kind in required and not present:
                raise PydanticCustomError("subobject_missing", "{key} is required for this kind", {"key": key})
            if present and allowed is not None and self.kind not in allowed:
                raise PydanticCustomError("subobject_not_allowed", "{key} is not allowed for this kind",
                                          {"key": key})
        return self


class Blueprint(BaseModel):
    """``tm.blueprint.v2``: every field is required except those with a default."""

    model_config = ConfigDict(extra="forbid")

    motivation: StrictStr
    no_motivation_reason: NoMotivationReason
    mode: BlueprintMode
    must_say: StrictStr
    can_say: StrictStr
    forbidden: StrictStr
    #: ``{type, goal}`` or ``null`` (no question this turn); a string is rejected.
    check: Optional[CheckSpec]
    assumptions: List[Assumption]
    metrics: List[Metric]
    table: Optional[TableSpec]
    steps: List[BlueprintStep] = Field(min_length=1, max_length=MAX_STEPS)
    #: ``novice`` is the schema default and also the level when nothing is known of the reader.
    reader_level: ReaderLevel = "novice"
    #: Filled from ``reader_level``; the planner does not have to author it.
    reader_plan: Optional[ReaderPlan] = None
    #: Terms the planner wants glossed at first use this turn.
    gloss_terms: List[Text] = Field(default_factory=list, max_length=20)
    #: Heading intents (null = no headings). Two nodes minimum, two levels maximum.
    heading_tree: Optional[List[HeadingNode]] = Field(default=None, min_length=2, max_length=8)
    #: Symbols and terms introduced for the first time in this course (optional).
    new_notation: List[NewNotationItem] = Field(default_factory=list, max_length=MAX_NEW_NOTATION)

    @model_validator(mode="after")
    def _fill_reader_plan(self) -> "Blueprint":
        if self.reader_plan is None:
            self.reader_plan = PlannerReaderPolicy.for_level(self.reader_level)
        return self


__all__ = ["Blueprint", "BlueprintStep", "CheckField", "NewNotationItem", "PlannerReaderPolicy", "ReaderPlan",
           "SubobjectRules"]
