"""Course identity value objects, name normalization and the frozen wire shapes (interface v1).

Field names are part of the frozen interface v1: ``Course``, ``Binding`` and the
``tm_course_proposal`` object, the ``deeptutor.course.v1`` block sent to tm-service and the
``deeptutor.session_course.v1`` session meta. Nothing here touches storage.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from typing import Any, ClassVar
import unicodedata

from pydantic import BaseModel, Field, field_validator

from deeptutor.learning.academic_metadata import SubjectVocabulary
from deeptutor.learning.models import LearningEvidence


class CourseError(Exception):
    """A course operation that the REST layer maps to ``{"detail": {"code", "message", ...}}``."""

    status_code: ClassVar[int] = 400
    code: ClassVar[str] = "course_error"

    def __init__(self, message: str = "", **extra: Any) -> None:
        super().__init__(message or self.code)
        self.message = message or self.code
        self.extra = extra

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


class InvalidCourseInputError(CourseError):
    status_code = 422
    code = "invalid_course_input"


class CourseExistsError(CourseError):
    status_code = 409
    code = "course_exists"


class PathAlreadyLinkedError(CourseError):
    status_code = 409
    code = "path_already_linked"


class TurnRunningError(CourseError):
    status_code = 409
    code = "turn_running"


class PreferenceClearError(CourseError):
    status_code = 500
    code = "preference_clear_failed"


class RevisionConflictError(CourseError):
    status_code = 409
    code = "revision_conflict"


class CourseNotFoundError(CourseError):
    status_code = 404
    code = "course_not_found"


class PathNotFoundError(CourseError):
    status_code = 404
    code = "path_not_found"


class ProposalNotFoundError(CourseError):
    status_code = 404
    code = "proposal_not_found"


class SessionNotFoundError(CourseError):
    status_code = 404
    code = "session_not_found"


class ModeNotApplicableError(CourseError):
    status_code = 422
    code = "mode_not_applicable"


class SuggestionUnavailableError(CourseError):
    status_code = 503
    code = "suggestion_unavailable"


class CourseVocabulary(SubjectVocabulary):
    """The discipline vocabulary and the enumerations of the frozen interface."""

    KINDS: ClassVar[tuple[str, ...]] = ("multi_book", "single_book")
    PATH_STATUSES: ClassVar[tuple[str, ...]] = ("draft", "designing", "final")
    COURSE_STATUSES: ClassVar[tuple[str, ...]] = ("active", "archived")

    @classmethod
    def require_discipline(cls, value: Any) -> str:
        discipline = str(value or "").strip()
        if discipline not in cls.DISCIPLINES:
            raise InvalidCourseInputError(f"discipline must be one of {', '.join(cls.DISCIPLINES)}")
        return discipline

    @classmethod
    def require_subtype(cls, discipline: str, value: Any) -> str:
        subtype = str(value or "").strip()
        if not subtype:
            return ""
        if discipline != "medical" or subtype not in cls.MEDICAL_SUBTYPES:
            raise InvalidCourseInputError("discipline_sub is only a medical subtype")
        return subtype

    @classmethod
    def guess(cls, value: Any) -> str:
        """A model's discipline guess, or ``""`` when it is outside the vocabulary (never sent verbatim)."""
        guess = str(value or "").strip()
        return guess if guess in cls.DISCIPLINES else ""


class CourseNameKey:
    """The ``name_key`` / ``alias_key`` rule.

    NFKC, casefold, then every whitespace character and the listed punctuation are removed. Nothing else
    is folded (traditional/simplified Chinese, plurals and synonyms stay distinct). Because NFKC runs
    first, full-width variants of the listed ASCII characters are removed too.
    """

    REMOVED: ClassVar[frozenset[str]] = frozenset(
        "《》〈〉“”‘’\"'「」『』()（）[]【】·-_—:：,，.。"
    )
    #: The literal matcher ignores keys shorter than this (a one-letter alias would match any message).
    MIN_LITERAL_KEY = 2

    @classmethod
    def of(cls, text: Any) -> str:
        folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
        return "".join(ch for ch in folded if not ch.isspace() and ch not in cls.REMOVED)

    @classmethod
    def require(cls, text: Any, *, field: str = "name") -> str:
        key = cls.of(text)
        if not key:
            raise InvalidCourseInputError(f"{field} is empty after normalization", field=field)
        return key


class Course(BaseModel):
    """``Course`` of the frozen interface v1, with the v1.1 ``outline_prompted_at``."""

    course_id: str
    discipline: str
    discipline_sub: str = ""
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    path_id: str
    path_status: str = "draft"
    kind: str = "multi_book"
    books: list[dict[str, Any]] = Field(default_factory=list)
    status: str = "active"
    origin: str = "user_create"
    revision: int = 1
    created_at: float
    updated_at: float
    outline_prompted_at: float | None = None

    @field_validator("books", mode="before")
    @classmethod
    def normalize_books(cls, value: Any) -> list[dict[str, Any]]:
        from deeptutor.learning.course_books import CourseBooks

        return CourseBooks.entries(value or [])


class CourseBinding(BaseModel):
    """``Binding`` of the frozen interface v1."""

    binding_id: str
    session_id: str
    course_id: str = ""
    state: str
    source: str
    confirmed: bool = False
    origin_turn_id: str = ""
    created_at: float
    resolved_at: float | None = None
    ended_at: float | None = None


class CourseProposal(BaseModel):
    """The ``tm_course_proposal`` object, also the REST ``Proposal``."""

    SCHEMA: ClassVar[str] = "deeptutor.course_proposal.v1"

    schema_: str = Field(default="deeptutor.course_proposal.v1", alias="schema")
    proposal_id: str
    session_id: str
    turn_id: str
    binding_id: str = ""
    kind: str
    status: str = "open"
    current: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    suggested_name: str = ""
    suggested_discipline: str = ""
    legacy_path_id: str = ""
    fallback: bool = False

    model_config = {"populate_by_name": True}

    def wire(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True)

    @classmethod
    def course_ref(cls, course: Course) -> dict[str, Any]:
        return {
            "course_id": course.course_id,
            "canonical_name": course.canonical_name,
            "discipline": course.discipline,
        }


class CourseMatch(BaseModel):
    """The matcher's decision, persisted as ``tm_course_proposals.jev_json``."""

    decision: str
    course_id: str | None = None
    confidence: float | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    discipline_guess: str | None = None
    fallback: bool = False
    reason: str
    model: str = ""
    latency_ms: int = 0


class CourseShift(BaseModel):
    """A shift-check hit: another course clearly fits, the current one clearly does not."""

    course_id: str
    p: float
    current_p: float
    model: str = ""
    latency_ms: int = 0


class LearningEvidenceView(LearningEvidence):
    """Evidence as read projections show it; evidence whose conversation was deleted is labelled."""

    DELETED_LABEL: ClassVar[str] = "来自已删除对话"

    session_deleted: bool = False
    provenance_label: str = ""


class CourseWireBlock:
    """The ``deeptutor.course.v1`` block and the ``deeptutor.session_course.v1`` meta (11.3)."""

    SCHEMA = "deeptutor.course.v1"
    SESSION_SCHEMA = "deeptutor.session_course.v1"
    MAX_ALIASES = 8
    MAX_BOOKS = 16
    MAX_TEXT = 120
    MAX_BYTES = 4096
    STATUSES = ("bound", "pending", "declined", "none")

    @classmethod
    def none(cls) -> dict[str, Any]:
        return cls.build("none")

    @classmethod
    def build(
        cls,
        status: str,
        *,
        binding: CourseBinding | None = None,
        course: Course | None = None,
    ) -> dict[str, Any]:
        bound = status == "bound" and course is not None
        block = {
            "schema": cls.SCHEMA,
            "status": status if status in cls.STATUSES else "none",
            "course_id": course.course_id if bound else "",
            "canonical_name": course.canonical_name if bound else "",
            "discipline": course.discipline if bound else "",
            "discipline_sub": course.discipline_sub if bound else "",
            "aliases": list(course.aliases) if bound else [],
            "path_id": course.path_id if bound else "",
            "path_status": course.path_status if bound else "",
            "kind": course.kind if bound else "",
            # The tutoring v1 protocol retains its document-key string projection.
            "books": [book["document_key"] for book in course.books if not book["unresolved"]]
            if bound
            else [],
            "binding_id": binding.binding_id if binding is not None else "",
            "binding_source": binding.source if binding is not None else "",
            "confirmed": bool(binding.confirmed) if binding is not None else False,
        }
        return cls.bounded(block)

    @classmethod
    def bounded(cls, raw: Any) -> dict[str, Any]:
        """A well-formed block within the wire limits; an unusable input becomes ``none``."""
        if not isinstance(raw, dict):
            return cls.none()
        status = str(raw.get("status") or "none")
        if status not in cls.STATUSES:
            status = "none"
        block: dict[str, Any] = {"schema": cls.SCHEMA, "status": status}
        # Ids are never cut (a truncated id names nothing); only text fields are bounded.
        for key in ("course_id", "path_id", "binding_id"):
            block[key] = str(raw.get(key) or "")
        for key in (
            "canonical_name",
            "discipline",
            "discipline_sub",
            "path_status",
            "kind",
            "binding_source",
        ):
            block[key] = str(raw.get(key) or "")[: cls.MAX_TEXT]
        block["aliases"] = cls._strings(raw.get("aliases"), cls.MAX_ALIASES)
        block["books"] = cls._strings(raw.get("books"), cls.MAX_BOOKS)
        block["confirmed"] = raw.get("confirmed") is True
        if status != "bound":
            for key in ("course_id", "canonical_name", "discipline", "discipline_sub", "path_id"):
                block[key] = ""
            block["path_status"] = ""
            block["kind"] = ""
            block["aliases"] = []
            block["books"] = []
        ordered = {key: block[key] for key in cls.key_order()}
        while cls.size(ordered) > cls.MAX_BYTES and (ordered["books"] or ordered["aliases"]):
            (ordered["books"] or ordered["aliases"]).pop()
        while cls.size(ordered) > cls.MAX_BYTES and ordered["canonical_name"]:
            ordered["canonical_name"] = ordered["canonical_name"][:-8]
        return ordered

    @classmethod
    def key_order(cls) -> tuple[str, ...]:
        return (
            "schema",
            "status",
            "course_id",
            "canonical_name",
            "discipline",
            "discipline_sub",
            "aliases",
            "path_id",
            "path_status",
            "kind",
            "books",
            "binding_id",
            "binding_source",
            "confirmed",
        )

    @classmethod
    def size(cls, block: dict[str, Any]) -> int:
        return len(json.dumps(block, ensure_ascii=False).encode("utf-8"))

    @classmethod
    def session_meta(cls, block: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": cls.SESSION_SCHEMA,
            "status": block.get("status", "none"),
            "course_id": block.get("course_id", ""),
            "canonical_name": block.get("canonical_name", ""),
            "discipline": block.get("discipline", ""),
            "binding_id": block.get("binding_id", ""),
            "confirmed": bool(block.get("confirmed")),
        }

    @classmethod
    def _strings(cls, value: Any, limit: int) -> list[str]:
        if not isinstance(value, (list, tuple)):
            return []
        return [str(item)[: cls.MAX_TEXT] for item in value if str(item or "")][:limit]


__all__ = [
    "Course",
    "CourseBinding",
    "CourseError",
    "CourseExistsError",
    "CourseMatch",
    "CourseNameKey",
    "CourseNotFoundError",
    "CourseProposal",
    "CourseShift",
    "CourseVocabulary",
    "CourseWireBlock",
    "InvalidCourseInputError",
    "LearningEvidenceView",
    "ModeNotApplicableError",
    "PathAlreadyLinkedError",
    "PathNotFoundError",
    "ProposalNotFoundError",
    "RevisionConflictError",
    "SessionNotFoundError",
    "SuggestionUnavailableError",
    "TurnRunningError",
]
