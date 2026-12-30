"""Academic catalog reads keep workspace, account and learning-source identity intact."""
# MIT-licensed project file (not derived from DeepTutor sources).

import asyncio
from hashlib import sha256
from pathlib import Path

import pytest

from deeptutor.access.knowledge import (
    current_kb_manager,
    list_visible_knowledge_bases,
    resolve_for_rag,
)
from deeptutor.services.workspace.context import workspace_context
from deeptutor.services.workspace.knowledge import learning_source_access, qualified_kb_id


@pytest.fixture(autouse=True)
def link_roots(monkeypatch, tmp_path):
    """Let ordinary accounts use linked folders under the test directory."""
    monkeypatch.setenv("DEEPTUTOR_LINKED_FOLDER_ROOTS", str(tmp_path))


def _linked(name: str, folder: Path, files: dict[str, str]) -> None:
    """Register a linked library whose documents are the given synthetic files."""
    folder.mkdir(parents=True, exist_ok=True)
    for filename, text in files.items():
        (folder / filename).write_text(text, encoding="utf-8")
    current_kb_manager().register_linked_kb(name, str(folder), "library_search")


def test_explicit_learning_source_outside_the_workspace_selection_grounds(
    as_user, tmp_path, explicit_admin
):
    from deeptutor.learning.models import TopicSource, TopicSourceKind
    from deeptutor.learning.topic_generation import _ground_file_source

    with as_user("alice"):
        _linked("notes", tmp_path / "notes", {"lesson.md": "Type I and Type II error."})
        source = qualified_kb_id("notes")
        with workspace_context(), learning_source_access([source]):
            assert source == "account:kb:notes"
            assert "notes" in {row["name"] for row in list_visible_knowledge_bases()}
            grounded = asyncio.run(
                _ground_file_source(
                    TopicSource(
                        id="file-source",
                        kind=TopicSourceKind.FILE,
                        source_id="lesson.md",
                        label="lesson.md",
                        metadata={"kb_name": source, "path": "lesson.md"},
                    )
                )
            )

    assert grounded.available
    assert "Type I and Type II error" in grounded.excerpt


def test_same_name_account_libraries_keep_their_owner_content(as_user, tmp_path, explicit_admin):
    from deeptutor.learning.course_draft import CandidateMatcher, CourseDraft, MatchContext

    observed = {}
    for owner, label in (("alice", "first"), ("bob", "second")):
        with as_user(owner), workspace_context():
            _linked("notes", tmp_path / label, {f"{label}.md": f"{label} notes"})
            assert qualified_kb_id("notes") == "account:kb:notes"
            ref = "user:kb:notes"
            libraries = CourseDraft.accessible_libraries()
            assert [library.kb_ref for library in libraries] == ["user:kb:notes"]
            documents = {
                library.kb_ref: CandidateMatcher.documents_keys(library) for library in libraries
            }
            candidates = CandidateMatcher(libraries).match(MatchContext())
            assert documents == {ref: {f"{label}.md"}}
            ids = [candidate["id"] for candidate in candidates]
            assert len(ids) == len(set(ids)) == 1
            observed[owner] = documents
    assert observed == {
        "alice": {"user:kb:notes": {"first.md"}},
        "bob": {"user:kb:notes": {"second.md"}},
    }


def _pdf(path: Path, text: str) -> str:
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    builder = PDFBuilder()
    builder.add_page(width=200, height=200).text((20, 160), text)
    builder.write(path)
    return sha256(path.read_bytes()).hexdigest()
