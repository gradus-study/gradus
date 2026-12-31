"""Fixtures for the course draft tests. Reuses the course identity offline harness by import (read-only)."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from deeptutor.evidence import catalog
from tests.acceptance.course_draft.helpers import write_library
from tests.acceptance.course_identity.harness import CourseEnv, build_env


@pytest.fixture
def cc_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    """Empty course world: temp LearningStore, session DB, scripted JEV, course and mastery-path REST client."""
    root = tmp_path / "data" / "knowledge_bases"
    identities: dict[tuple[str, str], str] = {}

    def list_books() -> list[catalog.BookEntry]:
        config_path = root / "kb_config.json"
        if not config_path.exists():
            return []
        config = json.loads(config_path.read_text(encoding="utf-8"))
        # The catalog projects the title and the bib fields the matcher groups by.
        return [
            catalog.BookEntry(
                f"admin:kb:{name}",
                key,
                row["bib"].get("display_label", ""),
                kind=row["bib"].get("kind") or None,
                discipline=row["bib"].get("discipline") or None,
                authors=tuple(row["bib"].get("authors") or ()),
                authors_et_al=bool(row["bib"].get("authors_et_al")),
                document_id=identities.setdefault(
                    (name, key), str(uuid5(NAMESPACE_URL, f"course-draft:{name}:{key}"))
                ),
            )
            for name in config["knowledge_bases"]
            for key, row in json.loads(
                (root / name / "doc_meta.json").read_text(encoding="utf-8")
            ).items()
        ]

    monkeypatch.setattr(catalog, "list_books", list_books)
    yield build_env(monkeypatch, tmp_path)


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The fixture knowledge-base library; the working directory moves to tmp_path."""
    root = write_library(tmp_path)
    monkeypatch.chdir(tmp_path)
    return root
