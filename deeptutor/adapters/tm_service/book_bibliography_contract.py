"""Static book bibliography record contract."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

BOOK_BIBLIOGRAPHY_SCHEMA_VERSION = "dt.book_bibliography.v1"

NonEmpty = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="before")
    @classmethod
    def _omit_absent_fields(cls, value: object) -> object:
        if isinstance(value, dict) and any(field_value is None for field_value in value.values()):
            raise ValueError("optional fields must be omitted, not null")
        return value


class BibliographicAuthor(_Closed):
    """One author or organization in a book record."""

    name: NonEmpty | SkipJsonSchema[None] = None
    family: NonEmpty | SkipJsonSchema[None] = None
    given: NonEmpty | SkipJsonSchema[None] = None
    org: bool = False


BibliographicAuthorValue = Annotated[
    NonEmpty | BibliographicAuthor,
    Field(union_mode="left_to_right"),
]


class BookBibliography(_Closed):
    """Compact static book metadata used to format citations."""

    display_label: NonEmpty | SkipJsonSchema[None] = None
    kind: NonEmpty | SkipJsonSchema[None] = None
    language: NonEmpty | SkipJsonSchema[None] = None
    discipline: NonEmpty | SkipJsonSchema[None] = None
    title: NonEmpty | SkipJsonSchema[None] = None
    subtitle: NonEmpty | SkipJsonSchema[None] = None
    authors: list[BibliographicAuthorValue] | SkipJsonSchema[None] = None
    authors_et_al: bool | SkipJsonSchema[None] = None
    translators: list[NonEmpty] | SkipJsonSchema[None] = None
    edition: NonEmpty | SkipJsonSchema[None] = None
    edition_num: Annotated[int, Field(ge=1)] | SkipJsonSchema[None] = None
    publisher: NonEmpty | SkipJsonSchema[None] = None
    publish_place: NonEmpty | SkipJsonSchema[None] = None
    publish_place_display: NonEmpty | SkipJsonSchema[None] = None
    year: Annotated[int, Field(ge=1)] | NonEmpty | SkipJsonSchema[None] = None
    isbn: NonEmpty | SkipJsonSchema[None] = None
    doi: NonEmpty | SkipJsonSchema[None] = None
    container_title: NonEmpty | SkipJsonSchema[None] = None
    container_short: NonEmpty | SkipJsonSchema[None] = None
    volume: NonEmpty | SkipJsonSchema[None] = None
    issue: NonEmpty | SkipJsonSchema[None] = None
    pages: NonEmpty | SkipJsonSchema[None] = None
    article_number: NonEmpty | SkipJsonSchema[None] = None
    type: NonEmpty | SkipJsonSchema[None] = None
