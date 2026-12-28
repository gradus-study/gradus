"""Validated service values for learner material, history and retrieval requests."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from .discipline import DisciplineVerdict
from .source_identity import MaterialKind


class AboutMeResponse(BaseModel):
    """Saved learner material, not instructions, mastery evidence, or grading input."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["dt.about_me.v1"]
    address: Annotated[StrictStr, Field(
        max_length=40, pattern=r"^(?:[^\s](?:[^\n\r\x0b\x0c\x85\u2028\u2029]*[^\s])?)?$")]
    free_text: Annotated[StrictStr, Field(max_length=2000)]


class SessionSourceArguments(BaseModel):
    """Read-only archive locator; booleans and coerced numeric strings are invalid offsets."""

    model_config = ConfigDict(extra="forbid")
    archive_id: StrictStr = Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")
    offset: StrictInt = Field(default=0, ge=0)


class SessionSourceRequest(SessionSourceArguments):
    """App-owned dt.session_source.v1 request; credentials never appear in repr."""

    schema_version: Literal["dt.session_source.v1"] = "dt.session_source.v1"
    grant: StrictStr = Field(repr=False)
    user_id: StrictStr
    turn_id: StrictStr


class SessionSourceResponse(BaseModel):
    """App-owned archive page, validated before any text reaches the planner."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["dt.session_source.v1"]
    archive_id: StrictStr = Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")
    content: StrictStr
    offset: StrictInt = Field(ge=0)
    next_offset: StrictInt | None = Field(ge=0)
    total_chars: StrictInt = Field(ge=0)


class LearningRecordRequest(BaseModel):
    """App-owned dt.learning_record.v1 request; owner, workspace and turn come from the per-turn grant."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["dt.learning_record.v1"] = "dt.learning_record.v1"
    grant: StrictStr = Field(repr=False)
    kp_id: StrictStr
    limit: StrictInt = Field(default=20, ge=1, le=50)


class LearningRecordExplanationTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["explanation_turn"]
    turn_id: StrictStr
    session_id: StrictStr
    at: float
    relation: Literal["teach", "qa"]
    coverage: Literal["partial", "complete"]
    learner_said: StrictStr
    taught: StrictStr


class LearningRecordAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["attempt"]
    turn_id: StrictStr
    session_id: StrictStr
    at: float
    question_id: StrictStr
    result: Literal["correct", "incorrect", "partial"]
    scored: bool


class LearningRecordResponse(BaseModel):
    """App-owned learning record page, newest first, validated before any text reaches the planner."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["dt.learning_record.v1"]
    kp_id: StrictStr
    entries: list[Annotated[LearningRecordExplanationTurn | LearningRecordAttempt,
                            Field(discriminator="kind")]] = Field(max_length=50)


@dataclass(frozen=True)
class TurnMessage:
    """Code-level message view; preserve ordered history and non-text content.

    Lists become tuples without changing their parts; a mapping remains a mapping.
    There is no independently writable flattened text that can drift from content.
    """

    role: str
    content: str | tuple[Mapping[str, Any], ...] | Mapping[str, Any]

    @property
    def text(self) -> str:
        """Derive text without rewriting the original content.

        A string is returned verbatim. For a mapping or ordered tuple of mappings,
        take string-valued ``text`` only from parts whose type is ``text`` or
        ``input_text`` and join them with a newline; no text parts yields "".
        Do not strip, stringify other values, read image URLs as text or perform OCR.
        This is transport decoding, not semantic judgment or a domain word list.
        """
        if isinstance(self.content, str):
            return self.content
        parts = (self.content,) if isinstance(self.content, Mapping) else self.content
        return "\n".join(
            part["text"] for part in parts
            if part.get("type") in ("text", "input_text") and isinstance(part.get("text"), str)
        )


@dataclass(frozen=True)
class RequestCriteria:
    """Search content types, preferred books, discipline and optional book restriction."""

    content_types: tuple[str, ...]
    preferred_books: tuple[str, ...]
    discipline: DisciplineVerdict | None
    restricted_books: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetrievalRequest:
    """A complete planner search request, not a search keyword."""

    content: str
    criteria: RequestCriteria
    fallback: bool = False
    restriction_dropped: bool = False
    material_kind: MaterialKind = "reference"
