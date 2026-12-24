"""Published web-service language; no providers or runtime wiring.

Search and fetch are the two data operations; list_sources is a query.
Credentials belong to runtime composition and never to these public requests.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

SEARCH_MAX_RESULTS = 20
WEB_MAX_RESULTS = 10  # the most the search settings accept
SEARCH_DEFAULT_LIMIT = 5
FETCH_DEFAULT_MAX_CHARS = 50_000
WEB_MAX_BYTES = 4 * 1024 * 1024
WEB_TIMEOUT_S = 15.0
ARXIV_MIN_INTERVAL_S = 3.0  # arXiv's API terms: one request every three seconds
ARXIV_MAX_RESULTS = 20
ARXIV_MAX_BYTES = 32 * 1024 * 1024
RESEARCH_TIMEOUT_S = 45.0  # a whole fetch, not one request
PDF_MAX_PAGES = 20
PDF_MAX_IMAGES = 2
ZOTERO_MAX_RESULTS = 25  # SearchQuery.limit (<= 20) caps it in practice
ZOTERO_TIMEOUT_S = 15.0
GITHUB_MAX_BYTES = 128 * 1024  # per file
GITHUB_COMMIT_MAX_BYTES = 1024 * 1024  # a commit's metadata includes its diff
GITHUB_TREE_MAX_BYTES = 2 * 1024 * 1024  # lists every file of the repository

Operation = Literal["search", "fetch"]
SourceKind = Literal["search", "fetch", "both"]
ErrorCode = Literal[
    "unconfigured",
    "invalid_credentials",
    "not_found",
    "rate_limited",
    "timeout",
    "upstream_error",
    "bad_request",
    "disallowed_host",
    "too_large",
    "not_pdf",
    "unreadable",
]
SourceId = Annotated[str, Field(min_length=1)]
PageNumber = Annotated[int, Field(ge=1)]


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        hide_input_in_errors=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )


class SearchQuery(_Model):
    query: str = Field(min_length=1)
    sources: list[SourceId] = Field(default_factory=lambda: ["web"], min_length=1)
    limit: int = Field(default=SEARCH_DEFAULT_LIMIT, ge=1, le=SEARCH_MAX_RESULTS)
    since_year: int | None = Field(default=None, ge=1)
    sort: Literal["relevance", "date"] | None = None

    @field_validator("query")
    @classmethod
    def nonblank_query(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must not be blank")
        return value


class Hit(_Model):
    source_id: SourceId
    url: str
    title: str
    snippet: str
    published: str | None = None
    authors: list[str] | None = None
    ref: str | None = None
    content: str | None = None
    score: float | None = None
    doi: str | None = None
    item_type: str | None = None
    updated: str | None = None
    pdf_url: str | None = None
    alt_url: str | None = None


class SourceStatus(_Model):
    source_id: SourceId
    status: Literal["ok", "error"]
    error_code: ErrorCode | None = None

    @model_validator(mode="after")
    def coherent_error(self) -> Self:
        if (self.status == "error") != (self.error_code is not None):
            raise ValueError("only an error status must carry an error_code")
        return self


class SearchResponse(_Model):
    results: list[Hit] = Field(max_length=SEARCH_MAX_RESULTS)
    per_source: list[SourceStatus]

    @model_validator(mode="after")
    def coherent_sources(self) -> Self:
        statuses = {row.source_id: row.status for row in self.per_source}
        if len(statuses) != len(self.per_source):
            raise ValueError("per_source must contain only one status per source")
        if any(statuses.get(hit.source_id) != "ok" for hit in self.results):
            raise ValueError("each hit must belong to a successful source")
        return self


class FetchQuery(_Model):
    url: str | None = Field(default=None, min_length=1)
    ref: str | None = Field(default=None, min_length=1)
    max_chars: int = Field(default=FETCH_DEFAULT_MAX_CHARS, ge=1)
    pages: list[PageNumber] | None = Field(default=None, max_length=PDF_MAX_PAGES)
    figures: bool = False
    revision: str | None = Field(default=None, min_length=1, max_length=100)
    files: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(
        default_factory=list, max_length=8
    )

    @model_validator(mode="after")
    def one_target(self) -> Self:
        if (self.url is None) == (self.ref is None):
            raise ValueError("supply exactly one of url or ref")
        if not (self.url or self.ref or "").strip():
            raise ValueError("fetch target must not be blank")
        return self


class PageText(_Model):
    page: PageNumber
    text: str
    truncated: bool


class PageImage(_Model):
    page: PageNumber
    png: bytes


class FileRead(_Model):
    path: Annotated[str, Field(min_length=1, max_length=300)]
    status: Literal["read", "unavailable", "unverified"]
    truncated: bool = False
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    url: str | None = None
    text: str | None = None
    # Normalised reason for unavailable/unverified files; provider text is not echoed.
    error_code: ErrorCode | None = None


class Page(_Model):
    url: str
    title: str
    text: str
    content_type: str
    pages: list[PageText] | None = Field(default=None, max_length=PDF_MAX_PAGES)
    total_pages: int | None = Field(default=None, ge=1)
    partial: bool | None = None
    text_status: Literal["extracted", "no_extractable_text"] | None = None
    images: list[PageImage] | None = Field(default=None, max_length=PDF_MAX_IMAGES)
    truncated: bool = False
    source_id: SourceId
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    commit: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    requested_ref: str | None = None
    tree_truncated: bool | None = None
    files: list[FileRead] | None = Field(default=None, max_length=8)
    # Bibliographic record of the fetched item (arXiv: authors, abstract, dates,
    # ref, pdf_url), so a fetch by ref returns what preprint shows today.
    meta: Hit | None = None


class Limits(_Model):
    """None means no published value, not an invented provider limit."""

    min_interval_s: float | None = Field(default=None, ge=0)
    max_results: int | None = Field(default=None, ge=1)
    max_bytes: int | None = Field(default=None, ge=1)
    timeout_s: float | None = Field(default=None, gt=0)


WEB_LIMITS = Limits(
    max_results=WEB_MAX_RESULTS, max_bytes=WEB_MAX_BYTES, timeout_s=WEB_TIMEOUT_S
)
ARXIV_LIMITS = Limits(
    min_interval_s=ARXIV_MIN_INTERVAL_S,
    max_results=ARXIV_MAX_RESULTS,
    max_bytes=ARXIV_MAX_BYTES,
    timeout_s=RESEARCH_TIMEOUT_S,
)
ZOTERO_LIMITS = Limits(max_results=ZOTERO_MAX_RESULTS, timeout_s=ZOTERO_TIMEOUT_S)
GITHUB_LIMITS = Limits(max_bytes=GITHUB_MAX_BYTES, timeout_s=RESEARCH_TIMEOUT_S)


class SourceInfo(_Model):
    source_id: SourceId
    kind: SourceKind
    configured: bool
    needs_credentials: bool
    limits: Limits


class WebServiceError(Exception):
    """A single-source failure, with no raw provider message or credentials."""

    def __init__(self, source_id: str, error_code: ErrorCode) -> None:
        self.source_status = SourceStatus(
            source_id=source_id, status="error", error_code=error_code
        )
        super().__init__(f"{source_id}: {error_code}")


class WebService(Protocol):
    """Async request/response API, without events, revocation or credentials.

    search isolates failures in per_source (including zero-hit successes);
    fetch returns a Page or raises WebServiceError for the selected source.
    Invalid public requests map to bad_request at the future service boundary.
    """

    async def search(self, query: SearchQuery) -> SearchResponse: ...

    async def fetch(self, query: FetchQuery) -> Page: ...

    async def list_sources(self) -> list[SourceInfo]: ...


# Internal registration language. This mapping is supplied only by the runtime:
# deployment credentials from environment, user credentials from the account.
# It must never be serialized into requests, tool schemas, results or logs.
RuntimeCredentials = Mapping[str, SecretStr]


class CredentialResolver(Protocol):
    async def __call__(self, source_id: str) -> RuntimeCredentials | None: ...


class SourceSearch(Protocol):
    async def __call__(self, q: SearchQuery, creds: RuntimeCredentials | None) -> list[Hit]: ...


class SourceFetch(Protocol):
    async def __call__(
        self, ref_or_url: str, opts: FetchQuery, creds: RuntimeCredentials | None
    ) -> Page: ...


@dataclass(frozen=True)
class SourceSpec:
    """Internal replaceable source registration; not a model-visible schema."""

    id: str
    kinds: frozenset[Operation]
    configured: Callable[[], bool]
    limits: Limits
    search: SourceSearch | None = None
    fetch: SourceFetch | None = None
    hosts: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.kinds or not self.kinds <= {"search", "fetch"}:
            raise ValueError("a source needs an id and search/fetch kinds")
        if ("search" in self.kinds) != (self.search is not None):
            raise ValueError("search kind and handler must agree")
        if ("fetch" in self.kinds) != (self.fetch is not None):
            raise ValueError("fetch kind and handler must agree")
