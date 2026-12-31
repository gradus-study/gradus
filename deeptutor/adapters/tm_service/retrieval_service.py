"""Authorized retrieval orchestration for the tm-service bridge.

Text search returns explicit v2 execution outcomes. Completed weak KB matches may
use web recall; unavailable searches terminate without supplementation.

Figure-only selection for one blueprint step
(``FigureRetrievalRequest`` -> ``TmRetrievalService.handle_figures``).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections import OrderedDict
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal, Protocol, runtime_checkable

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from deeptutor.access.knowledge import resolve_for_rag
from deeptutor.core.errors import AccessError
from deeptutor.learning.qbank.material_roles import MaterialRoles
from deeptutor.services.rag.book_meta_index import BookMetaIndex
from deeptutor.services.rag.book_meta_publish import wire_bib
from deeptutor.services.rag.factory import LIBRARY_SEARCH_PROVIDER
from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.pipelines.library_search.config import (
    DEFAULT_RETRIEVAL_SCORE_TRACE_FILENAME,
    RETRIEVAL_SCORE_TRACE_ENV,
    LibrarySearchConfig,
    trace_enabled_from_env,
)
from deeptutor.services.rag.pipelines.library_search.discipline_filter import load_discipline_index
from deeptutor.services.rag.pipelines.library_search.figure_vision import FigureImageNormalizer
from deeptutor.services.rag.pipelines.library_search.figures import (
    CANDIDATE_CAP,
    CANDIDATES_MODE,
    DISCIPLINE_FIGURE_ROUTES,
    STEP_FIGURE_CAP,
    FigureCandidate,
    FigureChoice,
    resolve_discipline_route,
)
from deeptutor.services.rag.pipelines.library_search.intent import (
    IntentError,
    RetrievalIntent,
)
from deeptutor.services.rag.pipelines.library_search.row_scope import PageBounds, RowScope
from deeptutor.services.rag.service import RAGService
from deeptutor.services.rag.visual_assets import VisualAssetStore

from .contracts import FIGURES_SCHEMA_VERSION
from .intent_wire import RetrievalIntentWire
from .own_materials import OwnMaterials, find_own_materials, is_own, resolve_shared
from .retrieval_grant import GrantError, RetrievalGrant, RetrievalGrantVerifier
from .retrieval_purpose import KbPurposeResolution, KbPurposeResolver
from .retrieval_scope import InternalUserScope, ScopeError

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .retrieval_search_v6_contract import RetrievalSearchV6Request, RetrievalSearchV6Response


def _number_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class CourseBookOrdering:
    """Course-book preference: a 0.02 ordering boost within each discipline layer.

    The reported match score is never modified and no hit is removed.
    """

    @classmethod
    def order(
        cls,
        sources: Sequence[Mapping[str, Any]],
        book_keys: Sequence[Mapping[str, Any]] | None,
        *,
        kb_id: str = "",
        kb_name: str = "",
    ) -> list[dict[str, Any]]:
        """Stable re-rank of the returned hits with a small course-book preference.

        ``book_keys`` contains KB/document pairs. Unresolved legacy references
        receive no preference; a path alone cannot distinguish libraries.

        The boost only reorders inside the groups the pipeline already established.
        Those groups are read off the input order itself, never recomputed: a maximal
        run of rows sharing the same in-discipline/back-fill layer and the same
        windows-lead split (``order_with_windows``) is one group, and
        a hit never crosses a group boundary. So accepted windows stay ahead of the
        ordinary rows of their layer, the back-fill layer stays after the in-discipline
        layer, and rows without a rerank score stay last inside their group. With no
        mounted hit the input order is returned untouched.

        The boost never drops a hit, so a clearly more relevant book from outside the
        course is still returned and may still lead.
        """
        keys = {
            (str(book["kb_name"]), str(book["document_key"]))
            for book in (book_keys or ())
            if isinstance(book, Mapping)
            and book.get("kb_name")
            and book.get("document_key")
            and not book.get("unresolved")
        }
        if not keys:
            return [dict(source) for source in sources]

        def mounted(source: Mapping[str, Any]) -> bool:
            key = str(source.get("document_key") or source.get("source") or "").strip()
            source_kb = str(source.get("kb_name") or "").strip()
            if source_kb:
                names = {source_kb}
                if source_kb in {kb_name, kb_id.rsplit(":", 1)[-1]} and kb_id:
                    names.add(kb_id)
            else:
                names = {kb_id, kb_name} - {""}
            return bool(key) and any((name, key) in keys for name in names)

        if not any(mounted(source) for source in sources):
            return [dict(source) for source in sources]

        def key(item: tuple[int, Mapping[str, Any]]) -> tuple[Any, ...]:
            position, source = item
            relevance = _number_or_none(source.get("score"))
            mount_rank = 0 if mounted(source) else 1
            if relevance is None:
                return (1, 0, mount_rank, 0.0, position)
            # A book in scope only through an extra discipline label keeps its weight here.
            weight = _number_or_none(source.get("rank_weight"))
            relevance *= 1.0 if weight is None else weight
            return (0, -(relevance + (0.02 if mounted(source) else 0.0)), 0, 0, position)

        groups: list[list[tuple[int, Mapping[str, Any]]]] = []
        boundary: tuple[bool, bool] | None = None
        for position, source in enumerate(sources):
            # Layer first, then the windows-lead split, exactly as
            # order_with_windows emits them; a new group starts only where the input changes.
            group = (bool(source.get("backfill")), bool(source.get("window_of")))
            if group != boundary:
                groups.append([])
                boundary = group
            groups[-1].append((position, source))
        ordered: list[dict[str, Any]] = []
        for group in groups:
            ordered.extend(dict(source) for _position, source in sorted(group, key=key))
        return ordered


_DOC_EXTS = "pdf|epub|djvu|md|txt|docx|doc|pptx|html|htm|mobi|azw3|chm"
_EXT_RE = re.compile(r"\.(?:" + _DOC_EXTS + r")$", re.IGNORECASE)


def project_bib_fields(
    source_row: Mapping[str, Any],
    *,
    kb: str | None,
    document_key: str | None,
    index: BookMetaIndex | None,
) -> dict[str, Any]:
    """``book_title`` and (when a record exists) ``bib`` for one source or figure.

    ``book_title``: the bib ``display_label``, else ``""``; a trailing document extension is stripped. It is never taken from the
    row's ``title`` (a filename). ``bib`` is the wire form (no ``sources``, at most 3 authors, no
    authors for manuals/other). ``source_row`` is not modified.
    """
    key = str(document_key or "")
    bib = index.get(str(kb or ""), key) if (index is not None and kb and key) else None
    title = str(bib.get("display_label") or "") if bib else ""
    out: dict[str, Any] = {"book_title": _EXT_RE.sub("", title.strip()).strip()}
    if bib:
        out["bib"] = wire_bib(bib)
    return out


def final_not_web(figure: Mapping[str, Any]) -> bool:
    return str(figure.get("source_type") or figure.get("origin") or "") != "web"


class KbSearchPort(ABC):
    """Replaceable retrieval boundary used by orchestration tests."""

    @abstractmethod
    async def search(
        self,
        *,
        kb_name: str,
        query: str,
        top_k: int,
        intent: RetrievalIntent | None,
        **options: Any,
    ) -> dict[str, Any]:
        """``options``: optional ``exclude_chunk_ids`` and ``document_keys``; ``row_scope``
        (a ``RowScope``: answer material out, caller scope in) only when it filters something."""
        raise NotImplementedError

    async def search_own(
        self,
        *,
        query: str,
        libraries: Mapping[str, Path],
        intent: RetrievalIntent | None,
        exclude_chunk_ids: Sequence[str] = (),
        held_hashes: Collection[str] = (),
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Search only the student's own libraries (reference to folder).

        ``held_hashes``: the texts of ``exclude_chunk_ids``. What was found when ``timeout``
        seconds end is returned, if need be without a score.
        """
        raise NotImplementedError


class KbAccessDenied(Exception):
    """The current user cannot access the requested knowledge base."""


class KbProviderUnsupported(Exception):
    """The requested knowledge base is not backed by ``library_search``."""


class LibrarySearchKbSearcher(KbSearchPort):
    """Resolve access and invoke a KB's real ``library_search`` provider."""

    async def search(
        self,
        *,
        kb_name: str,
        query: str,
        top_k: int,
        intent: RetrievalIntent | None,
        **options: Any,
    ) -> dict[str, Any]:
        """``options``: ``exclude_chunk_ids`` and ``document_keys``, and ``row_scope`` (only when sent)."""
        try:
            # The access check may be remote; keep it off the event loop.
            resource = await asyncio.to_thread(resolve_for_rag, kb_name)
        except AccessError:
            raise KbAccessDenied from None
        if resource is None:
            raise KbAccessDenied

        rag_service = RAGService(kb_base_dir=str(resource.base_dir))
        if rag_service._resolve_provider(resource.name) != LIBRARY_SEARCH_PROVIDER:
            raise KbProviderUnsupported
        return await rag_service.search(
            query,
            resource.name,
            top_k=top_k,
            intent=intent,
            # The adapter reads the trace; the endpoint projection drops it.
            keep_retrieval_trace=trace_enabled_from_env(),
            **{
                key: value
                for key, value in options.items()
                if key
                in (
                    "exclude_chunk_ids",
                    "exclude_asset_ids",
                    "document_keys",
                    "row_scope",
                    "learner_hint",
                    "discipline",
                    "own_libraries",
                    "held_hashes",
                )
            },
        )

    async def search_own(
        self,
        *,
        query: str,
        libraries: Mapping[str, Path],
        intent: RetrievalIntent | None,
        exclude_chunk_ids: Sequence[str] = (),
        held_hashes: Collection[str] = (),
        timeout: float | None = None,
    ) -> dict[str, Any]:
        base = str(next(iter(libraries.values())).parent)
        pipeline = RAGService(kb_base_dir=base)._get_pipeline(LIBRARY_SEARCH_PROVIDER)
        return await pipeline.search_own_libraries(
            query,
            libraries,
            intent=intent,
            exclude_chunk_ids=exclude_chunk_ids,
            held_hashes=held_hashes,
            timeout=timeout,
        )


class FigureSearchPort(ABC):
    """Replaceable figure-selection boundary used by orchestration tests."""

    @abstractmethod
    async def select(
        self,
        *,
        kb_name: str,
        query: str,
        step_text: str,
        ref_chunk_ids: list[str],
        discipline_route: str | None,
        mode: str = "select",
    ) -> dict[str, Any]:
        raise NotImplementedError


class LibrarySearchFigureSearcher(FigureSearchPort):
    """Resolve access and run a KB's ``library_search`` step figure selection."""

    async def select(
        self,
        *,
        kb_name: str,
        query: str,
        step_text: str,
        ref_chunk_ids: list[str],
        discipline_route: str | None,
        mode: str = "select",
    ) -> dict[str, Any]:
        try:
            # The access check may be remote; keep it off the event loop.
            resource = await asyncio.to_thread(resolve_for_rag, kb_name)
        except AccessError:
            raise KbAccessDenied from None
        if resource is None:
            raise KbAccessDenied
        rag_service = RAGService(kb_base_dir=str(resource.base_dir))
        if rag_service._resolve_provider(resource.name) != LIBRARY_SEARCH_PROVIDER:
            raise KbProviderUnsupported
        pipeline = rag_service._get_pipeline(LIBRARY_SEARCH_PROVIDER)
        return await pipeline.select_step_figures(
            kb_name=resource.name,
            query=query,
            step_text=step_text,
            ref_chunk_ids=list(ref_chunk_ids),
            discipline_route=discipline_route,
            cap=CANDIDATE_CAP if mode == CANDIDATES_MODE else STEP_FIGURE_CAP,
            mode=mode,
        )


class CourseBookLookup(Protocol):
    """The mounted book keys of the course a teaching turn runs under."""

    def books_for_turn(self, turn_id: str, session_id: str = "") -> Sequence[Mapping[str, Any]]:
        """``session_id`` names the bound course while the turn has no academic record."""
        ...


class CourseStoreBookLookup:
    """Production ``CourseBookLookup``: ``course.books`` of the turn's bound course.

    Learning events project ``tm_turn_records``; before the first one, the session's
    binding names the course. An unbound turn, a learner without a store, or any read
    error reads as "no mounted books": the boost is an ordering preference and never
    fails a retrieval.

    A turn's books do not change while it runs, so the answer is cached per ``turn_id``
    in a small bounded LRU. The store read uses a sub-second busy timeout: a writer
    holding the course database must not consume the retrieval budget.
    """

    CACHE_ENTRIES = 64
    READ_BUSY_TIMEOUT_MS = 500

    def __init__(
        self,
        *,
        max_entries: int = CACHE_ENTRIES,
        busy_timeout_ms: int = READ_BUSY_TIMEOUT_MS,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._busy_timeout_ms = max(0, min(int(busy_timeout_ms), 1000))
        self._cache: OrderedDict[str, tuple[dict[str, Any], ...]] = OrderedDict()
        self._lock = threading.Lock()

    def _cached(self, turn: str) -> tuple[dict[str, Any], ...] | None:
        with self._lock:
            books = self._cache.get(turn)
            if books is not None:
                self._cache.move_to_end(turn)
            return books

    def _remember(self, turn: str, books: Sequence[dict[str, Any]]) -> None:
        with self._lock:
            self._cache[turn] = tuple(books)
            self._cache.move_to_end(turn)
            while len(self._cache) > self._max_entries:
                self._cache.popitem(last=False)

    def books_for_turn(self, turn_id: str, session_id: str = "") -> list[dict[str, Any]]:
        turn = str(turn_id or "").strip()
        if not turn:
            return []
        cached = self._cached(turn)
        if cached is not None:
            return list(cached)
        try:
            from deeptutor.learning.course_store import CourseStore
            from deeptutor.learning.storage import LearningStore

            # A learner who never opened a topic has no store and nothing to boost.
            # Otherwise open the resolved V2 root with ``initialize=False`` (no V1→V2
            # migration, no migration locks, no schema writes) and wait at most
            # READ_BUSY_TIMEOUT_MS for a writer.
            db_path = LearningStore.default_db_path()
            books = (
                CourseStore(LearningStore(root=db_path.parent, initialize=False)).books_for_turn(
                    turn, busy_timeout_ms=self._busy_timeout_ms, session_id=session_id
                )
                if db_path.exists()
                else []
            )
        except Exception as exc:  # noqa: BLE001 - the boost never breaks retrieval
            logger.info(
                "course book lookup failed for turn %s (%s)",
                turn,
                type(exc).__name__,
            )
            # Negative-cache the failure for this turn so locked DB reads don't
            # repeat the busy-timeout wait on subsequent retrieval calls.
            # Trade-off: a transient lock or read error disables the boost for
            # the rest of this turn rather than retrying on later calls.
            self._remember(turn, ())
            return []
        self._remember(turn, books)
        return list(books)


class RetrievalHttpError(Exception):
    """A safe public HTTP error returned by the internal endpoint."""

    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


class RetrievalErrorMapper:
    """Map explicit pipeline failures without converting them into empty success."""

    _DIRECT = {
        "judge_not_configured": (503, "Retrieval judge is not configured"),
        "search_timeout": (504, "Retrieval search timed out"),
        "fts_query_failed": (500, "Full-text search failed"),
    }
    _REINDEX = {
        "fts_index_missing",
        "fts_coverage_incomplete",
        "fts_schema_mismatch",
        "fts_unsupported_layout",
    }

    def map_result(self, result: dict[str, Any]) -> RetrievalHttpError | None:
        error_type = result.get("error_type")
        if bool(result.get("needs_reindex")) or (
            isinstance(error_type, str) and error_type in self._REINDEX
        ):
            code = error_type if isinstance(error_type, str) and error_type else "needs_reindex"
            return RetrievalHttpError(409, code, "Knowledge base must be reindexed")
        if isinstance(error_type, str) and error_type in self._DIRECT:
            status, message = self._DIRECT[error_type]
            return RetrievalHttpError(status, error_type, message)
        if error_type is not None:
            return RetrievalHttpError(500, "retrieval_failed", "Retrieval failed")
        return None


class RetrievalScope(BaseModel):
    """Optional hard filter of one search (closed).

    ``document_ids``: only these documents (empty: all). ``page_index_start`` / ``page_index_end``: inclusive
    0-based physical page indexes (the ``page_index`` of ``sources[]``); either bound needs exactly one document id,
    and both together need start <= end. ``exclude_document_ids``: never these documents. With a scope present the
    search never falls back to the tree or the web and never widens itself: no match is an empty result.
    """

    model_config = ConfigDict(extra="forbid")

    document_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        default_factory=list, max_length=50
    )
    page_index_start: StrictInt | None = Field(default=None, ge=0)
    page_index_end: StrictInt | None = Field(default=None, ge=0)
    exclude_document_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        default_factory=list, max_length=50
    )

    @model_validator(mode="after")
    def _page_bounds(self) -> RetrievalScope:
        if self.page_index_start is not None or self.page_index_end is not None:
            if len(set(self.document_ids)) != 1:
                raise ValueError("page bounds need exactly one document id")
            if (
                self.page_index_start is not None
                and self.page_index_end is not None
                and self.page_index_start > self.page_index_end
            ):
                raise ValueError("page_index_start must be <= page_index_end")
        return self

    def row_scope(self) -> RowScope:
        bounds = (
            PageBounds(self.document_ids[0], self.page_index_start, self.page_index_end)
            if self.page_index_start is not None or self.page_index_end is not None
            else None
        )
        return RowScope(
            exclude_documents=frozenset(self.exclude_document_ids),
            documents=frozenset(self.document_ids) if self.document_ids else None,
            page_bounds=bounds,
        )


class LearnerHint(BaseModel):
    """The learner's discipline profile, a preference for the query writer's scope (never a filter)."""

    model_config = ConfigDict(extra="ignore")

    learned_disciplines: list[Annotated[str, Field(max_length=64)]] = Field(
        default_factory=list, max_length=20
    )


class DisciplineVerdict(BaseModel):
    """The discipline the caller decided once for this turn (shared by search and figures).

    ``source`` says how it was decided: ``course`` (frozen from the bound course), ``jev`` (a model choice),
    ``keyword`` (keyword fallback) or ``none`` (undecided, e.g. low confidence: the receiver decides itself,
    exactly as when the field is missing). ``sub`` is a medical sub-discipline and only valid with ``main=medical``.
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"sub": {"not": {"type": "null"}}}, "required": ["sub"]},
                    "then": {"properties": {"main": {"const": "medical"}}},
                }
            ]
        },
    )

    main: Literal["math", "cs", "engineering", "physics", "chemistry", "medical", "other"]
    sub: Literal["physiology", "molecular", "clinical", "anatomy", "evidence"] | None = None
    source: Literal["course", "jev", "keyword", "none"]
    confidence: float | None = Field(default=None, ge=0, le=1)

    @field_validator("confidence", mode="before")
    @classmethod
    def _reject_bool_and_nonfinite_confidence(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("confidence must be a finite number, not a boolean")
        if isinstance(value, (int, float)) and not math.isfinite(value):
            raise ValueError("confidence must be finite")
        return value

    @model_validator(mode="after")
    def _sub_only_medical(self) -> DisciplineVerdict:
        if self.sub is not None and self.main != "medical":
            raise ValueError("sub is only valid with main=medical")
        return self

    @property
    def decided(self) -> bool:
        return self.source != "none"


class SearchRequestFields(BaseModel):
    """Validated wire body for the internal retrieval endpoint.

    ``intent`` is the named wire object (``RetrievalIntentWire``: three keys, unknown keys tolerated); the
    pipeline's ``RetrievalIntent`` still decides semantic validity.
    """

    model_config = ConfigDict(extra="forbid")

    # Declared here so that the property keeps its place in the schema when the version overrides it.
    schema_version: str
    grant: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    workspace: str = ""
    turn_id: str = Field(min_length=1)
    kb_names: list[str]
    query: str
    intent: RetrievalIntentWire | None = None
    top_k: StrictInt | None = None
    # Optional, for a need_more round: chunk ids the caller already holds, and the
    # books of its first retrieval (passed to the provider as ``document_ids``).
    # ``prefer_document_ids`` is a preference: an empty scoped result falls back to the unscoped search.
    exclude_chunk_ids: list[Annotated[str, Field(max_length=256)]] | None = Field(
        default=None,
        max_length=200,
        description=(
            "Chunk ids of all material this turn already gave, web pages and the members of a "
            "merged row included. They and copies of their text are left out before the match is "
            "judged."
        ),
    )
    exclude_asset_ids: list[Annotated[str, Field(max_length=256)]] | None = Field(
        default=None,
        max_length=200,
        description="Asset ids of the figures this turn already gave; copies of them stay out too.",
    )
    prefer_document_ids: list[Annotated[str, Field(max_length=256)]] | None = Field(
        default=None, max_length=50
    )
    # Optional hard filter (``RetrievalScope``). With a scope, ``prefer_document_ids`` only orders the search inside
    # it: preferred keys outside the scope are ignored, and the retry without the preference stays in the scope.
    scope: RetrievalScope | None = None
    # Optional: the learner's discipline profile; only a preference for the discipline scope
    # the query writer picks each round. Without it the writer picks freely.
    learner_hint: LearnerHint | None = None
    # Optional: the discipline decided once per turn by the caller. ``source`` course, jev or
    # keyword: the query writer no longer chooses ``main`` (it only picks ``fine`` under it) and the book-fit
    # question judges against ``main``. ``source=none`` or a missing field leaves the choice to the query writer.
    discipline: DisciplineVerdict | None = None

    @field_validator("query")
    @classmethod
    def _non_empty_query(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("query must not be empty")
        return normalized


class FigureRetrievalRequest(BaseModel):
    """Wire body of ``POST /internal/tm/retrieval/figures``."""

    model_config = ConfigDict(extra="forbid")

    # Contract version: missing reads as the current one; another string is 400 unsupported_schema_version, a non-string
    # is 400 bad_request.
    schema_version: Literal["dt.retrieval_figures.v4"] = FIGURES_SCHEMA_VERSION
    grant: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    workspace: str = ""
    turn_id: str = Field(min_length=1)
    kb_names: list[str]
    query: str
    step_text: str
    # Ordered blueprint refs; refs[0] is the anchor of the same-book rule.
    ref_chunk_ids: list[str] = Field(min_length=1, max_length=16)
    # Optional: the discipline decided once per turn. Main picks the figure route
    # (math, engineering/cs, physics, medical/chemistry -> medicine); ``other`` selects no figures. ``source=none``
    # or a missing field falls back to the classifier.
    discipline: DisciplineVerdict | None = None
    # Optional figure images for the writer (off by default).
    include_images: bool = False
    image_max_side: int = Field(default=1024, ge=256, le=1568)
    # ``candidates`` returns the step's coarse candidates (filters and image
    # dedupe; no JEV, no borrowing, at most 4) so the tutor's planner chooses; ``select`` is the JEV pick.
    mode: Literal["select", "candidates"]

    @field_validator("query")
    @classmethod
    def _non_empty_query(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("query must not be empty")
        return normalized

    @field_validator("ref_chunk_ids")
    @classmethod
    def _non_empty_refs(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if not cleaned or any(not item for item in cleaned):
            raise ValueError("ref_chunk_ids must be non-empty strings")
        return cleaned


# Same set as ``LibrarySearchPipeline.CONCEPT_ACTIVE_STATUSES`` (kept equal by a test).
CONCEPT_ACTIVE_STATUSES = frozenset({"used", "fallback_split"})
FIGURE_PAGE_CONTEXT_CHARS = 300
NON_EXPLICIT_OCCURRENCE = 1 << 30
# Writer images per figure response and per image (encoded bytes).
FIGURE_IMAGE_LIMIT = 2
FIGURE_IMAGE_MAX_BYTES = 1024 * 1024


@runtime_checkable
class FigureImageSource(Protocol):
    """Raw image bytes of one selected figure, or ``None``."""

    def load(self, kb_name: str, candidate: FigureCandidate) -> bytes | None: ...


class VisualAssetFigureImageSource:
    """Production ``FigureImageSource``: verified bytes from the KB's ``VisualAssetStore``.

    Called inside the request's user scope after the KB route was authorized; the KB is
    resolved again without a usage audit. Every failure is ``None`` (a fallback); bytes
    are never logged.
    """

    def load(self, kb_name: str, candidate: FigureCandidate) -> bytes | None:
        try:
            from deeptutor.access.knowledge import resolve_kb

            resource = resolve_kb(str(kb_name), require_write=False)
            kb_dir = resolve_kb_dir(
                str(resource.base_dir), str(getattr(resource, "name", "") or kb_name)
            )
            row = {
                "mime_type": getattr(candidate, "mime_type", None),
                "size": getattr(candidate, "size", None),
                "image_sha256": getattr(candidate, "image_sha256", None),
            }
            loaded = VisualAssetStore(kb_dir).read(str(candidate.asset_id), row=row)
        except Exception as exc:  # noqa: BLE001 - one unreadable image is a fallback
            logger.info("figure image unavailable (%s)", type(exc).__name__)
            return None
        if loaded is None:
            return None
        _record, data = loaded
        return data


def figure_image_payload(data: bytes | None, *, max_side: int) -> dict[str, Any] | None:
    """``{format, data_base64, width, height, encoded_size}`` or ``None``."""
    if not data:
        return None
    asset = FigureImageNormalizer.normalize(
        bytes(data), max_side=max_side, max_bytes=FIGURE_IMAGE_MAX_BYTES
    )
    if asset is None:
        return None
    if asset.encoded_size > FIGURE_IMAGE_MAX_BYTES or max(asset.width, asset.height) > max_side:
        return None
    if asset.width <= 0 or asset.height <= 0:
        return None
    return {
        "format": asset.image_format,
        "data_base64": asset.data_base64,
        "width": asset.width,
        "height": asset.height,
        "encoded_size": asset.encoded_size,
    }


def attach_figure_images(
    figures: Sequence[dict[str, Any]],
    chosen: Sequence[FigureCandidate],
    *,
    kb_name: str,
    source: FigureImageSource | None,
    max_side: int,
) -> int:
    """Set ``figure["image"]`` on every figure; return the fallback count.

    Only the first ``FIGURE_IMAGE_LIMIT`` figures are attempted; later ones get ``None``
    and are not counted. A missing source, empty bytes, a source error,
    a normalizer failure or an oversized result is one fallback.
    """
    fallbacks = 0
    for index, figure in enumerate(figures):
        if index >= FIGURE_IMAGE_LIMIT:
            figure["image"] = None
            continue
        image: dict[str, Any] | None = None
        candidate = chosen[index] if index < len(chosen) else None
        if source is not None and candidate is not None:
            try:
                data = source.load(kb_name, candidate)
            except Exception as exc:  # noqa: BLE001 - one unreadable image is a fallback
                logger.info("figure image source failed (%s)", type(exc).__name__)
                data = None
            image = figure_image_payload(data, max_side=max_side)
        if image is None:
            fallbacks += 1
        figure["image"] = image
    return fallbacks


def project_figure_response(
    choice: FigureChoice,
    *,
    labels: Sequence[str],
    route: str,
    ref_chunk_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The figure endpoint's public payload (no judge diagnostics).

    With ``ref_chunk_ids`` (the endpoint always passes them) every figure also
    carries ``for_chunk_ids`` (its chunks that are in ``ref_chunk_ids``, candidate order),
    ``page_context`` (first 300 characters), ``visual_kind`` and ``explicit_occurrence``
    (a bool: the label was cited explicitly). Without them the projection has none of these.
    """
    refs = {str(ref) for ref in ref_chunk_ids} if ref_chunk_ids is not None else None
    figures: list[dict[str, Any]] = []
    for index, candidate in enumerate(choice.chosen):
        probability = choice.probabilities[index] if index < len(choice.probabilities) else None
        borrowed = candidate.asset_id in choice.borrowed_asset_ids
        figures.append(
            {
                "asset_id": candidate.asset_id,
                "source_identity": "public_library",
                "material_role": "none",
                "document_key": candidate.document_key,
                "page": candidate.page,
                "label": candidate.figure_label,
                "caption": (getattr(candidate, "bound_caption", "") or candidate.caption),
                "probability": (round(float(probability), 4) if probability is not None else None),
                "origin": candidate.origin,
                "forced": candidate.asset_id in choice.forced_asset_ids,
                "borrowed": borrowed,
                # Another book's figure number is never cited.
                "cite_label": not borrowed,
                # Filled from the library's bibliography by ``project_bib_fields``; never a filename.
                "book_title": "",
                "image_sha256": str(getattr(candidate, "image_sha256", None) or ""),
                **(
                    {
                        "for_chunk_ids": [
                            str(chunk_id)
                            for chunk_id in (getattr(candidate, "for_chunk_ids", None) or [])
                            if str(chunk_id) in refs
                        ],
                        "page_context": str(getattr(candidate, "page_context", "") or "")[
                            :FIGURE_PAGE_CONTEXT_CHARS
                        ],
                        "visual_kind": str(getattr(candidate, "visual_kind", "") or ""),
                        "explicit_occurrence": int(
                            getattr(candidate, "explicit_occurrence", NON_EXPLICIT_OCCURRENCE)
                        )
                        < NON_EXPLICIT_OCCURRENCE,
                    }
                    if refs is not None
                    else {}
                ),
            }
        )
    return {
        "status": choice.status,
        "figures": figures,
        "discipline": {"labels": [str(label) for label in labels], "route": str(route)},
        "viz_suggested": bool(choice.viz_suggested),
    }


class RetrievalScoreTrace:
    """Opt-in per-turn retrieval score trace (JSON lines, metadata only).

    ``DEEPTUTOR_RETRIEVAL_SCORE_TRACE=1`` enables one line per retrieval
    request. ``DEEPTUTOR_RETRIEVAL_SCORE_TRACE_PATH`` overrides the file; the
    default is ``<user data>/logs/retrieval_scores.jsonl``.

    The record carries ids and metadata only: never chunk/page text, captions,
    snippets or answer material. A write failure is logged once per target
    and never breaks retrieval.
    """

    DEFAULT_FILENAME = DEFAULT_RETRIEVAL_SCORE_TRACE_FILENAME
    _write_lock = threading.Lock()
    _failure_lock = threading.Lock()
    _logged_failures: set[str] = set()

    def __init__(
        self,
        config: LibrarySearchConfig | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._clock = clock

    def enabled(self) -> bool:
        """Whether the switch is on; a broken config reads as off."""
        if self._config is not None:
            return bool(self._config.retrieval_score_trace)
        try:
            # Default off: avoid parsing the whole library-search config per request.
            return os.environ.get(RETRIEVAL_SCORE_TRACE_ENV) == "1"
        except Exception as exc:  # noqa: BLE001 - diagnostics never break retrieval
            self._log_failure("config", exc)
            return False

    def record(
        self,
        *,
        query: str,
        turn_id: str | None,
        intent: RetrievalIntent | None,
        requested_top_k: int,
        result: Mapping[str, Any],
        sources: Sequence[Mapping[str, Any]],
        final: str,
        levels: Sequence[Mapping[str, Any]],
        warnings: Sequence[str],
        kb_top_rerank_score_value: float | None,
        degraded_before_web: bool,
        book_titles: Mapping[str, str] | None = None,
        doc_disciplines: Mapping[str, str] | None = None,
        request_id: str | None = None,
    ) -> None:
        """Append one metadata record; every failure is swallowed."""
        try:
            settings = self._settings()
            if not settings.retrieval_score_trace:
                return
        except Exception as exc:  # noqa: BLE001 - diagnostics never break retrieval
            self._log_failure("config", exc)
            return
        try:
            payload = self._payload(
                query=query,
                turn_id=turn_id,
                request_id=request_id,
                intent=intent,
                requested_top_k=requested_top_k,
                result=result,
                sources=sources,
                final=final,
                levels=levels,
                warnings=warnings,
                kb_top_rerank_score_value=kb_top_rerank_score_value,
                degraded_before_web=degraded_before_web,
                book_titles=book_titles or {},
                doc_disciplines=doc_disciplines or {},
            )
            self._append(settings, payload)
        except Exception as exc:  # noqa: BLE001 - diagnostics never break retrieval
            try:
                key = str(self._path(settings))
            except Exception:  # noqa: BLE001 - the path itself is the failure
                key = "write"
            self._log_failure(key, exc)

    def _settings(self) -> LibrarySearchConfig:
        if self._config is not None:
            return self._config
        return LibrarySearchConfig.from_env()

    def _path(self, settings: LibrarySearchConfig) -> Path:
        raw = str(settings.retrieval_score_trace_path or "").strip()
        if raw:
            return Path(raw).expanduser()
        try:
            from deeptutor.services.path_service import get_path_service

            base = get_path_service().get_logs_dir()
        except Exception:  # noqa: BLE001 - the historical default remains usable
            base = Path("data/user/logs")
        return Path(base) / self.DEFAULT_FILENAME

    def _append(self, settings: LibrarySearchConfig, payload: Mapping[str, Any]) -> None:
        path = self._path(settings)
        line = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        with self._write_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.write("\n")

    def _payload(
        self,
        *,
        query: str,
        turn_id: str | None,
        request_id: str | None,
        intent: RetrievalIntent | None,
        requested_top_k: int,
        result: Mapping[str, Any],
        sources: Sequence[Mapping[str, Any]],
        final: str,
        levels: Sequence[Mapping[str, Any]],
        warnings: Sequence[str],
        kb_top_rerank_score_value: float | None,
        degraded_before_web: bool,
        book_titles: Mapping[str, str],
        doc_disciplines: Mapping[str, str],
    ) -> dict[str, Any]:
        retrieval = self._mapping(result.get("retrieval"))
        qgate = self._mapping(retrieval.get("qgate"))
        discipline = self._mapping(retrieval.get("discipline_filter"))
        required_types = (
            [str(label) for label in intent.required_types]
            if intent is not None
            else [str(label) for label in (qgate.get("required_types") or [])]
        )
        threshold = _number_or_none(qgate.get("threshold"))
        threshold = 0.0 if threshold is None else threshold
        labels = [
            str(label) for label in (discipline.get("disciplines") or []) if str(label).strip()
        ]
        return {
            "timestamp": datetime.fromtimestamp(
                self._clock(),
                tz=timezone.utc,
            ).isoformat(),
            "request_id": request_id,
            "turn_id": turn_id,
            "query": str(query),
            "requested_types": required_types,
            "intent": intent.to_public() if intent is not None else None,
            "discipline_route": resolve_discipline_route(labels),
            "discipline_labels": labels,
            "discipline_status": str(discipline.get("status") or ""),
            "discipline_rounds": [
                dict(entry)
                for entry in (retrieval.get("discipline_rounds") or [])
                if isinstance(entry, Mapping)
            ],
            "top_k": int(requested_top_k),
            "candidates": [
                self._candidate(
                    row,
                    threshold=threshold,
                    required_types=required_types,
                    book_titles=book_titles,
                    doc_disciplines=doc_disciplines,
                )
                for row in self._candidate_rows(result, sources)
            ],
            "kb_top_rerank_score": _number_or_none(kb_top_rerank_score_value),
            "qgate_status": self._qgate_status(qgate),
            "degrade_decision": (
                "D161" if degraded_before_web else ("D150" if final == "kb_degraded" else "none")
            ),
            "web_attempted": self._web_attempted(levels),
            "warnings": [str(item) for item in warnings if item],
            "level": str(final),
            "levels": [
                {
                    "level": str(level.get("level") or ""),
                    "status": str(level.get("status") or ""),
                    "reason": str(level.get("reason") or ""),
                    "seconds": max(0.0, float(level.get("seconds") or 0.0)),
                }
                for level in levels
                if isinstance(level, Mapping)
            ],
        }

    @classmethod
    def _candidate(
        cls,
        row: Mapping[str, Any],
        *,
        threshold: float,
        required_types: Sequence[str],
        book_titles: Mapping[str, str],
        doc_disciplines: Mapping[str, str],
    ) -> dict[str, Any]:
        labels = [str(label) for label in (row.get("chunk_types") or []) if str(label).strip()]
        chunk_type = row.get("chunk_type")
        if chunk_type is None and labels:
            chunk_type = labels[0]
        key = str(row.get("document_key") or "")
        relevance = _number_or_none(row.get("score"))
        qgate_pass = relevance is not None and relevance >= threshold
        return {
            "chunk_id": str(row.get("chunk_id") or ""),
            "document_key": key,
            "book_title": str(row.get("book_title") or book_titles.get(key) or ""),
            "doc_discipline_label": str(
                row.get("doc_discipline_label")
                or row.get("doc_discipline")
                or doc_disciplines.get(key)
                or ""
            ),
            "chunk_type": None if chunk_type is None else str(chunk_type),
            "chunk_types": labels,
            "score": relevance,
            "qgate_pass": qgate_pass,
            "backfill": bool(row.get("backfill")),
        }

    @classmethod
    def _candidate_rows(
        cls,
        result: Mapping[str, Any],
        sources: Sequence[Mapping[str, Any]],
    ) -> list[Mapping[str, Any]]:
        pools = [
            result.get("sources"),
            sources,
        ]
        rows: list[Mapping[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for pool in pools:
            if not isinstance(pool, Sequence) or isinstance(pool, (str, bytes)):
                continue
            for row in pool:
                if not isinstance(row, Mapping):
                    continue
                if not row.get("chunk_id") and not row.get("document_key"):
                    # Web and other non-KB rows carry no J score or chunk identity.
                    continue
                key = (
                    str(row.get("chunk_id") or ""),
                    str(row.get("document_key") or ""),
                )
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        return rows

    @staticmethod
    def _mapping(value: Any) -> Mapping[str, Any]:
        return value if isinstance(value, Mapping) else {}

    @staticmethod
    def _qgate_status(qgate: Mapping[str, Any]) -> str:
        status = str(qgate.get("status") or "").strip().lower()
        return status if status in {"passed", "failed", "unavailable"} else "passed"

    @staticmethod
    def _web_attempted(levels: Sequence[Mapping[str, Any]]) -> bool:
        return any(
            str(level.get("level") or "") == "web"
            and str(level.get("status") or "").strip().lower() != "skipped"
            for level in levels
            if isinstance(level, Mapping)
        )

    @classmethod
    def _log_failure(cls, key: str, exc: BaseException) -> None:
        with cls._failure_lock:
            if key in cls._logged_failures:
                return
            cls._logged_failures.add(key)
        logger.warning(
            "retrieval score trace failed for %s (%s); retrieval continues",
            key or "unknown",
            type(exc).__name__,
        )


class TmRetrievalService:
    """Verify, authorize, scope, search, and map one retrieval request."""

    _DEADLINE_ENV = "DEEPTUTOR_TM_FALLBACK_DEADLINE_SECONDS"
    _WEB_DEADLINE_ENV = "DEEPTUTOR_TM_FALLBACK_WEB_SECONDS"

    def __init__(
        self,
        verifier: RetrievalGrantVerifier,
        searcher: KbSearchPort,
        clock=time.time,
        figure_searcher: FigureSearchPort | None = None,
        bib_index: BookMetaIndex | None = None,
        *,
        figure_image_source: FigureImageSource | None = None,
        score_trace: RetrievalScoreTrace | None = None,
        course_books: CourseBookLookup | None = None,
        find_own_materials: Callable[[], OwnMaterials] = find_own_materials,
    ) -> None:
        self._find_own_materials = find_own_materials
        # None means every attempted figure image is a fallback.
        self._figure_image_source = figure_image_source
        # Mounted course books earn an ordering boost; no course means no change.
        self._course_books = course_books or CourseStoreBookLookup()
        self._bib_index = bib_index
        self._bib_indexes: dict[tuple[str, str], tuple[BookMetaIndex | None, str]] = {}
        self._bib_lock = threading.Lock()
        self._verifier = verifier
        self._searcher = searcher
        self._clock = clock
        self._held_passages: OrderedDict[tuple[str, str, str, str], str] = OrderedDict()
        self._held_passages_lock = threading.Lock()
        self._score_trace = score_trace or RetrievalScoreTrace()
        self._error_mapper = RetrievalErrorMapper()
        self._figure_searcher = figure_searcher or LibrarySearchFigureSearcher()

    def _trace_doc_disciplines(
        self,
        kb_name: str | None,
        resource: Any | None,
    ) -> dict[str, str]:
        """``document_key -> discipline`` for the score trace; metadata only, never raises."""
        try:
            if resource is None:
                return {}
            kb_dir = resolve_kb_dir(
                str(resource.base_dir),
                str(getattr(resource, "name", "") or kb_name or ""),
            )
            inverted: dict[str, str] = {}
            for label, keys in load_discipline_index(kb_dir, include_also_labels=False).items():
                for key in keys:
                    inverted.setdefault(str(key), str(label))
            return inverted
        except Exception:  # noqa: BLE001 - diagnostics never break retrieval
            return {}

    def _book_index(
        self, kb_name: str | None = None, resource: Any | None = None
    ) -> tuple[BookMetaIndex | None, str | None]:
        """``(index, kb directory name)`` for a knowledge base.

        An injected ``bib_index`` always wins. Otherwise the index comes from the resource the
        handler already resolved (its ``base_dir`` and ``name``): the KB is never resolved a second
        time. Only without a resource (should not happen in the handlers) the KB is resolved without
        a usage audit. One index per base directory is created lazily; a failure is negative-cached
        per ``(kb_name, base_dir)`` and logged once. Never raises.
        """
        if self._bib_index is not None:
            return self._bib_index, (str(getattr(resource, "name", "") or "") or kb_name)
        if resource is None and not kb_name:
            return None, kb_name
        key: tuple[str, str] = (str(kb_name or ""), "")
        try:
            if resource is None:
                with self._bib_lock:
                    failed = self._bib_indexes.get(("fallback", str(kb_name)))
                if failed is not None and failed[0] is None:
                    return None, kb_name
                from deeptutor.access.knowledge import resolve_kb

                resource = resolve_kb(str(kb_name), require_write=False)
            base = str(resource.base_dir)
            name = str(getattr(resource, "name", "") or kb_name or "")
            key = (str(kb_name or name), base)
        except Exception as exc:  # noqa: BLE001 - optional metadata
            with self._bib_lock:
                if ("fallback", str(kb_name)) not in self._bib_indexes:
                    self._bib_indexes[("fallback", str(kb_name))] = (
                        None,
                        f"{type(exc).__name__}: {exc}",
                    )
                    logger.warning(
                        "book metadata unavailable for kb %r: %s: %s",
                        kb_name,
                        type(exc).__name__,
                        exc,
                    )
            return None, kb_name
        with self._bib_lock:
            cached = self._bib_indexes.get(key)
            if cached is None:
                try:
                    cached = (BookMetaIndex(base), "")
                except Exception as exc:  # noqa: BLE001
                    cached = (None, f"{type(exc).__name__}: {exc}")
                    logger.warning(
                        "book metadata index failed for kb %r (%s): %s", kb_name, base, exc
                    )
                self._bib_indexes[key] = cached
        return cached[0], name

    def _figure_with_bib(
        self, figure: Mapping[str, Any], kb_name: str | None, resource: Any | None = None
    ) -> dict[str, Any]:
        item = dict(figure)
        document_key = item.get("document_key") or item.get("source_document_key")
        if final_not_web(item) and document_key:
            item.update(self._project(item, kb_name, document_key, resource))
        return item

    def _project(
        self,
        row: Mapping[str, Any],
        kb_name: str | None,
        document_key: Any,
        resource: Any | None = None,
    ) -> dict[str, Any]:
        index, name = self._book_index(kb_name, resource)
        return project_bib_fields(row, kb=name, document_key=document_key, index=index)

    async def handle_figures(self, request_body: FigureRetrievalRequest) -> dict[str, Any]:
        """Same grant, scope and error envelope as ``handle``."""
        grant = self._verify_and_authorize(request_body)
        self._validate_kb_count(request_body.kb_names)
        try:
            with InternalUserScope(request_body.user_id, request_body.workspace):
                return await self._figures_scoped(request_body, grant)
        except ScopeError as exc:
            raise RetrievalHttpError(403, exc.code, "Retrieval scope is forbidden") from None
        except AccessError:
            raise RetrievalHttpError(
                403,
                "kb_forbidden",
                "Knowledge base is not accessible",
            ) from None

    async def _figures_scoped(
        self,
        request_body: FigureRetrievalRequest,
        grant: RetrievalGrant,
    ) -> dict[str, Any]:
        route, resource = await asyncio.to_thread(self._resolve_route, request_body, grant)
        if route.ambiguous:
            raise RetrievalHttpError(
                409,
                "kb_purpose_ambiguous",
                "Multiple textbook knowledge bases match this intent",
            )
        if route.kb_name is None:
            # Chunk ids belong to a knowledge base; without one none can be resolved.
            raise RetrievalHttpError(400, "unknown_chunk_id", "Unknown chunk id")
        figure_route = (
            DISCIPLINE_FIGURE_ROUTES.get(request_body.discipline.main)
            if request_body.discipline is not None and request_body.discipline.decided
            else None
        )
        skipped_other = figure_route == "other"
        try:
            if skipped_other:
                # main=other selects no figures; the response says why.
                result = {"choice": FigureChoice(), "labels": [], "route": figure_route}
            else:
                result = await self._figure_searcher.select(
                    kb_name=route.ref or route.kb_name,
                    query=request_body.query,
                    step_text=request_body.step_text,
                    ref_chunk_ids=list(request_body.ref_chunk_ids),
                    discipline_route=figure_route,
                    mode=request_body.mode,
                )
        except KbAccessDenied:
            raise RetrievalHttpError(
                403,
                "kb_forbidden",
                "Knowledge base is not accessible",
            ) from None
        except KbProviderUnsupported:
            raise RetrievalHttpError(
                409,
                "kb_provider_unsupported",
                "Knowledge base provider is not library_search",
            ) from None
        if result.get("error_type") == "unknown_chunk_id":
            raise RetrievalHttpError(400, "unknown_chunk_id", "Unknown chunk id")
        mapped = self._error_mapper.map_result(result)
        if mapped is not None:
            raise mapped
        choice = result.get("choice")
        if not isinstance(choice, FigureChoice):
            raise RetrievalHttpError(500, "retrieval_failed", "Retrieval failed")
        payload = project_figure_response(
            choice,
            labels=list(result.get("labels") or []),
            route=str(result.get("route") or "other"),
            ref_chunk_ids=list(request_body.ref_chunk_ids),
        )
        # Non-anchor refs that are not chunk rows (dropped, not an error).
        payload["unresolved_refs"] = [str(ref) for ref in result.get("unresolved_refs") or []]
        if skipped_other:
            payload["discipline"]["reason"] = "discipline_other"
        session_id = ""
        books: Sequence[Mapping[str, Any]] = ()
        try:
            from deeptutor.services.session.ports import session_reader

            turn = await session_reader().get_turn(grant.turn_id)
            session_id = str((turn or {}).get("session_id") or "")
            books = await asyncio.to_thread(
                self._course_books.books_for_turn, grant.turn_id, session_id
            )
        except Exception:
            pass
        candidates = {candidate.asset_id: candidate for candidate in choice.chosen}
        try:
            roles = await asyncio.to_thread(MaterialRoles.load, route.kb_name)
        except (OSError, ValueError):
            roles = MaterialRoles()
        for figure in payload.get("figures", []):
            figure["library_ref"] = route.ref or route.kb_name
            candidate = candidates.get(str(figure.get("asset_id") or ""))
            if candidate is not None:
                figure["material_role"] = roles.classify(
                    {
                        "document_key": candidate.document_key,
                        "page_index": candidate.page_index,
                        "origin": candidate.origin,
                    },
                    route.kb_name,
                    figure=True,
                )
                if getattr(candidate, "origin", "") == "attachment":
                    figure["source_identity"] = "chat_attachment"
                elif any(
                    book.get("document_key") == candidate.document_key
                    and book.get("kb_name")
                    in {
                        route.kb_name,
                        str(getattr(resource, "id", "") or ""),
                    }
                    and not book.get("unresolved")
                    for book in books
                ):
                    figure["source_identity"] = "course_material"
            figure.update(
                self._project(figure, route.kb_name, figure.get("document_key"), resource)
            )
        if request_body.include_images:
            # Decoding and encoding are CPU bound; the user scope follows the thread.
            payload["image_fallbacks"] = await asyncio.to_thread(
                attach_figure_images,
                payload.get("figures", []),
                list(choice.chosen),
                kb_name=route.ref or route.kb_name,
                source=self._figure_image_source,
                max_side=request_body.image_max_side,
            )
        return payload

    async def handle(self, request_body: RetrievalSearchV6Request) -> RetrievalSearchV6Response:
        from .retrieval_search_v6_runtime import handle_search_v6

        response = await handle_search_v6(self, request_body)
        grant = self._verify_and_authorize(request_body)
        from deeptutor.services.rag.pipelines.library_search.final_sources import content_hash

        with self._held_passages_lock:
            for source in response.sources:
                key = (grant.user_id, grant.workspace, grant.session_id, source.chunk_id)
                self._held_passages[key] = content_hash(source.text)
                self._held_passages.move_to_end(key)
            while len(self._held_passages) > 10_000:
                self._held_passages.popitem(last=False)
        return response

    def held_passage_hashes(
        self,
        user_id: str,
        workspace: str,
        session_id: str,
        chunk_ids: Collection[str],
    ) -> frozenset[str]:
        """Return hashes retained for this authorized conversation."""
        with self._held_passages_lock:
            return frozenset(
                self._held_passages[(user_id, workspace, session_id, chunk_id)]
                for chunk_id in chunk_ids
                if (user_id, workspace, session_id, chunk_id) in self._held_passages
            )

    def _verify_and_authorize(self, request_body: SearchRequestFields) -> RetrievalGrant:
        try:
            grant = self._verifier.verify(request_body.grant)
            self._verifier.authorize(
                grant,
                user_id=request_body.user_id,
                workspace=request_body.workspace,
                turn_id=request_body.turn_id,
                kb_names=request_body.kb_names,
            )
            return grant
        except GrantError as exc:
            raise RetrievalHttpError(403, exc.code, exc.message) from None

    @staticmethod
    def _validate_kb_count(kb_names: Sequence[str]) -> None:
        if len(kb_names) > 1:
            raise RetrievalHttpError(
                400,
                "multi_kb_unsupported",
                "Multiple knowledge bases are not supported",
            )

    @staticmethod
    def _parse_intent(value: RetrievalIntentWire | None) -> RetrievalIntent | None:
        """Pipeline intent from the wire object; unknown wire keys were already ignored by the mapping."""
        if value is None:
            return None
        try:
            return RetrievalIntent.from_mapping(value.to_pipeline_mapping())
        except IntentError:
            raise RetrievalHttpError(400, "bad_intent", "Retrieval intent is invalid") from None

    @staticmethod
    def _clamp_top_k(value: int | None) -> int:
        requested = 10 if value is None else value
        return max(1, min(requested, 20))

    @classmethod
    def _positive_deadline(cls, key: str, default: float) -> float:
        raw = os.environ.get(key)
        if raw is None or not str(raw).strip():
            return default
        try:
            value = float(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a positive finite number") from None
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be a positive finite number")
        return value

    @classmethod
    def _fallback_deadlines(cls) -> tuple[float, float]:
        return (
            cls._positive_deadline(cls._DEADLINE_ENV, 140.0),
            cls._positive_deadline(cls._WEB_DEADLINE_ENV, 30.0),
        )

    def _resolve_route(
        self,
        request_body: SearchRequestFields,
        grant: RetrievalGrant,
    ) -> tuple[KbPurposeResolution, Any | None]:
        from .retrieval_search_v6_runtime import read_search_purpose

        resources: dict[str, Any] = {}
        unresolved: list[str] = []
        for name in dict.fromkeys(request_body.kb_names):
            try:
                ref, resource = resolve_shared(name, resolve_for_rag)
            except AccessError:
                raise
            if resource is None:
                raise AccessError(
                    403,
                    "Knowledge base is not accessible",
                )
            resources[ref] = resource

        for name in dict.fromkeys(grant.kb_names):
            if name in resources:
                continue
            try:
                ref, resource = resolve_shared(name, resolve_for_rag)
            except AccessError:
                unresolved.append(name)
                continue
            if resource is None:
                unresolved.append(name)
            else:
                resources[ref] = resource
        # An own library is searched as the student's own material, never as the textbook.
        resources = {ref: item for ref, item in resources.items() if not is_own(item)}

        resolution = KbPurposeResolver.resolve(
            list(resources),
            resolver=resources.get,
            reader=read_search_purpose if isinstance(request_body, SearchRequestFields) else None,
        )
        warnings = [
            *resolution.warnings,
            *(f"untagged_kb_ignored:{name}" for name in unresolved),
        ]
        return (
            KbPurposeResolution(
                kb_name=resolution.kb_name,
                reason=resolution.reason,
                status=resolution.status,
                ambiguous=resolution.ambiguous,
                warnings=list(dict.fromkeys(warnings)),
                ref=resolution.ref,
            ),
            resources.get(resolution.ref) if resolution.ref else None,
        )

    async def _search_selected(
        self,
        request_body: SearchRequestFields,
        kb_name: str,
        requested_top_k: int,
        intent: RetrievalIntent | None,
        row_scope: RowScope | None = None,
        resource: Any | None = None,
        own_libraries: Mapping[str, Path] | None = None,
        held_hashes: Collection[str] = (),
    ) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if held_hashes:
            options["held_hashes"] = held_hashes
        if own_libraries:
            options["own_libraries"] = own_libraries
        scope = request_body.scope
        if request_body.exclude_chunk_ids:
            options["exclude_chunk_ids"] = list(request_body.exclude_chunk_ids)
        if request_body.exclude_asset_ids:
            options["exclude_asset_ids"] = list(request_body.exclude_asset_ids)
        # ``allowed``: the scope's document allow-list (None: every document). The search never leaves it.
        allowed_ids = (
            list(dict.fromkeys(scope.document_ids))
            if scope is not None and scope.document_ids
            else None
        )
        preferred_ids = list(request_body.prefer_document_ids or [])
        if scope is not None:
            # Inside a scope a preference can only narrow: ids outside it are ignored.
            preferred_ids = [
                document_id
                for document_id in dict.fromkeys(preferred_ids)
                if (allowed_ids is None or document_id in allowed_ids)
                and document_id not in scope.exclude_document_ids
            ]
        allowed = self._paths_for_document_ids(resource, allowed_ids)
        preferred = self._paths_for_document_ids(resource, preferred_ids)
        if preferred:
            options["document_keys"] = preferred
        elif allowed is not None:
            options["document_keys"] = allowed
        if row_scope is not None and not row_scope.is_empty:
            options["row_scope"] = row_scope
        if request_body.learner_hint is not None:
            options["learner_hint"] = request_body.learner_hint.model_dump()
        if request_body.discipline is not None and request_body.discipline.decided:
            options["discipline"] = request_body.discipline.model_dump(exclude_none=True)
        try:
            result = await self._searcher.search(
                kb_name=kb_name,
                query=request_body.query,
                top_k=requested_top_k,
                intent=intent,
                **options,
            )
            if (
                preferred
                and isinstance(result, Mapping)
                and not result.get("error_type")
                and not result.get("error_code")
                and not result.get("needs_reindex")
                and isinstance(result.get("sources"), list)
                and not (result.get("retrieval") or {}).get("hybrid_failure")
                and not result.get("sources")
            ):
                # The book preference found nothing: search without it (inside the scope's allow-list, if any).
                if allowed is not None:
                    options["document_keys"] = allowed
                else:
                    options.pop("document_keys")
                preferred_facts = result.get("retrieval") or {}
                # The preference concerns shared books only; the own libraries are searched already.
                own_result = result.get("own")
                options.pop("own_libraries", None)
                result = await self._searcher.search(
                    kb_name=kb_name,
                    query=request_body.query,
                    top_k=requested_top_k,
                    intent=intent,
                    **options,
                )
                if own_result is not None and isinstance(result, dict):
                    result["own"] = own_result
                retrieval = result.get("retrieval") if isinstance(result, dict) else None
                if isinstance(retrieval, dict):
                    retrieval["book_scope_fallback"] = True
                    for key in ("held_passages", "held_text_unread"):
                        retrieval[key] = retrieval.get(key) or preferred_facts.get(key)
            return self._filtered_result(result, row_scope)
        except KbAccessDenied:
            raise RetrievalHttpError(
                403,
                "kb_forbidden",
                "Knowledge base is not accessible",
            ) from None
        except KbProviderUnsupported:
            raise RetrievalHttpError(
                409,
                "kb_provider_unsupported",
                "Knowledge base provider is not library_search",
            ) from None

    @staticmethod
    def _paths_for_document_ids(
        resource: Any | None, document_ids: list[str] | None
    ) -> list[str] | None:
        """Translate wire ids at the boundary to the local full-text adapter."""
        if document_ids is None:
            return None
        if resource is None:
            return []
        from deeptutor.knowledge.document_registry import document_registry

        kb_dir = resolve_kb_dir(str(resource.base_dir), str(resource.name))
        entries = document_registry(kb_dir / "metadata.json")
        return [
            str(entries[document_id]["path"])
            for document_id in document_ids
            if document_id in entries
        ]

    @staticmethod
    def _filtered_result(result: Any, row_scope: RowScope | None) -> Any:
        """Exclude blocked sources and figures, also filtered by the pipeline."""
        if row_scope is None or row_scope.is_empty or not isinstance(result, dict):
            return result
        out = dict(result)
        for key in ("sources", "figures"):
            if isinstance(out.get(key), list):
                if key == "sources" and any(not isinstance(row, Mapping) for row in out[key]):
                    continue
                out[key] = row_scope.keep(row for row in out[key] if isinstance(row, Mapping))
        return out

    @staticmethod
    def _retrieval_queries(result: Mapping[str, Any]) -> list[str]:
        retrieval = result.get("retrieval")
        retrieval = retrieval if isinstance(retrieval, Mapping) else {}
        raw = retrieval.get("queries")
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if str(item or "").strip()]


__all__ = [
    "LibrarySearchFigureSearcher",
    "LibrarySearchKbSearcher",
    "CourseBookLookup",
    "CourseBookOrdering",
    "CourseStoreBookLookup",
    "FigureImageSource",
    "FigureRetrievalRequest",
    "FigureSearchPort",
    "VisualAssetFigureImageSource",
    "attach_figure_images",
    "figure_image_payload",
    "project_figure_response",
    "KbAccessDenied",
    "KbProviderUnsupported",
    "KbSearchPort",
    "RetrievalErrorMapper",
    "RetrievalHttpError",
    "RetrievalScoreTrace",
    "RetrievalScope",
    "TmRetrievalService",
]
