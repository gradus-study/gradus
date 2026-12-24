"""DRAFT pending user review: read-only archive recall by archive or owned turn.

No endpoint imports these models. The requesting turn remains the grant subject;
the optional source identifies a separate target inside the signed owner scope.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator
from pydantic.json_schema import SkipJsonSchema

from .contracts import SessionSourceResponse, _schema_document

SESSION_SOURCE_V2_SCHEMA_VERSION = "dt.session_source.v2"
ArchiveId = Annotated[str, Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")]


class SessionSourceTarget(BaseModel):
    """Both identifiers must resolve to the same live session in the grant owner scope."""

    model_config = ConfigDict(extra="forbid")

    session_id: StrictStr
    turn_id: StrictStr


class SessionSourceV2Request(BaseModel):
    """Archive locator or target turn; user_id and top-level turn_id bind the requesting grant."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"anyOf": [{"required": ["archive_id"]}, {"required": ["source"]}]},
    )

    schema_version: Literal["dt.session_source.v2"]
    grant: StrictStr
    user_id: StrictStr
    turn_id: StrictStr
    archive_id: ArchiveId | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=lambda schema: schema.pop("default", None)
    )
    offset: StrictInt = Field(default=0, ge=0)
    source: SessionSourceTarget | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=lambda schema: schema.pop("default", None)
    )

    @model_validator(mode="before")
    @classmethod
    def _require_locator(cls, value: Any) -> Any:
        if isinstance(value, dict):
            if not any(key in value for key in ("archive_id", "source")):
                raise ValueError("archive_id is required without source")
            if any(key in value and value[key] is None for key in ("archive_id", "source")):
                raise ValueError("optional locators must be omitted, not null")
        return value


class SessionSourceV2Response(SessionSourceResponse):
    schema_version: Literal["dt.session_source.v2"]


def build_draft_schema_documents() -> dict[str, dict[str, Any]]:
    return {
        f"{SESSION_SOURCE_V2_SCHEMA_VERSION}.json": _schema_document(
            SESSION_SOURCE_V2_SCHEMA_VERSION,
            "Read-only session archive source: draft pending user review (not served)",
            {"request": SessionSourceV2Request, "response": SessionSourceV2Response},
        )
    }
