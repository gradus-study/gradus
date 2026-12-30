# Modified by the Gradus project, 2026.
"""A topic's materials must reach the tutor, and be honest when they cannot."""

from __future__ import annotations

from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from deeptutor.learning.models import TopicSource, TopicSourceKind
from deeptutor.learning.topic_materials import (
    build_topic_materials,
    render_topic_manifest,
)


def _source(kind: TopicSourceKind, source_id: str, label: str, **kwargs) -> TopicSource:
    return TopicSource(
        id=f"source_{source_id or label}",
        kind=kind,
        source_id=source_id,
        label=label,
        **kwargs,
    )


def test_goal_source_is_not_offered_as_readable_material() -> None:
    """The goal is the objective, not something to 'read'."""
    materials = build_topic_materials(
        [_source(TopicSourceKind.GOAL, "", "Learning goal", excerpt="Master RAG")]
    )
    assert materials.is_empty()
    assert render_topic_manifest(materials) == ("", {})


def test_knowledge_base_is_listed_as_searchable_but_never_readable() -> None:
    """A KB is searched with rag; listing it stops the tutor inventing it."""
    materials = build_topic_materials(
        [_source(TopicSourceKind.KNOWLEDGE_BASE, "mechanics-kb", "Mechanics KB")]
    )
    manifest, index = render_topic_manifest(materials)

    assert index == {}
    assert "search with rag" in manifest
    assert "mechanics-kb" in manifest


def test_unavailable_material_is_named_rather_than_dropped() -> None:
    """Silently dropping it is what let the tutor claim it had read the book."""
    materials = build_topic_materials(
        [_source(TopicSourceKind.FILE, "missing.pdf", "Missing book", available=False)]
    )
    manifest, index = render_topic_manifest(materials)

    assert index == {}
    assert "unavailable" in manifest
    assert "Missing book" in manifest
    # The instruction that actually prevents the hallucination.
    assert "Never describe or quote their contents" in manifest


def test_one_failing_material_never_takes_the_turn_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Losing a material degrades the lesson; raising would end the turn."""

    def _explode(*args) -> None:
        raise RuntimeError("chat store is down")

    monkeypatch.setattr("deeptutor.learning.topic_materials._load_chat_material", _explode)

    materials = build_topic_materials(
        [
            _source(TopicSourceKind.CHAT, "chat_1", "Broken chat", position=0),
            _source(TopicSourceKind.FILE, "notes.pdf", "Synthetic notes", position=1),
        ]
    )
    manifest, index = render_topic_manifest(materials)

    assert materials.warnings == ["chat:chat_1"]
    assert index == {}
    assert "Synthetic notes" in manifest
    assert "search with rag" in manifest
    assert "could not be loaded" in manifest


def test_notebook_is_never_read_or_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    materials = build_topic_materials([_source(TopicSourceKind.NOTEBOOK, "nb_1", "Study log")])
    manifest, index = render_topic_manifest(materials)

    assert index == {}
    assert manifest == ""
    assert materials.is_empty()


# ── the working-history sources added with the mastery goal rework ──────────


def test_a_hand_picked_knowledge_base_file_is_searchable_not_a_dead_end(monkeypatch):
    """Picking one document out of a library used to produce a material the
    tutor was told it could never read — so the careful selection was silently
    worse than selecting the whole base."""
    materials = build_topic_materials(
        [
            _source(
                TopicSourceKind.FILE,
                "papers/attention.pdf",
                "attention.pdf",
                metadata={"kb_name": "ml-papers"},
            )
        ]
    )
    row = materials.materials[0]
    assert row.available is True
    assert "ml-papers" in row.note
    assert "search with rag" in row.note

    manifest, index = render_topic_manifest(materials)
    # The header explains what an `unavailable` row means; this row must not be
    # one, so check the row itself rather than the whole block.
    file_row = next(line for line in manifest.splitlines() if "attention.pdf" in line)
    assert "unavailable" not in file_row
    assert index == {}


def test_a_chat_transcript_becomes_readable_material(monkeypatch):
    """Reuses chat's own reader, so a conversation attached to a goal reads
    exactly like one attached to a chat turn."""

    def _fake_load(session_id):
        from deeptutor.services.session.ports import SessionSource

        assert session_id == "sess_42"
        return SessionSource(
            "User: 什么是特征值\nAssistant: 一个向量方向不变的标量倍数…", "线性代数答疑"
        )

    monkeypatch.setattr(
        "deeptutor.services.session.ports.session_reader_factory",
        lambda: SimpleNamespace(sync_reader=lambda _: SimpleNamespace(read_source=_fake_load)),
    )

    materials = build_topic_materials([_source(TopicSourceKind.CHAT, "sess_42", "旧对话")])
    row = materials.materials[0]
    assert row.readable is True
    assert row.name == "线性代数答疑"
    assert "特征值" in row.full_text
    assert row.sid.startswith("tc-")
    assert render_topic_manifest(materials)[1] == {row.sid: row.full_text}


def test_a_question_bank_entry_becomes_readable_material(monkeypatch):
    async def _fake_entry(store, entry_id):
        assert entry_id == 7
        return "**Q:** 2+2?\n**Their answer:** 5 (wrong)", "2+2?"

    monkeypatch.setattr(
        "deeptutor.services.session.source_inventory._load_question_entry", _fake_entry
    )
    monkeypatch.setattr(
        "deeptutor.learning.topic_materials._session_store", lambda: SimpleNamespace()
    )

    materials = build_topic_materials([_source(TopicSourceKind.QUESTION_BANK, "7", "一道错题")])
    row = materials.materials[0]
    assert row.readable is True
    assert row.sid == "tq-7"
    assert "wrong" in row.full_text


def test_a_malformed_question_bank_reference_says_so_instead_of_raising():
    materials = build_topic_materials(
        [_source(TopicSourceKind.QUESTION_BANK, "not-a-number", "坏引用")]
    )
    row = materials.materials[0]
    assert row.available is False
    assert "valid entry id" in row.note


@pytest.mark.parametrize("kind", ["book", "partner_group", "cowriter", "unknown_material"])
@pytest.mark.parametrize("deserialize", [False, True])
@pytest.mark.parametrize("available,source_id", [(True, "old_1:sess_9"), (False, "")])
def test_unknown_source_kind_raises_before_workspace_lookup(
    kind: str,
    deserialize: bool,
    available: bool,
    source_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from deeptutor.services.workspace.models import WorkspaceError

    workspace_context = Mock(side_effect=WorkspaceError("This workspace no longer exists."))
    monkeypatch.setattr("deeptutor.services.workspace.context.workspace_context", workspace_context)
    stored_source = {
        "id": "source_retired",
        "kind": kind,
        "source_id": source_id,
        "label": "Old material",
        "available": available,
        "excerpt": "Stale cached content",
        "metadata": {"content_workspace_id": "deleted-workspace"},
    }
    if deserialize:
        with pytest.raises(ValidationError, match="kind") as error:
            TopicSource.model_validate(stored_source)
        assert error.value.errors()[0]["type"] == "enum"
        assert error.value.errors()[0]["input"] == kind
    else:
        with pytest.raises(ValueError, match=f"Unknown topic source kind: '{kind}'"):
            build_topic_materials([SimpleNamespace(**stored_source)])
    workspace_context.assert_not_called()
