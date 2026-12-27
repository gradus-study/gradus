"""Visual asset reads do not re-parse the manifest per image.

Synthetic data and fakes only: a temporary KB
directory with generated PNG files and a generated manifest; no network, no LLM, no book text.
Why: a real manifest is 155 MB and one json.loads of it takes 1.43 s while holding the GIL, so three
concurrent figure calls would time out at 15 s.

Required behaviour:
- The manifest is not parsed once per image. At most one parse per process per manifest version
  (keyed by path, size and mtime_ns), with single-flight under concurrent reads. The index keeps
  only asset_id -> (mime_type, size, image_sha256), not the whole dict.
- The image bytes are still verified against size and image_sha256 (a tampered file is rejected).
- A rewritten manifest (new version) is read again, so a newly indexed figure becomes visible.

Interface used by these gates (existing names, unchanged):
  deeptutor.services.rag.visual_assets.VisualAssetStore(kb_dir).read(asset_id) -> (record, bytes) | None
  deeptutor.services.rag.visual_assets.VisualAssetStore(kb_dir).records()     -> dict (unchanged)
  deeptutor.services.rag.pipelines.library_search.figure_vision.FigureVisionAssetLoader(kb_dir).load(asset_id)
The manifest parse is counted by wrapping json.loads for payloads longer than 100 000 characters.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import hashlib
import importlib
import io
import json
from pathlib import Path
import sys
import threading
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BIG = 100_000          # manifest-sized payload threshold for the parse counter
N_FILLER = 2500        # filler records make the manifest well above BIG


def _va() -> Any:
    return importlib.import_module("deeptutor.services.rag.visual_assets")


def _loader_mod() -> Any:
    return importlib.import_module("deeptutor.services.rag.pipelines.library_search.figure_vision")


def _png(rgb: tuple[int, int, int]) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), rgb).save(buf, "PNG")
    return buf.getvalue()


def _record(data: bytes, index: int) -> dict[str, Any]:
    sha = hashlib.sha256(data).hexdigest()
    return {
        "asset_id": sha,
        "source_path": f"book-{index}.pdf",
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": sha,
        "page": index + 1,
        "caption": "示意图" * 4,
    }


def _write_manifest(kb: Path, records: dict[str, dict[str, Any]]) -> None:
    root = kb / "visual_assets"
    root.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "assets": records}
    (root / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def _make_kb(tmp_path: Path, n_assets: int = 2) -> tuple[Path, list[str], list[bytes]]:
    kb = tmp_path / "kb"
    root = kb / "visual_assets"
    root.mkdir(parents=True)
    records: dict[str, dict[str, Any]] = {}
    ids: list[str] = []
    blobs: list[bytes] = []
    for i in range(n_assets):
        data = _png((40 * i + 10, 20, 30))
        rec = _record(data, i)
        (root / f"{rec['asset_id']}.png").write_bytes(data)
        records[rec["asset_id"]] = rec
        ids.append(rec["asset_id"])
        blobs.append(data)
    for j in range(N_FILLER):
        key = hashlib.sha256(f"filler-{j}".encode()).hexdigest()
        records[key] = {
            "asset_id": key, "source_path": f"filler-{j % 7}.pdf", "mime_type": "image/png",
            "size": 1, "image_sha256": "0" * 64, "page": j % 400, "caption": "长图注样本" * 12,
        }
    _write_manifest(kb, records)
    return kb, ids, blobs


@pytest.fixture
def parse_counter(monkeypatch: pytest.MonkeyPatch):
    va = _va()
    real_loads = va.json.loads
    counter = {"n": 0}
    lock = threading.Lock()

    def counting_loads(payload, *args, **kwargs):
        if isinstance(payload, (str, bytes)) and len(payload) > BIG:
            with lock:
                counter["n"] += 1
        return real_loads(payload, *args, **kwargs)

    monkeypatch.setattr(va.json, "loads", counting_loads)
    counter["real_loads"] = real_loads   # for the test's own manifest reads (not counted)
    return counter


def test_sequential_reads_parse_manifest_at_most_once(tmp_path: Path, parse_counter) -> None:
    kb, ids, blobs = _make_kb(tmp_path)
    store = _va().VisualAssetStore(kb)
    for _ in range(4):
        for aid, data in zip(ids, blobs):
            loaded = store.read(aid)
            assert loaded is not None, "a valid asset must still be returned"
            assert loaded[1] == data
    assert parse_counter["n"] <= 1, f"manifest parsed {parse_counter['n']} times for 8 reads"


def test_fresh_store_instances_share_one_parse(tmp_path: Path, parse_counter) -> None:
    kb, ids, _blobs = _make_kb(tmp_path)
    for aid in ids * 3:
        assert _va().VisualAssetStore(kb).read(aid) is not None
    assert parse_counter["n"] <= 1, f"manifest parsed {parse_counter['n']} times across instances"


def test_concurrent_reads_single_parse(tmp_path: Path, parse_counter) -> None:
    kb, ids, blobs = _make_kb(tmp_path)
    store = _va().VisualAssetStore(kb)
    errors: list[str] = []

    def worker() -> None:
        for _ in range(5):
            for aid, data in zip(ids, blobs):
                loaded = store.read(aid)
                if loaded is None or loaded[1] != data:
                    errors.append(aid)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, "concurrent reads must return the verified bytes"
    assert parse_counter["n"] <= 1, f"concurrent reads parsed the manifest {parse_counter['n']} times"


def test_returned_record_matches_manifest(tmp_path: Path, parse_counter) -> None:
    kb, ids, blobs = _make_kb(tmp_path)
    record, data = _va().VisualAssetStore(kb).read(ids[0])
    assert record["asset_id"] == ids[0]
    assert record["mime_type"] == "image/png"
    assert record["size"] == len(blobs[0])
    assert data == blobs[0]


def test_tampered_image_bytes_are_rejected(tmp_path: Path, parse_counter) -> None:
    kb, ids, blobs = _make_kb(tmp_path)
    store = _va().VisualAssetStore(kb)
    # same mime, different bytes: the sha256 and size checks must reject it
    (kb / "visual_assets" / f"{ids[0]}.png").write_bytes(_png((250, 250, 0)))
    assert store.read(ids[0]) is None, "sha256 mismatch must not be served"
    loaded = store.read(ids[1])
    assert loaded is not None and loaded[1] == blobs[1], "an untouched asset is still served"


def test_figure_vision_loader_rejects_tampered_bytes(tmp_path: Path, parse_counter) -> None:
    kb, ids, blobs = _make_kb(tmp_path)
    loader = _loader_mod().FigureVisionAssetLoader(kb)
    assert loader.load(ids[1]) is not None, "a valid figure loads through the loader"
    (kb / "visual_assets" / f"{ids[1]}.png").write_bytes(_png((0, 250, 250)))
    assert loader.load(ids[1]) is None, "a tampered figure falls back to text (None)"


def test_unknown_or_malformed_id_returns_none(tmp_path: Path, parse_counter) -> None:
    kb, _ids, _blobs = _make_kb(tmp_path)
    store = _va().VisualAssetStore(kb)
    assert store.read("0" * 64) is None
    assert store.read("not-a-hex-id") is None


def test_rewritten_manifest_is_read_again(tmp_path: Path, parse_counter) -> None:
    kb, ids, _blobs = _make_kb(tmp_path)
    store = _va().VisualAssetStore(kb)
    assert store.read(ids[0]) is not None
    new_data = _png((5, 200, 5))
    new_rec = _record(new_data, 9)
    (kb / "visual_assets" / f"{new_rec['asset_id']}.png").write_bytes(new_data)
    records = parse_counter["real_loads"]((kb / "visual_assets" / "manifest.json").read_text(encoding="utf-8"))["assets"]
    records[new_rec["asset_id"]] = new_rec
    _write_manifest(kb, records)
    loaded = store.read(new_rec["asset_id"])
    assert loaded is not None and loaded[1] == new_data, "a newly published asset must be visible"
    assert parse_counter["n"] <= 2, f"manifest parsed {parse_counter['n']} times for two versions"
