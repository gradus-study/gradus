from __future__ import annotations

from tests._support.library_seed import _passage


def test_seeded_chunk_ids_are_stable_and_file_specific() -> None:
    first = _passage({}, "books", "first.md", "synthetic-digest", 0)["chunk_id"]
    repeat = _passage({}, "books", "first.md", "synthetic-digest", 0)["chunk_id"]
    other_file = _passage({}, "books", "second.md", "synthetic-digest", 0)["chunk_id"]

    assert first == repeat
    assert first != other_file
