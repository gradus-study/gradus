"""Academic catalog reads keep workspace, account and learning-source identity intact."""
# MIT-licensed project file (not derived from DeepTutor sources).

import asyncio
from hashlib import sha256
from pathlib import Path

from deeptutor.access.knowledge import (
    current_kb_manager,
    list_visible_knowledge_bases,
    resolve_for_rag,
)
from deeptutor.services.workspace.context import workspace_context
from deeptutor.services.workspace.knowledge import learning_source_access, qualified_kb_id


def _library(name: str, files: dict[str, str]) -> dict[str, str]:
    """Create an account library with registered synthetic document identities."""
    from tests._support.document_registry import register_documents
    from tests._support.libraries import create_library

    manager = current_kb_manager()
    create_library(manager, name)
    folder = manager.base_dir / name
    for filename, text in files.items():
        (folder / "raw" / filename).write_text(text, encoding="utf-8")
    return register_documents(folder / "metadata.json", list(files))


def test_explicit_learning_source_outside_the_workspace_selection_grounds(
    as_user, explicit_admin, tmp_path, monkeypatch
):
    from deeptutor.learning.models import TopicSource, TopicSourceKind
    from deeptutor.learning.topic_generation import _ground_file_source
    from tests._support.document_registry import register_documents

    monkeypatch.setenv("DEEPTUTOR_LINKED_FOLDER_ROOTS", str(tmp_path))
    with as_user("alice"):
        manager = current_kb_manager()
        external = tmp_path / "linked-notes-fixture"
        external.mkdir(parents=True)
        (external / "lesson.md").write_text("Type I and Type II error.", encoding="utf-8")
        manager.register_linked_kb("notes", str(external), "library_search")
        # Linked manifests enumerate the external root, including its registry
        # and lock. Register the complete inventory, not just the selected file.
        document_ids = register_documents(
            external / "metadata.json",
            ["lesson.md", "metadata.json", "metadata.json.lock"],
        )
        source = qualified_kb_id("notes")
        with workspace_context(), learning_source_access([source]):
            assert source == "account:kb:notes"
            assert "notes" in {row["name"] for row in list_visible_knowledge_bases()}
            grounded = asyncio.run(
                _ground_file_source(
                    TopicSource(
                        id="file-source",
                        kind=TopicSourceKind.FILE,
                        source_id=document_ids["lesson.md"],
                        label="lesson.md",
                        metadata={"kb_name": source, "path": "lesson.md"},
                    )
                )
            )

    assert grounded.available
    assert grounded.source_id == document_ids["lesson.md"]
    assert grounded.metadata["documents"] == [document_ids["lesson.md"]]
    assert "Type I and Type II error" in grounded.excerpt


def test_same_name_account_libraries_keep_their_owner_content(as_user, explicit_admin):
    from deeptutor.learning.course_draft import CandidateMatcher, CourseDraft, MatchContext

    observed = {}
    for owner, label in (("alice", "first"), ("bob", "second")):
        with as_user(owner), workspace_context():
            document_ids = _library("notes", {f"{label}.md": f"{label} notes"})
            assert qualified_kb_id("notes") == "account:kb:notes"
            ref = "user:kb:notes"
            libraries = CourseDraft.accessible_libraries()
            assert [library.kb_ref for library in libraries] == ["user:kb:notes"]
            documents = {
                library.kb_ref: CandidateMatcher.documents_keys(library) for library in libraries
            }
            candidates = CandidateMatcher(libraries).match(MatchContext())
            assert documents == {ref: {document_ids[f"{label}.md"]}}
            ids = [candidate["id"] for candidate in candidates]
            assert len(ids) == len(set(ids)) == 1
            observed[owner] = documents
    assert set(observed) == {"alice", "bob"}
    alice_ids = observed["alice"]["user:kb:notes"]
    bob_ids = observed["bob"]["user:kb:notes"]
    assert len(alice_ids) == len(bob_ids) == 1
    assert alice_ids.isdisjoint(bob_ids)


def _pdf(path: Path, text: str) -> str:
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    builder = PDFBuilder()
    builder.add_page(width=200, height=200).text((20, 160), text)
    builder.write(path)
    return sha256(path.read_bytes()).hexdigest()
