# Modified by the Gradus project, 2026.
"""Deletion requires confirmation and never removes an external record's files."""

import json
from pathlib import Path

import pytest

from deeptutor.knowledge.manager import KnowledgeBaseManager


def _record(tmp_path: Path, kind: str) -> tuple[KnowledgeBaseManager, Path, Path]:
    base = tmp_path / "kbs"
    base.mkdir()
    local = base / "Library"
    local.mkdir()
    (local / "keep.md").write_text("Synthetic local notes")
    external = tmp_path / "external"
    external.mkdir()
    (external / "keep.md").write_text("Synthetic external notes")
    entry = {"path": "Library"}
    if kind:
        entry.update(type=kind, external_path=str(external))
    (base / "kb_config.json").write_text(json.dumps({"knowledge_bases": {"Library": entry}}))
    return KnowledgeBaseManager(str(base)), local, external


@pytest.mark.parametrize("kind", ["", "linked", "unknown_external"])
@pytest.mark.parametrize("response", ["no", "eof"])
def test_cancelled_delete_preserves_record_and_files(tmp_path, monkeypatch, kind, response):
    manager, local, external = _record(tmp_path, kind)
    before = manager.config_file.read_bytes()

    def answer(_prompt):
        if response == "eof":
            raise EOFError
        return response

    monkeypatch.setattr("builtins.input", answer)
    if response == "eof":
        with pytest.raises(EOFError):
            manager.delete_knowledge_base("Library")
    else:
        assert manager.delete_knowledge_base("Library") is False
    assert manager.config_file.read_bytes() == before
    assert (local / "keep.md").read_text() == "Synthetic local notes"
    assert (external / "keep.md").read_text() == "Synthetic external notes"


@pytest.mark.parametrize("kind", ["linked", "unknown_external"])
def test_delete_external_record_preserves_same_named_local_directory(tmp_path, kind):
    manager, local, external = _record(tmp_path, kind)
    assert manager.delete_knowledge_base("Library", confirm=True) is True
    assert "Library" not in json.loads(manager.config_file.read_text())["knowledge_bases"]
    assert (local / "keep.md").read_text() == "Synthetic local notes"
    assert (external / "keep.md").read_text() == "Synthetic external notes"


def test_delete_managed_library_removes_its_local_directory(tmp_path):
    manager, local, external = _record(tmp_path, "")
    assert manager.delete_knowledge_base("Library", confirm=True) is True
    assert not local.exists()
    assert (external / "keep.md").read_text() == "Synthetic external notes"
    assert "Library" not in json.loads(manager.config_file.read_text())["knowledge_bases"]
