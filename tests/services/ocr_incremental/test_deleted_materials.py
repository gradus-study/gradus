# MIT-licensed project file (not derived from DeepTutor sources).
"""OCR records of a deleted library document go; those of any remaining document stay."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

import pytest

from deeptutor.services.ocr_incremental import deleted_materials, service
from deeptutor.services.ocr_incremental.adopt import _sha_lock
from deeptutor.services.ocr_incremental.deleted_materials import DeletedMaterialCleanup
from deeptutor.services.ocr_incremental.queue import IncrementalQueue, SavedQueue
from deeptutor.services.ocr_incremental.review import ReviewStore
from deeptutor.services.rag.student_storage import StorageUnreadable
from tests._support.clock import SimClock

BOOK = b"%PDF-1.4 synthetic book"
SHA = hashlib.sha256(BOOK).hexdigest()


class World:
    def __init__(self, root: Path) -> None:
        self.state, self.libraries = root / "state", root / "libraries"
        self.clock = SimClock(1_000_000.0)
        self.queue = IncrementalQueue(self.state, clock=self.clock, runner=self)
        self.review = ReviewStore(self.state / "review.json", clock=self.clock)
        self.failing = False
        self.cleanup = self.reopened()

    def reopened(self) -> DeletedMaterialCleanup:
        return DeletedMaterialCleanup(
            self.queue,
            self.review,
            self.state / "work",
            lambda: {path: "a student" for path in self.libraries.iterdir() if path.is_dir()},
            self.clock.now,
        )

    def run_batch(self, files):
        for file in files:
            raw = Path(file.base_dir) / file.kb_ref / "raw"
            raw.mkdir(parents=True, exist_ok=True)
            if not self.failing:
                (raw / file.name).write_bytes(Path(file.staged_path).read_bytes())
                self.result(file.sha256)
        return {file.file_id: "engine failed" if self.failing else None for file in files}

    def result(self, sha: str, **meta) -> Path:
        book = self.state / "work" / sha[:16]
        (book / "raw" / "vendor").mkdir(parents=True, exist_ok=True)
        (book / "ocr_pages.json").write_text("{}")
        (book / "meta.json").write_text(json.dumps({"sha256": sha, **meta}))
        return book

    def upload(self, kb: str, content: bytes = BOOK, *, run: bool = True):
        source = self.state / "upload.pdf"
        source.write_bytes(content)
        row = self.queue.enqueue(
            f"key-{kb}", source, name="book.pdf", base_dir=str(self.libraries), kb_ref=kb
        )
        if run:
            self.clock.set(self.clock.now() + 61)
            self.queue.tick()
            self.review.add_gaps(row.kb_name, row.file_id, row.sha256, "book.pdf", "/x", [0])
        return row

    def raw(self, kb: str) -> Path:
        return self.libraries / kb / "raw" / "book.pdf"

    @property
    def rows(self) -> set[str]:
        return {row.kb_name for row in self.queue.list_files()}

    @property
    def results(self) -> set[str]:
        return {p.name for p in (self.state / "work").iterdir() if not p.name.startswith(".")}


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_deleted_document_leaves_nothing_and_can_be_uploaded_again(world):
    row = world.upload("a")
    world.raw("a").unlink()
    world.cleanup.run("key-a")
    assert world.rows == set() and world.results == set()
    assert world.review.entry("key-a", row.file_id) is None
    assert not [p for p in (world.state / "work" / ".work").iterdir()]
    assert world.upload("a", run=False).state == "queued"


def test_a_result_serves_every_library_that_still_has_the_content(world):
    world.upload("a")
    world.upload("b")
    world.raw("a").unlink()
    world.cleanup.run("key-a")
    assert world.rows == {"key-b"} and world.results == {SHA[:16]}
    world.raw("b").unlink()
    world.cleanup.run("key-b")
    assert world.rows == set() and world.results == set()


def test_a_result_stays_for_a_library_without_a_queue_row(world):
    world.upload("a")
    copied = world.libraries / "copied" / "raw" / "folder" / "renamed.pdf"
    copied.parent.mkdir(parents=True)
    copied.write_bytes(BOOK)
    world.raw("a").unlink()
    for _ in range(2):
        world.cleanup.run()
    assert world.rows == set() and world.results == {SHA[:16]}


def test_a_result_stays_when_only_a_retired_workspace_still_references_it(world):
    world.upload("a")
    legacy_library = world.libraries / "retired-workspace" / "old-book"
    raw = legacy_library / "raw"
    raw.mkdir(parents=True)
    (raw / "renamed.pdf").write_bytes(BOOK)
    world.raw("a").unlink()
    (world.libraries / "a" / "raw").rmdir()
    (world.libraries / "a").rmdir()
    world.cleanup = DeletedMaterialCleanup(
        world.queue,
        world.review,
        world.state / "work",
        lambda: {legacy_library: "workspace legacy of a student"},
        world.clock.now,
    )

    world.cleanup.run()

    assert world.rows == set() and world.results == {SHA[:16]}


@pytest.mark.parametrize("state", ["queued", "ocr_running", "failed_or_manual"])
def test_unfinished_uploads_keep_their_row_and_result(world, state):
    world.upload("a")
    world.raw("a").unlink()
    world.failing = state == "failed_or_manual"
    during = []
    if state == "ocr_running":
        run_batch = world.run_batch

        def observed(files):
            during.append((world.cleanup.run(), world.rows, world.results))
            return run_batch(files)

        world.run_batch = observed
    world.upload("b", run=state != "queued")
    if during:
        assert during[0][1:] == ({"key-b"}, {SHA[:16]})
    else:
        world.cleanup.run()
        assert world.rows == {"key-b"} and world.results == {SHA[:16]}


def test_a_moved_document_and_a_near_duplicate_are_not_deleted(world):
    world.upload("a")
    folder = world.raw("a").parent / "chapter"
    folder.mkdir()
    os.replace(world.raw("a"), folder / "other.pdf")
    world.cleanup.run()
    assert world.rows == {"key-a"} and world.results == {SHA[:16]}
    os.replace(folder / "other.pdf", world.raw("a"))
    world.upload("a", BOOK + b" second scan")
    with world.queue._txn():
        for row in world.queue._files.values():
            if row.sha256 != SHA:
                row.duplicate_of = "book.pdf"
        world.queue._save()
    world.raw("a").write_bytes(BOOK)
    world.cleanup.run()
    assert len(world.queue.list_files()) == 2


def test_an_unmounted_or_unreadable_library_is_not_taken_for_deleted(world, monkeypatch):
    world.upload("a")
    away = world.libraries.rename(world.libraries.with_name("away"))
    assert world.cleanup.find().rows == []
    away.rename(world.libraries)

    def unreadable(_path):
        raise PermissionError("no access")

    with monkeypatch.context() as patch:
        patch.setattr(deleted_materials.os, "listdir", unreadable)
        with pytest.raises(OSError):
            world.cleanup.run()
    assert world.rows == {"key-a"} and world.results == {SHA[:16]}


def test_an_empty_mount_point_is_not_taken_for_deleted(world):
    world.upload("a")
    world.libraries.rename(world.libraries.with_name("away"))
    (world.libraries / "lost+found").mkdir(parents=True)
    world.cleanup.run()
    assert world.rows == {"key-a"} and world.results == {SHA[:16]}
    # The register of libraries proves that the last one was really deleted.
    (world.libraries / "kb_config.json").write_text("{}")
    world.cleanup.run()
    assert world.rows == set()


@pytest.mark.parametrize("place", ["unreadable folder", "linked folder", "dangling link"])
def test_a_part_that_cannot_be_searched_stops_the_cleanup(world, tmp_path, place):
    world.upload("a")
    raw = world.raw("a").parent
    folder = raw / "chapter"
    if place == "unreadable folder":
        folder.mkdir()
        os.replace(world.raw("a"), folder / "book.pdf")
        folder.chmod(0)
    else:
        (tmp_path / "disk").mkdir()
        os.replace(world.raw("a"), tmp_path / "disk" / "book.pdf")
        folder.symlink_to(tmp_path / ("disk" if place == "linked folder" else "gone"))
    try:
        with pytest.raises(OSError):
            world.cleanup.run()
    finally:
        if place == "unreadable folder":
            folder.chmod(0o755)
    assert world.rows == {"key-a"} and world.results == {SHA[:16]}


def test_a_result_in_use_or_wanted_again_meanwhile_stays(world, monkeypatch):
    world.upload("a")
    world.raw("a").unlink()
    with _sha_lock(world.state / "work", SHA):
        world.cleanup.run("key-a")  # The student's request does not wait for the running work.
    assert world.rows == set() and world.results == {SHA[:16]}
    find = world.cleanup.find

    def find_then_upload(kb_name=None):
        found = find(kb_name)
        world.upload("b")
        return found

    monkeypatch.setattr(world.cleanup, "find", find_then_upload)
    world.cleanup.run()
    assert world.rows == {"key-b"} and world.results == {SHA[:16]}


def test_results_left_by_an_earlier_library_deletion_are_found(world):
    world.upload("kept")
    left = world.result("ab" * 32)
    supplied = world.result("cd" * 32, adopted_from=["/srv/paid-books/one"])
    scratch = world.state / "work" / ".work" / "batch-1"
    recovered = world.result("ef" * 32, adopted_from=[str(scratch)])
    preview = DeletedMaterialCleanup(
        SavedQueue(world.state),
        world.review,
        world.state / "work",
        lambda: dict.fromkeys(world.libraries.iterdir(), "a student"),
        world.clock.now,
    ).find()
    assert preview.results == [left, recovered] and left.is_dir()
    world.cleanup.run()
    assert world.results == {SHA[:16], supplied.name}


def test_an_interrupted_cleanup_is_repeated(world, monkeypatch):
    world.upload("a")
    world.raw("a").unlink()
    forget = world.queue.forget

    def stopped(_ids):
        raise KeyboardInterrupt

    monkeypatch.setattr(world.queue, "forget", stopped)
    with pytest.raises(KeyboardInterrupt):
        world.cleanup.run()
    assert world.rows == {"key-a"}
    monkeypatch.setattr(world.queue, "forget", forget)
    world.reopened().run()
    assert world.rows == set() and world.results == set()


def test_an_unreadable_search_keeps_results_but_not_confirmed_rows(world, caplog, monkeypatch):
    world.upload("a")
    world.upload("b", BOOK + b"2")
    world.raw("a").unlink()

    def unreadable():
        raise StorageUnreadable("The folder of workspace w of account u is missing")

    with monkeypatch.context() as patch:
        patch.setattr(world.cleanup, "_libraries", unreadable)
        patch.setattr(service, "get_deleted_material_cleanup", lambda: world.cleanup)
        service._cleanup(world.queue)
        assert world.cleanup.find().unreadable is not None
    assert "The folder of workspace w of account u is missing" in caplog.text
    assert world.rows == {"key-b"} and len(world.results) == 2
    world.cleanup.run()
    assert len(world.results) == 1


@pytest.mark.parametrize("move", ["to a place listed before", "after its search"])
def test_a_library_that_moves_during_the_search_keeps_its_result(world, monkeypatch, move):
    world.upload("a")
    world.raw("a").unlink()
    copy = world.libraries / "b" / "raw" / "book.pdf"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(BOOK)
    away = world.libraries.with_name("elsewhere")
    contents_in = deleted_materials.contents_in

    def then_moved(kb_dir, wanted):
        found = contents_in(kb_dir, wanted) if move == "after its search" else set()
        if (world.libraries / "b").exists():
            (world.libraries / "b").rename(away)
        return found if kb_dir.name != "b" else set()

    with monkeypatch.context() as patch:
        patch.setattr(deleted_materials, "contents_in", then_moved)
        with pytest.raises(OSError, match="changed during the search"):
            world.cleanup.run()
    assert world.results == {SHA[:16]}
    away.rename(world.libraries / "b")
    world.cleanup.run()
    assert world.results == {SHA[:16]}
