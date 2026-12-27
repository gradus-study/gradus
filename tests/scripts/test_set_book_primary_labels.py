"""Synthetic KB coverage for the reviewed primary-label migration."""
# MIT-licensed project file (not derived from DeepTutor sources).

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path

import pytest

from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    BookLabels,
    LaneScope,
    ScopeCatalog,
)
from scripts import add_book_labels
from scripts import set_book_primary_labels as migration


@pytest.fixture
def inputs(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    meta = {
        "chem.pdf": {
            "discipline": "medical_chemistry",
            "bib": {"title": "Synthetic physical chemistry", "discipline": "medical_chemistry"},
            "also_labels": [
                {"main": "physics", "fine": "物理化学"},
                {"main": "chemistry", "fine": "物理化学"},
            ],
            "custom": {"keep": [1, 2]},
        },
        "signal.pdf": {
            "discipline": "engineering",
            "fine_discipline": "signals_systems",
        },
        "untouched.pdf": {"discipline": "math", "fine_discipline": "analysis"},
    }
    mapping = {
        "chem.pdf": {
            "main": "chemistry",
            "fine": "物理化学",
            "also_labels": [
                {"main": "medical", "fine": "medical_chemistry"},
                {"main": "medical", "fine": "medical_chemistry"},
            ],
        },
        "signal.pdf": {"main": "engineering", "fine": "signal"},
    }
    path = kb / "doc_meta.json"
    path.write_text(json.dumps(meta), encoding="utf-8")
    mapping_path = tmp_path / "mapping.json"
    mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
    return kb, path, mapping_path, meta, mapping


def test_dry_run_prints_titles_changes_and_count_without_writes(inputs, capsys):
    kb, path, mapping_path, meta, mapping = inputs
    before, stamp = path.read_bytes(), path.stat().st_mtime_ns
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[0]) == {
        "key": "chem.pdf",
        "title": "Synthetic physical chemistry",
        "before": {"main": "medical", "fine": "medical_chemistry"},
        "primary": {"main": "chemistry", "fine": "物理化学"},
        "also_labels": [
            {"main": "physics", "fine": "物理化学"},
            {"main": "medical", "fine": "medical_chemistry"},
        ],
    }
    assert json.loads(lines[1])["key"] == "signal.pdf"
    assert lines[-2:] == ["changed: 2 / 2", "dry run (nothing written)"]
    assert path.read_bytes() == before and path.stat().st_mtime_ns == stamp
    assert list(kb.iterdir()) == [path]
    original = deepcopy(meta), deepcopy(mapping)
    migration.plan(meta, mapping)
    assert (meta, mapping) == original


def test_atomic_apply_preserves_other_fields_membership_and_is_idempotent(
    inputs, monkeypatch, capsys
):
    kb, path, mapping_path, original, _ = inputs
    before = path.read_bytes()
    path.chmod(0o640)
    replace = add_book_labels.os.replace
    calls = []

    def checked_replace(source, target):
        assert source.parent == kb and target == path
        assert path.read_bytes() == before
        assert next(kb.glob("doc_meta.json.bak-*")).read_bytes() == before
        calls.append((source, target))
        replace(source, target)

    monkeypatch.setattr(add_book_labels.os, "replace", checked_replace)
    args = ["--kb", str(kb), "--mapping", str(mapping_path)]
    assert migration.main([*args, "--apply"]) == 0
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["chem.pdf"] == {
        **original["chem.pdf"],
        "discipline": "chemistry",
        "fine_discipline": "物理化学",
        "also_labels": [
            {"main": "physics", "fine": "物理化学"},
            {"main": "medical", "fine": "medical_chemistry"},
        ],
    }
    assert result["signal.pdf"] == {"discipline": "engineering", "fine_discipline": "signal"}
    assert result["untouched.pdf"] == original["untouched.pdf"]
    catalog = ScopeCatalog({key: BookLabels.of(key, entry) for key, entry in result.items()})
    for main in ("medical", "physics", "chemistry"):
        assert catalog.keys_for(LaneScope(main=(main,))) == ["chem.pdf"]
    assert path.stat().st_mode & 0o777 == 0o640
    after, stamp = path.read_bytes(), path.stat().st_mtime_ns
    assert migration.main([*args, "--apply"]) == 0
    assert migration.main(args) == 0
    assert capsys.readouterr().out.count("changed: 0 / 2") == 2
    assert path.read_bytes() == after and path.stat().st_mtime_ns == stamp
    assert len(calls) == 1 and len(list(kb.iterdir())) == 2


@pytest.mark.parametrize(
    ("key", "raw", "message"),
    [
        ("missing.pdf", {"main": "cs", "fine": "x"}, "missing document key"),
        ("chem.pdf", {"main": "medicine", "fine": "x"}, "unknown main"),
        ("chem.pdf", {"main": "cs", "fine": None}, "fine must be text"),
        ("chem.pdf", {"main": "cs"}, "mapping must contain"),
        ("chem.pdf", {"main": "cs", "fine": "x", "typo": []}, "mapping must contain"),
        ("chem.pdf", [], "mapping must contain"),
        ("chem.pdf", {"main": "cs", "fine": "x"}, "must retain old main"),
        (
            "chem.pdf",
            {"main": "medical", "fine": "x", "also_labels": [{"main": "medical", "fine": "y"}]},
            "equals primary main",
        ),
        (
            "chem.pdf",
            {"main": "medical", "fine": "x", "also_labels": [{"main": "physics"}]},
            "contain main and fine",
        ),
        ("chem.pdf", {"main": "medical", "fine": "x", "also_labels": None}, "must be a list"),
    ],
)
def test_invalid_mapping_never_partially_writes(inputs, capsys, key, raw, message):
    kb, path, mapping_path, _, mapping = inputs
    mapping_path.write_text(
        json.dumps({"signal.pdf": mapping["signal.pdf"], key: raw}), encoding="utf-8"
    )
    before = path.read_bytes()
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping_path), "--apply"]) == 2
    assert message in capsys.readouterr().err
    assert path.read_bytes() == before and list(kb.iterdir()) == [path]


@pytest.mark.parametrize("meta,mapping", [([], {}), ({}, []), ({"x": None}, {"x": {}})])
def test_invalid_metadata_or_mapping_objects(meta, mapping):
    with pytest.raises(ValueError):
        migration.plan(meta, mapping)


def test_corrupt_existing_additional_labels_are_not_silently_lost(inputs):
    _, _, _, meta, mapping = inputs
    meta["chem.pdf"]["also_labels"].append({"main": "unknown", "fine": "x"})
    with pytest.raises(ValueError, match="unknown main"):
        migration.plan(meta, mapping)


def test_same_main_additional_conflict_is_not_silently_dropped(inputs):
    _, _, _, meta, mapping = inputs
    meta["chem.pdf"]["also_labels"].append({"main": "chemistry", "fine": "different"})
    with pytest.raises(ValueError, match="equals new primary main"):
        migration.plan(meta, mapping)


def test_failed_replace_keeps_original_and_backup_and_cleans_temp(inputs, monkeypatch):
    kb, path, mapping_path, _, _ = inputs
    before = path.read_bytes()

    def failed_replace(*_args):
        raise OSError("synthetic replace failure")

    monkeypatch.setattr(add_book_labels.os, "replace", failed_replace)
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping_path), "--apply"]) == 2
    assert path.read_bytes() == before
    assert next(kb.glob("doc_meta.json.bak-*")).read_bytes() == before
    assert len(list(kb.iterdir())) == 2


def test_empty_mapping_does_not_write_or_backup(inputs, capsys):
    kb, path, mapping_path, _, _ = inputs
    mapping_path.write_text("{}", encoding="utf-8")
    before, stamp = path.read_bytes(), path.stat().st_mtime_ns
    assert migration.main(["--kb", str(kb), "--mapping", str(mapping_path), "--apply"]) == 0
    assert "changed: 0 / 0" in capsys.readouterr().out
    assert path.read_bytes() == before and path.stat().st_mtime_ns == stamp
    assert list(kb.iterdir()) == [path]


@pytest.mark.parametrize("apply", [False, True])
def test_lock_covers_read_plan_and_write_and_preserves_concurrent_update(
    inputs, monkeypatch, apply
):
    kb, path, mapping_path, _, _ = inputs
    held = False
    real_lock, real_plan, real_write = migration.doc_meta_lock, migration.plan, migration._write
    concurrent_pair = {"main": "cs", "fine": "simulation"}

    @contextmanager
    def checked_lock(root):
        nonlocal held
        assert root == kb.parent
        with real_lock(root):
            meta = json.loads(path.read_text(encoding="utf-8"))
            meta["chem.pdf"]["also_labels"].append(concurrent_pair)
            path.write_text(json.dumps(meta), encoding="utf-8")
            held = True
            try:
                yield
            finally:
                held = False

    def checked_plan(meta, mapping):
        assert held
        assert concurrent_pair in meta["chem.pdf"]["also_labels"]
        return real_plan(meta, mapping)

    def checked_write(path, meta):
        assert held
        return real_write(path, meta)

    monkeypatch.setattr(migration, "doc_meta_lock", checked_lock)
    monkeypatch.setattr(migration, "plan", checked_plan)
    monkeypatch.setattr(migration, "_write", checked_write)
    args = ["--kb", str(kb), "--mapping", str(mapping_path)]
    assert migration.main([*args, "--apply"] if apply else args) == 0
    assert not held
    assert (
        concurrent_pair in json.loads(path.read_text(encoding="utf-8"))["chem.pdf"]["also_labels"]
    )
