"""Archiving raw OCR vendor responses.

Only synthetic data: every fixture is built under pytest's tmp_path with the text marker SYNTH-MARK-TEXT.
No real cache, work or backup directory is read or written. No network, no LLM.
Missing modules or options FAIL (pytest.fail or an
assertion), they do not ERROR at import time.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest, validate_ocr_pages

DT_ROOT = Path(os.environ.get("MIG13B2_DT_ROOT", Path(__file__).resolve().parents[3]))
SIG = "b824bca31da7ef16"
CODE_FINGERPRINT = "9508adf2723ae58923c10569f91596d9b49792e9092326a3da54a4f23d6840c4"
MARK = "SYNTH-MARK-TEXT"
UTC_DATE = "2026-11-12"
OPTIONS = ("--manifest", "--cache-root", "--work-root", "--backup-root", "--apply", "--json", "--utc-date")

SPEC_A = {"book": "1111222233334444", "pages": [(7, "mineru-vlm")]}
SPEC_B = {"book": "aaaabbbbccccdddd", "pages": [(3, "paddleocr-vl-1.6"), (41, "paddleocr-vl-1.6")]}


# ---------------------------------------------------------------- helpers


def _mod(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.fail(f"not implemented yet: module {name} ({exc})")


@dataclass
class Fixture:
    base: Path
    cache: Path
    work: Path
    backup: Path
    manifest: Path

    def entry(self, book: str) -> Path:
        return self.cache / book[:2] / book / SIG

    def ocr_pages(self, book: str) -> Path:
        return self.entry(book) / "ocr_pages.json"


def _page(idx: int, engine: str | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "page_index": idx,
        "bbox_space": "norm1000",
        "source": "ocr",
        "image_width": 1000,
        "image_height": 1000,
        "elements": [
            {"category": "text", "content": f"{MARK} {idx}", "bbox": [10, 10, 500, 100], "source": "ocr"}
        ],
    }
    if engine is not None:
        record["engine"] = engine
    return record


def _vendor_bytes(engine: str, idx: int) -> bytes:
    # CRLF, odd spacing, non-ASCII and no trailing newline: the archive must keep these bytes.
    text = (
        '{\r\n "engine": "%s",\r\n "meta": {"synthetic": true, "page": %d},\r\n'
        ' "response": {"text": "%s 中文  "}}' % (engine, idx, MARK)
    )
    return text.encode("utf-8")


def make_fixture(base: Path, specs: list[dict[str, Any]]) -> Fixture:
    cache, work, backup = base / "cache", base / "work", base / "backups"
    cache.mkdir(parents=True)
    work.mkdir(parents=True)
    items: list[dict[str, Any]] = []
    for spec in specs:
        book = spec["book"]
        entry = cache / book[:2] / book / SIG
        entry.mkdir(parents=True)
        pages = [_page(0)] + [_page(idx, engine) for idx, engine in spec["pages"]]
        payload = {
            "schema": "ocr_pages",
            "version": 1,
            "engine": "ovisocr",
            "engine_version": "synthetic",
            "pages": sorted(pages, key=lambda r: r["page_index"]),
        }
        (entry / "ocr_pages.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        stamp = {"signature": SIG, "engine": "ovisocr", "ocr_pages_sha256": ocr_pages_digest(payload)}
        (entry / "manifest.json").write_text(json.dumps(stamp), encoding="utf-8")
        (entry / "tm_crops").mkdir()
        tm_blocks = cache / "tm_blocks" / (book + "0" * 48) / SIG
        tm_blocks.mkdir(parents=True)
        (tm_blocks / "ovisocr@3.json").write_bytes(b'{"synthetic": "tm_blocks"}')
        vendor_dir = work / book / "raw" / "vendor"
        vendor_dir.mkdir(parents=True)
        for idx, engine in spec["pages"]:
            name = f"p{idx:04d}.{engine}.json"
            data = _vendor_bytes(engine, idx)
            (vendor_dir / name).write_bytes(data)
            items.append(
                {
                    "book": book,
                    "page_index": idx,
                    "engine": engine,
                    "source": name,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    manifest = base / "manifest.json"
    manifest.write_text(
        json.dumps({"schema": "mig13b2_manifest", "version": 1, "signature": SIG, "items": items}),
        encoding="utf-8",
    )
    return Fixture(base, cache, work, backup, manifest)


def two_books(tmp_path: Path) -> Fixture:
    return make_fixture(tmp_path, [SPEC_A, SPEC_B])


def snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if root.exists():
        for path in sorted(root.rglob("*")):
            if path.is_file():
                out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def run_cli(
    fx: Fixture,
    *,
    apply: bool = False,
    extra: tuple[str, ...] = (),
    date: str | None = UTC_DATE,
    manifest: Path | None = None,
    cache: Path | None = None,
    backup: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "scripts.rescan.vendors",
        "backfill",
        "--manifest",
        str(manifest or fx.manifest),
        "--cache-root",
        str(cache or fx.cache),
        "--work-root",
        str(fx.work),
        "--backup-root",
        str(backup or fx.backup),
        "--json",
    ]
    if date is not None:
        cmd += ["--utc-date", date]
    if apply:
        cmd.append("--apply")
    cmd += list(extra)
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(DT_ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "HTTP_PROXY": "http://127.0.0.1:9",
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "NO_PROXY": "localhost,127.0.0.1,testserver",
        }
    )
    return subprocess.run(cmd, cwd=DT_ROOT, env=env, capture_output=True, text=True, timeout=300)


def report_of(res: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    try:
        return json.loads(res.stdout)
    except ValueError:
        pytest.fail(f"stdout is not the JSON report (rc={res.returncode}); stderr tail: {res.stderr[-300:]!r}")
    raise AssertionError("unreachable")


def assert_refused(res: subprocess.CompletedProcess[str], fx: Fixture, before: dict[str, str]) -> None:
    rep = report_of(res)
    assert res.returncode == 2, res.stderr[-300:]
    assert isinstance(rep.get("refused"), str) and rep["refused"], rep
    assert rep.get("backup_dir") is None, rep
    assert snapshot(fx.base) == before, "a refused run changed the filesystem"


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def set_manifest_stamp(fx: Fixture, book: str) -> None:
    payload = load(fx.ocr_pages(book))
    stamp_path = fx.entry(book) / "manifest.json"
    stamp = load(stamp_path)
    stamp["ocr_pages_sha256"] = ocr_pages_digest(payload)
    stamp_path.write_text(json.dumps(stamp), encoding="utf-8")


def page_of(payload: dict[str, Any], idx: int) -> dict[str, Any]:
    return next(p for p in payload["pages"] if p.get("page_index") == idx)


# ---------------------------------------------------------------- V1-V6: CLI surface, dry run, apply


def test_v01_cli_help_pins_options() -> None:
    env = dict(os.environ)
    env.update({"PYTHONPATH": str(DT_ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
    res = subprocess.run(
        [sys.executable, "-m", "scripts.rescan.vendors", "backfill", "--help"],
        cwd=DT_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert res.returncode == 0, res.stderr[-300:]
    missing = [opt for opt in OPTIONS if opt not in res.stdout]
    assert not missing, f"backfill --help lacks {missing}"


def test_v02_dry_run_is_default_and_writes_nothing(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    before = snapshot(fx.base)
    res = run_cli(fx)
    rep = report_of(res)
    assert res.returncode == 0, res.stderr[-300:]
    assert rep["mode"] == "dry-run" and rep["refused"] is None and rep["backup_dir"] is None, rep
    assert [i["status"] for i in rep["items"]] == ["would-write"] * 3, rep["items"]
    assert snapshot(fx.base) == before, "dry run changed the filesystem"


def test_v03_apply_archives_bytes_points_pages_and_backs_up(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    pre = {b: fx.ocr_pages(b).read_bytes() for b in (SPEC_A["book"], SPEC_B["book"])}
    res = run_cli(fx, apply=True)
    rep = report_of(res)
    assert res.returncode == 0, res.stderr[-300:]
    assert rep["mode"] == "apply" and rep["refused"] is None, rep
    assert [i["status"] for i in rep["items"]] == ["written"] * 3, rep["items"]
    for item in rep["items"]:
        book, idx, engine = item["book"], item["page_index"], item["engine"]
        expected = f"raw/vendor/p{idx:04d}.{engine}.json"
        assert item["vendor_raw"] == expected
        archived = fx.entry(book) / expected
        source = fx.work / book / "raw" / "vendor" / f"p{idx:04d}.{engine}.json"
        assert archived.is_file(), expected
        assert archived.read_bytes() == source.read_bytes(), "archive is not byte-identical to the source"
        assert page_of(load(fx.ocr_pages(book)), idx)["vendor_raw"] == expected
    backup_dir = fx.backup / f"mig13b2_{UTC_DATE}"
    assert rep["backup_dir"] == str(backup_dir), rep["backup_dir"]
    for book, data in pre.items():
        backed = backup_dir / book / "ocr_pages.json"
        assert backed.is_file(), f"no backup for {book}"
        assert backed.read_bytes() == data, "backup is not the pre-apply file"


def test_v04_apply_is_idempotent(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    assert report_of(run_cli(fx, apply=True))["refused"] is None
    after_first = snapshot(fx.base)
    res = run_cli(fx, apply=True)
    rep = report_of(res)
    assert res.returncode == 0, res.stderr[-300:]
    assert [i["status"] for i in rep["items"]] == ["noop"] * 3, rep["items"]
    assert rep["backup_dir"] is None, "a no-op run must not create a backup"
    assert snapshot(fx.base) == after_first, "second apply changed the filesystem"


def test_v05_digest_and_other_pages_unchanged(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    before = {b: load(fx.ocr_pages(b)) for b in (SPEC_A["book"], SPEC_B["book"])}
    assert run_cli(fx, apply=True).returncode == 0
    for book, old in before.items():
        new = load(fx.ocr_pages(book))
        assert ocr_pages_digest(new) == ocr_pages_digest(old), "ocr_pages_digest changed"
        stamp = load(fx.entry(book) / "manifest.json")["ocr_pages_sha256"]
        assert ocr_pages_digest(new) == stamp, "digest no longer equals the manifest stamp"
        assert new["version"] == 1 and new["engine"] == old["engine"]
        for old_page, new_page in zip(old["pages"], new["pages"]):
            stripped = {k: v for k, v in new_page.items() if k != "vendor_raw"}
            assert stripped == old_page, "a page changed beyond the vendor_raw key"


def test_v06_only_allowed_cache_changes(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    before = snapshot(fx.base)
    assert run_cli(fx, apply=True).returncode == 0
    after = snapshot(fx.base)
    books = (SPEC_A["book"], SPEC_B["book"])
    expected_changed = {f"cache/{b[:2]}/{b}/{SIG}/ocr_pages.json" for b in books}
    changed = {k for k in before if k in after and before[k] != after[k]}
    removed = set(before) - set(after)
    added = set(after) - set(before)
    assert changed == expected_changed, changed
    assert not removed, removed
    allowed_added = {f"cache/{b[:2]}/{b}/{SIG}/raw/vendor/p{i:04d}.{e}.json" for b, pages in
                     ((SPEC_A["book"], SPEC_A["pages"]), (SPEC_B["book"], SPEC_B["pages"])) for i, e in pages}
    allowed_added |= {f"backups/mig13b2_{UTC_DATE}/{b}/ocr_pages.json" for b in books}
    assert added == allowed_added, sorted(added ^ allowed_added)
    assert not [k for k in after if k.endswith(".tmp") or "/." in k and k.split("/")[-1].startswith(".")]


# ---------------------------------------------------------------- V7-V16: refusals and byte fidelity


def test_v07_manifest_signature_mismatch_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    doc = load(fx.manifest)
    doc["signature"] = "0000000000000000"
    other = tmp_path / "manifest_other_sig.json"
    other.write_text(json.dumps(doc), encoding="utf-8")
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True, manifest=other), fx, before)


def test_v08_entry_missing_at_signature_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    entry = fx.entry(SPEC_B["book"])
    entry.rename(entry.with_name("deadbeefdeadbeef"))
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v09_missing_source_refuses_all_or_nothing(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    (fx.work / SPEC_B["book"] / "raw" / "vendor" / "p0041.paddleocr-vl-1.6.json").unlink()
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v10_source_sha_mismatch_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    source = fx.work / SPEC_A["book"] / "raw" / "vendor" / "p0007.mineru-vlm.json"
    source.write_bytes(source.read_bytes() + b" ")
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v11_source_engine_field_mismatch_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    source = fx.work / SPEC_A["book"] / "raw" / "vendor" / "p0007.mineru-vlm.json"
    data = source.read_bytes().replace(b'"mineru-vlm"', b'"ovisocr3"')
    source.write_bytes(data)
    doc = load(fx.manifest)
    for item in doc["items"]:
        if item["book"] == SPEC_A["book"]:
            item["bytes"] = len(data)
            item["sha256"] = hashlib.sha256(data).hexdigest()
    fx.manifest.write_text(json.dumps(doc), encoding="utf-8")
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v12_page_engine_mismatch_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    path = fx.ocr_pages(SPEC_A["book"])
    payload = load(path)
    page_of(payload, 7)["engine"] = "paddleocr-vl-1.6"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    set_manifest_stamp(fx, SPEC_A["book"])
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v13_page_index_absent_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    doc = load(fx.manifest)
    doc["items"][0]["page_index"] = 999
    fx.manifest.write_text(json.dumps(doc), encoding="utf-8")
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v14_conflicting_vendor_raw_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    path = fx.ocr_pages(SPEC_B["book"])
    payload = load(path)
    page_of(payload, 3)["vendor_raw"] = "raw/vendor/p0003.mineru-vlm.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v15_conflicting_archive_file_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    target = fx.entry(SPEC_A["book"]) / "raw" / "vendor" / "p0007.mineru-vlm.json"
    target.parent.mkdir(parents=True)
    target.write_bytes(b'{"engine": "mineru-vlm", "other": true}')
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v16_archived_bytes_identical_to_source(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    assert run_cli(fx, apply=True).returncode == 0
    for book, idx, engine in ((SPEC_A["book"], 7, "mineru-vlm"), (SPEC_B["book"], 41, "paddleocr-vl-1.6")):
        source = (fx.work / book / "raw" / "vendor" / f"p{idx:04d}.{engine}.json").read_bytes()
        archived = (fx.entry(book) / "raw" / "vendor" / f"p{idx:04d}.{engine}.json").read_bytes()
        assert archived == source, "not byte-identical"
        assert b"\r\n" in archived and not archived.endswith(b"\n"), "bytes were normalised"


# ---------------------------------------------------------------- V17-V22: roots, gate, output, idempotence


def test_v17_backup_root_inside_cache_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    before = snapshot(fx.base)
    res = run_cli(fx, apply=True, backup=fx.cache / "backups")
    assert_refused(res, fx, before)


def test_v18_work_root_untouched(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    before = snapshot(fx.work)
    assert run_cli(fx, apply=True).returncode == 0
    assert snapshot(fx.work) == before, "the work root changed"


def test_v19_gate_clean_and_pointers_valid(tmp_path: Path) -> None:
    gate_cls = _mod("deeptutor.services.rag.tm_blocks.consistency").ConsistencyGate
    raw_re = _mod("deeptutor.services.rag.tm_blocks.page_elements").VENDOR_RAW_RE
    fx = two_books(tmp_path)
    before: dict[str, list[tuple[Any, ...]]] = {}
    for book in (SPEC_A["book"], SPEC_B["book"]):
        report = gate_cls(strict=False).check(load(fx.ocr_pages(book)), entry_dir=fx.entry(book))
        before[book] = sorted((i.page_index or -1, i.code, i.severity) for i in report.issues)
    assert run_cli(fx, apply=True).returncode == 0
    for book in (SPEC_A["book"], SPEC_B["book"]):
        payload = load(fx.ocr_pages(book))
        validate_ocr_pages(payload)
        report = gate_cls(strict=False).check(payload, entry_dir=fx.entry(book))
        assert report.ok, [i.to_dict() for i in report.issues if i.severity == "error"]
        assert sorted((i.page_index or -1, i.code, i.severity) for i in report.issues) == before[book]
    for item in load(fx.manifest)["items"]:
        page = page_of(load(fx.ocr_pages(item["book"])), item["page_index"])
        raw = page.get("vendor_raw")
        match = raw_re.match(raw) if isinstance(raw, str) else None
        assert match is not None, raw
        assert int(match.group(1)) == item["page_index"] and match.group(2) == page["engine"] == item["engine"]
        archived = load(fx.entry(item["book"]) / raw)
        assert archived["engine"] == item["engine"], "archived engine differs from the page engine"


def test_v20_entry_stamp_mismatch_refused(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    stamp_path = fx.entry(SPEC_B["book"]) / "manifest.json"
    stamp = load(stamp_path)
    stamp["ocr_pages_sha256"] = "0" * 64
    stamp_path.write_text(json.dumps(stamp), encoding="utf-8")
    before = snapshot(fx.base)
    assert_refused(run_cli(fx, apply=True), fx, before)


def test_v21_output_never_prints_book_text(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    dry = run_cli(fx)
    applied = run_cli(fx, apply=True)
    report_of(dry)
    report_of(applied)
    for res in (dry, applied):
        assert MARK not in res.stdout and MARK not in res.stderr, "book text leaked into the output"


def test_v22_dry_run_after_apply_reports_noop(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    assert run_cli(fx, apply=True).returncode == 0
    res = run_cli(fx)
    rep = report_of(res)
    assert res.returncode == 0, res.stderr[-300:]
    assert [i["status"] for i in rep["items"]] == ["noop"] * 3, rep["items"]


# ---------------------------------------------------------------- V23-V28: invariants and naming


def test_v25_archive_path_and_regex_pinned() -> None:
    archive = _mod("scripts.rescan.vendors.archive").VendorArchive
    pages = _mod("deeptutor.services.rag.tm_blocks.page_elements")
    assert archive.rel_path(677, "mineru-vlm") == "raw/vendor/p0677.mineru-vlm.json"
    assert archive.rel_path(171, "paddleocr-vl-1.6") == "raw/vendor/p0171.paddleocr-vl-1.6.json"
    assert {"mineru-vlm", "paddleocr-vl-1.6"} <= set(pages.VENDOR_ENGINES)
    assert pages.VENDOR_RAW_RE.match("raw/vendor/p0677.mineru-vlm.json")
    assert not pages.VENDOR_RAW_RE.match("raw/vendor/p0677.mineru-vlm.json.sha256")


def test_v26_bad_arguments_exit_two(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    cmd = [
        sys.executable, "-m", "scripts.rescan.vendors", "backfill",
        "--cache-root", str(fx.cache), "--work-root", str(fx.work), "--backup-root", str(fx.backup),
    ]
    env = dict(os.environ)
    env.update({"PYTHONPATH": str(DT_ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
    res = subprocess.run(cmd, cwd=DT_ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert res.returncode == 2, "a missing --manifest must exit 2"


def test_v27_default_backup_dir_name_is_utc_date(tmp_path: Path) -> None:
    fx = two_books(tmp_path)
    res = run_cli(fx, apply=True, date=None)
    rep = report_of(res)
    assert res.returncode == 0, res.stderr[-300:]
    assert rep["backup_dir"] is not None
    assert re.search(r"mig13b2_\d{4}-\d{2}-\d{2}$", rep["backup_dir"]), rep["backup_dir"]


def test_v28_multi_book_and_five_digit_page_index(tmp_path: Path) -> None:
    spec_c = {"book": "5555666677778888", "pages": [(12345, "paddleocr-vl-1.6")]}
    fx = make_fixture(tmp_path, [SPEC_A, spec_c])
    res = run_cli(fx, apply=True)
    rep = report_of(res)
    assert res.returncode == 0, res.stderr[-300:]
    assert [i["status"] for i in rep["items"]] == ["written"] * 2, rep["items"]
    target = fx.entry(spec_c["book"]) / "raw" / "vendor" / "p12345.paddleocr-vl-1.6.json"
    assert target.is_file()
    assert page_of(load(fx.ocr_pages(spec_c["book"])), 12345)["vendor_raw"] == "raw/vendor/p12345.paddleocr-vl-1.6.json"
