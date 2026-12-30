"""Host capabilities required by the teaching pipeline.

The teaching package owns the contracts; concrete applications provide the
implementations.  All methods deliberately retain the data shapes currently
used by the teaching pipeline so changes here do not alter teaching semantics.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Protocol, Sequence


class BridgeError(Exception):
    """A safe, typed failure from the retrieval bridge."""

    def __init__(
        self, code: str, message: str = "", status: int | None = None
    ) -> None:
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message or code)


class BridgeFatalError(BridgeError):
    """A contract incompatibility the turn cannot continue past; never degraded, never retried.

    ``unsupported_schema_version`` is the first member: a narrower request or a missing optional field cannot
    fix a version mismatch, so the whole turn ends with ``error(code)`` instead of an empty/degraded answer.
    An ordinary :class:`BridgeError` keeps its degradable meaning.
    """


class RetrievalPort(Protocol):
    """Knowledge-base search."""

    async def search_knowledge(
        self,
        *,
        query: str,
        kb_ids: Optional[Sequence[str]],
        count: int,
        user: Mapping[str, Any],
    ) -> Any:
        """Search the given knowledge bases (``None`` = every base the user may read)."""
        ...


class BridgeRetrievalPort(Protocol):
    """Internal retrieval endpoint used when no local retrieval is allowed.

    ``discipline`` (attribute, default None): the per-turn ``DisciplineVerdict`` sent on ``search`` and
    ``figures``. The port is per turn."""

    def set_discipline(self, discipline: Optional[Any]) -> None:
        """Bind the per-turn ``DisciplineVerdict`` used by ``search`` and ``figures``."""
        ...

    async def search(
        self,
        *,
        query: str,
        material_kind: str,
        intent: Mapping[str, Any],
        top_k: int,
        scope: Optional[Mapping[str, Any]] = None,
        discipline: Optional[Any] = None,
        exclude_chunk_ids: Sequence[str] = (),
        exclude_asset_ids: Sequence[str] = (),
    ) -> Mapping[str, Any]:
        """Return endpoint JSON or raise :class:`BridgeError`.

        ``material_kind``: ``"from_student"`` for something of the student's own to talk about,
        ``"reference"`` for anything else. ``intent``, ``discipline`` and ``scope`` describe references
        and are not sent with ``"from_student"``. ``exclude_*`` name what the turn already has.

        ``discipline`` overrides the per-turn verdict for this call.

        ``scope`` (exercise turns only): ``{"document_keys", "page_index_start", "page_index_end",
        "exclude_document_keys", "prefer_document_keys"}``. Callers pass it only to a ``search`` that accepts it
        and filter the returned sources themselves as well."""
        ...

    async def figures(
        self,
        *,
        query: str,
        step_text: str,
        ref_chunk_ids: Sequence[str],
        discipline: Optional[Any] = None,
        include_images: bool = False,
        mode: str = "select",
    ) -> Mapping[str, Any]:
        """Per-step figure selection (``POST /internal/tm/retrieval/figures``).

        ``mode="candidates"`` returns the step's coarse, unjudged candidates for the planner.

        ``ref_chunk_ids`` are the step's ordered refs as chunk ids (first = same-book anchor;
        window sources contribute their member ids).  ``include_images`` asks the host to attach
        figure images (``include_images`` of the figure request; the implementation sends it only when true).  Returns the endpoint JSON
        (``figures``, ``viz_suggested``, ``status``, ``discipline``, ``unresolved_refs``) or
        raises :class:`BridgeError` (e.g. 400 ``unknown_chunk_id``, timeout, 5xx).
        """
        ...

    async def session_source(self, *, archive_id: str, offset: int = 0) -> Mapping[str, Any]:
        """Return a dt.session_source.v1 page using this turn's identity, or raise BridgeError."""
        ...

    async def source_text(self, *, document_id: str, page_index: Optional[int] = None,
                          pictures: int = 4, rotation: int = 0,
                          timeout_seconds: float = 15.0) -> Mapping[str, Any]:
        """Read one attachment of this conversation: any dt.source_text.v3 answer, or raise BridgeError.

        ``page_index`` limits the read to one page. ``pictures`` is how many page images to return, 0 for
        none; a photo is one. ``rotation`` turns them clockwise, counted from the original.
        """
        ...

    async def about_me(self) -> Mapping[str, Any]:
        """Read saved learner information with this turn's grant, or raise BridgeError."""
        ...

    async def learner_record_detail(
        self, *, ref: str, page: int | None = None
    ) -> Mapping[str, Any]:
        """Read a summary ref with this turn's grant via POST /internal/tm/learning/record.

        Only conversation refs accept a page (starting at 1). Return a validated
        dt.learner_record_detail.v1 ok/not_found envelope, or raise BridgeError.
        The backend enforces which refs this turn may read and rechecks deletion.
        """
        ...


class HostPorts(Protocol):
    """Aggregate used by pipeline objects.

    Course and learner data belong to DeepTutor and lesson.db is never opened
    (tm-service's ``ServiceHost`` is the only host).
    """

    retrieval: RetrievalPort
