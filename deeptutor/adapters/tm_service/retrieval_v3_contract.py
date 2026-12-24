"""DRAFT: one retrieval request returning text or figure/table materials."""

from __future__ import annotations

import base64
import binascii
import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from .book_bibliography_contract import BookBibliography

RETRIEVAL_V2_SCHEMA_VERSION = "dt.retrieval.v3"
MAX_IMAGE_SIDE = 1568
MAX_IMAGE_BYTES = 1024 * 1024
MAX_IMAGE_BASE64_CHARS = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_BOOK_KEYS = 50
MAX_ANCHOR_MATERIALS = 16
MAX_NOTES = 32
MAX_NOTE_LENGTH = 1000
MAX_ANCHOR_ID_LENGTH = 256
MAX_WINDOW_MEMBERS = 128

NonEmpty = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
DocumentKey = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]
AnchorId = Annotated[str, Field(min_length=1, max_length=MAX_ANCHOR_ID_LENGTH, pattern=r"\S")]
ContentType = Literal[
    "定义",
    "定理陈述",
    "证明",
    "例题",
    "应用",
    "习题",
    "图表/插图",
    "其他",
]
MainDiscipline = Literal["math", "cs", "engineering", "physics", "chemistry", "medical", "other"]
MedicalSubDiscipline = Literal["physiology", "molecular", "clinical", "anatomy", "evidence"]
_SUB_DISCIPLINE_CONSTRAINT = {
    "allOf": [
        {
            "if": {"required": ["sub"]},
            "then": {"properties": {"main": {"const": "medical"}}},
        }
    ]
}


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="before")
    @classmethod
    def _omit_absent_fields(cls, value: object) -> object:
        if isinstance(value, dict) and any(field_value is None for field_value in value.values()):
            raise ValueError("optional fields must be omitted, not null")
        return value


class Discipline(_Closed):
    """Requested or material discipline; sub-disciplines are medical only."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra=_SUB_DISCIPLINE_CONSTRAINT,
    )

    main: MainDiscipline
    sub: MedicalSubDiscipline | SkipJsonSchema[None] = None

    @model_validator(mode="after")
    def _sub_only_medical(self) -> Discipline:
        if self.sub is not None and self.main != "medical":
            raise ValueError("sub is only valid with main=medical")
        return self


class Location(_Closed):
    """Book location; chunk_id must not occur in window_members (checked by the model)."""

    chunk_id: AnchorId | SkipJsonSchema[None] = None
    page: (Annotated[int, Field(ge=1)] | NonEmpty) | SkipJsonSchema[None] = None
    page_index: Annotated[int, Field(ge=0)] | SkipJsonSchema[None] = None
    section: NonEmpty | SkipJsonSchema[None] = None
    window_members: list[AnchorId] = Field(default_factory=list, max_length=MAX_WINDOW_MEMBERS)

    @model_validator(mode="after")
    def _anchor_is_not_a_window_member(self) -> Location:
        if self.chunk_id is not None and self.chunk_id in self.window_members:
            raise ValueError("chunk_id is the citation anchor, not a window member")
        return self


class BookSource(_Closed):
    """Book source; citation merging uses page, falling back to page_index."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={
            "anyOf": [
                {
                    "required": ["location"],
                    "properties": {"location": {"required": ["page"]}},
                },
                {
                    "required": ["location"],
                    "properties": {"location": {"required": ["page_index"]}},
                },
            ]
        },
    )

    kind: Literal["book"]
    document_key: DocumentKey
    location: Location

    @model_validator(mode="after")
    def _has_page_locator(self) -> BookSource:
        if self.location.page is None and self.location.page_index is None:
            raise ValueError("a book source requires page or page_index")
        return self


class WebSource(_Closed):
    """Web page source."""

    kind: Literal["web"]
    url: Annotated[str, Field(pattern=r"^https?://[^/@\s?#]+(?:[/?#][^\s]*)?$")]
    title: NonEmpty | SkipJsonSchema[None] = None


MaterialSource = Annotated[BookSource | WebSource, Field(discriminator="kind")]


class AnchorMaterial(_Closed):
    """Selected text source location used to find nearby figures or tables."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={"allOf": [{"properties": {"location": {"required": ["chunk_id"]}}}]},
    )

    document_key: DocumentKey
    location: Location

    @model_validator(mode="after")
    def _requires_anchor(self) -> AnchorMaterial:
        if self.location.chunk_id is None:
            raise ValueError("an anchor material requires chunk_id")
        return self


class RequestCriteria(_Closed):
    """Request conditions; book keys resolve only inside the authorized KB set."""

    content_types: list[ContentType] = Field(
        default_factory=list,
        description="IntentTable labels; 图表/插图 requests figure/table materials.",
    )
    discipline: Discipline | SkipJsonSchema[None] = None
    preferred_books: list[DocumentKey] = Field(
        default_factory=list,
        max_length=MAX_BOOK_KEYS,
        description="Grant-scoped document keys used as ranking weights only.",
    )
    restricted_books: list[DocumentKey] = Field(
        default_factory=list,
        max_length=MAX_BOOK_KEYS,
        description="Grant-scoped document-key allow-list; empty means unrestricted.",
    )
    anchor_materials: list[AnchorMaterial] = Field(
        default_factory=list,
        max_length=MAX_ANCHOR_MATERIALS,
        description="Optional text locations around which to retrieve figures or tables.",
    )


class RetrievalNeed(_Closed):
    """Self-contained retrieval request."""

    content_to_explain: NonEmpty = Field(
        description="Natural-language content to explain, not search keywords."
    )
    criteria: RequestCriteria


class MatchMeasure(_Closed):
    """Numeric match fact with an explicit scale."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "properties": {"basis": {"const": "visual"}},
                        "required": ["basis"],
                    },
                    "then": {"properties": {"value": {"minimum": 0, "maximum": 1}}},
                }
            ]
        },
    )

    basis: Literal["jev", "bm25", "visual"]
    value: Annotated[float, Field(allow_inf_nan=False)]

    @field_validator("value", mode="before")
    @classmethod
    def _reject_boolean_value(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("a match value must be numeric, not boolean")
        return value

    @model_validator(mode="after")
    def _visual_is_probability(self) -> MatchMeasure:
        if self.basis == "visual" and not 0 <= self.value <= 1:
            raise ValueError("visual match value must be a probability from 0 to 1")
        if not math.isfinite(self.value):
            raise ValueError("match value must be finite")
        return self


class MatchStrength(_Closed):
    """Material match facts, including discipline relation; no sufficiency verdict."""

    description: NonEmpty
    measure: MatchMeasure
    source_discipline: Discipline | SkipJsonSchema[None] = None
    cross_discipline: bool = False


class TextMaterial(_Closed):
    """Retrieved text and its source."""

    kind: Literal["text"]
    text: NonEmpty
    source: MaterialSource
    source_identity: Literal["course_material", "chat_attachment", "public_library"]
    material_role: Literal["question", "answer", "question_with_answer", "none"]
    content_types: list[ContentType]
    match_strength: MatchStrength


OpaqueAssetReference = Annotated[
    str,
    Field(
        min_length=1,
        max_length=512,
        pattern=r"^\S+$",
        json_schema_extra={"pattern": r"^(?![Dd][Aa][Tt][Aa]:)(?![Hh][Tt][Tt][Pp][Ss]?://)\S+$"},
        description="Opaque asset identifier, not a URL or data URL.",
    ),
]
Base64Image = Annotated[
    str,
    Field(
        min_length=4,
        max_length=MAX_IMAGE_BASE64_CHARS,
        pattern=r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$",
        description=f"Base64 image bytes; decoded size is at most {MAX_IMAGE_BYTES} bytes.",
    ),
]


class ImageContent(_Closed):
    """Writer image payload with bounded dimensions and decoded bytes."""

    format: Literal["png", "jpeg", "webp"]
    data_base64: Base64Image
    width: Annotated[int, Field(ge=1, le=MAX_IMAGE_SIDE)]
    height: Annotated[int, Field(ge=1, le=MAX_IMAGE_SIDE)]

    @field_validator("data_base64")
    @classmethod
    def _decoded_image_within_limit(cls, value: str) -> str:
        try:
            decoded = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("data_base64 must be valid base64") from exc
        if len(decoded) > MAX_IMAGE_BYTES:
            raise ValueError("decoded image exceeds the byte limit")
        return value


class FigureTableMaterial(_Closed):
    """Figure or table image with opaque display reference and optional writer bytes."""

    kind: Literal["figure_table"]
    image_reference: OpaqueAssetReference
    image_content: ImageContent | SkipJsonSchema[None] = Field(
        default=None,
        description="Image bytes for writer vision input when requested and available.",
    )
    figure_title: NonEmpty | SkipJsonSchema[None] = None
    caption: NonEmpty | SkipJsonSchema[None] = None
    source: BookSource
    source_identity: Literal["course_material", "chat_attachment", "public_library"]
    material_role: Literal["question", "answer", "question_with_answer", "none"]
    match_strength: MatchStrength

    @field_validator("image_reference")
    @classmethod
    def _asset_reference_is_opaque(cls, value: str) -> str:
        if value.lower().startswith(("data:", "http://", "https://")):
            raise ValueError("image_reference is opaque and cannot be a URL")
        return value


Material = Annotated[TextMaterial | FigureTableMaterial, Field(discriminator="kind")]


class BookRecord(_Closed):
    """Static display and citation data for one grant-scoped book."""

    title: NonEmpty | SkipJsonSchema[None] = None
    bibliography: dict[str, Any] | SkipJsonSchema[None] = Field(
        default=None,
        description="Validated against dt.book_bibliography.v1.",
    )

    @field_validator("bibliography")
    @classmethod
    def _validate_bibliography(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            BookBibliography.model_validate(value)
        return value


class UncoveredContent(_Closed):
    """Requested aspect or content type for which no material was returned."""

    content: NonEmpty
    content_types: list[ContentType] = Field(default_factory=list)


class RetrievalV3Request(_Closed):
    """Draft request envelope; KB names must already be authorized by grant."""

    schema_version: Literal["dt.retrieval.v3"]
    grant: NonEmpty
    turn_id: NonEmpty
    user_id: NonEmpty = Field(description="Authorization only; not retrieval or ranking input.")
    kb_names: list[NonEmpty] = Field(
        description="Knowledge bases authorized by grant; book keys never add a KB."
    )
    include_image_content: bool = Field(
        default=False,
        description="Include bounded image bytes for writer vision input.",
    )
    retrieval_request: RetrievalNeed


class RetrievalV3Response(_Closed):
    """Materials, static book records and factual evidence notes."""

    schema_version: Literal["dt.retrieval.v3"]
    books: dict[DocumentKey, BookRecord] = Field(
        description="One static book record per document key used by returned materials.",
        json_schema_extra={"additionalProperties": False},
    )
    materials: list[Material]
    notes: list[Annotated[str, Field(min_length=1, max_length=MAX_NOTE_LENGTH, pattern=r"\S")]] = (
        Field(
            default_factory=list,
            max_length=MAX_NOTES,
            description="Factual evidence limitations only; never a sufficiency verdict.",
        )
    )
    uncovered_content: list[UncoveredContent] = Field(
        default_factory=list,
        max_length=MAX_NOTES,
        description="Requested aspects or content types for which no material was returned.",
    )

    @model_validator(mode="after")
    def _book_records_cover_book_sources(self) -> RetrievalV3Response:
        missing = {
            material.source.document_key
            for material in self.materials
            if isinstance(material, (TextMaterial, FigureTableMaterial))
            and isinstance(material.source, BookSource)
            and material.source.document_key not in self.books
        }
        if missing:
            raise ValueError(f"missing response books records: {sorted(missing)}")
        return self
