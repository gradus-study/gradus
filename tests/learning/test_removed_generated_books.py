"""Unknown persisted learning sources must fail when read."""

import sqlite3
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from deeptutor.learning.models import (
    LearningProgress,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.topic_materials import build_topic_materials


@pytest.mark.parametrize("kind", ["book", "partner_group", "cowriter", "unknown_material"])
def test_persisted_topic_with_unknown_source_kind_raises_on_read(tmp_path, kind):
    store = LearningStore(root=tmp_path)
    store.save(LearningProgress(book_id="old-course"))
    store.put_topic(
        TopicMetadata(path_id="old-course", goal="Learn vectors"),
        [TopicSource(id="source", kind="file", source_id="vectors.pdf", label="Vectors")],
    )
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE mastery_topic_sources SET kind = ?", (kind,))

    with pytest.raises(ValidationError, match="kind") as error:
        LearningStore(root=tmp_path).get_topic("old-course")
    assert error.value.errors()[0]["type"] == "enum"
    assert error.value.errors()[0]["input"] == kind


def test_unknown_source_kind_in_record_raises_when_materials_are_read(tmp_path):
    store = LearningStore(root=tmp_path)
    store.save(LearningProgress(book_id="course"))
    store.put_topic(
        TopicMetadata(path_id="course", goal="Learn vectors"),
        [TopicSource(id="source", kind="file", source_id="vectors.pdf", label="Vectors")],
    )
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE mastery_topic_sources SET kind = ?", ("unknown_material",))
        connection.row_factory = sqlite3.Row
        record = dict(connection.execute("SELECT * FROM mastery_topic_sources").fetchone())

    with pytest.raises(ValueError, match="Unknown topic source kind: 'unknown_material'"):
        build_topic_materials([SimpleNamespace(**record)])
