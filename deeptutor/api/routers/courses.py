"""Course identity REST API, mounted at ``/api/courses``.

Errors use ``{"detail": {"code": "<snake_case>", "message": "...", ...extra}}``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from deeptutor.learning.academic_metadata import AcademicMetadata
from deeptutor.learning.course_binding import CourseBindingService
from deeptutor.learning.course_books import CourseBook, CourseBookAvailability
from deeptutor.learning.course_models import CourseError, SessionNotFoundError


class CourseCreateBody(BaseModel):
    discipline: str
    discipline_sub: str | None = None
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    books: list[CourseBook | str] = Field(default_factory=list)
    kind: str | None = None
    session_id: str | None = None
    proposal_id: str | None = None
    adopt_path_id: str | None = None


class CourseLookupBody(BaseModel):
    name: str
    discipline: str


class CoursePatchBody(BaseModel):
    revision: int
    canonical_name: str | None = None
    add_aliases: list[str] = Field(default_factory=list)
    remove_aliases: list[str] = Field(default_factory=list)
    status: str | None = None


class SuggestNameBody(BaseModel):
    session_id: str | None = None
    proposal_id: str | None = None
    legacy_path_id: str | None = None


class SessionCourseBody(BaseModel):
    course_id: str
    mode: str
    proposal_id: str | None = None


class LearningSessionBody(BaseModel):
    mode: str = "study"


class DeclineBody(BaseModel):
    proposal_id: str | None = None


class CourseRoute(APIRoute):
    """Request validation failures on course routes use the frozen error body."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def validated(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                return JSONResponse(
                    status_code=422,
                    content={
                        "detail": {
                            "code": "invalid_request",
                            "message": "The request body or query is invalid.",
                            "errors": jsonable_encoder(exc.errors()),
                        }
                    },
                )

        return validated


class CourseRouter:
    """Course routes as bound methods (no module-level handler functions)."""

    def __init__(self, service: CourseBindingService | None = None) -> None:
        self._service = service or CourseBindingService()
        self.router = APIRouter(route_class=CourseRoute)
        add = self.router.add_api_route
        add("", self.list_courses, methods=["GET"])
        add("", self.create_course, methods=["POST"], status_code=201)
        add("/metadata", self.academic_metadata, methods=["GET"])
        add("/lookup", self.lookup, methods=["POST"])
        add("/suggest-name", self.suggest_name, methods=["POST"])
        add("/sessions/{session_id}", self.session_view, methods=["GET"])
        add("/sessions/{session_id}", self.change_binding, methods=["PUT"])
        add("/sessions/{session_id}/decline", self.decline, methods=["POST"])
        add("/sessions/{session_id}/unbind", self.unbind, methods=["POST"])
        add(
            "/sessions/{session_id}/proposals/{proposal_id}/dismiss", self.dismiss, methods=["POST"]
        )
        add("/{course_id}", self.patch_course, methods=["PATCH"])
        add("/{course_id}/outline-prompted", self.outline_prompted, methods=["POST"])
        add("/{course_id}/confirm", self.confirm, methods=["POST"])
        add(
            "/{course_id}/sessions", self.create_learning_session, methods=["POST"], status_code=201
        )
        add("/{course_id}/archive", self.archive, methods=["POST"])
        add("/{course_id}/restore", self.restore, methods=["POST"])

    @staticmethod
    def _http(exc: CourseError) -> HTTPException:
        return HTTPException(status_code=exc.status_code, detail=exc.detail())

    @staticmethod
    def _session(session_id: str) -> str:
        value = str(session_id or "").strip()
        if not value or len(value) > 200:
            raise SessionNotFoundError("unknown conversation")
        return value

    async def academic_metadata(self) -> AcademicMetadata:
        return AcademicMetadata.current()

    async def list_courses(
        self, q: str = "", discipline: str = "", status: str = "active"
    ) -> dict[str, Any]:
        store = await self._service.store()
        courses = await asyncio.to_thread(
            store.list_courses, q=q, discipline=discipline, status=status
        )
        def project():
            availability = CourseBookAvailability(
                (book.get("kb_name"), book.get("document_key"))
                for course in courses
                for book in course.books
            )
            return {
                "courses": [
                    {**course.model_dump(), "books": availability.books(course.books)}
                    for course in courses
                ]
            }

        return await asyncio.to_thread(project)

    async def create_course(self, body: CourseCreateBody) -> dict[str, Any]:
        try:
            course, binding = await self._service.create(body.model_dump())
        except CourseError as exc:
            raise self._http(exc) from None
        result: dict[str, Any] = {"course": course.model_dump()}
        if binding is not None:
            result["binding"] = binding.model_dump()
        return result

    async def lookup(self, body: CourseLookupBody) -> dict[str, Any]:
        store = await self._service.store()
        try:
            found = await asyncio.to_thread(store.lookup, body.name, body.discipline)
        except CourseError as exc:
            raise self._http(exc) from None
        return {
            "exact": found["exact"].model_dump() if found["exact"] is not None else None,
            "alias_hit": found["alias_hit"].model_dump()
            if found["alias_hit"] is not None
            else None,
            "similar": [course.model_dump() for course in found["similar"]],
        }

    async def patch_course(self, course_id: str, body: CoursePatchBody) -> dict[str, Any]:
        store = await self._service.store()
        try:
            course = await asyncio.to_thread(
                lambda: store.update_course(
                    course_id,
                    revision=body.revision,
                    canonical_name=body.canonical_name,
                    add_aliases=body.add_aliases,
                    remove_aliases=body.remove_aliases,
                    status=body.status,
                )
            )
        except CourseError as exc:
            raise self._http(exc) from None
        return {"course": course.model_dump()}

    async def outline_prompted(self, course_id: str) -> dict[str, Any]:
        """Mark the outline prompt as shown; idempotent."""
        store = await self._service.store()
        try:
            course = await asyncio.to_thread(store.mark_outline_prompted, course_id)
        except CourseError as exc:
            raise self._http(exc) from None
        return {"course": course.model_dump()}

    async def confirm(self, course_id: str) -> dict[str, Any]:
        """The learner confirms the draft; designing -> final.

        Only ``path_status`` changes: the draft's materials were attached at the first
        build. A draft course (no outline yet) is refused with 422 ``mode_not_applicable``.
        """
        from deeptutor.learning.course_draft import CourseDraft

        store = await self._service.store()
        try:
            course = await asyncio.to_thread(
                CourseDraft.confirm_course, store.learning_store, course_id
            )
        except CourseError as exc:
            raise self._http(exc) from None
        return {"course": course.model_dump()}

    async def create_learning_session(
        self, course_id: str, body: LearningSessionBody | None = None
    ) -> dict[str, Any]:
        """Open a new study conversation already bound to this course.

        The course's planning conversation is untouched. ``mode`` is the conversation type the
        learner is continuing (``study`` by default; ``review`` is the other learning type).
        """
        try:
            session, binding = await self._service.create_learning_session(
                course_id, mode=(body.mode if body is not None else "study")
            )
        except CourseError as exc:
            raise self._http(exc) from None
        return {"session": session, "binding": binding.model_dump()}

    async def archive(self, course_id: str) -> dict[str, Any]:
        """Hide the course and its default path; all data stays. Idempotent."""
        return await self._set_status(course_id, "archived")

    async def restore(self, course_id: str) -> dict[str, Any]:
        """Bring an archived course back. Idempotent."""
        return await self._set_status(course_id, "active")

    async def _set_status(self, course_id: str, status: str) -> dict[str, Any]:
        # The store is the caller's own (per-user learning root), so another user's course id is a 404.
        store = await self._service.store()
        try:
            course = await asyncio.to_thread(store.set_status, course_id, status)
        except CourseError as exc:
            raise self._http(exc) from None
        return {"course": course.model_dump()}

    async def suggest_name(self, body: SuggestNameBody) -> dict[str, Any]:
        try:
            return await self._service.suggest_name(
                session_id=body.session_id or "",
                proposal_id=body.proposal_id or "",
                legacy_path_id=body.legacy_path_id or "",
            )
        except CourseError as exc:
            raise self._http(exc) from None

    async def session_view(self, session_id: str) -> dict[str, Any]:
        try:
            sid = self._session(session_id)
        except CourseError as exc:
            raise self._http(exc) from None
        store = await self._service.store()
        view = await asyncio.to_thread(store.session_view, sid)
        return {
            "binding": view["binding"].model_dump() if view["binding"] is not None else None,
            "course": view["course"].model_dump() if view["course"] is not None else None,
            "proposals": [proposal.wire() for proposal in view["proposals"]],
        }

    async def change_binding(self, session_id: str, body: SessionCourseBody) -> dict[str, Any]:
        try:
            change = await self._service.change_binding(
                self._session(session_id),
                course_id=body.course_id,
                mode=body.mode,
                proposal_id=body.proposal_id or "",
            )
        except CourseError as exc:
            raise self._http(exc) from None
        return {
            "binding": change.binding.model_dump(),
            "backfilled_rows": change.backfilled_rows,
            "mastery_rows_left_on_previous_path": change.mastery_rows_left_on_previous_path,
        }

    async def decline(self, session_id: str, body: DeclineBody | None = None) -> dict[str, Any]:
        try:
            binding = await self._service.decline(
                self._session(session_id), proposal_id=(body.proposal_id if body else "") or ""
            )
        except CourseError as exc:
            raise self._http(exc) from None
        return {"binding": binding.model_dump()}

    async def unbind(self, session_id: str) -> dict[str, Any]:
        """"移出课程". The next turn runs unbound; recorded learning data stays.

        Idempotent: a conversation that is not bound answers ``unbound: false`` with its current binding.
        409 ``turn_running`` while a turn of the conversation runs; 404 for an unknown conversation.
        """
        try:
            removal = await self._service.unbind(self._session(session_id))
        except CourseError as exc:
            raise self._http(exc) from None
        return {
            "unbound": removal.changed,
            "previous_course_id": removal.previous_course_id,
            "binding": removal.binding.model_dump() if removal.binding is not None else None,
        }

    async def dismiss(self, session_id: str, proposal_id: str) -> dict[str, Any]:
        try:
            sid = self._session(session_id)
            store = await self._service.store()
            proposal = await asyncio.to_thread(store.dismiss, sid, proposal_id)
        except CourseError as exc:
            raise self._http(exc) from None
        return {"proposal": proposal.wire()}


router = CourseRouter().router

__all__ = ["CourseRouter", "router"]
