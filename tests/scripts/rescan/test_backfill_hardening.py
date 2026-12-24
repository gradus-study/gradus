"""Regression tests for the backfill hardening (synthetic data only, not a frozen gate)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any

import pytest

_GATES = Path(__file__).resolve().parents[2] / "acceptance" / "ocr_vendor_archive"
sys.path.insert(0, str(_GATES))
import test_ocr_vendor_archive as g  # noqa: E402  (frozen fixtures, reused read-only)

from scripts.rescan.vendors import backfill as bf  # noqa: E402
from scripts.rescan.vendors.__main__ import main  # noqa: E402

A, B = g.SPEC_A["book"], g.SPEC_B["book"]


def _argv(fx: g.Fixture, *, apply: bool = False, date: str = g.UTC_DATE) -> list[str]:
    argv = ["backfill", "--manifest", str(fx.manifest), "--cache-root", str(fx.cache), "--work-root", str(fx.work),
            "--backup-root", str(fx.backup), "--json", "--inventory", "--utc-date", date]
    return argv + (["--apply"] if apply else [])


def _run(fx: g.Fixture, capsys: pytest.CaptureFixture[str], **kw: Any) -> tuple[int, dict[str, Any]]:
    rc = main(_argv(fx, **kw))
    out = capsys.readouterr().out
    return rc, json.loads(out)


def _bdir(fx: g.Fixture) -> Path:
    return fx.backup / f"mig13b2_{g.UTC_DATE}"


def test_resume_after_interrupt_reuses_identical_backup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fx = g.two_books(tmp_path)
    pre = fx.ocr_pages(A).read_bytes()
    assert _run(fx, capsys, apply=True)[0] == 0
    backup_before = g.snapshot(_bdir(fx))
    fx.ocr_pages(A).write_bytes(pre)  # as if the pointer write never happened
    rc, rep = _run(fx, capsys, apply=True)
    assert rc == 0 and rep["refused"] is None, rep
    assert [i["status"] for i in rep["items"] if i["book"] == A] == ["written"]
    assert [i["status"] for i in rep["items"] if i["book"] == B] == ["noop"] * 2
    assert (_bdir(fx) / A / "ocr_pages.json").read_bytes() == pre
    assert {k: v for k, v in g.snapshot(_bdir(fx)).items() if k != "inventory.json"} == {
        k: v for k, v in backup_before.items() if k != "inventory.json"
    }
    rc, rep = _run(fx, capsys, apply=True)  # fully pointed, backup present: noop
    assert rc == 0 and {i["status"] for i in rep["items"]} == {"noop"}


def test_differing_backup_refused_with_recovery_hint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fx = g.two_books(tmp_path)
    stale = _bdir(fx) / A / "ocr_pages.json"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"{}")
    before = g.snapshot(fx.base)
    rc, rep = _run(fx, capsys, apply=True)
    assert rc == 2 and "never overwritten" in rep["refused"] and "rerun" in rep["refused"]
    assert g.snapshot(fx.base) == before


def test_inventory_written_and_verified(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fx = g.two_books(tmp_path)
    pre = {b: fx.ocr_pages(b).read_bytes() for b in (A, B)}
    assert _run(fx, capsys, apply=True)[0] == 0
    inv = json.loads((_bdir(fx) / "inventory.json").read_text(encoding="utf-8"))
    for book, data in pre.items():
        row = inv["books"][book]
        assert row["sha256"] == hashlib.sha256(data).hexdigest() and row["bytes"] == len(data)
        assert row["source"] == str(fx.ocr_pages(book)) and row["utc"]
        assert (_bdir(fx) / book / "ocr_pages.json").read_bytes() == data


def test_backup_readback_mismatch_stops_before_archives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = g.two_books(tmp_path)
    real = bf._atomic_write

    def corrupt(target: Path, data: bytes) -> None:
        real(target, data[:-1] if target.name == "ocr_pages.json" and "mig13b2_" in str(target) else data)

    monkeypatch.setattr(bf, "_atomic_write", corrupt)
    rc, rep = _run(fx, capsys, apply=True)
    assert rc == 2 and "read-back" in rep["error"]
    assert not list(fx.cache.rglob("raw/vendor"))


def test_rehash_before_write_refuses(tmp_path: Path) -> None:
    fx = g.two_books(tmp_path)
    books, backup_dir = bf.plan(fx.manifest, fx.cache, fx.work, fx.backup, g.UTC_DATE, True)
    src = fx.work / B / "raw" / "vendor" / "p0041.paddleocr-vl-1.6.json"
    src.write_bytes(src.read_bytes() + b" ")
    before = g.snapshot(fx.cache)
    with pytest.raises(bf.Refused):
        bf._apply(books, backup_dir, {"backup_dir": None}, True)
    assert g.snapshot(fx.cache) == before and not backup_dir.exists()
    fx = g.two_books(tmp_path / "second")
    books, backup_dir = bf.plan(fx.manifest, fx.cache, fx.work, fx.backup, g.UTC_DATE)
    fx.ocr_pages(A).write_bytes(fx.ocr_pages(A).read_bytes() + b"\n")
    with pytest.raises(bf.Refused):
        bf._apply(books, backup_dir, {"backup_dir": None}, True)
    assert not backup_dir.exists()


@pytest.mark.parametrize("which", ["raw", "vendor", "ocr_pages", "archive", "entry"])
def test_symlinks_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str], which: str) -> None:
    fx = g.two_books(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    entry = fx.entry(A)
    if which == "raw":
        (entry / "raw").symlink_to(elsewhere)
    elif which == "vendor":
        (entry / "raw").mkdir()
        (entry / "raw" / "vendor").symlink_to(elsewhere)
    elif which == "ocr_pages":
        moved = elsewhere / "ocr_pages.json"
        moved.write_bytes(fx.ocr_pages(A).read_bytes())
        fx.ocr_pages(A).unlink()
        fx.ocr_pages(A).symlink_to(moved)
    elif which == "archive":
        (entry / "raw" / "vendor").mkdir(parents=True)
        target = elsewhere / "x.json"
        target.write_bytes(fx.work.joinpath(A, "raw", "vendor", "p0007.mineru-vlm.json").read_bytes())
        (entry / "raw" / "vendor" / "p0007.mineru-vlm.json").symlink_to(target)
    else:
        moved = tmp_path / "moved_entry"
        entry.rename(moved)
        entry.symlink_to(moved)
    rc, rep = _run(fx, capsys, apply=True)
    assert rc == 2 and "symlink" in rep["refused"], rep


def test_fsync_of_directories(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    fx = g.two_books(tmp_path)
    synced: list[Path] = []
    real = bf._fsync_dir
    monkeypatch.setattr(bf, "_fsync_dir", lambda p: (synced.append(Path(p)), real(p))[1])
    assert _run(fx, capsys, apply=True)[0] == 0
    assert (fx.entry(A) / "raw" / "vendor") in synced and fx.entry(A) in synced
    assert fx.entry(B) in synced and _bdir(fx) in synced
    # the archive directory is synced before the first pointer (ocr_pages.json) replacement
    # (checked structurally: every archive dir appears; ordering is enforced by _apply's phases)


def test_leftover_tmp_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fx = g.two_books(tmp_path)
    (fx.entry(A) / ".ocr_pages.json.123.abcdef12.tmp").write_bytes(b"x")
    before = g.snapshot(fx.base)
    rc, rep = _run(fx, capsys, apply=True)
    assert rc == 2 and ".ocr_pages.json.123.abcdef12.tmp" in rep["refused"]
    assert g.snapshot(fx.base) == before
    (fx.entry(A) / ".ocr_pages.json.123.abcdef12.tmp").unlink()
    (fx.entry(B) / "raw" / "vendor").mkdir(parents=True)
    (fx.entry(B) / "raw" / "vendor" / ".p0003.paddleocr-vl-1.6.json.9.0123abcd.tmp").write_bytes(b"x")
    assert _run(fx, capsys)[0] == 2


def test_write_failure_reports_json_and_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = g.two_books(tmp_path)
    real = bf._atomic_write

    def boom(target: Path, data: bytes) -> None:
        if target.name.startswith("p0041"):
            raise OSError("disk full")
        real(target, data)

    monkeypatch.setattr(bf, "_atomic_write", boom)
    rc, rep = _run(fx, capsys, apply=True)
    assert rc == 2 and "disk full" in rep["error"], rep
    assert {i["status"] for i in rep["items"]} <= {"written", "would-write", "noop"}
    assert all(i["status"] != "written" or i["book"] != B for i in rep["items"])
    assert fx.ocr_pages(B).read_bytes() == json.dumps(
        json.loads(fx.ocr_pages(B).read_text(encoding="utf-8")), ensure_ascii=False, indent=2
    ).encode("utf-8"), "pointer must not be written after an archive failure"


@pytest.mark.parametrize("date", ["2026-13-45", "2026-02-30", "２０２６-11-12", "2026-1-2", "٢٠٢٦-١١-١٢"])
def test_bad_dates_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str], date: str) -> None:
    fx = g.two_books(tmp_path)
    before = g.snapshot(fx.base)
    rc, rep = _run(fx, capsys, apply=True, date=date)
    assert rc == 2 and rep["refused"], rep
    assert g.snapshot(fx.base) == before
