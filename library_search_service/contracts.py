"""Versioned HTTP contracts provided by the library search service."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictInt, StrictStr, model_validator

SCHEMA_VERSION = "lib"
JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
OpaqueLibraryId = Annotated[
    StrictStr,
    Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"),
]


class ContractModel(BaseModel):
    """A closed request or response object."""

    model_config = ConfigDict(extra="forbid")


class PassageInput(ContractModel):
    """A parsed passage and its stable location, supplied by the backend."""

    chunk_id: StrictStr = Field(
        min_length=1,
        description="Globally unique stable passage identifier, supplied by the backend and unchanged by library moves.",
    )
    text: StrictStr = Field(
        description="Complete parsed passage text; parsing remains in the backend."
    )
    page_index: StrictInt | None = Field(
        description="Zero-based physical page index; null when the source has no page mapping."
    )
    source_digest: StrictStr = Field(
        min_length=1, description="Source document version fingerprint."
    )
    file_name: StrictStr = Field(
        description="Original display filename; never opened as a path by the service."
    )
    page: StrictInt | None = Field(
        description="Printed page number, independent of physical page_index."
    )
    page_label: StrictStr | None = Field(
        description="Original display page label, including Roman numerals."
    )
    locator_kind: Literal["page", "section"] = Field(
        description="Whether the source is located by page or section."
    )
    block_ids: list[StrictStr] = Field(description="Ordered source layout block identifiers.")
    page_source: StrictStr | None = Field(
        description="Provenance of the page mapping, preserved verbatim."
    )
    alignment_score: float | None = Field(
        description="Original page alignment confidence, not a match score."
    )
    alignment_method: StrictStr | None = Field(description="Original page alignment method.")
    reference_text: StrictStr = Field(description="Text used to resolve figure/table references.")
    section: StrictStr | None = Field(
        description="Section heading or path associated with the passage."
    )
    ordinal: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Passage order within its document, used for adjacent-passage reads."
    )
    metadata: dict[str, str | int | float | bool | None] = Field(
        description="Opaque searchable metadata; it contains no file path."
    )


class DocumentPassage(PassageInput):
    """A passage to store, with the text the keyword index is built from."""

    # Required: without it the service would index raw text, which the query tokenizer
    # never matches for CJK and which keeps markup the backend strips.
    search_view: StrictStr = Field(
        description="Backend-built keyword text: titles added, non-searchable markup removed. The service tokenizes it for full-text search; `text` is what reads and results return."
    )


class FigureInput(ContractModel):
    """A stored figure/table located by document version and layout block."""

    asset_id: StrictStr = Field(min_length=1, description="Stable visual asset identifier.")
    caption: StrictStr = Field(description="Extracted figure or table caption.")
    page_index: StrictInt | None = Field(description="Zero-based physical page index, when known.")
    page: StrictInt | None = Field(description="Printed page number, when known.")
    block_id: StrictStr | None = Field(
        description="Identifier of the source layout block, when known."
    )
    source_digest: StrictStr = Field(description="Source document version fingerprint.")
    file_name: StrictStr = Field(
        description="Original display filename; not a service filesystem path."
    )
    parser_signature: StrictStr = Field(description="Parser configuration fingerprint.")
    block_order: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Source layout order within the document."
    )
    kind: Literal["image", "chart", "table"] = Field(description="Visual block type.")
    page_context: StrictStr = Field(description="Surrounding page text, preserved verbatim.")
    bbox: list[float] | None = Field(
        description="Original bounding box coordinates; null when absent."
    )
    image_sha256: StrictStr = Field(description="Digest of the visual image bytes.")
    mime_type: StrictStr = Field(description="Visual image media type.")
    size: Annotated[StrictInt, Field(ge=0)] = Field(description="Image size in bytes.")
    figure_label_display: StrictStr | None = Field(description="Original displayed figure label.")
    labels: list[VisualLabel] = Field(description="All indexed figure/table labels for this block.")
    extras: VisualExtras = Field(description="Typed caption binding and front-matter flags.")


class VisualLabel(ContractModel):
    """An indexed visual label, including repeated occurrences."""

    kind: Literal["figure", "table"] = Field(
        description="Label category, distinct from visual block kind."
    )
    label_key: StrictStr = Field(
        description="Normalized figure/table number used for exact lookup."
    )
    label_display: StrictStr = Field(description="Original label text.")
    occurrence: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Occurrence number of the label."
    )


class VisualExtras(ContractModel):
    """Caption binding fields needed by the backend visual reader."""

    bound_caption: StrictStr = Field(description="Caption selected by layout binding.")
    caption_source: StrictStr = Field(description="Provenance of the bound caption.")
    bind_side: StrictStr = Field(description="Caption position relative to the image.")
    bind_gap: float | None = Field(description="Original gap between image and caption.")
    bind_panel: bool = Field(description="Whether this is a bound panel.")
    bind_caption_block_id: StrictStr = Field(description="Source block of the bound caption.")
    front_matter: bool = Field(description="Whether the visual belongs to front matter.")
    weak_candidate: bool = Field(description="Original weak visual candidate flag.")


class PageRange(ContractModel):
    """Optional inclusive physical page bounds, validated before executing a request."""

    page_index_start: StrictInt | None = Field(
        default=None, ge=0, description="Inclusive physical page lower bound."
    )
    page_index_end: StrictInt | None = Field(
        default=None, ge=0, description="Inclusive physical page upper bound."
    )

    @model_validator(mode="after")
    def ordered_pages(self) -> PageRange:
        if self.page_index_start is not None and self.page_index_end is not None:
            if self.page_index_start > self.page_index_end:
                raise ValueError("page_index_start must not exceed page_index_end")
        return self


SearchWeight = Annotated[float, Field(gt=0, allow_inf_nan=False)]
RecallCount = Annotated[StrictInt, Field(ge=1, le=100)]
CandidateCap = Annotated[StrictInt, Field(ge=1, le=300)]


class KeywordQuery(ContractModel):
    """One backend-written full-text/BM25 recall list, in fusion order."""

    query: StrictStr = Field(min_length=1, max_length=8000, description="Keyword search text.")
    lane: StrictStr = Field(
        min_length=1,
        max_length=128,
        description="Opaque backend label for a language lane or concept round; no service policy.",
    )
    weight: SearchWeight = Field(
        default=1.0,
        description="Finite positive RRF vote multiplier, weight/(60+rank); today every list uses 1.",
    )
    recall_count: RecallCount = Field(
        default=100, description="Per-query OR BM25 top-k, before row exclusions."
    )
    document_keys: list[StrictStr] | None = Field(
        default=None,
        max_length=100,
        description="Query-specific document scope intersected with the request allow-list; null inherits it, empty recalls nothing.",
    )
    document_weights: dict[StrictStr, SearchWeight] = Field(
        default_factory=dict,
        max_length=100,
        description="Per-document BM25 multipliers applied before this query's top-k cut; omitted keys use 1, not a document filter.",
    )


class DisciplineBackfill(ContractModel):
    """Optional wide recall after the in-scope keyword pool has been fused."""

    minimum_candidates: Annotated[StrictInt, Field(ge=1, le=1000)] = Field(
        default=100,
        description="Run only below this in-scope pool size; fill the deficit with rows that pass the request exclusions.",
    )
    queries: list[KeywordQuery] = Field(
        min_length=1,
        description="Wide queries in backend execution order, with their original document weights; query scopes are normally null.",
    )


class SearchPlan(ContractModel):
    """Backend-owned recall inputs for one merged pool and one final ranking stage."""

    question: StrictStr = Field(
        min_length=1,
        max_length=8000,
        description="Original question, embedded once for dense recall and used unchanged for the single final rerank stage.",
    )
    keyword_queries: list[KeywordQuery] = Field(
        min_length=1,
        description="Ordered recall lists, including repeated queries when they cast separate votes; the service never writes queries.",
    )
    vector_recall_count: RecallCount = Field(
        default=100,
        description="One dense top-k on the original question across eligible documents; vector-disabled documents never participate.",
    )
    vector_mode: Literal["eligible_documents", "disabled"] = Field(
        default="eligible_documents",
        description="Whether this plan performs the one dense recall; own-library plans set disabled because their documents have vectors disabled.",
    )
    reserved_chunk_ids: list[StrictStr] = Field(
        default_factory=list,
        max_length=8,
        description="Ordered locator hits already selected by the backend's position/figure reservation; retained through the keyword candidate cut unless excluded.",
    )
    in_scope_document_keys: list[StrictStr] | None = Field(
        default=None,
        max_length=100,
        description="Final discipline scope for backfill and dense-hit marking; null means no discipline preference.",
    )
    backfill: DisciplineBackfill | None = Field(
        default=None,
        description="Optional discipline backfill appended after primary keyword fusion; outside-scope rows always follow in-scope rows at the rerank cut and final sort.",
    )
    keyword_candidate_cap: RecallCount = Field(
        default=100, description="Primary keyword RRF cut before appending discipline backfill."
    )
    fusion_candidate_cap: Annotated[StrictInt, Field(ge=1, le=200)] = Field(
        default=200,
        description="Keyword/dense RRF cut before stable discipline ordering and dedup.",
    )
    candidate_cap: CandidateCap = Field(
        default=50,
        description="Final candidate cap before the one rerank stage; today 50 for hybrid, up to 300 for keyword_groups (transport may batch).",
    )
    secondary_document_keys: list[StrictStr] = Field(
        default_factory=list,
        max_length=100,
        description="Documents whose rerank scores are weighted for ordering.",
    )
    secondary_weight: float = Field(
        default=1.0,
        ge=0,
        le=1,
        allow_inf_nan=False,
        description="Multiply secondary-document scores only for ordering within each discipline layer; return the original match_score.",
    )
    merge_mode: Literal["hybrid", "keyword_groups"] = Field(
        default="hybrid",
        description="hybrid uses keyword/dense RRF and same-document/page text dedup; keyword_groups uses library-major keyword RRF, groups equal text across files and expands copies after ranking, without dense recall.",
    )
    keyword_group_cap: RecallCount = Field(
        default=20,
        description="For keyword_groups only: maximum distinct keyword text groups before adding other-language groups.",
    )
    additional_chunk_ids: list[StrictStr] = Field(
        default_factory=list,
        max_length=300,
        description="For keyword_groups only: backend-selected other-language passages in read order; append unmatched normalized-text groups up to candidate_cap, and drop unscored groups with no keyword match.",
    )


class ExcludedPageRange(PageRange):
    """A closed physical page interval excluded for one document."""

    page_index_start: StrictInt = Field(ge=0, description="Inclusive excluded physical page start.")
    page_index_end: StrictInt = Field(ge=0, description="Inclusive excluded physical page end.")


class SearchRequest(PageRange):
    """Execute one backend search plan over explicitly authorized libraries."""

    schema_version: Literal["lib.search.v2"] = Field(
        description="Identifies the exact search request/response contract version.",
    )
    library_ids: list[OpaqueLibraryId] = Field(
        min_length=1,
        max_length=50,
        description="Opaque library identifiers selected and authorized by the backend.",
    )
    plan: SearchPlan = Field(description="Complete recall, merge and final ranking plan.")
    document_keys: list[StrictStr] = Field(
        default_factory=list,
        max_length=100,
        description="Optional allow-list of documents; empty means all documents in the named libraries.",
    )
    exclude_chunk_ids: list[StrictStr] = Field(
        default_factory=list,
        max_length=500,
        description="Passage identifiers excluded from results.",
    )
    exclude_document_keys: list[StrictStr] = Field(
        default_factory=list,
        max_length=100,
        description="Hard document exclusions applied to every recall source.",
    )
    required_document_keys: list[StrictStr] | None = Field(
        default=None,
        max_length=100,
        description="Additional hard row-scope allow-list; null imposes no extra restriction, empty excludes every row.",
    )
    page_document_key: StrictStr | None = Field(
        default=None,
        description="When present, page bounds accept only this document; unknown page mappings are outside any bounded range.",
    )
    exclude_pages: dict[StrictStr, list[ExcludedPageRange]] = Field(
        default_factory=dict,
        max_length=100,
        description="Per-document physical page exclusions; unknown page mappings in those documents are excluded too.",
    )
    exclude_content_hashes: list[StrictStr] = Field(
        default_factory=list,
        max_length=500,
        description="Backend-provided SHA-1 hashes of NFKC, whitespace-free, case-folded held text, including held passages outside the searched libraries; exclude their copies too.",
    )
    limit: Annotated[StrictInt, Field(ge=1, le=100)] = Field(
        description="Maximum number of ranked passages."
    )


class RankedPassage(ContractModel):
    """A passage returned from retrieval with independent keyword and match scores."""

    library_id: OpaqueLibraryId = Field(description="Opaque identifier of the source library.")
    document_key: StrictStr = Field(description="Globally unique stable document identifier.")
    passage: PassageInput = Field(description="Passage text and source location.")
    visual_asset_ids: list[StrictStr] = Field(
        description="Asset ids of stored visuals in the same document and source version whose layout block_id is among the passage's block_ids, in block_order; empty when none. Permission filtering belongs to the backend."
    )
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

    library_id: OpaqueLibraryId | None = Field(
        description="Affected library; null for a shared dependency."
    )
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
    ] = Field(description="Behavior applied to this request while preserving successful stages.")


class SearchResponse(ContractModel):
    """Ranked passages and explicit fallback diagnostics for each requested library."""

    schema_version: Literal["lib.search.v2"] = Field(
        default="lib.search.v2",
        description="Identifies the exact search request/response contract version.",
    )
    results: list[RankedPassage] = Field(description="Results in final relevance order.")
    degradations: list[Degradation] = Field(
        description="Per-library/stage fallback details; empty when all requested stages succeeded."
    )


class RerankRequest(ContractModel):
    """Rerank supplied passages without performing retrieval."""

    schema_version: Literal["lib.rerank.v1"] = Field(
        description="Identifies the exact rerank request/response contract version.",
    )
    query: StrictStr = Field(
        min_length=1, max_length=8000, description="Text against which passages are scored."
    )
    passages: list[RankedPassage] = Field(
        min_length=1, max_length=200, description="Candidate passages."
    )


class RerankResponse(ContractModel):
    """Reranked passages or an explicit reranker degradation."""

    schema_version: Literal["lib.rerank.v1"] = Field(
        default="lib.rerank.v1",
        description="Identifies the exact rerank request/response contract version.",
    )
    results: list[RankedPassage] = Field(description="Candidates in reranked order.")
    degradation: Degradation | None = Field(
        description="Null when reranking succeeded; otherwise keyword order is retained and scores are null."
    )


class AddDocumentRequest(ContractModel):
    """Atomically add or replace one document and its full-text passages."""

    schema_version: Literal["lib.add_document.v1"] = Field(
        description="Identifies the exact add-document contract version.",
    )
    library_id: OpaqueLibraryId = Field(
        description="Opaque library identifier; never a filesystem path."
    )
    vector_enabled: bool = Field(
        description="Vector policy for this document only. False means keyword recall plus rerank and no vector backfill; this setting follows the document when moved."
    )
    document_key: StrictStr = Field(
        min_length=1,
        description="Globally unique stable document identifier supplied by the backend; unchanged by library moves.",
    )
    passages: list[DocumentPassage] = Field(
        max_length=10000, description="Backend-parsed and chunked passages to store."
    )
    figures: list[FigureInput] = Field(
        default_factory=list, description="Figure/table references for these passages."
    )


class AddDocumentResponse(ContractModel):
    """Result of a committed document write; vector backfill may continue asynchronously."""

    schema_version: Literal["lib.add_document.v1"] = Field(
        default="lib.add_document.v1",
        description="Identifies the exact add-document contract version.",
    )
    library_id: OpaqueLibraryId = Field(description="Library that was updated.")
    document_key: StrictStr = Field(description="Document that was added or replaced.")
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of stored passages."
    )
    vector_backfill: Literal["queued", "not_applicable"] = Field(
        description="Whether newly added passages were queued for asynchronous vector calculation."
    )


class RemoveDocumentRequest(ContractModel):
    """Remove a document or every document in one library in a single storage transaction."""

    schema_version: Literal["lib.remove_document.v1"] = Field(
        description="Identifies the exact removal contract version.",
    )
    library_id: OpaqueLibraryId = Field(
        description="Opaque library identifier; never a filesystem path."
    )
    document_key: StrictStr | None = Field(
        description="Document to remove; null removes every document currently carrying this library label, plus their passages and vectors. The label itself remains a valid empty library."
    )


class RemoveDocumentResponse(ContractModel):
    """Removal outcome; an empty library label is retained after deleting its documents."""

    schema_version: Literal["lib.remove_document.v1"] = Field(
        default="lib.remove_document.v1",
        description="Identifies the exact removal contract version.",
    )
    removed: bool = Field(
        description="Whether the named document existed, or at least one document carried the label and was deleted."
    )
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of passages removed."
    )


class DeleteLibraryRequest(ContractModel):
    """Delete one library label and all storage owned by it."""

    schema_version: Literal["lib.delete_library.v1"] = Field(
        description="Identifies the exact delete-library contract version.",
    )
    library_id: OpaqueLibraryId = Field(
        description="Opaque library identifier; never a filesystem path."
    )


class DeleteLibraryResponse(ContractModel):
    """Report whether a library and its passages were removed."""

    schema_version: Literal["lib.delete_library.v1"] = Field(
        default="lib.delete_library.v1",
        description="Identifies the exact delete-library contract version.",
    )
    removed: bool = Field(description="Whether a physical library existed and was deleted.")
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of passages removed with the library."
    )


class MoveDocumentRequest(ContractModel):
    """Atomically move a document and its indexed data to another library label."""

    schema_version: Literal["lib.move_document.v1"] = Field(
        description="Identifies the exact move-document contract version.",
    )
    document_key: StrictStr = Field(
        min_length=1,
        description="Globally unique document identifier; it is unchanged by the move.",
    )
    source_library_id: OpaqueLibraryId = Field(
        description="Current library label that must own the document."
    )
    target_library_id: OpaqueLibraryId = Field(
        description="Destination label; the service creates its empty physical store if needed."
    )


class MoveDocumentResponse(ContractModel):
    """Result of an all-or-nothing document move."""

    schema_version: Literal["lib.move_document.v1"] = Field(
        default="lib.move_document.v1",
        description="Identifies the exact move-document contract version.",
    )
    document_key: StrictStr = Field(description="Unchanged globally unique document identifier.")
    source_library_id: OpaqueLibraryId = Field(description="Former library label.")
    target_library_id: OpaqueLibraryId = Field(description="New library label.")
    moved: bool = Field(description="True when the complete move committed.")
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of passages moved with the document."
    )


class RebuildRequest(ContractModel):
    """Rebuild the single vector index associated with a library label."""

    schema_version: Literal["lib.rebuild.v1"] = Field(
        description="Identifies the exact rebuild contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Opaque library identifier to rebuild.")


class RebuildResponse(ContractModel):
    """Accepted vector rebuild operation."""

    schema_version: Literal["lib.rebuild.v1"] = Field(
        default="lib.rebuild.v1", description="Identifies the exact rebuild contract version."
    )
    library_id: OpaqueLibraryId = Field(description="Library being rebuilt.")
    operation_id: StrictStr = Field(
        description="Identifier for observing this rebuild through status."
    )
    state: Literal["queued", "running"] = Field(description="Current rebuild state.")


class LibraryStatus(ContractModel):
    """Vector-index availability and document-level vector policy counts for one label."""

    library_id: OpaqueLibraryId = Field(description="Opaque library identifier.")
    vector_state: Literal[
        "disabled",
        "ready",
        "missing",
        "backfilling",
        "corrupt",
        "model_mismatch",
        "error",
        "loading",
    ] = Field(
        description="Availability of the library label's single vector index for vector-enabled documents; disabled when there are no vector-enabled documents."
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
        description="Fraction of vectors in the latest incremental batch clipped by trained quantization bounds.",
    )
    operation_id: StrictStr | None = Field(description="Active rebuild/backfill operation, if any.")
    fulltext_available: bool = Field(
        description="Whether the published full-text index can be queried."
    )
    fulltext_version: StrictStr | None = Field(
        description="Published full-text generation identifier; null if absent."
    )
    fulltext_schema_version: StrictInt | None = Field(
        description="Stored full-text table schema version; null if absent."
    )
    document_count: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of distinct indexed documents."
    )
    vector_documents_disabled: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of documents in this library label with vector_enabled=false."
    )
    vector_documents_complete: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of vector-enabled documents whose current passages all have usable vectors."
    )
    vector_documents_backfilling: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of vector-enabled documents with one or more passages queued or being calculated."
    )


class StatusRequest(ContractModel):
    """Read status for all libraries or a selected subset."""

    schema_version: Literal["lib.status.v2"] = Field(
        description="Identifies the exact status contract version."
    )
    library_ids: list[OpaqueLibraryId] = Field(
        default_factory=list,
        max_length=500,
        description="Libraries to inspect; empty means every library.",
    )


class StatusResponse(ContractModel):
    """Service version and per-library vector status."""

    schema_version: Literal["lib.status.v2"] = Field(
        default="lib.status.v2", description="Identifies the exact status contract version."
    )
    contract_versions: dict[
        Literal[
            "search",
            "rerank",
            "add_document",
            "remove_document",
            "delete_library",
            "move_document",
            "rebuild",
            "status",
            "read",
            "error",
        ],
        StrictStr,
    ] = Field(description="Exact lib.* version served for each operation, checked by the backend.")
    service_state: Literal["ready", "loading"] = Field(
        description="Whether the service has completed index preload."
    )
    libraries: list[LibraryStatus] = Field(
        description="Status records for requested or all known libraries."
    )


class ReadBase(ContractModel):
    """Common routing fields for a bounded, service-owned read."""

    schema_version: Literal["lib.read.v1"] = Field(
        description="Identifies the exact read contract version."
    )
    library_id: OpaqueLibraryId | None = Field(
        default=None,
        description="Optional opaque library label filter; when supplied the service verifies that each requested document or passage belongs to it.",
    )
    limit: Annotated[StrictInt, Field(ge=1, le=500)] = Field(description="Maximum returned rows.")


class PassagesRead(ReadBase):
    """Resolve public passage identifiers and optionally their immediate neighbors."""

    kind: Literal["passages"] = Field(description="Lookup by public passage identifiers.")
    chunk_ids: list[StrictStr] = Field(
        min_length=1,
        max_length=200,
        description="Passage ids in requested order; unknown ids are returned in missing_chunk_ids.",
    )
    include_adjacent: bool = Field(
        default=False, description="Include the previous and next passage for each id."
    )


class DocumentPassagesRead(ReadBase, PageRange):
    """Read document passages in either direction by ordinal and physical page range."""

    kind: Literal["document_passages"] = Field(description="Ordered document passage scan.")
    document_key: StrictStr = Field(min_length=1, description="Document to scan.")
    source_digest: StrictStr | None = Field(
        default=None, description="Exact version to read; null selects current."
    )
    start_ordinal: Annotated[StrictInt, Field(ge=0)] | None = Field(
        default=None,
        description="Inclusive ordinal cursor; null starts at the first/last row in scan direction.",
    )
    direction: Literal["forward", "backward"] = Field(
        default="forward", description="Ascending or descending ordinal order."
    )
    section_contains: list[StrictStr] = Field(
        default_factory=list,
        max_length=20,
        description="Optional case-sensitive substrings matched against section; empty means every section.",
    )
    text_prefix_contains: list[StrictStr] = Field(
        default_factory=list,
        max_length=20,
        description="Optional substrings matched against the opening text window used by exercise lookup.",
    )


class DocumentTextRead(ReadBase, PageRange):
    """Read bounded parsed text; user-facing whole-document restrictions belong to the backend."""

    kind: Literal["document_text"] = Field(description="Read stored parsed text.")
    document_key: StrictStr = Field(min_length=1, description="Required document identifier.")
    max_chars: Annotated[StrictInt, Field(ge=1, le=1000000)] = Field(
        description="Hard output character cap; truncated says whether more text exists."
    )


class VisualBlocksRead(ReadBase, PageRange):
    """Read layout blocks, optionally locating figures/tables by normalized label."""

    kind: Literal["visual_blocks"] = Field(description="Read indexed visual blocks.")
    document_keys: list[StrictStr] = Field(
        default_factory=list, max_length=100, description="Document allow-list; empty means all."
    )
    labels: list[VisualLabelQuery] = Field(
        default_factory=list,
        max_length=100,
        description="Exact label lookups; empty means all labels and unlabelled blocks.",
    )
    exclude_front_matter: bool = Field(
        default=True, description="Exclude front-matter blocks before label/page matching."
    )
    offset: Annotated[StrictInt, Field(ge=0)] = Field(
        default=0, description="Offset in document, digest, page, block-order, asset-id order."
    )


class VisualLabelQuery(ContractModel):
    """Exact figure/table number query."""

    kind: Literal["figure", "table"] = Field(description="Label kind to match.")
    label_key: StrictStr = Field(min_length=1, description="Normalized label number to match.")


class DocumentsRead(ReadBase):
    """Page through the indexed document inventory."""

    kind: Literal["documents"] = Field(description="Read distinct indexed documents.")
    after_document_key: StrictStr | None = Field(
        default=None, description="Exclusive document-key cursor in ascending order."
    )


class DocumentVersion(ContractModel):
    """One source version the service holds passages for.

    Parse identity (engine, parser signature) and which version is current stay with the
    backend's parse artifacts; the backend joins them to this record by source_digest.
    """

    source_digest: StrictStr = Field(description="Content fingerprint of this source version.")
    passage_count: Annotated[StrictInt, Field(ge=0)] = Field(
        description="Number of stored passages carrying this source_digest."
    )


class DocumentInventory(ContractModel):
    """A document and every source version retained in the index."""

    document_key: StrictStr = Field(description="Globally unique stable document identifier.")
    versions: list[DocumentVersion] = Field(
        min_length=1, description="All retained source versions, including the current version."
    )


class ReadRequest(
    RootModel[
        Annotated[
            PassagesRead
            | DocumentPassagesRead
            | DocumentTextRead
            | VisualBlocksRead
            | DocumentsRead,
            Field(discriminator="kind"),
        ]
    ]
):
    """Read variant selected by kind; unrelated fields are rejected."""


class ReadPassage(ContractModel):
    """Stored passage with its source location."""

    document_key: StrictStr = Field(description="Globally unique stable document identifier.")
    row_id: StrictInt = Field(
        description="Service-assigned globally unique row identifier used by position algorithms; not a public citation id."
    )
    passage: PassageInput = Field(description="Stored passage content and location.")


class ReadVisualBlock(ContractModel):
    """Figure or table block linked to its owning document."""

    document_key: StrictStr = Field(description="Document owning the visual block.")
    visual: FigureInput = Field(description="Figure/table caption and source layout location.")


class ReadResponse(ContractModel):
    """Typed rows for the requested read operation."""

    schema_version: Literal["lib.read.v1"] = Field(
        default="lib.read.v1", description="Identifies the exact read contract version."
    )
    passages: list[ReadPassage] = Field(
        description="Passages returned by passage or document_passages reads."
    )
    visual_blocks: list[ReadVisualBlock] = Field(
        description="Figure/table and layout blocks for visual_blocks reads."
    )
    document_keys: list[StrictStr] = Field(description="Document keys for documents reads.")
    documents: list[DocumentInventory] = Field(
        description="Document inventory rows for documents reads, including every source version."
    )
    full_text: StrictStr | None = Field(
        description="Parsed text within requested page bounds and character cap; null for other read kinds."
    )
    source_digest: StrictStr | None = Field(
        description="Document version for document_text/document_passages; null for multi-document reads."
    )
    missing_chunk_ids: list[StrictStr] = Field(
        description="Requested public passage ids absent from the index."
    )
    next_start_ordinal: StrictInt | None = Field(
        description="Next inclusive scan cursor; null when exhausted."
    )
    next_document_key: StrictStr | None = Field(
        description="Pass as after_document_key to continue the inventory; null when exhausted."
    )
    next_offset: StrictInt | None = Field(
        description="Next visual-block offset; null when exhausted."
    )
    truncated: bool = Field(description="Whether more rows or text exist beyond the requested cap.")


class ErrorBody(ContractModel):
    """Stable failure category and safe diagnostic text."""

    code: Literal[
        "bad_request",
        "unsupported_schema_version",
        "unauthorized",
        "library_not_found",
        "document_not_found",
        "service_loading",
        "vector_unavailable",
        "storage_unavailable",
        "operation_conflict",
        "internal_error",
    ] = Field(
        description="Stable error category; it does not include paths, tokens, or source text."
    )
    message: StrictStr = Field(description="Safe explanation of the failure.")


class ErrorEnvelope(ContractModel):
    """Error body returned for every non-2xx response."""

    error: ErrorBody = Field(description="Categorized service failure.")


SCHEMA_MODELS = {
    "lib.search.v2.json": (SearchRequest, SearchResponse),
    "lib.rerank.v1.json": (RerankRequest, RerankResponse),
    "lib.add_document.v1.json": (AddDocumentRequest, AddDocumentResponse),
    "lib.remove_document.v1.json": (RemoveDocumentRequest, RemoveDocumentResponse),
    "lib.delete_library.v1.json": (DeleteLibraryRequest, DeleteLibraryResponse),
    "lib.move_document.v1.json": (MoveDocumentRequest, MoveDocumentResponse),
    "lib.rebuild.v1.json": (RebuildRequest, RebuildResponse),
    "lib.status.v2.json": (StatusRequest, StatusResponse),
    "lib.read.v1.json": (ReadRequest, ReadResponse),
    "lib.error.v1.json": (ErrorEnvelope,),
}
