"""The negative-cache state machine.

Only a confirmed absence may be cached.  A transient ``OSError`` must not pin
a knowledge base to "not found" for the life of the process, and a corrupt
manifest is scanned (and warned about) once per version, then recovers.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import threading

from PIL import Image
import pytest

from deeptutor.services.rag import visual_asset_index as index_module
from deeptutor.services.rag import visual_assets as va
from deeptutor.services.rag.visual_asset_index import (
    VisualAssetIndexCache,
    VisualAssetManifest,
    VisualAssetStatus,
)


def _png(color: tuple[int, int, int] = (7, 8, 9)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buffer, "PNG")
    return buffer.getvalue()


def _record(data: bytes) -> dict[str, object]:
    digest = hashlib.sha256(data).hexdigest()
    return {
        "asset_id": digest,
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": digest,
        "source_path": "book.pdf",
        "managed_source": False,
        "caption": "",
        "figure_labels": [],
    }


def _kb(tmp_path: Path, name: str = "kb") -> tuple[Path, str, dict[str, object]]:
    VisualAssetIndexCache.shared().clear()
    kb = tmp_path / name
    root = kb / "visual_assets"
    root.mkdir(parents=True)
    data = _png()
    record = _record(data)
    (root / f"{record['asset_id']}.png").write_bytes(data)
    _write_manifest(kb, {str(record["asset_id"]): record})
    return kb, str(record["asset_id"]), record


def _write_manifest(kb: Path, assets: dict[str, object]) -> None:
    (kb / "visual_assets" / "manifest.json").write_text(
        json.dumps({"version": 1, "assets": assets}, ensure_ascii=False), encoding="utf-8"
    )


def test_transient_io_error_is_retriable_and_never_cached(tmp_path: Path, monkeypatch) -> None:
    kb, asset_id, _record_ = _kb(tmp_path)
    real = VisualAssetManifest.iter_records
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("Input/output error")
        return real(self)

    monkeypatch.setattr(VisualAssetManifest, "iter_records", flaky)
    store = va.VisualAssetStore(kb)
    first = store.resolve(asset_id)
    assert first.status is VisualAssetStatus.UNAVAILABLE
    assert first.retry_after == 1.0
    assert store.read(asset_id) is None
    # Inside the backoff window the answer is still "retry shortly", and the
    # manifest is not re-read on every image request.
    second = store.resolve(asset_id)
    assert second.status is VisualAssetStatus.UNAVAILABLE
    assert calls["n"] == 1
    # The failure was not cached as an empty index: the next attempt succeeds.
    monkeypatch.setattr(VisualAssetIndexCache, "UNAVAILABLE_BACKOFF", 0.0)
    third = store.resolve(asset_id)
    assert third.status is VisualAssetStatus.OK
    assert third.data == _png()
    assert calls["n"] == 2


def test_corrupt_manifest_is_scanned_and_warned_once_then_recovers(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    kb, asset_id, record = _kb(tmp_path)
    manifest = kb / "visual_assets" / "manifest.json"
    manifest.write_text("{not json", encoding="utf-8")
    store = va.VisualAssetStore(kb)
    real = VisualAssetStoreScan.seam()
    calls: list[int] = []

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(va.VisualAssetStore, "_scan_manifest", counting)
    with caplog.at_level("WARNING"):
        statuses = [store.resolve(asset_id).status for _ in range(5)]
    assert statuses == [VisualAssetStatus.CORRUPT] * 5
    assert len(calls) == 1
    assert sum("Cannot read source figures" in item.message for item in caplog.records) == 1
    # Repairing the manifest is a new version: the next read recovers at once.
    _write_manifest(kb, {asset_id: record})
    recovered = store.resolve(asset_id)
    assert recovered.status is VisualAssetStatus.OK
    assert recovered.data == _png()


def test_confirmed_absence_is_not_found_without_rescanning(tmp_path: Path, monkeypatch) -> None:
    kb, asset_id, _record_ = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    assert store.resolve(asset_id).status is VisualAssetStatus.OK
    real = VisualAssetStoreScan.seam()
    calls: list[int] = []

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(va.VisualAssetStore, "_scan_manifest", counting)
    for _ in range(4):
        assert store.resolve("0" * 64).status is VisualAssetStatus.NOT_FOUND
    assert calls == []


def test_missing_manifest_is_absent_then_recovers_after_its_ttl(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    (kb / "visual_assets").mkdir(parents=True)
    now = [1000.0]
    cache = VisualAssetIndexCache(clock=lambda: now[0])
    store = va.VisualAssetStore(kb)
    store.index_cache = cache
    data = _png()
    record = _record(data)
    asset_id = str(record["asset_id"])
    assert store.resolve(asset_id).status is VisualAssetStatus.ABSENT
    (kb / "visual_assets" / f"{asset_id}.png").write_bytes(data)
    _write_manifest(kb, {asset_id: record})
    # The short absence TTL still serves the cached answer once.
    assert store.resolve(asset_id).status is VisualAssetStatus.ABSENT
    # Step an injected clock instead of sleeping: a loaded CI host must not be
    # able to turn this into a flaky assertion.
    now[0] += VisualAssetIndexCache.ABSENT_TTL / 2
    assert store.resolve(asset_id).status is VisualAssetStatus.ABSENT
    now[0] += VisualAssetIndexCache.ABSENT_TTL / 2 + 0.01
    assert store.resolve(asset_id).status is VisualAssetStatus.OK


def test_invalid_bytes_are_not_cached(tmp_path: Path) -> None:
    kb, asset_id, _record_ = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    path = kb / "visual_assets" / f"{asset_id}.png"
    good = path.read_bytes()
    path.write_bytes(_png((200, 1, 1)))
    assert store.resolve(asset_id).status is VisualAssetStatus.INVALID
    path.write_bytes(good)
    assert store.resolve(asset_id).status is VisualAssetStatus.OK


class VisualAssetStoreScan:
    """The unpatched scan seam, so a test can count its calls."""

    @staticmethod
    def seam():
        return va.VisualAssetStore._scan_manifest


def test_records_mapping_does_not_read_as_empty_when_the_manifest_is_corrupt(
    tmp_path: Path, caplog
) -> None:
    kb, asset_id, _record_ = _kb(tmp_path)
    (kb / "visual_assets" / "manifest.json").write_text("{not json", encoding="utf-8")
    records = va.VisualAssetStore(kb).records()

    with caplog.at_level("WARNING"):
        assert records.get(asset_id) is None
    assert any("Cannot read visual asset record" in item.message for item in caplog.records)
    # A mapping that cannot be iterated must not report itself as empty.
    with pytest.raises(OSError):
        list(records)
    with pytest.raises(OSError):
        len(records)
    with pytest.raises(OSError):
        records[asset_id]


def test_records_mapping_raises_on_a_transient_failure(tmp_path: Path, monkeypatch) -> None:
    kb, asset_id, _record_ = _kb(tmp_path)
    store = va.VisualAssetStore(kb)

    def failing(self):
        raise OSError("Input/output error")

    monkeypatch.setattr(VisualAssetManifest, "iter_records", failing)
    records = store.records()
    with pytest.raises(OSError):
        len(records)
    with pytest.raises(OSError):
        list(records)
    assert records.get(asset_id) is None


def test_records_len_counts_a_manifest_published_during_the_absence_ttl(
    tmp_path: Path,
) -> None:
    kb = tmp_path / "kb"
    (kb / "visual_assets").mkdir(parents=True)
    now = [1000.0]
    cache = VisualAssetIndexCache(clock=lambda: now[0])
    store = va.VisualAssetStore(kb)
    store.index_cache = cache
    records = store.records()
    assert len(records) == 0

    data = _png()
    record = _record(data)
    asset_id = str(record["asset_id"])
    (kb / "visual_assets" / f"{asset_id}.png").write_bytes(data)
    _write_manifest(kb, {asset_id: record})
    # The negative answer is still cached, but the view must not claim zero
    # records for a file it can read.
    assert len(records) == 1
    assert list(records) == [asset_id]
    assert records[asset_id] == record


def test_oversized_record_is_read_by_a_stream_without_rebuilding_the_index(
    tmp_path: Path, monkeypatch
) -> None:
    """A record beyond ``MAX_SPAN_BYTES`` must not look like a replaced manifest."""
    kb = tmp_path / "kb"
    root = kb / "visual_assets"
    root.mkdir(parents=True)
    assets: dict[str, dict[str, object]] = {}
    for color in ((1, 2, 3), (4, 5, 6)):
        data = _png(color)
        record = _record(data)
        (root / f"{record['asset_id']}.png").write_bytes(data)
        assets[str(record["asset_id"])] = record
    big_id, small_id = sorted(assets)
    assets[big_id]["context"] = "x" * (index_module.MAX_SPAN_BYTES + 4096)
    _write_manifest(kb, assets)

    store = va.VisualAssetStore(kb)
    VisualAssetIndexCache.shared().clear()
    calls: list[int] = []
    real = VisualAssetStoreScan.seam()

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(va.VisualAssetStore, "_scan_manifest", counting)
    assert store.resolve(big_id).status is VisualAssetStatus.OK
    assert calls == [1]
    # The record lookup agrees with ``resolve`` and neither rescans.
    assert store.manifest_record(big_id).status is VisualAssetStatus.OK
    assert store.resolve(big_id).status is VisualAssetStatus.OK
    assert calls == [1]
    # Its neighbours keep their spans and their warm index.
    assert store.resolve(small_id).status is VisualAssetStatus.OK
    assert calls == [1]


def test_a_transient_stat_failure_serves_the_cached_index(tmp_path: Path, monkeypatch) -> None:
    kb, asset_id, _record_ = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    assert store.resolve(asset_id).status is VisualAssetStatus.OK

    def failing_stamp(self):
        raise OSError("Input/output error")

    def must_not_rebuild(self):
        pytest.fail("a cached index must not be rebuilt after one stat error")

    monkeypatch.setattr(VisualAssetManifest, "stamp", failing_stamp)
    monkeypatch.setattr(va.VisualAssetStore, "_scan_manifest", must_not_rebuild)
    assert store.resolve(asset_id).status is VisualAssetStatus.OK


def test_absent_knowledge_bases_do_not_take_index_slots(tmp_path: Path) -> None:
    kb, _asset_id, _record_ = _kb(tmp_path, "healthy")
    healthy = VisualAssetManifest(kb, kb / "visual_assets")
    cache = VisualAssetIndexCache(max_entries=1)
    builds: list[int] = []

    def build():
        builds.append(1)
        return va.VisualAssetMemoryIndex.build(healthy)

    assert cache.get(healthy, build=build).status is VisualAssetStatus.OK
    for index in range(5):
        missing = tmp_path / f"missing-{index}"
        (missing / "visual_assets").mkdir(parents=True)
        absent = VisualAssetManifest(missing, missing / "visual_assets")
        assert cache.get(absent).status is VisualAssetStatus.ABSENT
    assert cache.get(healthy, build=build).status is VisualAssetStatus.OK
    assert builds == [1]


def test_complete_keeps_an_index_another_thread_already_rebuilt(tmp_path: Path) -> None:
    kb, asset_id, record = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    cache = VisualAssetIndexCache()
    old = cache.get(store.manifest)
    assert old.status is VisualAssetStatus.OK and old.stamp is not None

    _write_manifest(kb, {asset_id: record, "0" * 64: record})
    new = cache.get(store.manifest)
    assert new.stamp is not None and new.stamp != old.stamp

    builds: list[int] = []

    def build():
        builds.append(1)
        return va.VisualAssetMemoryIndex.build(store.manifest)

    # A read that raced with the replacement still carries the old stamp.
    cache.complete(store.manifest, old.stamp, build=build)
    assert builds == []
    assert cache.get(store.manifest).stamp == new.stamp


def test_manifest_replaced_during_the_scan_is_rebuilt_without_deadlocking(
    tmp_path: Path,
) -> None:
    """A manifest swapped mid-scan retries once; the retry must not hold the build lock."""
    kb, asset_id, record = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    cache = VisualAssetIndexCache.shared()
    cache.clear()
    seam = va.VisualAssetStore._scan_manifest
    calls: list[int] = []
    results: list[object] = []

    def build():
        calls.append(1)
        index = seam(store)
        if len(calls) == 1:
            # A writer rewrites the manifest while this scan is in flight.
            _write_manifest(kb, {asset_id: record, "0" * 64: record})
        return index

    worker = threading.Thread(
        target=lambda: results.append(cache.get(store.manifest, build=build)), daemon=True
    )
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the manifest-replaced retry deadlocked on the build lock"
    assert len(calls) == 2
    assert results[0].status is VisualAssetStatus.OK
    assert results[0].stamp == store.manifest.stamp()
