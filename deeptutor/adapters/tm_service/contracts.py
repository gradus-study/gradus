"""Versioned wire contracts the backend provides, and the turn-request model it sends.

The pydantic models here (and ``RetrievalSearchV6Request`` /
``FigureRetrievalRequest`` in ``retrieval_service``) are the source of the JSON Schema files under
``contracts/``. ``tests/contracts`` fails when a file drifts from its model. The turn request is
owned by the tutor service; ``TmTurnRequest`` is only the sender's typed view of it and is checked against
``contracts/tm.turn_request.v10.json``.

A search must name its version; a figures request without one means the current version. Another
string is ``400 unsupported_schema_version``; malformed versions are ``400 bad_request``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator
from pydantic.json_schema import GenerateJsonSchema, models_json_schema

SEARCH_SCHEMA_VERSION = "dt.retrieval_search.v6"
FIGURES_SCHEMA_VERSION = "dt.retrieval_figures.v4"
TURN_REQUEST_SCHEMA_VERSION = "tm.turn_request.v10"
SESSION_SOURCE_SCHEMA_VERSION = "dt.session_source.v1"
JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
ERROR_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
#: ``UnsupportedSchemaVersion.message`` echoes at most this many code points of the caller's ``schema_version``.
ECHOED_SUPPLIED_MAX_CHARS = 64


# ---- wire contract versions -------------------------------------------------------------------


class UnsupportedSchemaVersion(ValueError):
    """The body names a contract version this endpoint does not serve (a *string* version, not a type error).

    The endpoint maps it to the error envelope as ``400 {"error": {"code": "unsupported_schema_version", ...}}``.
    ``bad_request`` is deliberately not reused: a consumer's scope/field fallback retries on ``bad_request``, and
    a version mismatch cannot be fixed by retrying a narrower request.

    ``message`` echoes at most :data:`ECHOED_SUPPLIED_MAX_CHARS` code points of the supplied value: the request
    body is caller-controlled, and the message travels back in the response and into the logs.
    """

    status = 400
    code = "unsupported_schema_version"

    def __init__(self, expected: str, supplied: object) -> None:
        self.expected = expected
        self.supplied = supplied
        echoed = supplied[:ECHOED_SUPPLIED_MAX_CHARS] if isinstance(supplied, str) else supplied
        self.message = (
            f"schema_version {echoed!r} is not supported; this endpoint serves {expected}"
        )
        super().__init__(self.message)


class WireContractVersion:
    """One versioned contract: accept a request body's version, stamp a response payload with it.

    ``accept`` passes a missing value (the transition rule: missing reads as v1) and a non-string value (that is a
    malformed field, which the request model's ``Literal`` reports as ``400 bad_request``). Only another *string*
    raises :class:`UnsupportedSchemaVersion`.
    """

    def __init__(self, version: str) -> None:
        self.version = version

    def accept(self, body: object) -> None:
        """Raise :class:`UnsupportedSchemaVersion` when a string ``schema_version`` names another contract."""
        if not isinstance(body, Mapping):
            return
        supplied = body.get("schema_version")
        if supplied is None or not isinstance(supplied, str):
            return
        if supplied != self.version:
            raise UnsupportedSchemaVersion(self.version, supplied)

    def stamped(self, payload: dict[str, Any]) -> dict[str, Any]:
        """``{**payload, "schema_version": version}``: the response states this contract's own version.

        A ``schema_version`` left in ``payload`` cannot override it, so a response can never claim a version the
        endpoint does not serve.
        """
        return {**payload, "schema_version": self.version}


# ---- turn request as the backend sends it (owned by the tutor) ------------------------------------------


class TmTurnUser(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    role: str = "user"


#: Length caps count code points; the pattern rejects padding, exactly as the tutor's ``StyleCard`` does.
STYLE_DESCRIPTION_MAX = 400
STYLE_EXAMPLE_MAX = 800
_UNPADDED = r"^(?:\S(?:[\s\S]*\S)?)?$"


class TmStyleCard(BaseModel):
    """``style_card`` of ``tm.turn_request.v10``: two required strings, empty while no role card exists."""

    model_config = ConfigDict(extra="forbid")

    description: Annotated[StrictStr, Field(max_length=STYLE_DESCRIPTION_MAX, pattern=_UNPADDED)]
    example: Annotated[StrictStr, Field(max_length=STYLE_EXAMPLE_MAX, pattern=_UNPADDED)]


#: The app drops the oldest attachments beyond this.
MAX_TURN_ATTACHMENTS = 20


class TmChatAttachment(BaseModel):
    """One ``attachments[]`` row: a reference only, read back through ``dt.source_text.v3``."""

    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1)
    kind: Literal["image", "file"]
    filename: str
    mime_type: str
    turns_ago: StrictInt = Field(ge=0)


#: The app drops the oldest entries beyond this.
MAX_EARLIER_TURNS = 200
#: The student's words quoted for a turn that is not in ``messages``.
MAX_EARLIER_STUDENT_CHARS = 4000


class TmEarlierTurn(BaseModel):
    """One ``earlier_turns[]`` row: the points (要点) stored with an earlier answer of this branch."""

    model_config = ConfigDict(extra="forbid")

    turns_ago: StrictInt = Field(ge=1)
    archive_id: StrictStr = Field(pattern=r"^hs-tutor-")
    reply_index: Annotated[StrictInt, Field(ge=0)] | None
    student: StrictStr = Field(max_length=MAX_EARLIER_STUDENT_CHARS)
    points: dict[str, Any]


class TmTurnMetadata(BaseModel):
    """The request's declared metadata keys; values are checked by the receiver."""

    model_config = ConfigDict(extra="forbid")

    tm_params: Any = None
    deeptutor: Any = None


class TmTurnRequest(BaseModel):
    """The body of ``POST /v1/turns`` as DeepTutor builds it; must satisfy ``tm.turn_request.v10``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["tm.turn_request.v10"] = TURN_REQUEST_SCHEMA_VERSION
    handoff_allowed: StrictBool
    session_id: str = Field(min_length=1)
    turn_id: str = Field(min_length=1)
    user: TmTurnUser
    messages: list[dict[str, Any]] = Field(min_length=1)
    style_card: TmStyleCard
    attachments: list[TmChatAttachment] = Field(max_length=MAX_TURN_ATTACHMENTS)
    earlier_turns: list[TmEarlierTurn] = Field(max_length=MAX_EARLIER_TURNS)
    metadata: TmTurnMetadata = Field(default_factory=TmTurnMetadata)
    knowledge_bases: list[str] = Field(default_factory=list)
    retrieval_grant: str | None = None
    workspace: str = ""

    @model_validator(mode="after")
    def _attachments_are_unique_and_newest_first(self) -> TmTurnRequest:
        """The receiver refuses these too, although the JSON Schema cannot state them."""
        ids = [item.attachment_id for item in self.attachments]
        ages = [item.turns_ago for item in self.attachments]
        if len(set(ids)) != len(ids) or ages != sorted(ages):
            raise ValueError("attachments must be unique and newest first")
        return self

    @model_validator(mode="after")
    def _earlier_turns_name_replies(self) -> TmTurnRequest:
        """The receiver refuses these too, although the JSON Schema cannot state them."""
        ages = [item.turns_ago for item in self.earlier_turns]
        if ages != sorted(set(ages), reverse=True):
            raise ValueError("earlier turns must be unique and oldest first")
        for item in self.earlier_turns:
            if item.reply_index is None:
                continue
            if (
                item.student
                or item.reply_index >= len(self.messages)
                or self.messages[item.reply_index].get("role") != "assistant"
            ):
                raise ValueError(
                    "an earlier turn in messages must name its reply and quote nothing"
                )
        return self

    def to_wire(self) -> dict[str, Any]:
        """The JSON-ready dict; ``retrieval_grant`` and ``workspace`` appear only when they were set."""
        wire = self.model_dump(mode="python", exclude_unset=True)
        return {"schema_version": self.schema_version, **wire}


# ---- retrieval responses and the error envelope ---------------------------------------------------------


class _Open(BaseModel):
    """Responses may grow optional fields without a version bump."""

    model_config = ConfigDict(extra="allow")


#: What a material is to the student, whatever the evidence context stores it in.
SourceIdentity = Literal[
    "from_student", "course_material", "own_material", "public_reference", "web"
]


class RetrievalSourceItem(_Open):
    """One ``sources[]`` row. The tutor (``BridgeSource.from_row``) drops a row without a non-empty
    ``chunk_id`` and ``text``, so both are required here; the other keys are the ones it reads, all optional.
    Unknown keys are allowed (a compatible addition keeps the version). ``document_id`` and ``chunk_id``
    are opaque identifiers: they lead a citation back to its page and say nothing about the material.
    ``file_name`` is display-only and must never be used as an identifier.

    ``page_index`` is the 0-based physical page index of the document (the OCR run's ``page_index``), the basis of
    ``scope.page_index_start``/``page_index_end``; ``page`` is the 1-based page
    number shown to readers.
    """

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={"not": {"required": ["document_key"]}},
    )

    chunk_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    source_identity: SourceIdentity = Field(
        description=(
            "What the material is to the student: from_student, sent in this conversation; "
            "course_material, used in the student's course; own_material, another file the student "
            "owns; public_reference, a shared book that is not the "
            "student's textbook; web, a web page."
        )
    )
    material_role: Literal["question", "answer", "question_with_answer", "none"]
    document_id: str | None = None
    library_ref: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Opaque name of the library that holds document_id; a citation needs both to open the "
            "page. It is unique for the student, unlike a library's title. It is no permission: "
            "never send it in kb_names. Absent for a web page "
            "and for what the student sent in this conversation."
        ),
    )
    is_short: bool | None = Field(
        default=None,
        strict=True,
        description="Whole material has at most 20 physical pages, as in dt.source_text.v3; null if unknown or web.",
    )
    page_count: int | None = Field(
        default=None,
        ge=1,
        strict=True,
        description="Whole material's recorded physical page count, not the hit range; null if unknown or web.",
    )
    source: str | None = None
    page: int | str | None = None
    page_index: int | str | None = None
    section: str | None = None
    locator_kind: str | None = None
    title: str | None = None
    book: str | None = None
    book_name: str | None = None
    chunk_type: str | None = None
    chunk_types: list[str] | None = None
    url: str | None = None
    book_title: str | None = None
    bib: dict[str, Any] | None = None
    block_ids: list[str] | None = None
    window_of: list[str] | None = None
    score: float | None = None
    # Deprecated: no longer emitted; the discipline scope is a preference, not a verdict per source.
    # The field stays so a consumer that still reads it keeps working (absent reads as no verdict).
    discipline_match: bool | None = None
    # Optional: no book suited the learner's course, so this best-available source is
    # kept and marked; ``source_discipline`` is the book's main discipline and free-text fine label.
    discipline_fallback: bool | None = None
    source_discipline: dict[str, str] | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_document_key(cls, value: Any) -> Any:
        if isinstance(value, dict) and "document_key" in value:
            raise ValueError("document_key is not part of dt.retrieval_search.v6")
        return value


class FigureDiscipline(_Open):
    labels: list[str]
    route: str
    # Set (e.g. ``discipline_other``) when no figures were selected because of the request's discipline.
    reason: str | None = None


class FigureItem(_Open):
    """One ``figures[]`` row; ``asset_id`` is the key the tutor needs, the rest is what it reads."""

    asset_id: str
    library_ref: str = Field(
        min_length=1,
        description=(
            "Opaque name of the library that holds the figure, for the address of its image. It is "
            "no permission: never send it in kb_names."
        ),
    )
    source_identity: Literal["course_material", "chat_attachment", "public_library"]
    material_role: Literal["question", "answer", "question_with_answer", "none"]
    document_key: str | None = None
    page: int | str | None = None
    label: str | None = None
    caption: str | None = None
    probability: float | None = None
    origin: str | None = None
    forced: bool | None = None
    borrowed: bool | None = None
    cite_label: bool | None = None
    book_title: str | None = None
    image_sha256: str | None = None
    for_chunk_ids: list[str] | None = None
    page_context: str | None = None
    visual_kind: str | None = None
    explicit_occurrence: bool | None = None
    image: dict[str, Any] | None = None
    bib: dict[str, Any] | None = None


class RetrievalFiguresResponse(_Open):
    schema_version: Literal["dt.retrieval_figures.v4"]
    status: str
    figures: list[FigureItem]
    discipline: FigureDiscipline
    viz_suggested: bool
    unresolved_refs: list[str]
    image_fallbacks: int | None = None


class ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=ERROR_CODE_PATTERN)
    message: str


class ErrorEnvelope(BaseModel):
    """``{"error": {"code", "message"}}`` for every non-2xx answer of the internal retrieval endpoints."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorBody


class SessionSourceRequest(BaseModel):
    """One archive in the authenticated turn's session; no caller-selected session or workspace."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["dt.session_source.v1"]
    grant: StrictStr
    user_id: StrictStr
    turn_id: StrictStr
    archive_id: str = Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")
    offset: StrictInt = Field(default=0, ge=0)


class SessionSourceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["dt.session_source.v1"]
    archive_id: str = Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")
    content: str
    offset: StrictInt = Field(ge=0)
    next_offset: Annotated[StrictInt, Field(ge=0)] | None
    total_chars: StrictInt = Field(ge=0)


# ---- course and mastery snapshot (sent in the turn request's metadata.deeptutor) -------------------------


class CourseBlock(_Open):
    """``deeptutor.course.v1`` (``CourseWireBlock``): at most 4096 bytes serialized."""

    schema_: Literal["deeptutor.course.v1"] = Field(alias="schema")
    status: Literal["bound", "pending", "declined", "none"]
    course_id: str
    canonical_name: str
    discipline: str
    discipline_sub: str
    aliases: list[str] = Field(max_length=8)
    path_id: str
    path_status: str
    kind: str
    books: list[str] = Field(max_length=16)
    binding_id: str
    binding_source: str
    confirmed: bool

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class MasteryOpenQuestion(_Open):
    """The pending card, by id and type only (no text, answer or explanation).

    ``exercise_id`` is the question-bank item id or null for a card that is not a bank item;
    ``practice_only`` cards are answered and fed back but never scored.
    """

    question_id: str
    knowledge_point_id: str
    question_type: str
    exercise_id: str | None = None
    practice_only: bool = False


class NotationItem(_Open):
    """One ``notation[]`` row of the snapshot: a symbol or a term of this course.

    Exactly eight fields, the same shape the tutor reads. ``introduced_in_session`` says whether the row was
    first introduced in the current session of the turn; ``last_used_at`` is the ingest time of the last event
    that used the item (null when unknown).
    """

    kind: Literal["symbol", "term"]
    norm_key: str
    symbol: str = ""
    meaning: str = ""
    term_zh: str = ""
    term_en: str = ""
    introduced_in_session: bool = False
    last_used_at: float | None = None


# ---- schema export --------------------------------------------------------------------------------------


class _CompactGenerateJsonSchema(GenerateJsonSchema):
    """Remove generated titles without removing a property whose name is ``title``."""

    @staticmethod
    def _strip_generated_titles(value: Any) -> Any:
        if isinstance(value, dict):
            cleaned: dict[str, Any] = {}
            for key, child in value.items():
                if key == "title":
                    continue
                if key == "default" and child is None:
                    continue
                if key == "properties" and isinstance(child, dict):
                    cleaned[key] = {
                        property_name: _CompactGenerateJsonSchema._strip_generated_titles(
                            property_schema
                        )
                        for property_name, property_schema in child.items()
                    }
                else:
                    cleaned[key] = _CompactGenerateJsonSchema._strip_generated_titles(child)
            return cleaned
        if isinstance(value, list):
            return [_CompactGenerateJsonSchema._strip_generated_titles(item) for item in value]
        return value

    def generate_definitions(self, inputs: Any) -> tuple[dict[Any, Any], dict[Any, Any]]:
        json_schemas, definitions = super().generate_definitions(inputs)
        return (
            self._strip_generated_titles(json_schemas),
            self._strip_generated_titles(definitions),
        )

    def generate(self, schema: Any, mode: str = "validation") -> dict[str, Any]:
        return self._strip_generated_titles(super().generate(schema, mode))


def _schema_document(
    name: str,
    title: str,
    models: dict[str, type[BaseModel]],
    *,
    compact: bool = False,
) -> dict[str, Any]:
    """``$defs`` document for ``models`` (``{definition name: model}``), keyed by the model class names."""
    _, defs = models_json_schema(
        [(model, "validation") for model in models.values()],
        ref_template="#/$defs/{model}",
        schema_generator=_CompactGenerateJsonSchema if compact else GenerateJsonSchema,
    )
    document: dict[str, Any] = {
        "$schema": JSON_SCHEMA_DIALECT,
        "$id": f"urn:gradus:contract:{name}",
        "x-roles": {role: model.__name__ for role, model in models.items()},
    }
    if not compact:
        document["title"] = title
    document.update(defs)
    return document


def build_schema_documents() -> dict[str, dict[str, Any]]:
    """``{file name: schema document}`` for every contract the backend provides."""
    from .about_me_v1_contract import ABOUT_ME_V1, AboutMeRequest, AboutMeResponse
    from .book_bibliography_contract import (
        BOOK_BIBLIOGRAPHY_SCHEMA_VERSION,
        BookBibliography,
    )
    from .learner_record_contract import LEARNER_RECORD_V1, LearnerRecordV1
    from .learner_record_detail_contract import (
        LEARNER_RECORD_DETAIL_V1,
        LearnerRecordDetailRequest,
        LearnerRecordDetailResponse,
    )
    from .learning_draft_contract import MASTERY_SNAPSHOT_V4, MasterySnapshotV4
    from .retrieval_search_v6_contract import (
        SEARCH_V6_SCHEMA_VERSION,
        RetrievalSearchV6Request,
        RetrievalSearchV6Response,
    )
    from .retrieval_service import FigureRetrievalRequest
    from .retrieval_v3_contract import (
        RETRIEVAL_V2_SCHEMA_VERSION,
        RetrievalV3Request,
        RetrievalV3Response,
    )
    from .source_text_v3_contract import (
        SOURCE_TEXT_SCHEMA_VERSION,
        SourceTextRequest,
        SourceTextResponse,
    )

    return {
        "dt.about_me.v1.json": _schema_document(
            ABOUT_ME_V1,
            "About-me text, read-only query",
            {"request": AboutMeRequest, "response": AboutMeResponse},
        ),
        "dt.source_text.v3.json": _schema_document(
            SOURCE_TEXT_SCHEMA_VERSION,
            "Source text",
            {"request": SourceTextRequest, "response": SourceTextResponse},
        ),
        "deeptutor.course.v1.json": _schema_document(
            "deeptutor.course.v1", "Course identity block", {"block": CourseBlock}
        ),
        "deeptutor.mastery_snapshot.v4.json": _schema_document(
            MASTERY_SNAPSHOT_V4,
            "Slim mastery snapshot",
            {"snapshot": MasterySnapshotV4},
        ),
        "deeptutor.learner_record.v1.json": _schema_document(
            LEARNER_RECORD_V1,
            "Per-turn learner record summary",
            {"record": LearnerRecordV1},
        ),
        "dt.learner_record_detail.v1.json": _schema_document(
            LEARNER_RECORD_DETAIL_V1,
            "On-demand learner record detail",
            {"request": LearnerRecordDetailRequest, "response": LearnerRecordDetailResponse},
        ),
        "dt.retrieval_search.v6.json": _schema_document(
            SEARCH_V6_SCHEMA_VERSION,
            "Retrieval search outcomes",
            {"request": RetrievalSearchV6Request, "response": RetrievalSearchV6Response},
        ),
        "dt.retrieval_figures.v4.json": _schema_document(
            FIGURES_SCHEMA_VERSION,
            "Retrieval figures",
            {"request": FigureRetrievalRequest, "response": RetrievalFiguresResponse},
        ),
        "dt.book_bibliography.v1.json": _schema_document(
            BOOK_BIBLIOGRAPHY_SCHEMA_VERSION,
            "Static book bibliography",
            {"bibliography": BookBibliography},
            compact=True,
        ),
        "dt.retrieval.v3.json": _schema_document(
            RETRIEVAL_V2_SCHEMA_VERSION,
            "DRAFT unified retrieval (not served)",
            {"request": RetrievalV3Request, "response": RetrievalV3Response},
            compact=True,
        ),
        "dt.error.v1.json": _schema_document(
            "dt.error.v1", "Error envelope", {"envelope": ErrorEnvelope}
        ),
        "dt.session_source.v1.json": _schema_document(
            SESSION_SOURCE_SCHEMA_VERSION,
            "Read-only session archive source",
            {"request": SessionSourceRequest, "response": SessionSourceResponse},
        ),
    }


def canonical_schema(value: Any) -> Any:
    """Canonical form for drift checks: ``title`` strings (a pydantic generator cosmetic) are removed.

    JSON objects compare equal regardless of key order, so comparing the canonical values is enough.
    """
    if isinstance(value, dict):
        return {
            k: canonical_schema(v)
            for k, v in value.items()
            if not (k == "title" and isinstance(v, str))
        }
    if isinstance(value, list):
        return [canonical_schema(v) for v in value]
    return value


def render_schema(document: dict[str, Any]) -> str:
    """Render schemas; compact draft contracts keep each property schema on one line."""
    if document.get("$id") in {
        "urn:gradus:contract:dt.retrieval.v3",
        "urn:gradus:contract:dt.book_bibliography.v1",
    }:

        def emit(value: Any, depth: int = 0) -> list[str]:
            indent = "  " * depth
            if isinstance(value, dict):
                if not value:
                    return [indent + "{}"]
                lines = [indent + "{"]
                entries = sorted(value.items())
                for index, (key, child) in enumerate(entries):
                    comma = "," if index + 1 < len(entries) else ""
                    key_text = json.dumps(key, ensure_ascii=False)
                    field_indent = "  " * (depth + 1)
                    if key == "properties" and isinstance(child, dict):
                        lines.append(f"{field_indent}{key_text}: {{")
                        properties = sorted(child.items())
                        for property_index, (property_name, schema) in enumerate(properties):
                            property_comma = "," if property_index + 1 < len(properties) else ""
                            property_text = json.dumps(property_name, ensure_ascii=False)
                            schema_text = json.dumps(
                                schema,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ": "),
                            )
                            lines.append(
                                f"{'  ' * (depth + 2)}{property_text}: {schema_text}{property_comma}"
                            )
                        lines.append(f"{field_indent}}}{comma}")
                        continue
                    child_lines = emit(child, depth + 1)
                    lines.append(f"{field_indent}{key_text}: {child_lines[0].lstrip()}")
                    if len(child_lines) == 1:
                        lines[-1] += comma
                    else:
                        lines.extend(child_lines[1:-1])
                        lines.append(child_lines[-1] + comma)
                lines.append(indent + "}")
                return lines
            if isinstance(value, list):
                if not value:
                    return [indent + "[]"]
                lines = [indent + "["]
                for index, item in enumerate(value):
                    item_lines = emit(item, depth + 1)
                    comma = "," if index + 1 < len(value) else ""
                    lines.extend(item_lines[:-1])
                    lines.append(item_lines[-1] + comma)
                lines.append(indent + "]")
                return lines
            return [indent + json.dumps(value, ensure_ascii=False)]

        return "\n".join(emit(document)) + "\n"
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


__all__ = [
    "CourseBlock",
    "ECHOED_SUPPLIED_MAX_CHARS",
    "ErrorEnvelope",
    "FIGURES_SCHEMA_VERSION",
    "NotationItem",
    "RetrievalFiguresResponse",
    "SEARCH_SCHEMA_VERSION",
    "SESSION_SOURCE_SCHEMA_VERSION",
    "SessionSourceRequest",
    "SessionSourceResponse",
    "TURN_REQUEST_SCHEMA_VERSION",
    "MAX_TURN_ATTACHMENTS",
    "TmChatAttachment",
    "TmStyleCard",
    "TmTurnRequest",
    "UnsupportedSchemaVersion",
    "WireContractVersion",
    "build_schema_documents",
    "canonical_schema",
    "render_schema",
]
