import json

import pytest

from scripts.migrate.notes_blocks_to_markdown import MigrationError, migrate


_ABSENT = object()


def _manifest(data_root, doc_id, *, content, blocks=_ABSENT, parent_id=_ABSENT, account=None):
    root = data_root if account is None else data_root / "users" / account
    path = (
        root / "user" / "workspace" / "co-writer" / "documents" / f"doc_{doc_id}" / "manifest.json"
    )
    path.parent.mkdir(parents=True)
    payload = {"id": doc_id, "title": "Note", "content": content}
    if blocks is not _ABSENT:
        payload["blocks"] = blocks
    if parent_id is not _ABSENT:
        payload["parent_id"] = parent_id
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _paragraph(text="converted"):
    return {
        "id": "p1",
        "type": "paragraph",
        "props": {},
        "content": [{"type": "text", "text": text, "styles": {}}],
        "children": [],
    }


def test_apply_converts_equal_content_and_backs_up_manifest(tmp_path):
    path = _manifest(
        tmp_path,
        "abcd1234",
        content="converted",
        blocks=[_paragraph()],
        parent_id="feed1234",
    )
    original = path.read_bytes()

    assert migrate(tmp_path, apply=True) == 1

    saved = json.loads(path.read_text())
    assert saved["content"] == "converted"
    assert "blocks" not in saved and "parent_id" not in saved
    backups = list(path.parent.glob("manifest.json.blocks-to-markdown-*.bak"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original


def test_content_mismatch_stops_batch_before_any_manifest_is_written(tmp_path):
    first = _manifest(tmp_path, "abcd1234", content="old", blocks=[_paragraph("new")])
    second = _manifest(
        tmp_path, "feed1234", content="new", blocks=[_paragraph("new")], account="student"
    )
    before = {path: path.read_bytes() for path in (first, second)}

    with pytest.raises(MigrationError, match="abcd1234: converted Markdown differs"):
        migrate(tmp_path, apply=True)

    assert {path: path.read_bytes() for path in before} == before
    assert not list(tmp_path.rglob("*.bak"))


def test_unknown_block_type_stops_batch(tmp_path):
    path = _manifest(
        tmp_path,
        "abcd1234",
        content="old",
        blocks=[{"id": "x", "type": "unknown"}],
    )
    before = path.read_bytes()

    with pytest.raises(MigrationError, match="unsupported block type 'unknown'"):
        migrate(tmp_path, apply=True)

    assert path.read_bytes() == before
    assert not list(tmp_path.rglob("*.bak"))


def test_rerun_leaves_migrated_manifest_unchanged(tmp_path):
    path = _manifest(
        tmp_path,
        "abcd1234",
        content="converted",
        blocks=[_paragraph()],
        parent_id="feed1234",
    )
    migrate(tmp_path, apply=True)
    before = path.read_bytes()
    backup_count = len(list(path.parent.glob("*.bak")))

    assert migrate(tmp_path, apply=True) == 0

    assert path.read_bytes() == before
    assert len(list(path.parent.glob("*.bak"))) == backup_count


def test_dry_run_does_not_write_manifest_or_backup(tmp_path):
    path = _manifest(
        tmp_path,
        "abcd1234",
        content="converted",
        blocks=[_paragraph()],
        parent_id="feed1234",
    )
    before = path.read_bytes()

    assert migrate(tmp_path, apply=False) == 1

    assert path.read_bytes() == before
    assert not list(tmp_path.rglob("*.bak"))


def test_saved_null_fields_are_dropped_in_every_account(tmp_path):
    # Every manifest the old code saved carries "blocks": null and
    # "parent_id": null, so all of them must be rewritten.
    admin = _manifest(tmp_path, "abcd1234", content="plain", blocks=None, parent_id=None)
    student = _manifest(
        tmp_path, "feed1234", content="plain", blocks=None, parent_id=None, account="student"
    )
    untouched = _manifest(tmp_path, "beef1234", content="plain", account="other")
    before = untouched.read_bytes()

    assert migrate(tmp_path, apply=True) == 2

    for path in (admin, student):
        assert json.loads(path.read_text()) == {
            "id": path.parent.name.removeprefix("doc_"),
            "title": "Note",
            "content": "plain",
        }
    assert untouched.read_bytes() == before
