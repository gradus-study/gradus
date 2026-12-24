"""Synthetic KB coverage for the reviewed additional-label migration."""
# MIT-licensed project file (not derived from DeepTutor sources).

from contextlib import contextmanager
import json

import pytest

from scripts import add_book_labels as migration


@pytest.fixture
def inputs(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    meta = {
        "intro.pdf": {
            "discipline": "signal",
            "bib": {"title": "Synthetic probability"},
            "also_labels": [{"main": "physics", "fine": "noise"}],
        },
        "untouched.pdf": {"discipline": "math", "fine_discipline": "analysis"},
    }
    path = kb / "doc_meta.json"
    path.write_text(json.dumps(meta), encoding="utf-8")
    mapping = tmp_path / "mapping.json"
    mapping.write_text(
        json.dumps(
            {
                "intro.pdf": [
                    {"main": "math", "fine": "概率论"},
                    {"main": "physics", "fine": "noise"},
                    {"main": "math", "fine": "概率论"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return kb, path, mapping, meta


def test_dry_run_prints_primary_title_and_union_without_writes(inputs, capsys):
    kb, path, mapping, _ = inputs
    before = path.read_bytes()
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping)]) == 0
    lines = capsys.readouterr().out.splitlines()
    entry = json.loads(lines[0])
    assert entry == {
        "key": "intro.pdf",
        "title": "Synthetic probability",
        "primary": {"main": "engineering", "fine": "signal"},
        "also_labels": [
            {"main": "physics", "fine": "noise"},
            {"main": "math", "fine": "概率论"},
        ],
    }
    assert lines[-1] == "dry run (nothing written)"
    assert path.read_bytes() == before and list(kb.iterdir()) == [path]


@pytest.mark.parametrize(
    ("key", "pair", "message"),
    [
        ("missing.pdf", {"main": "cs", "fine": "algorithms"}, "missing document key"),
        ("untouched.pdf", {"main": "astrology", "fine": "stars"}, "unknown main"),
        ("intro.pdf", {"main": "engineering", "fine": "probability"}, "equals primary main"),
    ],
)
def test_failures_validate_all_entries_before_writing(inputs, capsys, key, pair, message):
    kb, path, mapping, _ = inputs
    # A valid change preceding the invalid one must never be partially applied.
    mapping.write_text(
        json.dumps(
            {
                "untouched.pdf": [{"main": "physics", "fine": "analysis"}],
                key: [pair],
            }
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping), "--apply"]) == 2
    assert message in capsys.readouterr().err
    assert path.read_bytes() == before and list(kb.iterdir()) == [path]


def test_apply_is_atomic_preserves_primary_and_is_idempotent(inputs, monkeypatch, capsys):
    kb, path, mapping, original = inputs
    before = path.read_bytes()
    path.chmod(0o640)
    replace = migration.os.replace
    calls = []

    def checked_replace(source, target):
        assert target == path and source.parent == kb
        assert path.read_bytes() == before
        assert next(kb.glob("doc_meta.json.bak-*")).read_bytes() == before
        calls.append((source, target))
        replace(source, target)

    monkeypatch.setattr(migration.os, "replace", checked_replace)
    args = ["--kb", str(kb), "--mapping", str(mapping), "--apply"]
    assert migration.main(args) == 0
    assert len(calls) == 1
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["intro.pdf"] == {
        **original["intro.pdf"],
        "also_labels": [
            {"main": "physics", "fine": "noise"},
            {"main": "math", "fine": "概率论"},
        ],
    }
    assert result["untouched.pdf"] == original["untouched.pdf"]
    assert path.stat().st_mode & 0o777 == 0o640
    after = path.read_bytes()
    assert not after.endswith(b"\n")  # Match ingestion's atomic_write_json.
    stamp = path.stat().st_mtime_ns
    assert migration.main(args) == 0
    assert path.read_bytes() == after and path.stat().st_mtime_ns == stamp
    assert len(calls) == 1 and len(list(kb.iterdir())) == 2
    assert "unchanged" in capsys.readouterr().out


def test_failed_replace_leaves_original_backup_and_no_temporary_file(inputs, monkeypatch):
    kb, path, mapping, _ = inputs
    before = path.read_bytes()

    def failed_replace(*_args):
        raise OSError("synthetic replace failure")

    monkeypatch.setattr(migration.os, "replace", failed_replace)
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping), "--apply"]) == 2
    assert path.read_bytes() == before
    assert next(kb.glob("doc_meta.json.bak-*")).read_bytes() == before
    assert len(list(kb.iterdir())) == 2


def test_apply_sets_nonempty_field_on_book_without_additional_labels(inputs):
    kb, path, mapping, original = inputs
    pairs = [{"main": "physics", "fine": "analysis"}]
    mapping.write_text(json.dumps({"untouched.pdf": pairs}), encoding="utf-8")
    args = ["--kb", str(kb), "--mapping", str(mapping), "--apply"]
    assert migration.main(args) == 0
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["untouched.pdf"] == {**original["untouched.pdf"], "also_labels": pairs}
    stamp = path.stat().st_mtime_ns
    assert migration.main(args) == 0
    assert path.stat().st_mtime_ns == stamp and len(list(kb.iterdir())) == 2


def test_empty_mapping_keeps_absent_field_and_does_not_write(inputs, capsys):
    kb, path, mapping, _ = inputs
    mapping.write_text(json.dumps({"untouched.pdf": []}), encoding="utf-8")
    before, stamp = path.read_bytes(), path.stat().st_mtime_ns
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping), "--apply"]) == 0
    assert path.read_bytes() == before and path.stat().st_mtime_ns == stamp
    assert list(kb.iterdir()) == [path]
    assert "unchanged" in capsys.readouterr().out


@pytest.mark.parametrize("apply", [False, True])
def test_lock_covers_metadata_read_plan_and_write(inputs, monkeypatch, apply):
    kb, path, mapping, original = inputs
    held = False
    real_lock, real_plan, real_write = migration.doc_meta_lock, migration.plan, migration._write
    concurrent_pair = {"main": "cs", "fine": "algorithms"}

    @contextmanager
    def checked_lock(root):
        nonlocal held
        assert root == kb.parent
        with real_lock(root):
            # Simulate a writer finishing before we acquire the shared lock.
            meta = json.loads(path.read_text(encoding="utf-8"))
            meta["intro.pdf"]["also_labels"].append(concurrent_pair)
            path.write_text(json.dumps(meta), encoding="utf-8")
            held = True
            try:
                yield
            finally:
                held = False

    def checked_plan(meta, mapping):
        assert held
        assert concurrent_pair in meta["intro.pdf"]["also_labels"]
        return real_plan(meta, mapping)

    def checked_write(path, meta):
        assert held
        return real_write(path, meta)

    monkeypatch.setattr(migration, "doc_meta_lock", checked_lock)
    monkeypatch.setattr(migration, "plan", checked_plan)
    monkeypatch.setattr(migration, "_write", checked_write)
    args = ["--kb", str(kb), "--mapping", str(mapping)]
    assert migration.main([*args, "--apply"] if apply else args) == 0
    assert not held
    result = json.loads(path.read_text(encoding="utf-8"))
    assert concurrent_pair in result["intro.pdf"]["also_labels"]
    assert result["untouched.pdf"] == original["untouched.pdf"]
