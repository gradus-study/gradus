"""``UploadRefs``: the one place that reads, writes and merges the refs field."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import logging

from deeptutor.services.rag.upload_refs import UploadRefs

A = {"kb": "kb1", "file_id": "f1", "filename": "a.pdf"}
B = {"kb": "kb2", "file_id": "f2", "filename": "b.pdf"}


class TestRead:
    def test_new_key(self):
        assert UploadRefs.read({"upload_refs": [A]}) == [A]

    def test_legacy_key_is_the_fallback(self):
        assert UploadRefs.read({"owui_refs": [A]}) == [A]

    def test_missing_or_malformed_is_empty(self):
        assert UploadRefs.read({}) == []
        assert UploadRefs.read(None) == []
        assert UploadRefs.read({"upload_refs": "x", "owui_refs": None}) == []
        assert UploadRefs.read({"upload_refs": [A, "junk", 3]}) == [A]

    def test_empty_new_key_does_not_fall_back(self):
        # an explicit new key wins, even when empty
        assert UploadRefs.read({"upload_refs": []}) == []

    def test_both_keys_merge_and_warn_once(self, caplog):
        dup = {"kb": "kb9", "file_id": "f1", "filename": "dup.pdf"}
        same = dict(A)
        record = {"upload_refs": [A], "owui_refs": [same, dup, B]}
        with caplog.at_level(logging.WARNING, logger="deeptutor.services.rag.upload_refs"):
            refs = UploadRefs.read(record, where="doc_meta['x']")
        assert refs == [A, dup, B]  # new key first; an identical ref collapses, same file_id with another filename does not
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1 and "doc_meta['x']" in warnings[0].getMessage()

    def test_single_key_does_not_warn(self, caplog):
        with caplog.at_level(logging.WARNING, logger="deeptutor.services.rag.upload_refs"):
            UploadRefs.read({"owui_refs": [A]})
            UploadRefs.read({"upload_refs": [A]})
        assert not caplog.records

    def test_read_returns_copies(self):
        record = {"upload_refs": [A]}
        UploadRefs.read(record)[0]["filename"] = "changed"
        assert record["upload_refs"][0]["filename"] == "a.pdf"


class TestWrite:
    def test_write_uses_the_new_key_and_drops_the_legacy_one(self):
        record = {"tags": [], "owui_refs": [A]}
        UploadRefs.write(record, [A, B])
        assert record == {"tags": [], "upload_refs": [A, B]}

    def test_merge_dedupes_on_file_id_and_filename(self):
        assert UploadRefs.merge([A], [dict(A), dict(A, filename="other"), B]) == [A, dict(A, filename="other"), B]

    def test_merge_never_collapses_refs_without_a_file_id(self):
        named = {"filename": "x.pdf"}
        assert UploadRefs.merge([named], [named, {"filename": "y.pdf"}]) == [named, named, {"filename": "y.pdf"}]
