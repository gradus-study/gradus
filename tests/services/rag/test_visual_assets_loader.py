"""Mime, size and sha come from the visual_blocks row; the manifest is not needed."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path

from PIL import Image

from deeptutor.services.rag import visual_assets as va
from deeptutor.services.rag.pipelines.library_search.figure_vision import (
    FigureVisionAssetLoader,
    FigureVisionRequestBuilder,
)
from deeptutor.services.rag.pipelines.library_search.figures import FigureCandidate


def _kb(tmp_path: Path) -> tuple[Path, str, bytes]:
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), (9, 8, 7)).save(buf, "PNG")
    data = buf.getvalue()
    sha = hashlib.sha256(data).hexdigest()
    root = tmp_path / "kb" / "visual_assets"
    root.mkdir(parents=True)
    (root / f"{sha}.png").write_bytes(data)  # note: no manifest at all
    return tmp_path / "kb", sha, data


def test_row_hint_serves_image_without_any_manifest(tmp_path: Path) -> None:
    kb, sha, data = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    assert store.read(sha) is None  # no manifest, no row: nothing to verify against
    record, loaded = store.read(
        sha, row={"mime_type": "image/png", "size": len(data), "image_sha256": sha}
    )
    assert loaded == data and record["mime_type"] == "image/png" and record["size"] == len(data)


def test_row_hint_is_still_verified(tmp_path: Path) -> None:
    kb, sha, data = _kb(tmp_path)
    store = va.VisualAssetStore(kb)
    assert (
        store.read(sha, row={"mime_type": "image/png", "size": len(data) + 1, "image_sha256": sha})
        is None
    )
    assert (
        store.read(sha, row={"mime_type": "image/png", "size": len(data), "image_sha256": "0" * 64})
        is None
    )
    assert (
        store.read(sha, row={"mime_type": "image/bmp", "size": len(data), "image_sha256": sha})
        is None
    )


def test_loader_prepare_uses_candidate_row_fields(tmp_path: Path) -> None:
    kb, sha, data = _kb(tmp_path)
    cand = FigureCandidate(
        asset_id=sha,
        document_key="d",
        source_hash="s",
        file_name="f",
        visual_kind="image",
        figure_label=None,
        caption="",
        page_context="",
        page=1,
        page_index=0,
        block_id="b",
        block_order=1,
        image_sha256=sha,
        mime_type="image/png",
        size=len(data),
    )
    fallbacks = FigureVisionRequestBuilder.prepare(
        [cand], mode="image_all", loader=FigureVisionAssetLoader(kb)
    )
    assert fallbacks == 0
    assert cand.image_asset is not None
    assert cand.image_asset.image_format == "png"
    assert (cand.image_asset.width, cand.image_asset.height) == (300, 300)
    encoded = base64.b64decode(cand.image_asset.data_base64)
    assert cand.image_asset.encoded_size == len(encoded)
    with Image.open(io.BytesIO(encoded)) as image:
        assert image.size == (300, 300)
        assert image.getpixel((0, 0)) == (9, 8, 7)


def _manifest_kb(tmp_path: Path, name: str = "kb"):
    import json
    import threading  # noqa: F401

    buf = io.BytesIO()
    Image.new("RGB", (300, 300), (1, 2, 3)).save(buf, "PNG")
    data = buf.getvalue()
    sha = hashlib.sha256(data).hexdigest()
    root = tmp_path / name / "visual_assets"
    root.mkdir(parents=True)
    (root / f"{sha}.png").write_bytes(data)
    rec = {
        "asset_id": sha,
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": sha,
        "source_path": "b.pdf",
        "source_document_id": "document-id",
        "source_locator": "blocks.json#/0",
        "managed_source": False,
        "caption": "Figure 1: learning curve",
        "figure_labels": ["1"],
    }
    (root / "manifest.json").write_text(
        json.dumps({"version": 1, "assets": {sha: rec}}), encoding="utf-8"
    )
    return tmp_path / name, sha, data


def test_corrupt_manifest_is_scanned_and_warned_once_per_version(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    kb, sha, _data = _manifest_kb(tmp_path)
    (kb / "visual_assets" / "manifest.json").write_text("{not json", encoding="utf-8")
    calls = []
    real = va.VisualAssetStore._scan_manifest

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(va.VisualAssetStore, "_scan_manifest", counting)
    store = va.VisualAssetStore(kb)
    with caplog.at_level("WARNING"):
        for _ in range(5):
            assert store.read(sha) is None
    assert len(calls) == 1
    assert sum("Cannot read source figures" in r.message for r in caplog.records) == 1


def test_concurrent_reads_scan_the_manifest_exactly_once(tmp_path: Path, monkeypatch) -> None:
    import threading

    kb, sha, data = _manifest_kb(tmp_path)
    calls = []
    real = va.VisualAssetStore._scan_manifest

    def counting(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(va.VisualAssetStore, "_scan_manifest", counting)
    results = []

    def worker():
        store = va.VisualAssetStore(kb)
        results.append(store.read(sha))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1
    assert all(r is not None and r[1] == data for r in results)


def test_read_rejects_symlinked_root_on_both_paths(tmp_path: Path) -> None:
    kb, sha, data = _manifest_kb(tmp_path, "real")
    outside = tmp_path / "outside"
    (kb.parent / "kb2").mkdir()
    (kb.parent / "kb2" / "visual_assets").symlink_to(kb / "visual_assets")
    store = va.VisualAssetStore(kb.parent / "kb2")
    assert store.read(sha) is None
    assert (
        store.read(sha, row={"mime_type": "image/png", "size": len(data), "image_sha256": sha})
        is None
    )
    assert va.VisualAssetStore(kb).read(sha) is not None
    assert not hasattr(va.VisualAssetStore, "prewarm_index")
    del outside


def test_statuses_distinguish_absent_corrupt_and_not_found(tmp_path: Path) -> None:
    from deeptutor.services.rag.visual_asset_index import VisualAssetStatus

    absent_kb, absent_id, absent_data = _kb(tmp_path)
    absent = va.VisualAssetStore(absent_kb)
    assert (
        absent.resolve(
            absent_id,
            row={"mime_type": "image/png", "size": len(absent_data), "image_sha256": absent_id},
        ).status
        is VisualAssetStatus.OK
    )
    assert absent.resolve(absent_id).status is VisualAssetStatus.ABSENT
    assert absent.resolve("../manifest.json").status is VisualAssetStatus.NOT_FOUND

    kb, sha, _data = _manifest_kb(tmp_path, "kb2")
    store = va.VisualAssetStore(kb)
    assert store.resolve(sha).status is VisualAssetStatus.OK
    assert store.resolve("0" * 64).status is VisualAssetStatus.NOT_FOUND
    store.manifest_path.write_text("{not json", encoding="utf-8")
    assert store.resolve(sha).status is VisualAssetStatus.CORRUPT
    assert store.read(sha) is None


def test_records_is_a_lazy_mapping(tmp_path: Path) -> None:
    from collections.abc import Mapping

    kb, sha, data = _manifest_kb(tmp_path)
    store = va.VisualAssetStore(kb)
    records = store.records()
    assert isinstance(records, Mapping) and not isinstance(records, dict)
    assert len(records) == 1
    assert records[sha]["image_sha256"] == sha
    assert dict(records) == {sha: records[sha]}
    assert list(records) == [sha]
    assert list(records.values())[0]["size"] == len(data)
    assert records.get("missing") is None


def test_retrieve_visual_never_parses_the_whole_manifest(tmp_path: Path, monkeypatch) -> None:
    from deeptutor.services.rag.source_visuals import retrieve_visual

    kb, sha, data = _manifest_kb(tmp_path)

    def forbidden(self):
        raise AssertionError("retrieve_visual parsed the whole manifest")

    monkeypatch.setattr(va.VisualAssetStore, "_read_manifest", forbidden)
    evidence = retrieve_visual(kb, "kb", asset_id=sha)
    assert not evidence.error
    assert evidence.images[0][0]["asset_id"] == sha
    assert evidence.images[0][1] == data
