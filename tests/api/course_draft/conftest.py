# MIT-licensed project file (not derived from DeepTutor sources).
"""A student with a real shelf, and the calls the course draft tests share. Offline: no model."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from typing import Any

import httpx
import pytest

from deeptutor.capabilities.mastery.tools import (
    MasteryBuildTool,
    MasterySourcesTool,
    MasteryStatusTool,
)
from deeptutor.learning import fill_blank_jev
from deeptutor.learning.course_draft import CourseDraft
from deeptutor.learning.storage import LearningStore
from tests._support.libraries import Libraries, Library
from tests.acceptance.course_identity.harness import (
    CourseApi,
    ScriptedJev,
    _block_external_sockets,
    manifest_routers,
)
from tests.multi_user.conftest import as_user as as_user

STUDENT = "student-1"

Documents = Mapping[str, tuple[str, str, str]]


def shelve(
    libraries: Libraries,
    name: str,
    documents: Documents,
    *,
    readers: tuple[str, ...] = (STUDENT,),
    owner: str = "",
    **entry: str,
) -> Library:
    """A library of books, each given as (kind, title, discipline).

    It is the private library of ``owner``, or one of the site that ``readers`` may read.
    """
    files = dict.fromkeys(documents, b"%PDF")
    if owner:
        library = libraries.own(owner, name, files, **entry)
    else:
        library = libraries.site(name, files, **entry)
        for reader in readers:
            libraries.grant(reader, library.ref)
    for key, (kind, title, discipline) in documents.items():
        library.describe(key, kind=kind, display_label=title, discipline=discipline)
    return library


@dataclass
class CourseEnv:
    """The course routes, the model that ranks, and the libraries on the shelf."""

    api: CourseApi
    jev: ScriptedJev
    libraries: Libraries
    shelf: dict[str, Library] = field(default_factory=dict)

    def document_id(self, key: str) -> str:
        """The registered id of one uniquely named document on this test's shelf."""
        hits = [
            library.document_id(key)
            for library in self.shelf.values()
            if (library.raw / key).is_file()
        ]
        assert len(hits) == 1, (key, hits)
        return hits[0]


def _open(monkeypatch: pytest.MonkeyPatch, libraries: Libraries, *, admin: bool) -> CourseEnv:
    _block_external_sockets(monkeypatch)
    # Most tests use the rule-based matcher; those of the ranking set a mode.
    jev = ScriptedJev(mode="unconfigured")
    monkeypatch.setattr(
        fill_blank_jev, "default_client", lambda: None if jev.mode == "unconfigured" else jev
    )
    site: tuple[tuple[str, Documents, dict[str, str]], ...] = (
        (
            "math_tb",
            {"la": ("book", "Linear Algebra Done Right", "math")},
            {"purpose": "textbook"},
        ),
        (
            "phys_tb",
            {"cm": ("book", "Classical Mechanics", "physics")},
            {"purpose": "textbook"},
        ),
        ("math_tb2", {"la2": ("book", "Matrix Analysis", "math")}, {"purpose": "textbook"}),
        ("untagged", {"n1": ("note", "Week 1 notes", "")}, {}),
        (
            "bio_ex",
            {"q1": ("other", "Biology drills", "medical")},
            {"purpose": "exercise_bank"},
        ),
    )
    readers = () if admin else (STUDENT,)
    shelf = {
        name: shelve(libraries, name, documents, readers=readers, source="admin", **entry)
        for name, documents, entry in site
    }
    shelf["mine"] = shelve(
        libraries,
        "mine",
        {"u1": ("note", "My notes", "")},
        readers=(),
        owner="" if admin else STUDENT,
        source="user",
    )
    return CourseEnv(CourseApi(manifest_routers()), jev, libraries, shelf)


@pytest.fixture
def student(as_user) -> Any:
    """Act as a student, who reads only what is granted."""
    with as_user(STUDENT, role="user"):
        yield STUDENT


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, libraries: Libraries, student: str) -> CourseEnv:
    """The shelf of a student: granted site libraries, and one of their own."""
    return _open(monkeypatch, libraries, admin=False)


@pytest.fixture
def admin_env(monkeypatch: pytest.MonkeyPatch, libraries: Libraries) -> CourseEnv:
    """The same shelf as the administrator sees it, whose libraries go by their bare names."""
    return _open(monkeypatch, libraries, admin=True)


@pytest.fixture
def chat_store(env: CourseEnv) -> Any:
    """The student's own conversations, where the draft leaves its notices."""
    from deeptutor.services.session import get_session_store

    return get_session_store()


@contextmanager
def refusing(table: str) -> Iterator[None]:
    """The learning database takes no new rows for ``table``, as when the disk is full."""
    store = LearningStore()
    with store._connect() as conn:
        conn.execute(
            f"CREATE TRIGGER refused BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"
        )
    try:
        yield
    finally:
        with store._connect() as conn:
            conn.execute("DROP TRIGGER refused")


async def create_course(env: CourseEnv, **extra: Any) -> str:
    body = {
        "goal": "掌握线性代数的特征值",
        "sources": [{"kind": "goal", "label": "Learning goal", "excerpt": "掌握线性代数的特征值"}],
        "modules": [],
        "course": {"discipline": "math", "canonical_name": "线性代数"},
        **extra,
    }
    response = await env.api.post("/api/mastery-paths/topics", json=body)
    assert response.status_code == 200, response.text
    return response.json()["path_id"]


def tool_kwargs(path_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "_mastery_path_id": path_id,
        "_mastery_session_mode": "outline",
        "_session_id": "s1",
        "_turn_id": "t1",
        **extra,
    }


def chapter(name: str, point: str, objective: str = "o") -> dict[str, Any]:
    """One chapter with one knowledge point, as the outline tool takes it."""
    return {
        "name": name,
        "objective": objective,
        "knowledge_points": [
            {
                "name": point,
                "type": "concept",
                "kind": "concept",
                "weight": "normal",
                "learning_objective": "Explain this idea in your own words.",
            }
        ],
    }


def two_modules() -> list[dict[str, Any]]:
    return [chapter("M1", "特征值", "o1"), chapter("M2", "行列式", "o2")]


async def build(path_id: str, modules: list[dict[str, Any]] | None = None) -> Any:
    built = await MasteryBuildTool().execute(
        **tool_kwargs(path_id, modules=modules or [chapter("M", "特征值")])
    )
    assert built.success, built.content
    return built


def candidates_of(path_id: str) -> dict[str, dict[str, Any]]:
    return {
        candidate["source_id"]: candidate
        for group in CourseDraft.build_draft(LearningStore(), path_id)["groups"]
        for candidate in group["candidates"]
    }


async def status_of(path_id: str, session_id: str = "s1") -> dict[str, Any]:
    result = await MasteryStatusTool().execute(
        **{**tool_kwargs(path_id), "_session_id": session_id}
    )
    assert result.success, result.content
    return json.loads(result.content)


async def call_sources(path_id: str, **extra: Any) -> tuple[Any, dict[str, Any]]:
    result = await MasterySourcesTool().execute(**tool_kwargs(path_id, **extra))
    return result, (json.loads(result.content) if result.success else {})


async def add_book(env: CourseEnv, path_id: str, **body: str) -> httpx.Response:
    """Add a book that the student picked in a library."""
    return await env.api.post(f"/api/mastery-paths/topics/{path_id}/draft/sources", json=body)


def map_body(
    topic: dict[str, Any], *, rename: dict[str, str] | None = None, keep: int | None = None
) -> dict[str, Any]:
    """A `PUT /map` body that keeps every id and relation, as the draft page sends it."""
    modules = topic["map"]["modules"][:keep]
    return {
        "modules": [
            {
                "id": entry["id"],
                "name": (rename or {}).get(entry["id"], entry["name"]),
                "objective": entry["objective"],
                "knowledge_points": [
                    {"id": point["id"], "name": point["name"], "type": point["type"]}
                    for point in entry["knowledge_points"]
                ],
            }
            for entry in modules
        ],
        "base_revision": topic["path_revision"],
    }
