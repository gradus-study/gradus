"""Outcome classification of a retrieval search and bounded automatic web supplementation."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from itertools import zip_longest
import json
import logging
import math
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Any, Literal

from deeptutor.learning.qbank.material_roles import MaterialRoles
from deeptutor.services.rag.pipelines.library_search.coverage import unread_note
from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope

from .contracts import RetrievalSourceItem
from .given_passages import UNREAD_NOTE, read_given_texts
from .own_materials import (
    OwnMaterials,
    choose_rows,
    display_title,
    drop_copies,
    measure_own_rows,
    place_own_rows,
)
from .retrieval_purpose import KbPurposeResolution
from .retrieval_search_v6_contract import RetrievalSearchV6Response
from .source_text_v2_contract import SHORT_MATERIAL_MAX_PAGES

if TYPE_CHECKING:
    from deeptutor.multi_user.models import KnowledgeResource
    from deeptutor.services.rag.hybrid.own_libraries import OwnSearchResult
    from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
    from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope
    from deeptutor.services.rag.pipelines.library_search.web_fallback import WebResult

    from .retrieval_search_v6_contract import RetrievalSearchV6Request
    from .retrieval_service import RetrievalScope, TmRetrievalService

logger = logging.getLogger(__name__)


def match_threshold() -> float:
    from deeptutor.services.rag.hybrid.config import HybridConfig

    return HybridConfig.from_env().web_threshold


def read_search_purpose(resource: KnowledgeResource) -> tuple[str | None, bool]:
    """Read required purpose config without treating read failures as untagged KBs.

    Preserve ``(purpose, invalid)`` for readable entries, including absent tags.
    Raise an OSError or ValueError on missing, unreadable, malformed or structurally
    invalid config; the authorized search service classifies that failure as
    configuration_unavailable. This interface does not change figure routing.
    """
    from .retrieval_purpose import VALID_KB_PURPOSES, KbPurposeResolver

    entry = _config_entry(KbPurposeResolver._config_path(resource), resource.name)
    raw = entry.get("purpose")
    if raw in (None, ""):
        return None, False
    return (raw, False) if isinstance(raw, str) and raw in VALID_KB_PURPOSES else (None, True)


def _config_entry(path: Path, name: str) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("knowledge_bases"), dict):
        raise ValueError("invalid KB configuration structure")
    entry = payload["knowledge_bases"].get(name, {})
    if not isinstance(entry, dict):
        raise ValueError("invalid KB configuration entry")
    return entry


def resolve_search_provider(kb_base_dir: str | Path, kb_name: str) -> str:
    """Resolve the text provider without hiding required config read failures.

    Preserve binding precedence for readable config and optional legacy metadata.
    Raise OSError or ValueError when required config cannot be read or parsed;
    classify it as configuration_unavailable, not an unsupported-provider HTTP
    error. A successfully resolved unsupported provider keeps its existing 409.
    This search-only interface leaves other RAG consumers unchanged.
    """
    from deeptutor.services.rag.factory import DEFAULT_PROVIDER, normalize_provider_name
    from deeptutor.services.rag.provider_binding import load_metadata_provider

    entry = _config_entry(Path(kb_base_dir) / "kb_config.json", kb_name)
    provider = entry.get("rag_provider")
    if provider is not None and not isinstance(provider, str):
        raise ValueError("invalid rag_provider")
    if provider:
        return normalize_provider_name(provider)
    return load_metadata_provider(kb_base_dir, kb_name) or DEFAULT_PROVIDER


def _response(
    outcome: str,
    reason: str,
    sources: Sequence[RetrievalSourceItem] = (),
    notes: Sequence[str] = (),
) -> RetrievalSearchV6Response:
    return RetrievalSearchV6Response(
        schema_version="dt.retrieval_search.v6",
        outcome=outcome,
        reason_code=reason,
        sources=list(sources),
        notes=list(notes),
    )


_INDEX_ERRORS = {
    "fts_index_missing",
    "fts_coverage_incomplete",
    "fts_schema_mismatch",
    "fts_unsupported_layout",
    "needs_reindex",
    "dense_index_missing",
    "dense_index_stale",
    "dense_index_invalid",
    "dense_index_not_mapped",
}
_CONFIG_ERRORS = {
    "configuration_unavailable",
    "hybrid_not_configured",
    "hybrid_url_invalid",
    "hybrid_key_missing",
    "embed_url_absent",
    "embed_url_invalid",
    "rerank_url_absent",
    "rerank_url_invalid",
    "hybrid_key_absent",
}
_DEPENDENCY_ERRORS = {
    "dependency_unavailable",
    "judge_not_configured",
    "hybrid_queue_full",
    "hybrid_request_failed",
    "embedding_invalid",
    "rerank_invalid",
}

# Library search service reasons that only lose semantic recall; reranking still measures matches.
_VECTOR_DEGRADATIONS = frozenset(
    {
        "vector_index_missing",
        "vector_index_corrupt",
        "vector_model_mismatch",
        "vector_service_unavailable",
        "service_loading",
    }
)


def _safe_code(value: Any) -> str | None:
    return (
        value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) else None
    )


def safe_notes(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(note[:1000] for note in values if note))[-32:]


def match_score(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value <= 1 and math.isfinite(value) else None


def classify_search_failure(
    *,
    phase: Literal["configuration", "index", "dependency", "search"],
    error_code: str | None = None,
    error: Exception | None = None,
) -> RetrievalSearchV6Response:
    """Build an unavailable response using only approved reasons and safe notes.

    Use phase and original cause, never an exception message, to distinguish
    configuration, timeout, index, dependency and residual search
    failures. Return no text sources. Authorization, validation and incompatible
    version errors must propagate as HTTP errors before this call; cancellation
    must propagate too. This result is terminal for automatic supplementation.
    """
    code = _safe_code(error_code)
    if phase == "configuration":
        reason = "configuration_unavailable"
    elif isinstance(error, TimeoutError) or code in {"search_timeout", "hybrid_deadline"}:
        reason = "search_timeout"
    elif phase == "index" or code in _INDEX_ERRORS:
        reason = "index_unavailable"
    elif code in _CONFIG_ERRORS:
        reason = "configuration_unavailable"
    elif phase == "dependency" or isinstance(error, ImportError) or code in _DEPENDENCY_ERRORS:
        reason = "dependency_unavailable"
    else:
        reason = "search_failed"
    return _response(
        "unavailable",
        reason,
        notes=[
            f"Text search unavailable: {reason}; no automatic web supplement attempted.",
            *([f"Search diagnostic: {code}."] if code and code != reason else []),
        ],
    )


def classify_kb_search(
    *,
    result: Mapping[str, Any],
    sources: Sequence[RetrievalSourceItem],
    threshold: float,
    held: bool = False,
) -> RetrievalSearchV6Response:
    """Classify a completed KB answer after scope and final selection.

    Execution errors take precedence over candidate count. A successful empty
    search is no_sources, or no_more_sources if it left out material the caller
    already holds (``held``); retained candidates with unavailable measurement or
    Q-GATE are match_unmeasured with a factual note. Otherwise compare the eligible
    returned maximum with the low-match threshold for retrieved or low_match. Never
    substitute BM25, RRF or a credibility score for a measured match.
    """
    code = result.get("error_type") or result.get("error_code")
    if code or result.get("needs_reindex"):
        return classify_search_failure(
            phase="index" if result.get("needs_reindex") else "search",
            error_code=code or "needs_reindex",
        )
    retrieval = result.get("retrieval") or {}
    if not isinstance(retrieval, Mapping):
        return classify_search_failure(phase="search")
    failure = _safe_code(retrieval.get("hybrid_failure"))
    if not sources and failure:
        return classify_search_failure(phase="search", error_code=failure)
    if not sources:
        return _response("weak", "no_more_sources" if held else "no_sources")
    gate = retrieval.get("qgate") or {}
    status = gate.get("status") if isinstance(gate, Mapping) else None
    eligible = [
        score
        for source in sources
        if not source.discipline_fallback and source.discipline_match is not False
        if (score := match_score(source.score)) is not None
    ]
    if failure or status not in {"passed", "failed"} or not eligible:
        return _response(
            "weak",
            "match_unmeasured",
            sources,
            [
                "Returned candidates have no eligible measured match or Q-GATE is unavailable.",
                *([f"Search diagnostic: {failure}."] if failure else []),
            ],
        )
    return _response(
        "results" if max(eligible) >= threshold else "weak",
        "retrieved" if max(eligible) >= threshold else "low_match",
        sources,
    )


_WEB_SUPPLEMENT_WEAK_REASONS = frozenset({"low_match", "no_sources", "no_more_sources"})


def web_supplement_allowed(
    *,
    kb_response: RetrievalSearchV6Response,
    scope: RetrievalScope | None,
) -> bool:
    """Allow web recall only on measured weak outcomes when no hard scope is present.

    Return true for ``low_match``, ``no_sources``, and ``no_more_sources`` without
    a scope. Return false for ``results``, ``match_unmeasured`` (unmeasured
    relevance due to rerank or service degradation), any other weak reason, and
    ``unavailable`` (search failure), including timeouts and failures that carry
    internal candidates. Deadline exhaustion is recorded separately as a web
    note and cannot change the KB outcome.
    """
    return (
        kb_response.outcome == "weak"
        and kb_response.reason_code in _WEB_SUPPLEMENT_WEAK_REASONS
        and scope is None
    )


def finalize_search_response(
    *,
    kb_response: RetrievalSearchV6Response,
    web_result: WebResult | None,
    web_note: str | None,
    threshold: float,
) -> RetrievalSearchV6Response:
    """Finalize the text outcome after permitted, filtered web supplementation.

    No web result, failure, rejection or unusable measurement retains the weak
    KB reason and candidates and adds a bounded factual note. Only returned web
    material with a finite relevance measurement meeting threshold can upgrade
    to results. It then goes before the weak candidates, whose last ones make room so that the
    requested number of results holds. Preserve independent figures and answer-material metadata.
    Project only declared fields, without legacy retrieval bags or traces.
    """
    if kb_response.outcome != "weak":
        return kb_response
    notes = list(kb_response.notes)
    if web_note:
        notes.append(web_note)
    if web_result is not None and web_result.held and kb_response.reason_code == "no_sources":
        kb_response = kb_response.model_copy(update={"reason_code": "no_more_sources"})
    sources = []
    reason = None
    if web_result is not None:
        if getattr(web_result, "retry_failed", False):
            notes.append("Web supplement retry failed; first-round result retained.")
        if web_result.status == "accepted":
            from urllib.parse import urlsplit

            for raw in web_result.sources:
                if not isinstance(raw, Mapping):
                    continue
                try:
                    url = urlsplit(str(raw.get("url") or ""))
                except ValueError:
                    continue
                if url.scheme not in {"http", "https"} or not url.netloc:
                    continue
                row = dict(raw)
                # Relevance is the match measurement; credibility is not part of this score.
                row["score"] = match_score(row.get("relevance"))
                row.update(
                    page_count=None, is_short=None, source_identity="web", material_role="none"
                )
                try:
                    sources.append(source_item(row))
                except ValueError:
                    continue
            measured = [source.score for source in sources if source.score is not None]
            if sources and measured and max(measured) >= threshold:
                # Limits cut from the end: the rows that carry the match go first.
                sources.sort(key=lambda source: (source.score or 0.0) < threshold)
                combined = [*sources, *kb_response.sources][: kb_response.requested_top_k]
                return kb_response.model_copy(
                    update={
                        "outcome": "results",
                        "reason_code": "retrieved",
                        "sources": combined,
                        "returned_count": len(combined),
                        "notes": safe_notes([*notes, "Web supplement returned measured material."]),
                    }
                )
            reason = (
                "no_results"
                if not sources
                else ("match_unmeasured" if not measured else "low_confidence")
            )
        else:
            allowed = {
                "deadline",
                "web_unconfigured",
                "judge_unavailable",
                "web_search_failed",
                "no_results",
                "low_confidence",
            }
            reason = web_result.reason if web_result.reason in allowed else "web_search_failed"
    if reason:
        notes.append(f"Web supplement failed: {reason}; KB outcome and candidates retained.")
    return kb_response.model_copy(update={"notes": safe_notes(notes)})


#: How this context stores or produced a row. The tutor learns what a material is to the student.
_INTERNAL_FIELDS = {"origin", "source_type", "kb_name", "rank_weight", "document_key"}


def _wire_row(row: Mapping[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in row.items() if key not in _INTERNAL_FIELDS}
    if kept.get("library_ref") is None:
        kept.pop("library_ref", None)
    if "members" in kept:
        kept["members"] = [_wire_row(member) for member in kept["members"]]
    return kept


def source_item(row: Mapping[str, Any]) -> RetrievalSourceItem:
    """The wire row, without this context's own fields."""
    return RetrievalSourceItem.model_validate(_wire_row(row))


def _failure_reason(error: Exception) -> str:
    return "search_timeout" if isinstance(error, TimeoutError) else "search_failed"


#: Kept from the end of a search of own libraries, to read what was found.
LAST_READS_SECONDS = 1.0


def textbook_folder(resource: Any) -> Path:
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    base = Path(resource.base_dir)
    return resolve_kb_dir(base.parent if base.name == resource.name else base, resource.name)


async def look_up_own_materials(service: TmRetrievalService, seconds: float) -> OwnMaterials:
    from deeptutor.services.rag.hybrid.own_libraries import run_apart

    try:
        return await asyncio.wait_for(run_apart(service._find_own_materials), seconds)
    except Exception as exc:  # Without a clear answer about ownership, nothing is searched.
        logger.warning("own_materials_unlisted type=%s", type(exc).__name__)
        return OwnMaterials(failure=_failure_reason(exc))


async def search_own_alone(
    service: TmRetrievalService,
    request_body: RetrievalSearchV6Request,
    own: OwnMaterials,
    deadline: float,
    *,
    intent: RetrievalIntent | None = None,
    held_hashes: Collection[str] = (),
) -> dict[str, Any]:
    """Search the student's own libraries without a textbook, until ``deadline`` (monotonic).

    A failure is recorded in ``own``, and the result is empty. Scoring stops
    ``LAST_READS_SECONDS`` earlier, so that what was found by then is still returned.
    """
    seconds = deadline - time.monotonic()
    try:
        async with asyncio.timeout(seconds):
            return dict(
                await service._searcher.search_own(
                    query=request_body.query,
                    libraries=own.folders,
                    intent=intent,
                    exclude_chunk_ids=request_body.exclude_chunk_ids or [],
                    held_hashes=held_hashes,
                    timeout=max(0.0, seconds - LAST_READS_SECONDS),
                )
            )
    except Exception as exc:
        logger.warning("own_materials_search_failed type=%s", type(exc).__name__)
        own.failure = _failure_reason(exc)
        return {"sources": [], "figures": []}


def describe_row(
    service: TmRetrievalService,
    raw: Mapping[str, Any],
    library_ref: str | None,
    kb_name: str,
    resource: Any,
    notes: list[str],
) -> dict[str, Any] | None:
    """The row with its library and bibliography; a failed lookup adds a note."""
    row = dict(raw)
    row["score"] = match_score(row.get("score"))
    if library_ref:
        row["library_ref"] = library_ref
    row.setdefault("source_type", "textbook")
    row.setdefault("origin", "kb")
    # Never infer the whole document's length from a hit's page or text.
    row.update(page_count=None, is_short=None)
    if row.get("document_key") and not row.get("document_id"):
        notes.append("A search result without a registered document id was omitted.")
        return None
    if row.get("document_id"):
        try:
            projection = service._project(row, kb_name, row["document_key"], resource)
            row.update(projection)
            bib = projection.get("bib")
            count = bib.get("page_count") if isinstance(bib, Mapping) else None
            if type(count) is int and count > 0:
                row.update(page_count=count, is_short=count <= SHORT_MATERIAL_MAX_PAGES)
        except Exception:
            notes.append("Optional bibliography lookup failed.")
    return row


def describe_own_rows(
    service: TmRetrievalService,
    own: OwnMaterials,
    result: OwnSearchResult | None,
    notes: list[str],
) -> list[dict[str, Any]]:
    rows = []
    for raw in result.sources if result is not None else []:
        library = own.libraries[raw["library_ref"]]
        resource = library.resource
        row = describe_row(service, raw, library.ref, resource.name, resource, notes)
        if row is None:
            continue
        title = display_title(row["document_key"], str(row.get("title") or ""))
        row.update(
            title=title, file_name=title, material_role="none", source_identity="own_material"
        )
        rows.append(row)
    return rows


async def course_books(service: TmRetrievalService, turn_id: str) -> Sequence[Mapping[str, Any]]:
    """The books of the course that the turn runs under."""
    from deeptutor.services.session.ports import session_reader

    # Before its first learning event a turn has no academic record; its
    # session's binding then names the course.
    turn = await session_reader().get_turn(turn_id)
    session_id = str((turn or {}).get("session_id") or "")
    return await asyncio.to_thread(service._course_books.books_for_turn, turn_id, session_id)


def mark_course_files(
    own_rows: Sequence[dict[str, Any]],
    books: Sequence[Mapping[str, Any]],
    names: Mapping[str, Collection[str]],
) -> None:
    """An own file that a course uses is course material. ``names``: how courses name each library."""
    for row in own_rows:
        if _in_libraries(row, books, names[row["library_ref"]]):
            row["source_identity"] = "course_material"


def _in_libraries(
    row: Mapping[str, Any], books: Sequence[Mapping[str, Any]], names: Collection[Any]
) -> bool:
    """Whether a course uses this document of the library known by ``names``."""
    return any(
        book.get("document_key") == row.get("document_key")
        and book.get("kb_name") in names
        and not book.get("unresolved")
        for book in books
    )


def _combine(
    textbook: list[dict[str, Any]], own: list[dict[str, Any]], threshold: float
) -> list[dict[str, Any]]:
    """One ranking of both."""
    # Which own passages stay is decided first: a copy must not displace a text and then be dropped.
    textbook, own = drop_copies(textbook, measure_own_rows(textbook, own))
    if own and all(row["score"] is None for row in own):
        return [row for pair in zip_longest(textbook, own) for row in pair if row is not None]
    return place_own_rows(textbook, own, threshold=threshold)


async def handle_search_v6(
    service: TmRetrievalService,
    request_body: RetrievalSearchV6Request,
) -> RetrievalSearchV6Response:
    """Execute the service entry after endpoint body validation.

    What is the student's own to discuss and references are searched apart; a book or web page
    never stands in for what the student has.

    Verify the grant and authorize before classifying runtime failures. Resolve
    purpose and scope, search, project source identity and material roles,
    classify the KB answer, decide whether web recall may supplement it, optionally supplement and finalize. Preserve HTTP errors and
    cancellation. The endpoint must serialize the validated model directly.
    """
    from deeptutor.core.errors import AccessError
    from deeptutor.services.rag.factory import LIBRARY_SEARCH_PROVIDER
    from deeptutor.services.rag.hybrid.own_libraries import WAIT_SECONDS
    from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
    from deeptutor.services.rag.pipelines.library_search.web_fallback import FallbackWebSearch

    from .retrieval_scope import InternalUserScope, ScopeError
    from .retrieval_service import CourseBookOrdering, RetrievalHttpError

    grant = service._verify_and_authorize(request_body)
    service._validate_kb_count(request_body.kb_names)
    intent = service._parse_intent(request_body.intent)
    top_k = service._clamp_top_k(request_body.top_k)
    started = time.monotonic()
    try:
        with InternalUserScope(request_body.user_id, request_body.workspace):
            if request_body.material_kind == "from_student":
                from .student_content_search import search_what_the_student_has

                # The verified turn decides which files count; callers cannot name another one.
                return await search_what_the_student_has(service, request_body, grant, top_k)
            failure = None
            try:
                total_seconds, web_seconds = service._fallback_deadlines()
                threshold = match_threshold()
            except (OSError, ValueError, TypeError):
                return classify_search_failure(phase="configuration")
            own = OwnMaterials()
            if request_body.scope is None:  # A scope names documents of the shared libraries.
                # Beside the textbook's own lookup, and short enough to leave it the time it needs.
                seconds = min(WAIT_SECONDS, total_seconds / 4)
                own_lookup = asyncio.create_task(look_up_own_materials(service, seconds))
            try:
                # KB resolution may be a remote access check; keep it off the loop.
                route, resource = await asyncio.to_thread(
                    service._resolve_route, request_body, grant
                )
                if route.ambiguous:
                    raise RetrievalHttpError(
                        409, "kb_purpose_ambiguous", "Multiple textbook knowledge bases match"
                    )
                if resource is not None:
                    base = Path(resource.base_dir)
                    if base.name == resource.name:
                        base = base.parent
                    if resolve_search_provider(base, resource.name) != LIBRARY_SEARCH_PROVIDER:
                        raise RetrievalHttpError(
                            409,
                            "kb_provider_unsupported",
                            "Knowledge base provider is not library_search",
                        )
            except RetrievalHttpError:
                raise
            except (OSError, ValueError, TypeError):
                failure = classify_search_failure(phase="configuration")
                route, resource = KbPurposeResolution(None, "configuration", "error"), None
            if request_body.scope is None:
                own = await own_lookup
            row_scope, notes = RowScope(), []
            if request_body.scope is not None:
                scoped_rows = request_body.scope.row_scope()
                page_bounds = scoped_rows.page_bounds
                page_paths = (
                    service._paths_for_document_ids(resource, [page_bounds.document_key])
                    if page_bounds is not None
                    else None
                )
                index_scope = RowScope(
                    exclude_documents=frozenset(
                        service._paths_for_document_ids(
                            resource, list(scoped_rows.exclude_documents)
                        )
                        or ()
                    ),
                    documents=(
                        frozenset(
                            service._paths_for_document_ids(resource, list(scoped_rows.documents))
                            or ()
                        )
                        if scoped_rows.documents is not None
                        else None
                    ),
                    page_bounds=(
                        type(page_bounds)(
                            page_paths[0] if page_paths else "", page_bounds.start, page_bounds.end
                        )
                        if page_bounds is not None
                        else None
                    ),
                )
                row_scope = row_scope.merged(index_scope)
            notes.extend(
                "Routing diagnostic: " + warning.split(":")[0] + "." for warning in route.warnings
            )
            if route.kb_name is None and failure is None:
                notes.append("Textbook routing completed without a selected knowledge base.")
            result: Mapping[str, Any] = {"sources": [], "figures": []}
            roles = MaterialRoles()
            given = await read_given_texts(grant.turn_id, request_body.exclude_chunk_ids or [])
            if route.kb_name is not None:
                try:
                    roles = await asyncio.to_thread(MaterialRoles.load, route.kb_name)
                except (OSError, ValueError):
                    notes.append("Optional material registration lookup failed.")
                try:
                    remaining = started + total_seconds - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    result = await asyncio.wait_for(
                        service._search_selected(
                            request_body,
                            route.ref or route.kb_name,
                            top_k * 2 if roles.problems else top_k,
                            intent,
                            row_scope,
                            resource=resource,
                            **({"own_libraries": own.folders} if own.libraries else {}),
                            **({"held_hashes": given.hashes} if given.hashes else {}),
                        ),
                        timeout=remaining,
                    )
                except RetrievalHttpError:
                    raise
                except Exception as exc:
                    failure = classify_search_failure(phase="search", error=exc)
                else:
                    if not isinstance(result, Mapping):
                        failure = classify_search_failure(phase="search")
                    elif (
                        result.get("error_type")
                        or result.get("error_code")
                        or result.get("needs_reindex")
                    ):
                        failure = classify_kb_search(result=result, sources=[], threshold=threshold)
                    elif not isinstance(result.get("sources"), list):
                        failure = classify_search_failure(phase="search")
                    elif unread := unread_note(result):
                        notes.append(unread)
            if failure is not None:
                result = {"sources": [], "figures": []}
            result = dict(result)
            own_result = result.pop("own", None)
            if own.libraries and own_result is None:
                # The textbook gave no answer; the student's own materials still can.
                folders = [*own.folders.values()]
                if resource is not None:
                    folders.append(textbook_folder(resource))
                given = await read_given_texts(
                    grant.turn_id, request_body.exclude_chunk_ids or [], folders
                )
                alone = await search_own_alone(
                    service,
                    request_body,
                    own,
                    started + total_seconds,
                    intent=intent,
                    held_hashes=given.hashes,
                )
                own_result = alone.pop("own", None)
                if own_result is not None:
                    result = alone
            own.report(own_result, threshold)
            notes += own.notes
            if own.shared_libraries_unreadable:
                notes.append("shared_libraries_unreadable")
            own_rows = describe_own_rows(service, own, own_result, notes)
            own_rows = [
                row
                for row in own_rows
                if row["library_ref"] in own.libraries
                and (
                    own.libraries[row["library_ref"]].folder / "raw" / row["document_key"]
                ).is_file()
            ]
            rows = []
            seen = set()
            excluded = set(request_body.exclude_chunk_ids or [])
            held = bool(request_body.exclude_chunk_ids) or (
                own_result is not None and own_result.held
            )
            course_material_document_ids: set[str] = set()
            for raw in row_scope.keep(result.get("sources") or []):
                if not isinstance(raw, Mapping):
                    return classify_search_failure(phase="search")
                identity = (raw.get("document_key"), raw.get("chunk_id"))
                if raw.get("chunk_id") in excluded:
                    held = True
                    continue
                if identity in seen:
                    continue
                seen.add(identity)
                described = describe_row(
                    service, raw, route.ref or route.kb_name, route.kb_name, resource, notes
                )
                if described is not None:
                    rows.append(described)
            try:
                books = await course_books(service, grant.turn_id)
                own_names = own.course_names(route.kb_name)
                mark_course_files(own_rows, books, own_names)
                # Figures come from the textbook library, which may have a file of the same name.
                course_material_document_ids.update(
                    str(book["document_key"])
                    for book in books
                    if book.get("document_key")
                    and not book.get("unresolved")
                    and not any(book.get("kb_name") in names for names in own_names.values())
                )
                for row in rows:
                    if _in_libraries(
                        row,
                        books,
                        {
                            row.get("kb_name"),
                            route.kb_name,
                            str(getattr(resource, "id", "") or ""),
                        },
                    ):
                        row["_course_material"] = True
                        document_key = row.get("document_key")
                        if document_key:
                            course_material_document_ids.add(str(document_key))
                rows = CourseBookOrdering.order(
                    rows,
                    books,
                    kb_id=str(getattr(resource, "id", "") or ""),
                    kb_name=str(route.kb_name or ""),
                )
            except Exception:
                notes.append("Optional course preference lookup failed.")
            try:
                for row in rows:
                    course_material = bool(row.pop("_course_material", False))
                    row["source_identity"] = (
                        "course_material" if course_material else "public_reference"
                    )
                    role = row.get("material_role")
                    row["material_role"] = (
                        role
                        if role in {"question", "answer", "question_with_answer", "none"}
                        else "none"
                    )
                    registered_role = (
                        roles.classify(row, route.kb_name) if route.kb_name is not None else "none"
                    )
                    if registered_role != "none" and row["material_role"] != "question_with_answer":
                        row["material_role"] = registered_role
                if route.kb_name is not None:
                    rows = roles.merge(rows, route.kb_name)
                rows = _combine(rows, own_rows, threshold)
                rows = choose_rows(rows, top_k, own.libraries, threshold=threshold)
                sources = [source_item(row) for row in rows]
            except ValueError:
                return classify_search_failure(phase="search")
            facts = result.get("retrieval") or {}
            if isinstance(facts, Mapping):
                held = held or bool(facts.get("held_passages"))
                for flag, note in (
                    (
                        facts.get("book_scope_fallback"),
                        "Preferred-book search was empty; allowed-scope search completed.",
                    ),
                    (facts.get("query_generation") == "fallback", "Query writer fallback used."),
                    (
                        given.unread or facts.get("held_text_unread"),
                        UNREAD_NOTE,
                    ),
                    (
                        "figure_unavailable" in (facts.get("warnings") or []),
                        "Optional figure selection unavailable; text result retained.",
                    ),
                    (
                        "optional_metadata_unavailable" in (facts.get("warnings") or []),
                        "Optional document metadata unavailable; text result retained.",
                    ),
                ):
                    if flag:
                        notes.append(note)
                vector_codes = [
                    code for code in facts.get("warnings") or [] if code in _VECTOR_DEGRADATIONS
                ]
                # After a failed rerank the unmeasured-match notes already say what happened.
                if vector_codes and not _safe_code(facts.get("hybrid_failure")):
                    notes.append(
                        f"Semantic recall unavailable ({', '.join(vector_codes)}); "
                        "keyword candidates were still reranked."
                    )
            if failure is not None:
                if not sources:
                    return failure.model_copy(
                        update={"notes": safe_notes([*own.notes, *failure.notes])}
                    )
                notes.append(f"部分检索不可用:{failure.reason_code}")
            elif any(
                row.score is not None and row.library_ref in own.libraries for row in sources
            ) and _safe_code(facts.get("hybrid_failure")):
                # The textbook passages could not be measured, the own ones were.
                unmeasured = classify_search_failure(
                    phase="search", error_code=facts["hybrid_failure"]
                )
                notes.append(f"部分检索不可用:{unmeasured.reason_code}")
                result = {**result, "retrieval": {**facts, "hybrid_failure": None}}
            if any(row.score is not None and row.library_ref in own.libraries for row in sources):
                facts = result.get("retrieval") or {}
                result = {**result, "retrieval": {**facts, "qgate": {"status": "passed"}}}
            kb = classify_kb_search(result=result, sources=sources, threshold=threshold, held=held)
            own_was_measured = any(
                source.source_identity == "own_material" and source.score is not None
                for source in sources
            )
            if not own_was_measured:
                kb = kb.model_copy(
                    update={
                        "notes": [
                            note
                            for note in kb.notes
                            if note
                            != "Returned candidates have no eligible measured match or Q-GATE is unavailable."
                        ]
                    }
                )
            raw_figures = result.get("figures") or []
            if not isinstance(raw_figures, list) or any(
                not isinstance(row, Mapping) for row in raw_figures
            ):
                raw_figures = []
                notes.append("Optional figure payload unavailable; text result retained.")
            figures = []
            held_figures = set(request_body.exclude_asset_ids or [])
            for figure in row_scope.keep(raw_figures):
                if figure.get("asset_id") in held_figures:
                    continue
                try:
                    item = service._figure_with_bib(figure, route.kb_name, resource)
                except Exception:
                    item = dict(figure)
                    notes.append("Optional bibliography lookup failed.")
                figure_document_key = item.get("document_key") or item.get("source_document_key")
                item["source_identity"] = (
                    "course_material"
                    if figure_document_key in course_material_document_ids
                    else "public_reference"
                )
                if route.kb_name is not None:
                    item["library_ref"] = route.ref or route.kb_name
                item["material_role"] = (
                    roles.classify(item, route.kb_name, figure=True)
                    if route.kb_name is not None
                    else "none"
                )
                figures.append(item)
            figure_count = result.get("figure_candidates_count", 0)
            if isinstance(figure_count, bool) or not isinstance(figure_count, int):
                figure_count = 0
            kb = kb.model_copy(
                update={
                    "notes": safe_notes([*notes, *kb.notes]),
                    "query": request_body.query,
                    "requested_top_k": top_k,
                    "returned_count": len(kb.sources),
                    "figures": figures,
                    "figure_candidates_count": figure_count,
                    "scope_applied": request_body.scope is not None,
                }
            )
            kb = kb.model_copy(
                update={
                    "sources": [
                        source
                        for source in kb.sources
                        if source.library_ref not in own.libraries
                        or source.document_id is not None
                    ]
                }
            )

            def record(
                response: RetrievalSearchV6Response, *, attempted: bool = False
            ) -> RetrievalSearchV6Response:
                try:
                    final = (
                        "web"
                        if any(source.source_identity == "web" for source in response.sources)
                        else (
                            "kb"
                            if response.outcome == "results"
                            else "kb_degraded"
                            if response.sources
                            else "none"
                        )
                    )
                    service._score_trace.record(
                        query=request_body.query,
                        turn_id=grant.turn_id,
                        intent=intent,
                        requested_top_k=top_k,
                        result=result,
                        sources=[
                            source.model_dump(exclude_unset=True) for source in response.sources
                        ],
                        final=final,
                        levels=[{"level": "web", "status": "error"}] if attempted else [],
                        warnings=[
                            *response.notes,
                            *(
                                ["low_quality_evidence"]
                                if kb.outcome == "weak" and kb.sources
                                else []
                            ),
                        ],
                        kb_top_rerank_score_value=max(
                            (
                                source.score
                                for source in kb.sources
                                if source.score is not None
                                and not source.discipline_fallback
                                and source.discipline_match is not False
                            ),
                            default=None,
                        ),
                        degraded_before_web=False,
                        doc_disciplines=service._trace_doc_disciplines(route.kb_name, resource),
                    )
                except Exception:
                    response = response.model_copy(
                        update={
                            "notes": safe_notes(
                                [*response.notes, "Optional diagnostic trace failed."]
                            )
                        }
                    )
                return response

            if not web_supplement_allowed(kb_response=kb, scope=request_body.scope):
                if (
                    kb.outcome == "weak"
                    and kb.reason_code in _WEB_SUPPLEMENT_WEAK_REASONS
                    and request_body.scope is not None
                ):
                    kb = kb.model_copy(
                        update={"notes": safe_notes([*kb.notes, "Web supplement skipped: scope."])}
                    )
                return record(kb)
            web_result = None
            web_note = None
            deadline = min(started + total_seconds, time.monotonic() + web_seconds)
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                web_result = await asyncio.wait_for(
                    FallbackWebSearch(LibrarySearchConfig.from_env()).search(
                        query=request_body.query,
                        alternate_query=None,
                        intent=intent,
                        queries=service._retrieval_queries(result),
                        deadline_at=deadline,
                        exclude_chunk_ids=request_body.exclude_chunk_ids or [],
                    ),
                    timeout=remaining,
                )
            except Exception as exc:
                reason = "deadline" if isinstance(exc, TimeoutError) else "web_search_failed"
                web_note = f"Web supplement failed: {reason}; KB outcome and candidates retained."
            response = finalize_search_response(
                kb_response=kb,
                web_result=web_result,
                web_note=web_note,
                threshold=threshold,
            )
            # What failed may answer another search; what was left out stays left out all turn.
            if own.failure and response.reason_code == "no_more_sources":
                response = response.model_copy(update={"reason_code": "no_sources"})
            return record(response, attempted=remaining > 0)
    except ScopeError as exc:
        raise RetrievalHttpError(403, exc.code, "Retrieval scope is forbidden") from None
    except AccessError:
        raise RetrievalHttpError(403, "kb_forbidden", "Knowledge base is not accessible") from None
    except RetrievalHttpError:
        raise
    except Exception as exc:
        return classify_search_failure(phase="search", error=exc)
