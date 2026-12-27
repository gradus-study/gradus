"""Versioned HTTP contracts provided by the library search service."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

SCHEMA_VERSION = "lib"
JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
OpaqueLibraryId = Annotated[
    StrictStr,
    Field(min_length=1, max_length=256, pattern=r"^[^/\\]+$"),
]


class ContractModel(BaseModel):
    """A closed request or response object."""

    model_config = ConfigDict(extra="forbid")


class PassageInput(ContractModel):
    """A parsed passage and its stable location, supplied by the backend."""

    chunk_id: StrictStr = Field(min_length=1, description="Stable passage identifier within this library.")
    text: StrictStr = Field(description="Complete parsed passage text; parsing remains in the backend.")
    page_index: StrictInt | None = Field(
        description="Zero-based physical page index; null when the source has no page mapping."
    )
    page: StrictStr | None = Field(description="Human-facing page label, independent of page_index.")
    section: StrictStr | None = Field(description="Section heading or path associated with the passage.")
    ordinal: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Passage order within its document, used for adjacent-passage reads."
    )
    metadata: dict[str, str | int | float | bool | None] = Field(
        description="Opaque searchable metadata such as passage kind; it contains no file path."
    )


class FigureInput(ContractModel):
    """A figure/table reference associated with an indexed passage."""

    asset_id: StrictStr = Field(min_length=1, description="Stable visual asset identifier.")
    chunk_id: StrictStr | None = Field(
        description="Passage identifier associated with this figure or table, when available."
    )
    caption: StrictStr = Field(description="Extracted figure or table caption.")
    page_index: StrictInt | None = Field(description="Zero-based physical page index, when known.")
    page: StrictStr | None = Field(description="Human-facing page label, when known.")
    block_id: StrictStr | None = Field(description="Identifier of the source layout block, when known.")
    block_text: StrictStr | None = Field(description="Text of the layout block associated with the visual.")


class SearchRequest(ContractModel):
    """Search one or more explicitly named libraries and return ranked passages."""

    schema_version: Literal["lib.search.v1"] = Field(
        default="lib.search.v1", description="Identifies the exact search request/response contract version."
    )
    library_ids: list[OpaqueLibraryId] = Field(
        min_length=1,
        max_length=50,
        description="Opaque library identifiers selected and authorized by the backend.",
    )
    query: StrictStr = Field(min_length=1, max_length=8000, description="Search text.")
    document_keys: list[StrictStr] = Field(
        default_factory=list,
        max_length=100,
        description="Optional allow-list of documents; empty means all documents in the named libraries.",
    )
    exclude_chunk_ids: list[StrictStr] = Field(
        default_factory=list, max_length=500, description="Passage identifiers excluded from results."
    )
    page_index_start: StrictInt | None = Field(
        default=None, ge=0, description="Inclusive zero-based physical page lower bound."
    )
    page_index_end: StrictInt | None = Field(
        default=None, ge=0, description="Inclusive zero-based physical page upper bound."
    )
    limit: Annotated[StrictInt, Field(ge=1, le=100)] = Field(description="Maximum number of ranked passages.")


class RankedPassage(ContractModel):
    """A passage returned from retrieval with independent keyword and match scores."""

    library_id: OpaqueLibraryId = Field(description="Opaque identifier of the source library.")
    document_key: StrictStr = Field(description="Stable document identifier within the library.")
    passage: PassageInput = Field(description="Passage text and source location.")
    keyword_rank: Annotated[StrictInt, Field(ge=1)] | None = Field(
        description="One-based full-text rank; null when not recalled by keyword search."
    )
    vector_rank: Annotated[StrictInt, Field(ge=1)] | None = Field(
        description="One-based vector rank; null when vector retrieval did not return this passage."
    )
    match_score: float | None = Field(
        ge=0,
        le=1,
        description="Reranker match score in [0, 1]; null only when reranking failed.",
    )


class Degradation(ContractModel):
    """A per-library or per-stage degradation that did not make the service request fail."""

    library_id: OpaqueLibraryId | None = Field(description="Affected library; null for a shared dependency.")
    stage: Literal["vector", "rerank"] = Field(description="Retrieval stage that degraded.")
    reason_code: Literal[
        "vector_index_missing",
        "vector_index_corrupt",
        "vector_model_mismatch",
        "vector_service_unavailable",
        "rerank_service_unavailable",
        "service_loading",
    ] = Field(description="Stable reason code corresponding to the stated fallback behavior.")
    behavior: Literal[
        "keyword_and_rerank",
        "keyword_only",
        "existing_vectors_and_keyword",
    ] = Field(description="Behavior applied to this request while preserving successful stages.")


class SearchResponse(ContractModel):
    """Ranked passages and explicit fallback diagnostics for each requested library."""

    schema_version: Literal["lib.search.v1"] = Field(
        default="lib.search.v1", description="Identifies the exact search request/response contract version."
    )
    results: list[RankedPassage] = Field(description="Results in final relevance order.")
    degradations: list[Degradation] = Field(
        description="Per-library/stage fallback details; empty when all requested stages succeeded."
    )


class RerankRequest(ContractModel):
    """Rerank supplied passages without performing retrieval."""

    schema_version: Literal["lib.rerank.v1"] = Field(
        default="lib.rerank.v1", description="Identifies the exact rerank request/response contract version."
    )
    query: StrictStr = Field(min_length=1, max_length=8000, description="Text against which passages are scored.")
    passages: list[RankedPassage] = Field(min_length=1, max_length=200, description="Candidate passages.")


class RerankResponse(ContractModel):
    """Reranked passages or an explicit reranker degradation."""

    schema_version: Literal["lib.rerank.v1"] = Field(
        default="lib.rerank.v1", description="Identifies the exact rerank request/response contract version."
    )
    results: list[RankedPassage] = Field(description="Candidates in reranked order.")
    degradation: Degradation | None = Field(
        description="Null when reranking succeeded; otherwise keyword order is retained and scores are null."
    )


class AddDocumentRequest(ContractModel):
    """Atomically add or replace one document and its full-text passages."""

    schema_version: Literal["lib.add_document.v1"] = Field(
        default="lib.add_document.v1", description="Identifies the exact add-document contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Opaque library identifier; never a filesystem path.")
    document_key: StrictStr = Field(min_length=1, description="Stable document identifier within the library.")
    passages: list[PassageInput] = Field(description="Backend-parsed and chunked passages to store.")
    figures: list[FigureInput] = Field(default_factory=list, description="Figure/table references for these passages.")


class AddDocumentResponse(ContractModel):
    """Result of a committed document write; vector backfill may continue asynchronously."""

    schema_version: Literal["lib.add_document.v1"] = Field(
        default="lib.add_document.v1", description="Identifies the exact add-document contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Library that was updated.")
    document_key: StrictStr = Field(description="Document that was added or replaced.")
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(description="Number of stored passages.")
    vector_backfill: Literal["queued", "not_applicable"] = Field(
        description="Whether newly added passages were queued for asynchronous vector calculation."
    )


class RemoveDocumentRequest(ContractModel):
    """Remove a document or every document in one library in a single storage transaction."""

    schema_version: Literal["lib.remove_document.v1"] = Field(
        default="lib.remove_document.v1", description="Identifies the exact removal contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Opaque library identifier; never a filesystem path.")
    document_key: StrictStr | None = Field(
        description="Document to remove; null removes the library and all of its passages and vectors."
    )


class RemoveDocumentResponse(ContractModel):
    """Removal outcome; repeated removal is successful and reports removed=false."""

    schema_version: Literal["lib.remove_document.v1"] = Field(
        default="lib.remove_document.v1", description="Identifies the exact removal contract version."
    )
    removed: bool = Field(description="Whether the named document or library existed and was removed.")
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(description="Number of passages removed.")


class RebuildRequest(ContractModel):
    """Rebuild vector data for one library while search continues against existing vectors."""

    schema_version: Literal["lib.rebuild.v1"] = Field(
        default="lib.rebuild.v1", description="Identifies the exact rebuild contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Opaque library identifier to rebuild.")


class RebuildResponse(ContractModel):
    """Accepted vector rebuild operation."""

    schema_version: Literal["lib.rebuild.v1"] = Field(
        default="lib.rebuild.v1", description="Identifies the exact rebuild contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Library being rebuilt.")
    operation_id: StrictStr = Field(description="Identifier for observing this rebuild through status.")
    state: Literal["queued", "running"] = Field(description="Current rebuild state.")


class LibraryStatus(ContractModel):
    """Vector availability and progress for one library."""

    library_id: OpaqueLibraryId = Field(description="Opaque library identifier.")
    vector_state: Literal["ready", "missing", "backfilling", "corrupt", "model_mismatch", "error", "loading"] = (
        Field(description="Availability of the stored and in-memory vector index.")
    )
    reason_code: Literal[
        "none",
        "vector_index_missing",
        "vector_index_corrupt",
        "vector_model_mismatch",
        "vector_backfill_failed",
        "service_loading",
    ] = Field(description="Reason for a non-ready vector state, or none when ready.")
    last_updated_at: StrictStr | None = Field(
        description="UTC RFC 3339 time of the last completed vector-index update; null if never updated."
    )
    clipped_ratio: float | None = Field(
        ge=0,
        le=1,
        description="Fraction of vectors in the latest incremental batch clipped by trained quantization bounds."
    )
    operation_id: StrictStr | None = Field(description="Active rebuild/backfill operation, if any.")


class StatusRequest(ContractModel):
    """Read status for all libraries or a selected subset."""

    schema_version: Literal["lib.status.v1"] = Field(
        default="lib.status.v1", description="Identifies the exact status contract version."
    )
    library_ids: list[OpaqueLibraryId] = Field(
        default_factory=list, max_length=500, description="Libraries to inspect; empty means every library."
    )


class StatusResponse(ContractModel):
    """Service version and per-library vector status."""

    schema_version: Literal["lib.status.v1"] = Field(
        default="lib.status.v1", description="Identifies the exact status contract version."
    )
    contract_versions: dict[
        Literal[
            "search",
            "rerank",
            "add_document",
            "remove_document",
            "rebuild",
            "status",
            "read",
            "error",
        ],
        StrictStr,
    ] = Field(description="Exact lib.* version served for each operation, checked by the backend.")
    service_state: Literal["ready", "loading"] = Field(description="Whether the service has completed index preload.")
    libraries: list[LibraryStatus] = Field(description="Status records for requested or all known libraries.")


class ReadRequest(ContractModel):
    """Read stored passages, document passages, figures, or the library document catalog."""

    schema_version: Literal["lib.read.v1"] = Field(
        default="lib.read.v1", description="Identifies the exact read contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Opaque library identifier; never a filesystem path.")
    kind: Literal["passages", "document_passages", "document_text", "visual_blocks", "documents"] = Field(
        description="Select a passage lookup, document listing, visual/layout lookup, or library document catalog."
    )
    chunk_ids: list[StrictStr] = Field(
        default_factory=list, max_length=200, description="Passage ids for kind=passages, in requested order."
    )
    document_key: StrictStr | None = Field(
        description="Document key for document_passages, document_text, visual_blocks, or a scoped passage lookup."
    )
    start_ordinal: Annotated[StrictInt, Field(ge=0)] | None = Field(
        description="First passage order for document_passages, inclusive."
    )
    limit: Annotated[StrictInt, Field(ge=1, le=500)] = Field(description="Maximum returned rows.")
    include_adjacent: bool = Field(
        default=False, description="For passages, include the immediate previous and next passage for each id."
    )


class ReadPassage(ContractModel):
    """Stored passage with its source location."""

    document_key: StrictStr = Field(description="Stable document identifier within the library.")
    passage: PassageInput = Field(description="Stored passage content and location.")


class ReadVisualBlock(ContractModel):
    """Figure or table block linked to a document or passage."""

    chunk_id: StrictStr | None = Field(description="Related passage identifier, when available.")
    visual: FigureInput = Field(description="Figure/table caption and source layout location.")


class ReadResponse(ContractModel):
    """Typed rows for the requested read operation."""

    schema_version: Literal["lib.read.v1"] = Field(
        default="lib.read.v1", description="Identifies the exact read contract version."
    )
    passages: list[ReadPassage] = Field(description="Passages returned by passage or document_passages reads.")
    visual_blocks: list[ReadVisualBlock] = Field(description="Figure/table and layout blocks for visual_blocks reads.")
    document_keys: list[StrictStr] = Field(description="Document keys for documents reads.")
    full_text: StrictStr | None = Field(
        description="Complete stored parsed text for document_text reads; null for other read kinds."
    )


class ErrorBody(ContractModel):
    """Stable failure category and safe diagnostic text."""

    code: Literal[
        "bad_request",
        "unsupported_schema_version",
        "unauthorized",
        "library_not_found",
        "document_not_found",
        "permission_denied",
        "service_loading",
        "vector_unavailable",
        "reranker_unavailable",
        "storage_unavailable",
        "operation_conflict",
        "internal_error",
    ] = Field(description="Stable error category; it does not include paths, tokens, or source text.")
    message: StrictStr = Field(description="Safe explanation of the failure.")


class ErrorEnvelope(ContractModel):
    """Error body returned for every non-2xx response."""

    error: ErrorBody = Field(description="Categorized service failure.")


SCHEMA_MODELS = {
    "lib.search.v1.json": (SearchRequest, SearchResponse),
    "lib.rerank.v1.json": (RerankRequest, RerankResponse),
    "lib.add_document.v1.json": (AddDocumentRequest, AddDocumentResponse),
    "lib.remove_document.v1.json": (RemoveDocumentRequest, RemoveDocumentResponse),
    "lib.rebuild.v1.json": (RebuildRequest, RebuildResponse),
    "lib.status.v1.json": (StatusRequest, StatusResponse),
    "lib.read.v1.json": (ReadRequest, ReadResponse),
    "lib.error.v1.json": (ErrorEnvelope,),
}
