# MIT-licensed project file (not derived from DeepTutor sources).
"""References from the student's own libraries: which ones count, and their place in the answer."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from deeptutor.core.errors import AccessError
from deeptutor.services.rag.pipelines.library_search.final_sources import content_hash

if TYPE_CHECKING:
    from deeptutor.multi_user.models import KnowledgeResource
    from deeptutor.services.rag.pipelines.library_search.own_libraries import OwnSearchResult

#: Course books get this small lead among passages of the same layer.
COURSE_LEAD = 0.02
FAILED_NOTE = "Student's own materials could not be searched."

# Library kinds determine the backend's search tiers, not the storage service's policy.
SEARCH_TIERS = {
    "from_student": (("conversation",), ("own",)),
    "reference": (("own", "shared"),),
}
# ``rag/attachment_library.py`` once stored files saved from a conversation under such names.
_SAVED_NAME = re.compile(r"^conversation/[0-9a-f]{32}_")


@dataclass(frozen=True, slots=True)
class OwnLibrary:
    ref: str
    resource: KnowledgeResource
    folder: Path

    def aliases(self, user_id: str) -> set[str]:
        """The names a course may use for this library, except the bare one."""
        scope, name = self.ref.split(":kb:", 1)
        names = {self.ref, f"account:{user_id}:{self.ref.removeprefix('account:')}"}
        return names | {f"user:kb:{name}"} if scope == "account" else names


@dataclass(slots=True)
class OwnMaterials:
    """The libraries to search for one request, and what the answer must say about the others."""

    user_id: str = ""
    libraries: dict[str, OwnLibrary] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: ``search_timeout`` or ``search_failed`` if a library or the lookup failed.
    failure: str | None = None
    #: Whether another request of this turn may find what this one did not look at.
    incomplete: bool = False
    shared_libraries_unreadable: bool = False

    @property
    def folders(self) -> dict[str, Path]:
        return {ref: library.folder for ref, library in self.libraries.items()}

    def course_names(
        self, textbook: str | None, *, allow_bare_names: bool = True
    ) -> dict[str, set[str]]:
        """The names by which a course means each library.

        A bare name that the textbook library (``textbook``) also has means that one.
        Without textbook routing, callers must not treat bare names as own-library aliases.
        """
        return {
            ref: library.aliases(self.user_id)
            | (({library.resource.name} - {textbook}) if allow_bare_names else set())
            for ref, library in self.libraries.items()
        }

    def report(self, result: OwnSearchResult | None, threshold: float) -> None:
        """Add to ``notes`` what the search, if there was one, did not cover.

        ``threshold``: the score from which a passage counts as found.
        """
        from deeptutor.services.rag.pipelines.library_search.own_libraries import MAX_OWN_LIBRARIES

        if result is not None:
            self.failure = result.failure or self.failure
            if result.unread_files:
                self.notes.append(
                    f"Student's own materials not searched yet: {result.unread_files} files."
                )
            if result.unsupported_files:
                self.notes.append(
                    "Student's own materials in a format that cannot be searched: "
                    f"{result.unsupported_files} files."
                )
            if result.over_limit:
                self.notes.append(
                    "Student's own materials not searched: "
                    f"{result.over_limit} libraries over the limit of {MAX_OWN_LIBRARIES}."
                )
            found = any((row.get("score") or 0.0) >= threshold for row in result.sources)
            if result.unranked and not found:
                self.incomplete = True
                self.notes.append(
                    "Student's own materials in another language searched by shared words only: "
                    f"{result.unranked} passages."
                )
        if self.failure:
            self.incomplete = True
            self.notes += [FAILED_NOTE, f"部分检索不可用:{self.failure}"]


def is_own(resource: Any) -> bool:
    """Whether the storage of the acting account holds the library.

    An administrator's storage is the shared catalog, so its libraries are nobody's own.
    """
    return (
        getattr(resource, "source", None) == "user"
        and not getattr(resource, "assigned", False)
        and not str(resource.id).startswith("admin:")
    )


def resolve_shared(name: str, resolve: Callable[[str], Any]) -> tuple[str, Any]:
    """Resolve a library that a grant names, and the name that finds it again.

    A bare name finds the student's own library first. If a shared one has the same name, the
    grant means that one: own libraries are searched without being named.
    """
    resource = resolve(name)
    if ":" in name or not is_own(resource):
        return name, resource
    try:
        shared = resolve(f"admin:kb:{name}")
    except AccessError as exc:
        if exc.status_code not in {403, 404}:
            raise
        return name, resource
    return (f"admin:kb:{name}", shared) if shared is not None else (name, resource)


def find_own_materials() -> OwnMaterials:
    """Look up the libraries that belong to the current student, now.

    Libraries that the resolver refuses are left out. Any other failure means that none is
    searched: a part of the answer about access is not an answer.
    """
    from deeptutor.access.account import get_current_user
    from deeptutor.access.knowledge import (
        list_knowledge_bases_in_scope_with_status,
        resolve_for_rag,
        single_access_decision,
    )
    from deeptutor.access.knowledge_resources import qualified_kb_id
    from deeptutor.access.library import storage_owner_id
    from deeptutor.knowledge.kb_types import is_connected_kb
    from deeptutor.multi_user.paths import current_workspace_id, workspace_context
    from deeptutor.services.rag.factory import LIBRARY_SEARCH_PROVIDER
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    from .retrieval_search_v6_runtime import resolve_search_provider

    found = OwnMaterials(user_id=str(get_current_user().id))
    resources: list[tuple[str, Any]] = []
    with single_access_decision():
        for workspace_id in dict.fromkeys(("", current_workspace_id())):
            with workspace_context(workspace_id):
                rows, shared_unreadable = list_knowledge_bases_in_scope_with_status()
            found.shared_libraries_unreadable |= shared_unreadable
            for row in rows:
                if row.get("source") != "user" or row.get("assigned"):
                    continue
                ref = qualified_kb_id(str(row["name"]), workspace_id)
                try:
                    resource = resolve_for_rag(ref)
                except AccessError as exc:
                    if exc.status_code in {403, 404}:
                        continue
                    raise
                if is_own(resource) and not is_connected_kb(resource.metadata):
                    resources.append((ref, resource))
    unowned = 0
    for ref, resource in resources:
        # The same rule as ``access.library``: old libraries record no owner and belong to the
        # account that stores them.
        owner = resource.metadata.get("owner_id")
        if (storage_owner_id(ref) if owner is None else owner) != found.user_id:
            unowned += 1
            continue
        try:
            if resolve_search_provider(resource.base_dir, resource.name) != LIBRARY_SEARCH_PROVIDER:
                raise ValueError("unsupported provider")
            folder = resolve_kb_dir(resource.base_dir, resource.name)
        except (OSError, ValueError, AccessError):
            found.failure = "search_failed"
            continue
        found.libraries[ref] = OwnLibrary(ref, resource, folder)
    if unowned:
        found.notes.append(
            f"Student's own materials not searched: {unowned} libraries without a clear owner."
        )
    return found


def display_title(document_key: str, title: str) -> str:
    """The file name as the student knows it."""
    if _SAVED_NAME.match(document_key):
        return _SAVED_NAME.sub("", document_key)
    return title


def effective_score(row: Mapping[str, Any]) -> float | None:
    """The score that orders a row within its layer (``CourseBookOrdering``)."""
    score = row.get("score")
    if score is None:
        return None
    weight = row.get("rank_weight")
    lead = COURSE_LEAD if row.get("source_identity") == "course_material" else 0.0
    return score * (1.0 if weight is None else weight) + lead


def place_own_rows(
    textbook: Sequence[dict[str, Any]], own: Sequence[dict[str, Any]], *, threshold: float
) -> list[dict[str, Any]]:
    """Put own passages into the ordered textbook passages, whose order does not change.

    One that also counts as found (``threshold``) stands by its score in the leading layer, the
    passages of the question's discipline. A weaker one never passes a textbook passage that
    matches at least as well, whatever its layer.
    """
    scores = [effective_score(row) for row in textbook]

    def slot(row: dict[str, Any]) -> int:
        score = effective_score(row)
        if score is None:
            return len(textbook)
        if row["score"] >= threshold:
            return next(
                (
                    index
                    for index, (other, value) in enumerate(zip(textbook, scores, strict=True))
                    if other.get("backfill") or value is None or value < score
                ),
                len(textbook),
            )
        return max(
            (index + 1 for index, value in enumerate(scores) if value is None or value >= score),
            default=0,
        )

    ranked = sorted(own, key=lambda row: -(effective_score(row) or 0.0))
    slots = [slot(row) for row in ranked]
    placed: list[dict[str, Any]] = []
    for index in range(len(textbook) + 1):
        placed += [row for row, place in zip(ranked, slots, strict=True) if place == index]
        placed += textbook[index : index + 1]
    return placed


def drop_copies(
    textbook: Sequence[dict[str, Any]], own: Sequence[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep one of the same text: the course book, else the shared book, else the first own file.

    ``textbook`` may also be passages the student sent; those stay, whatever an own file is.
    """

    def texts(rows: Collection[dict[str, Any]], *, course: bool = False) -> set[str]:
        return {
            content_hash(row["text"])
            for row in rows
            if not course or row.get("source_identity") in ("course_material", "from_student")
        }

    course = texts(own, course=True) - texts(textbook, course=True)
    kept = [row for row in textbook if content_hash(row["text"]) not in course]
    seen = texts(kept)
    kept_own = []
    for row in sorted(own, key=lambda row: row.get("source_identity") != "course_material"):
        if (text := content_hash(row["text"])) not in seen:
            seen.add(text)
            kept_own.append(row)
    return kept, kept_own


def measure_own_rows(
    textbook: Sequence[dict[str, Any]], own: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The own passages that can stand beside the textbook ones if their own ranking failed.

    The score belongs to the text, so one with a scored copy in the textbook takes that score. The
    others stay only if nothing is scored: unmeasured passages never stand beside measured ones.
    """
    if any(row["score"] is not None for row in own):
        return list(own)
    known = {
        content_hash(row["text"]): row["score"] for row in textbook if row["score"] is not None
    }
    if not known:
        return list(own)
    return [
        dict(row, score=known[text]) for row in own if (text := content_hash(row["text"])) in known
    ]


def choose_rows(
    rows: Sequence[dict[str, Any]], top_k: int, own: Collection[str], *, threshold: float
) -> list[dict[str, Any]]:
    """The first ``top_k`` rows, but neither side pushes out the best of the other.

    If both sides have passages that count as found, at least two of the shared libraries (or all
    there are) and one of the student's own (libraries ``own``) are among them, in their order.
    As in ``classify_kb_search``, one from a book that does not fit the question's discipline
    does not count, however well it matches.
    """

    def is_found(row: Mapping[str, Any]) -> bool:
        return (
            not row.get("discipline_fallback")
            and row.get("discipline_match") is not False
            and (row.get("score") or 0) >= threshold
        )

    sides: dict[bool, list[int]] = {True: [], False: []}
    for index, row in enumerate(rows):
        if is_found(row):
            sides[row.get("library_ref") in own].append(index)
    kept: list[int] = []
    if top_k > 1 and all(sides.values()):
        kept = sides[False][: min(2, top_k - 1)] + sides[True][:1]
    elif top_k > 1 and sides[True]:
        textbook_side = [
            index for index, row in enumerate(rows) if row.get("library_ref") not in own
        ]
        if textbook_side:
            kept = [textbook_side[0], sides[True][0]]
    others = [index for index in range(len(rows)) if index not in kept]
    chosen = sorted(kept + others[: max(0, top_k - len(kept))])
    return [rows[index] for index in chosen]
