"""Persisted generated-book material remains loadable after feature deletion."""

import sqlite3

from deeptutor.learning.models import (
    LearningProgress,
    TopicMetadata,
    TopicSource,
    TopicSourceKind,
)
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.topic_materials import build_topic_materials, render_topic_manifest


def test_persisted_topic_with_generated_book_loads_as_removed_material(tmp_path):
    store = LearningStore(root=tmp_path)
    store.save(LearningProgress(book_id="old-course"))
    store.put_topic(
        TopicMetadata(path_id="old-course", goal="Learn vectors"),
        [
            TopicSource(
                id="legacy-book",
                kind=TopicSourceKind.BOOK,
                source_id="bk_deleted",
                label="Old generated book",
                excerpt="This stored excerpt must not be offered to the tutor.",
                metadata={"content_workspace_id": "ws_also_removed"},
            ),
            TopicSource(
                id="textbook",
                kind=TopicSourceKind.FILE,
                source_id="vectors.pdf",
                label="Vectors textbook",
                metadata={"kb_name": "mechanics"},
            ),
        ],
    )
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE mastery_topic_sources SET available = 1, excerpt = ? WHERE source_id = ?",
            ("This stored excerpt must not be offered to the tutor.", "legacy-book"),
        )

    topic = LearningStore(root=tmp_path).get_topic("old-course")
    assert topic is not None
    assert topic.sources[0].available is False
    assert topic.sources[0].excerpt == ""
    assert topic.sources[1].available is True
    materials = build_topic_materials(topic.sources)
    manifest, index = render_topic_manifest(materials)

    assert index == {}
    assert materials.warnings == []
    assert "Old generated book" in manifest
    assert "removed material" in manifest
    assert "stored excerpt" not in manifest
    assert "Vectors textbook" in manifest
    assert "search with rag" in manifest
    with sqlite3.connect(store.db_path) as connection:
        assert connection.execute(
            "SELECT available, excerpt FROM mastery_topic_sources WHERE source_id = ?",
            ("legacy-book",),
        ).fetchone() == (1, "This stored excerpt must not be offered to the tutor.")
