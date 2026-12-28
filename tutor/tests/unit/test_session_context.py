"""Session archive identifiers are read only from explicit source-id arrays."""

import json

from tm.services.conversation_context import summary_archive_ids


def test_only_archive_ids_arrays_authorize_reads():
    assert summary_archive_ids("not json") == set()
    assert summary_archive_ids(json.dumps({
        "covered_archive_ids": ["covered"], "text": "hs-tutor-free",
        "learner_state": [{"archive_ids": ["one", 2, None]}],
        "source_anchors": [{"nested": {"archive_ids": ["two"]}}],
        "open_items": [{"archive_ids": "three"}],
    })) == {"one", "two"}
