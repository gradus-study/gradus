"""Streaming the manifest record by record matches a full parse.

The stream replaces ``json.loads(manifest.read_text())`` for reads, so its
record boundaries, byte spans and escaping must agree with the standard
library on every shape a real manifest contains.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag import visual_asset_index as index_module
from deeptutor.services.rag.visual_asset_index import (
    AssetSpan,
    ManifestCorrupt,
    ManifestRecordStream,
    VisualAssetManifest,
    VisualAssetMemoryIndex,
)


def _write(
    tmp_path: Path,
    assets: dict[str, Any],
    *,
    version_after: bool = False,
    ensure_ascii: bool = False,
) -> Path:
    root = tmp_path / "kb" / "visual_assets"
    root.mkdir(parents=True)
    if version_after:
        body = (
            f'{{"assets": '
            f'{json.dumps(assets, ensure_ascii=ensure_ascii, sort_keys=True)}, "version": 1}}'
        )
    else:
        body = json.dumps(
            {"version": 1, "assets": assets}, ensure_ascii=ensure_ascii, sort_keys=True
        )
    (root / "manifest.json").write_text(body, encoding="utf-8")
    return tmp_path / "kb"


def _write_body(tmp_path: Path, body: str) -> Path:
    root = tmp_path / "kb" / "visual_assets"
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(body, encoding="utf-8")
    return root / "manifest.json"


def _rich_assets() -> dict[str, dict[str, Any]]:
    return {
        "a" * 64: {
            "asset_id": "a" * 64,
            "mime_type": "image/png",
            "size": 12,
            "image_sha256": "a" * 64,
            "caption": 'quoted "caption" with a brace } and a comma ,',
            # ``json.dumps`` writes the control characters in here as
            # ``\u00XX`` escapes even with ``ensure_ascii=False``.
            "context": "第一段\n第二段\t制表\v竖tab\x00nul\x1funit",
            "figure_labels": ["1-1", "表2"],
            "bbox": [1.5, -2.25, 3e2, 4.0],
            "nested": {"a": [1, {"b": None, "c": True, "d": False}], "e": -1.5e-3},
            "emoji": "全国优秀教材 一等奖 🏆📐",
        },
        "b" * 64: {
            "asset_id": "b" * 64,
            "mime_type": "image/jpeg",
            "size": 3,
            "image_sha256": "b" * 64,
            "caption": "big " + "x" * 5000,
            "table_html": "<table><tr><td>1</td></tr></table>",
        },
        "c" * 64: {
            "asset_id": "c" * 64,
            "mime_type": "image/png",
            "size": 1,
            "image_sha256": "c" * 64,
            "caption": "tail",
        },
    }


@pytest.mark.parametrize("chunk_chars", [7, 64, 4096, None])
@pytest.mark.parametrize("ensure_ascii", [False, True])
def test_stream_matches_full_parse_for_every_record(
    tmp_path: Path, chunk_chars: int | None, ensure_ascii: bool
) -> None:
    assets = _rich_assets()
    kb = _write(tmp_path, assets, ensure_ascii=ensure_ascii)
    manifest = VisualAssetManifest(kb, kb / "visual_assets")
    streamed = list(ManifestRecordStream(manifest.path, chunk_chars=chunk_chars))

    assert [item.asset_id for item in streamed] == list(assets)
    assert [item.record for item in streamed] == list(assets.values())
    stamp = manifest.stamp()
    for item in streamed:
        span = AssetSpan(
            mime=str(item.record.get("mime_type")),
            size=item.record.get("size"),
            sha256=str(item.record.get("image_sha256")),
            start=item.byte_start,
            end=item.byte_end,
        )
        reloaded = manifest.read_span(span, item.asset_id, stamp)
        assert reloaded == item.record


@pytest.mark.parametrize(
    "chunk_chars",
    [*range(5, 41), ManifestRecordStream.CHUNK_CHARS, None],
)
@pytest.mark.parametrize("ensure_ascii", [False, True])
def test_stream_survives_escapes_and_numbers_split_by_the_window(
    tmp_path: Path, chunk_chars: int | None, ensure_ascii: bool
) -> None:
    r"""Every window edge from 5 characters up must agree with a full parse.

    ``ensure_ascii=True`` is the case that used to fail: the window cut a
    ``\uXXXX`` escape and ``raw_decode`` reported ``Invalid \uXXXX escape``,
    which the scanner misread as a structurally corrupt manifest.
    """
    assets = {
        "a" * 64: {
            "asset_id": "a" * 64,
            "mime_type": "image/png",
            "size": 1234567890123,
            "caption": "控制\u000b字符\u0000与中文🏆",
            "context": "\u001f末位控制符",
        },
        "b" * 64: {
            "asset_id": "b" * 64,
            "mime_type": "image/jpeg",
            "size": 12,
            "caption": "tail",
        },
    }
    body = json.dumps(
        {
            "version": 123456789012345,
            "assets": assets,
            "revision": 98765432109876,
        },
        ensure_ascii=ensure_ascii,
        sort_keys=True,
    )
    path = _write_body(tmp_path, body)
    streamed = list(ManifestRecordStream(path, chunk_chars=chunk_chars))
    assert [item.asset_id for item in streamed] == list(assets)
    assert [item.record for item in streamed] == list(assets.values())
    assert streamed[0].record["size"] == 1234567890123


@pytest.mark.parametrize("chunk_chars", [5, 6, 7, 13, 40, None])
def test_multi_digit_top_level_values_are_never_truncated(
    tmp_path: Path, chunk_chars: int | None
) -> None:
    asset_id = "a" * 64
    body = (
        '{"version": 123456789012345, "assets": {'
        f'"{asset_id}": {{"asset_id": "{asset_id}", "size": 1234567890123}}}}, '
        '"revision": 98765432109876}'
    )
    path = _write_body(tmp_path, body)
    streamed = list(ManifestRecordStream(path, chunk_chars=chunk_chars))
    assert [item.asset_id for item in streamed] == [asset_id]
    assert streamed[0].record == {"asset_id": asset_id, "size": 1234567890123}


def test_stream_ignores_top_level_keys_after_assets(tmp_path: Path) -> None:
    assets = _rich_assets()
    kb = _write(tmp_path, assets, version_after=True)
    manifest = VisualAssetManifest(kb, kb / "visual_assets")
    assert [item.asset_id for item in manifest.iter_records()] == list(assets)


def test_index_omits_records_whose_key_and_asset_id_disagree(tmp_path: Path) -> None:
    assets = _rich_assets()
    assets["d" * 64] = {**assets["c" * 64], "asset_id": "f" * 64}
    kb = _write(tmp_path, assets)
    manifest = VisualAssetManifest(kb, kb / "visual_assets")
    index = VisualAssetMemoryIndex.build(manifest)
    assert len(index) == len(assets)
    assert index.lookup("d" * 64) is None
    assert index.lookup("f" * 64) is None
    assert index.lookup("a" * 64) is not None


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        '{"version": 1}',
        '{"assets": {"' + "a" * 64 + '": 1}}',
        '{"assets": {}} trailing',
    ],
)
def test_structural_problems_raise_manifest_corrupt(tmp_path: Path, body: str) -> None:
    path = _write_body(tmp_path, body)
    with pytest.raises(ManifestCorrupt):
        list(ManifestRecordStream(path))


@pytest.mark.parametrize(
    "body",
    [
        "",
        '{"assets": {}',
        '{"assets": {"' + "a" * 64 + '": {"asset_id": "' + "a" * 64 + '"}}',
    ],
)
def test_truncated_streams_are_unavailable_not_corrupt(tmp_path: Path, body: str) -> None:
    """A short file is retriable ("unavailable"), not a verdict on the content."""
    path = _write_body(tmp_path, body)
    with pytest.raises(OSError) as caught:
        list(ManifestRecordStream(path))
    assert not isinstance(caught.value, ManifestCorrupt)


def test_short_read_is_unavailable_not_corrupt(tmp_path: Path, monkeypatch) -> None:
    """A read that stops before the file's size is transient, not corrupt."""
    assets = {"a" * 64: {"asset_id": "a" * 64, "caption": "x" * 200}}
    path = _write(tmp_path, assets) / "visual_assets" / "manifest.json"
    real_fstat = os.fstat

    def lying_fstat(fd: int) -> os.stat_result:
        info = real_fstat(fd)
        return os.stat_result(
            (
                info.st_mode,
                info.st_ino,
                info.st_dev,
                info.st_nlink,
                info.st_uid,
                info.st_gid,
                info.st_size + 32,
                info.st_atime,
                info.st_mtime,
                info.st_ctime,
            )
        )

    monkeypatch.setattr(index_module.os, "fstat", lying_fstat)
    with pytest.raises(OSError) as caught:
        list(ManifestRecordStream(path))
    assert not isinstance(caught.value, ManifestCorrupt)


def test_missing_manifest_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        list(ManifestRecordStream(tmp_path / "visual_assets" / "manifest.json"))


def test_a_record_larger_than_the_chunk_is_read_in_one_piece(tmp_path: Path) -> None:
    assets = {"a" * 64: {"asset_id": "a" * 64, "caption": "y" * 50_000}}
    kb = _write(tmp_path, assets)
    records = list(ManifestRecordStream(kb / "visual_assets" / "manifest.json", chunk_chars=128))
    assert records[0].record == assets["a" * 64]


def test_an_oversized_record_is_skipped_without_losing_its_neighbours(tmp_path: Path) -> None:
    """One record past ``max_record_chars`` must not fail the whole manifest."""
    first, big, last = "a" * 64, "b" * 64, "c" * 64
    assets = {
        first: {"asset_id": first, "caption": "small"},
        big: {"asset_id": big, "caption": "z" * 4000},
        last: {"asset_id": last, "caption": "tail"},
    }
    kb = _write(tmp_path, assets)
    stream = ManifestRecordStream(
        kb / "visual_assets" / "manifest.json", chunk_chars=32, max_record_chars=512
    )
    streamed = list(stream)
    assert [item.asset_id for item in streamed] == [first, last]
    assert streamed[0].record == assets[first]
    assert streamed[1].record == assets[last]
    assert stream.skipped_records == 1
