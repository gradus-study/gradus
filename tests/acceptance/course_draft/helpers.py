"""Shared helpers of the course draft tests.

Fixed names used as they are: mastery_sources, mastery_status, mastery_build, mastery_revise,
PUT /api/mastery-paths/topics/{path_id}/map, path_status (draft / designing / final), course.books,
outline / study / review modes.

Everything else is an interface assumption. Where a name is not fixed,
the tests read behaviour (HTTP status, JSON keys found anywhere in a payload, tool results) rather than
private names. A wrong assumption fails the gate and the message names the assumption that broke.

  A1  Draft card. GET /api/mastery-paths/topics/{path_id}/draft returns JSON. Every candidate is a dict
         with the keys id, group, kb_name, title, source_kind, source_id, recommended, checked. Candidates are
         found anywhere in the JSON by the pair of keys "group" and "kb_name", so the envelope is free.
  A2  Groups. The group value is one of GROUPS (textbook = 教材, exercise = 习题与解答, lecture = 讲义,
         standard = 标准与规范, upload = 我的上传). Fixture mapping: KB purpose textbook -> textbook;
         exercise_bank -> exercise; manual -> standard; curriculum -> lecture; a KB whose kb_config entry has
         source "user" -> upload. A book's bib kind (note, manual, book, other) is not used for grouping here.
  A3  Learner toggle. PUT /api/mastery-paths/topics/{path_id}/draft/candidates/{candidate_id}, body
         {"checked": bool}. Checked true puts the candidate's source into the topic sources (GET
         /api/mastery-paths/topics/{path_id}, key "sources", items with kind and source_id); false removes it.
  A4  Upload marker. A KB whose kb_config.json entry carries "source": "user" is the learner's own upload
         library. Entries with "source": "admin" are the shared library.
  A5  mastery_sources. Parameters follow mastery_revise: action ("preview" | "commit"), preview_id,
         add (list of {kind, source_id, label}), remove (list of topic source ids). A preview result carries
         its preview_id in the JSON content (key "preview_id") or in metadata.
  A6  Mode and session kwargs injected by the loop: _mastery_path_id, _mastery_session_mode, _session_id,
         _turn_id (tools.py, _resolve_session_id and _resolve_turn_id).
  A7  Discipline block. The mastery_loop prompt pack (zh) has a top-level mapping "discipline" keyed by the
         TM discipline file stems: math, physics, cs, engineering, medical. Each value is non-empty.
  A8  Model role. A TaskKind member whose value is "mastery_outline", listed by task_kind_payload() with
         group "mastery". With no override it inherits the main model (task_override -> None).
  A9  Confirm. POST /api/courses/{course_id}/confirm moves designing -> final. Confirming a draft course
         (no outline yet) is refused with a 4xx, and the course stays draft.
  A10 course.books. Filled from file sources only. Each entry retains kb_name and document_id.
         These gates project document_id; identity and unavailable rows have separate regression tests.
  A11 Map concurrency. Either a stale mastery_revise commit is refused, or the learner's
         PUT /map edit is still present afterwards. A lost update (commit succeeds and the PUT edit is gone)
         is the failing case.
  A12 Knowledge-base root. Libraries live in <tmp>/data/knowledge_bases, with kb_config.json in that
         directory. The harness PathService root is <tmp>/data, so get_path_service() and the default
         ./data/knowledge_bases (the gates chdir to <tmp>) resolve to the same directory.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
import re
from typing import Any

import pytest

NOT_IMPLEMENTED = "not implemented yet: {}"

TOPIC_ROUTE = "/api/mastery-paths/topics"
TOPIC_GET = "/api/mastery-paths/topics/{path_id}"
DRAFT_ROUTE = "/api/mastery-paths/topics/{path_id}/draft"
CANDIDATE_ROUTE = "/api/mastery-paths/topics/{path_id}/draft/candidates/{candidate_id}"
MAP_ROUTE = "/api/mastery-paths/topics/{path_id}/map"
COURSES_ROUTE = "/api/courses"
CONFIRM_ROUTE = "/api/courses/{course_id}/confirm"

GROUPS = ("textbook", "exercise", "lecture", "standard", "upload")
DISCIPLINE_KEYS = ("math", "physics", "cs", "engineering", "medical")
OUTLINE_KIND = "mastery_outline"

# Shared library: name -> (purpose, source, {document key: (bib kind, display label)}).
LIBRARY: dict[str, tuple[str, str, dict[str, tuple[str, str]]]] = {
    "tb_a": ("textbook", "admin", {"doc-a": ("book", "Textbook A")}),
    "tb_b": ("textbook", "admin", {"doc-b": ("book", "Textbook B")}),
    "tb_c": ("textbook", "admin", {"doc-c": ("book", "Textbook C")}),
    "ex_bank": ("exercise_bank", "admin", {"ex-1": ("other", "Exercise Bank 1")}),
    "std_manual": ("manual", "admin", {"std-1": ("manual", "Standard Manual 1")}),
    "lec_curr": ("curriculum", "admin", {"lec-1": ("note", "Lecture Notes 1")}),
    "my_upload": ("", "user", {"up-1": ("note", "My Upload 1")}),
}
# A directory with a doc_meta.json but no kb_config entry: not a registered library, must never be a candidate.
ORPHAN = ("orphan_dir", {"orph-1": ("book", "Unregistered Book")})
# Positive evidence for the matcher: the bib discipline of each fixture textbook, keyed by document
# key. tb_a and tb_b are math (the course discipline); tb_c is a known different discipline and must not be recommended.
# up-1 (my_upload) is math too: an upload is recommended only with positive evidence.
DOC_DISCIPLINE: dict[str, str] = {
    "doc-a": "math",
    "doc-b": "math",
    "doc-c": "physics",
    "up-1": "math",
}

PREVIEW_RE = re.compile(r"preview_id[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9_\-:.]+)")


def not_implemented(what: str) -> None:
    pytest.fail(NOT_IMPLEMENTED.format(what))


def write_library(tmp_path: Path, library: dict | None = None, orphan: bool = True) -> Path:
    """Write the fixture libraries under <tmp>/data/knowledge_bases and return that root."""
    root = tmp_path / "data" / "knowledge_bases"
    root.mkdir(parents=True, exist_ok=True)
    entries: dict[str, dict[str, Any]] = {}
    for name, (purpose, source, docs) in (library or LIBRARY).items():
        kb_dir = root / name
        kb_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            key: {
                "bib": {
                    "kind": kind,
                    "display_label": label,
                    **({"discipline": DOC_DISCIPLINE[key]} if key in DOC_DISCIPLINE else {}),
                }
            }
            for key, (kind, label) in docs.items()
        }
        (kb_dir / "doc_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        entry: dict[str, Any] = {"source": source}
        if purpose:
            entry["purpose"] = purpose
        entries[name] = entry
    (root / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": entries}, ensure_ascii=False), encoding="utf-8"
    )
    if orphan:
        name, docs = ORPHAN
        kb_dir = root / name
        kb_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            key: {"bib": {"kind": kind, "display_label": label}}
            for key, (kind, label) in docs.items()
        }
        (kb_dir / "doc_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
    return root


def mode_kwargs(path_id: str, mode: str = "outline", **extra: Any) -> dict[str, Any]:
    """The kwargs the loop injects into every mastery tool call."""
    return {
        "_mastery_path_id": path_id,
        "_mastery_session_mode": mode,
        "_session_id": "cc-session",
        "_turn_id": "cc-turn",
        **extra,
    }


def tool_named(name: str) -> Any:
    """Instantiate the mastery tool whose definition is *name* (A5 for mastery_sources)."""
    from deeptutor.capabilities.mastery import tools as module

    for obj in vars(module).values():
        if not (
            inspect.isclass(obj)
            and obj.__module__ == module.__name__
            and hasattr(obj, "get_definition")
        ):
            continue
        try:
            instance = obj()
        except TypeError:
            continue
        if instance.get_definition().name == name:
            return instance
    not_implemented(f"tool {name!r}")
    return None


def result_json(result: Any) -> dict[str, Any]:
    try:
        data = json.loads(result.content or "")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def preview_id_of(result: Any) -> Any:
    """The preview_id a preview returned, passed back unchanged (mastery_revise wants the integer it issued)."""
    meta = getattr(result, "metadata", None) or {}
    if meta.get("preview_id") not in (None, ""):
        return meta["preview_id"]
    data = result_json(result)
    if data.get("preview_id") not in (None, ""):
        return data["preview_id"]
    found = PREVIEW_RE.search(getattr(result, "content", "") or "")
    if not found:
        return None
    value = found.group(1)
    return int(value) if value.isdigit() else value


def candidates_of(payload: Any) -> list[dict[str, Any]]:
    """Every dict anywhere in *payload* that carries both "group" and "kb_name"."""
    found: list[dict[str, Any]] = []
    stack = [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if "group" in item and "kb_name" in item:
                found.append(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def candidate_source(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": candidate["source_kind"],
        "source_id": candidate["source_id"],
        "label": candidate.get("title") or candidate["source_id"],
    }


def build_modules() -> list[dict[str, Any]]:
    return [
        {
            "name": "Module 1",
            "knowledge_points": [
                {
                    "name": "Truth tables",
                    "type": "memory",
                    "kind": "concept",
                    "weight": "light",
                    "learning_objective": "Explain this idea in your own words.",
                },
                {
                    "name": "Why XOR matters",
                    "type": "concept",
                    "kind": "concept",
                    "weight": "normal",
                    "learning_objective": "Explain this idea in your own words.",
                },
            ],
        }
    ]


async def create_topic(
    env: Any,
    *,
    name: str = "线性代数",
    goal: str = "我想精通线性代数的核心概念",
    sources: list[dict[str, Any]] | tuple = (),
    discipline: str = "math",
) -> dict[str, Any]:
    body = {
        "name": name,
        "goal": goal,
        "sources": list(sources),
        "course": {"discipline": discipline, "canonical_name": name},
    }
    response = await env.api.post(TOPIC_ROUTE, json=body)
    assert response.status_code in (200, 201), response.text
    return response.json()


async def topic(env: Any, path_id: str) -> dict[str, Any]:
    response = await env.api.get(TOPIC_GET.format(path_id=path_id))
    assert response.status_code == 200, response.text
    return response.json()


async def draft_card(env: Any, path_id: str) -> Any:
    response = await env.api.get(DRAFT_ROUTE.format(path_id=path_id))
    if response.status_code == 404:
        not_implemented(f"GET {DRAFT_ROUTE}")
    assert response.status_code == 200, response.text
    return response.json()


async def course_of(env: Any, path_id: str) -> dict[str, Any]:
    response = await env.api.get(COURSES_ROUTE)
    assert response.status_code == 200, response.text
    body = response.json()
    courses = body.get("courses", body) if isinstance(body, dict) else body
    for course in courses:
        if course.get("path_id") == path_id:
            return course
    raise AssertionError(f"no course for path {path_id!r}")


def book_entries(course: dict[str, Any]) -> list[str]:
    return [str(item["document_id"]) for item in course.get("books", [])]


async def build_outline(path_id: str, *, mode: str = "replace") -> Any:
    tool = tool_named("mastery_build")
    return await tool.execute(**mode_kwargs(path_id, modules=build_modules(), mode=mode))


async def sources_of(env: Any, path_id: str) -> list[dict[str, Any]]:
    return list((await topic(env, path_id)).get("sources", []))


def load_study_review() -> tuple[str, str]:
    """The study and review blocks of prompts/en/mastery_loop.yaml as frozen in fixtures/ (unchanged rule)."""
    base = Path(__file__).resolve().parent / "fixtures"
    return (
        (base / "study_en.txt").read_text(encoding="utf-8"),
        (base / "review_en.txt").read_text(encoding="utf-8"),
    )


def mastery_prompt_pack(language: str = "zh") -> dict[str, Any]:
    from deeptutor.services.prompt import get_prompt_manager

    return (
        get_prompt_manager().load_prompts(
            module_name="mastery", agent_name="mastery_loop", language=language
        )
        or {}
    )
