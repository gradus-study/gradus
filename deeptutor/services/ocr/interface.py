# MIT-licensed project file (not derived from DeepTutor sources).
"""Internal OCR port. Validation and persistence are supplied by the runtime provider."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

OcrMode = Literal["fast", "accurate"]
"""Latency/accuracy preference, not an engine selector or a guarantee of recognition quality."""

OcrState = Literal["pending", "parsing", "parsed", "failed"]
"""Durable task state: pending -> parsing -> parsed/failed; each retry is a new task."""

ElementKind = Literal["text", "formula", "table", "figure"]
"""Conversion-only layout categories; never question/answer or knowledge-library categories."""

QualityStatus = Literal["ok", "low_confidence", "missing", "unmeasured"]
"""Per-page recognition observation, not a decision to rescan or a material relevance score."""

ErrorCode = Literal[
    "invalid_document",
    "unsupported_format",
    "limit_exceeded",
    "access_denied",
    "quota_exceeded",
    "dependency_unavailable",
    "timeout",
    "recognition_failed",
    "accounting_unavailable",
    "idempotency_conflict",
    "not_found",
]
"""Engine-neutral failures; absent/inaccessible operations both use not_found on lookup."""


@dataclass(frozen=True)
class OcrDocument:
    """Immutable document bytes, without student, session or library metadata.

    media_type is an IANA type, not a filename or an engine hint. The provider must validate
    content/size and advertise supported types in deployment documentation. PDF, page images
    and PPT/PPTX are intended inputs; unavailable conversion yields unsupported_format before
    paid work, never silent page loss. No URL fetching or caller-controlled output paths.
    """

    content: bytes
    media_type: str


@dataclass(frozen=True)
class OcrRequest:
    """One billable conversion attempt, identically usable by both invocation forms.

    request_id is a caller-generated opaque idempotency key, scoped to billing_context.
    Repeating it with identical content, page selection and mode resumes/replays this attempt
    without another paid invocation; any changed input raises idempotency_conflict.
    billing_context is an opaque reference issued by the access entry, not a user id,
    bearer credential or caller-asserted permission. OCR uses it only via that entry for
    permission/quota checks and accounting; the conversion engine never receives it.
    page_indexes=None selects all physical pages; otherwise a nonempty, ascending, unique
    tuple of zero-based indexes. PPT slides become physical pages in presentation order.
    Invalid/out-of-range selection fails before paid work. No automatic quality-driven rescan.
    """

    request_id: str
    billing_context: str
    document: OcrDocument
    mode: OcrMode = "accurate"
    page_indexes: tuple[int, ...] | None = None


@dataclass(frozen=True)
class LayoutElement:
    """A page element in reading order, with no engine or vendor payload exposed.

    bbox=(left, top, right, bottom), normalized to [0, 1], origin at page top-left;
    left < right and top < bottom. None means location unmeasured, not full-page.
    text is Markdown for text, LaTeX (without delimiters) for formulas, or an optional
    verbatim caption for tables/figures. asset_ref references an OCR-owned image/crop;
    it is opaque, scoped to this operation, never a local path or credential-bearing URL.
    Tables/figures have an asset_ref unless their image could not be saved (then the page has the
    missing_picture issue); table transcription is not required. Consumers
    access assets only through read_asset, and must persist retained artifacts themselves.
    """

    kind: ElementKind
    bbox: tuple[float, float, float, float] | None
    text: str | None
    asset_ref: str | None


@dataclass(frozen=True)
class PageQuality:
    """Recognition quality for every selected page, including missing ones.

    confidence is a measured [0, 1] recognition confidence, or None if unavailable; do not
    fabricate/compare scores across engines. issues contains engine-neutral diagnostic
    codes (e.g. missing_text, incomplete_layout), never document text or raw exceptions.
    missing means no recognized page; a genuinely blank recognized page is not missing.
    Only evidence decides whether to submit another recognition attempt.
    """

    status: QualityStatus
    confidence: float | None
    issues: tuple[str, ...]


@dataclass(frozen=True)
class OcrPage:
    """One zero-based physical page, with complete Markdown/LaTeX and ordered layout.

    No truncation or retrieval chunking. Missing pages have empty markdown/elements and
    quality.status=missing; their entry must not be omitted. A printed page label is not
    inferred from page_index and is outside this conversion interface.
    """

    page_index: int
    markdown: str
    elements: tuple[LayoutElement, ...]
    quality: PageQuality


@dataclass(frozen=True)
class BillingReceipt:
    """Read-only accounting snapshot from the access entry, never an OCR ledger.

    entry_refs are opaque references to durable billing entries for ALL paid invocations,
    including failed/partial ones. pending means amounts need reconciliation; unknown is
    never zero. settled means a final aggregate amount >= 0 and ISO-4217 currency are
    present (zero for confirmed no-charge). Amount/currency are both None while pending.
    OCR must durably record billing intent before any paid work and reconcile uncertain
    outcomes using the same entries, not issue duplicate charges. Pricing/limits belong
    to billing; callers neither calculate fees nor write spend.json.
    """

    state: Literal["pending", "settled"]
    entry_refs: tuple[str, ...]
    amount: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class OcrFailure:
    """Safe operational failure, also used by OcrError; contains no content or credentials.

    retryable means a NEW attempt may succeed after correcting the cause (quota, source,
    configuration, etc.); it never authorizes blind paid retries. A transport timeout may
    leave work running: first get the original request's state and reconcile accounting.
    """

    code: ErrorCode
    message: str
    retryable: bool


@dataclass(frozen=True)
class OcrResult:
    """Conversion snapshot, including quality and accounting even on partial failure.

    page_count is the total source physical page count (>0), not selected-page count.
    pages contains exactly the selected indexes in ascending order, with explicit missing
    entries. A result with missing pages belongs to a failed task; low/unmeasured confidence
    alone does not fail a task or trigger rescan. Low confidence is not relevance.
    Result retention is at least task retention; consumers own longer-lived persistence.
    """

    page_count: int
    pages: tuple[OcrPage, ...]
    billing: BillingReceipt


@dataclass(frozen=True)
class OcrTask:
    """Durable attempt snapshot, scoped to the originating billing context.

    request_id identifies the same attempt for submit/recognize/get. pending/parsing have
    result=None and failure=None. parsed requires a complete result and failure=None.
    failed requires failure; result may retain partial output. billing is always present,
    including rejected work, and equals result.billing when a result exists. Conversion
    can be terminal while billing is pending; later get calls may refresh billing only.
    expires_at is the earliest deletion time (UTC ISO-8601) for task/result/assets; None
    while nonterminal or accounting is pending. Terminal settled tasks are retained for
    seven days and stay readable until they are deleted; no nonterminal/unreconciled operation expires by itself. Any task goes
    earlier when its owner is deleted; the accounting record stays.
    """

    request_id: str
    state: OcrState
    result: OcrResult | None
    failure: OcrFailure | None
    billing: BillingReceipt
    expires_at: str | None


class OcrError(RuntimeError):
    """Interface/transport failure, not a returned terminal recognition failure.

    A provider supplies failure and, if acceptance may have occurred, request_id. Accepted
    recognition failures are returned as failed tasks instead. This exception NEVER proves
    no charge/work occurred: recover using the original request_id and billing_context.
    Fail-closed checks, malformed requests and unknown/expired assets also use this type.
    No engine exceptions or secret-bearing messages may escape this boundary.
    """

    failure: OcrFailure
    request_id: str | None

    def __init__(self, failure: OcrFailure, request_id: str | None = None) -> None:
        super().__init__(failure.message)
        self.failure = failure
        self.request_id = request_id


class OcrService(Protocol):
    """Single internal OCR port; two invocation forms, no engine or KB/student concepts.

    All methods may raise OcrError. Paid work requires access-entry permission/quota checks
    and durable accounting intent; if either is unavailable, do not start paid work.
    Persistence/idempotency must survive restart and concurrent submissions. Switching
    between recognize and submit with the same request must not duplicate conversion.
    Cancellation of an awaiting coroutine does not imply cancellation of paid work.
    """

    async def recognize(self, request: OcrRequest, *, timeout_s: float = 30.0) -> OcrTask:
        """Await a terminal task for a small page selection; not a blocking Python call.

        Provider checks documented immediate-call page/size limits before paid work;
        oversized selections fail with limit_exceeded (caller may choose submit).
        timeout_s must be positive. A wait timeout raises OcrError(timeout) with request_id;
        the durable operation remains queryable, so do not start another paid attempt.
        Returns parsed or failed, with identical accounting semantics to submit/get.
        """
        ...

    async def submit(self, request: OcrRequest, *, retry_of: str | None = None) -> OcrTask:
        """Durably accept a task and return promptly; does not wait for conversion.

        Existing keys replay their current snapshot, including terminal failures.
        Explicit retry uses a NEW request_id and retry_of referencing a failed, settled
        attempt in the same billing scope; get/reconcile the original before retrying.
        retry_of is part of the idempotency fingerprint and is not a request to overwrite
        old output. A retry rechecks access/quota and can incur a new charge. Invalid
        retry lineage fails before paid work; an attempt no longer stored does not block one.
        """
        ...

    async def get(self, request_id: str, *, billing_context: str) -> OcrTask:
        """Read status/result without starting conversion or generating OCR charges.

        Access is rechecked via the access entry; no caller may read another scope.
        Unknown, expired and inaccessible keys all raise OcrError(not_found).
        Transient lookup failure must not change the durable task to failed.
        """
        ...

    async def read_asset(self, request_id: str, asset_ref: str, *, billing_context: str) -> bytes:
        """Read an operation-scoped table/figure image without conversion/OCR charges.

        Same access/retention rules as get; unknown/expired/inaccessible refs yield
        not_found. Bytes are a PNG image in displayed page orientation. Reads do not
        invoke an engine, rescan a page, or access arbitrary filesystem paths/URLs.
        """
        ...
