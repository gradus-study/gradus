"""Deadline and retrieval-value checks for the turn boundary and the dialogue planner.

These checks interpret transport values, not open student input. Semantic choices remain
with the model.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeVar, get_args

from .discipline import DisciplineVerdict
from .retrieval_types import VALID_TYPES
from .source_identity import MaterialKind
from .turn_model import DeadlineCancelSearchBudget, RequestCriteria, RetrievalRequest

T = TypeVar("T")


@dataclass(frozen=True)
class LearnerRoute:
    """Internal formed intent; never a public request or learner-profile field."""

    kind: Literal["default", "direct", "method"]
    method: str | None = None
    direct: bool = False


def check_cancel(budget: DeadlineCancelSearchBudget) -> None:
    """Cancellation propagates; it must never turn into an unavailable fallback."""
    signal = budget.cancel_event
    if signal() if callable(signal) else signal.is_set():
        raise asyncio.CancelledError


async def await_budget(awaitable: Awaitable[T], budget: DeadlineCancelSearchBudget) -> T:
    """Bound a port call by the shared clock and cancellation marker."""
    try:
        check_cancel(budget)
        if time.monotonic() >= budget.deadline:
            raise TimeoutError
    except BaseException:
        # Do not schedule an already expired/cancelled port coroutine.
        if hasattr(awaitable, "close"):
            awaitable.close()
        raise
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            check_cancel(budget)
            remaining = budget.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            done, _ = await asyncio.wait((task,), timeout=min(remaining, 0.05))
            check_cancel(budget)
            if time.monotonic() >= budget.deadline:
                raise TimeoutError
            if done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def valid_retrieval_request(value: Any) -> bool:
    """Check structure/vocabulary only; suitability belongs to the model ports."""
    return (
        isinstance(value, RetrievalRequest)
        and isinstance(value.content, str) and bool(value.content.strip())
        and value.material_kind in get_args(MaterialKind)
        and isinstance(value.criteria, RequestCriteria)
        and isinstance(value.criteria.content_types, tuple)
        and all(isinstance(t, str) and t in VALID_TYPES for t in value.criteria.content_types)
        and isinstance(value.criteria.preferred_books, tuple)
        and len(value.criteria.preferred_books) <= 50
        and all(isinstance(book, str) and 0 < len(book) <= 256 for book in value.criteria.preferred_books)
        and len(set(value.criteria.preferred_books)) == len(value.criteria.preferred_books)
        and isinstance(value.criteria.restricted_books, tuple)
        and len(value.criteria.restricted_books) <= 50
        and all(isinstance(book, str) and 0 < len(book) <= 256 for book in value.criteria.restricted_books)
        and len(set(value.criteria.restricted_books)) == len(value.criteria.restricted_books)
        and _valid_discipline(value.criteria.discipline)
        and isinstance(value.fallback, bool)
        and isinstance(value.restriction_dropped, bool)
        and not (value.restriction_dropped and value.criteria.restricted_books)
    )


def drop_unknown_book_restriction(
    request: RetrievalRequest, *, known_documents: tuple[str, ...],
) -> RetrievalRequest:
    """Drop the whole restriction if any book is unknown; preserve all other criteria.

    Call only after structural validation. Membership is a closed-set identifier
    check, not a title/keyword match. Known does not imply explicitly requested:
    the boundary independently confirms that via JEV before accepting a restriction.
    """
    if set(request.criteria.restricted_books) <= set(known_documents):
        return request
    return replace(
        request, criteria=replace(request.criteria, restricted_books=()),
        restriction_dropped=True,
    )


def _valid_discipline(value: Any) -> bool:
    return value is None or (
        isinstance(value, DisciplineVerdict)
        and value.main in DisciplineVerdict.VALID_MAIN
        and value.source in DisciplineVerdict.VALID_SOURCE
        and (value.sub is None or (
            value.main == "medical" and value.sub in DisciplineVerdict.VALID_SUB
        ))
        and (value.confidence is None or (
            not isinstance(value.confidence, bool)
            and isinstance(value.confidence, (int, float))
            and math.isfinite(value.confidence) and 0 <= value.confidence <= 1
        ))
    )
