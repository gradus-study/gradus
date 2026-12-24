# MIT-licensed project file (not derived from DeepTutor sources).
"""Reader figure crops are stored as WebP and served with that media type.

All fixtures are synthetic PIL images; no book data or paid model is used.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageFilter
import pytest

from deeptutor.services.parsing.types import ParsedDocument
from deeptutor.services.rag import visual_assets
from deeptutor.services.rag.source_visuals import page_image
from deeptutor.services.rag.visual_assets import VisualAssetStore, collect_visual_assets
from deeptutor.services.rag.webp_images import WEBP_RULE, WebpEncoder
from tests._support.pdf_fixtures import PDFBuilder


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _clean_figure() -> Image.Image:
    image = Image.new("RGB", (320, 200), "white")
    draw = ImageDraw.Draw(image)
    for x in range(10, 310):
        image.putpixel((x, 100), (0, 0, 0))
    draw.rectangle((30, 30, 130, 80), outline=(10, 80, 160))
    return image


def _photo() -> Image.Image:
    rng = random.Random(7)
    image = Image.new("RGB", (320, 200))
    image.putdata(
        [
            (
                min(255, x // 2 + rng.randrange(40)),
                min(255, y + rng.randrange(40)),
                rng.randrange(256),
            )
            for y in range(200)
            for x in range(320)
        ]
    )
    return image.filter(ImageFilter.GaussianBlur(1))


def _chunk(data: bytes) -> bytes:
    return data[12:16]


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "book.pdf"
    with PDFBuilder() as pdf:
        page = pdf.add_page(width=595, height=842)
        page.text((72, 100), "Synthetic page")
        pdf.write(source)
    assets = tmp_path / "assets"
    assets.mkdir()
    return kb, source, assets


def test_rule_selection_in_stored_crops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    kb, source, assets = _fixture(tmp_path)
    pictures = {
        "formula": _photo(),
        "figure": _clean_figure(),
        "photo": _photo(),
    }
    blocks = []
    for name, kind in (("formula", "equation"), ("figure", "image"), ("photo", "image")):
        path = assets / f"{name}.png"
        path.write_bytes(_png(pictures[name]))
        blocks.append(
            {
                "type": kind,
                "img_path": str(path),
                "page_idx": 0,
                "caption": name,
            }
        )
    parsed = ParsedDocument(
        markdown="",
        blocks=blocks,
        asset_dir=assets,
        parser_signature="synthetic-webp",
        engine="synthetic",
    )
    # The equation crop is intentionally outside the visual-block filter.
    monkeypatch.setattr(visual_assets, "_visual_assets_referenced_blocks_only", lambda: False)
    candidates = collect_visual_assets(parsed, source, kb)
    assert {candidate.record["mime_type"] for candidate in candidates} == {"image/webp"}

    store = VisualAssetStore(kb)
    store.publish(candidates)
    by_caption = {candidate.record["caption"]: candidate for candidate in candidates}

    formula = by_caption["formula"]
    data = store.read(formula.record["asset_id"])[1]
    assert formula.record["webp_lossless"] is True
    assert _chunk(data) == b"VP8L"

    figure = by_caption["figure"]
    data = store.read(figure.record["asset_id"])[1]
    assert figure.record["webp_lossless"] is True
    assert _chunk(data) == b"VP8L"

    photo = by_caption["photo"]
    data = store.read(photo.record["asset_id"])[1]
    assert photo.record["webp_lossless"] is False
    assert _chunk(data) == b"VP8 "


def test_formula_rule_ignores_colour_count():
    data, lossless = WebpEncoder.encode(_photo(), "formula")
    assert lossless is True and _chunk(data) == b"VP8L"
    data, lossless = WebpEncoder.encode(_photo(), "image")
    assert lossless is False and _chunk(data) == b"VP8 "


def test_oversize_crop_is_scaled_below_the_webp_limit(tmp_path: Path):
    kb, source, assets = _fixture(tmp_path)
    wide = assets / "wide.png"
    wide.write_bytes(_png(Image.new("RGB", (20000, 8), (5, 20, 40))))
    parsed = ParsedDocument(
        markdown="",
        blocks=[{"type": "image", "img_path": str(wide), "page_idx": 0}],
        asset_dir=assets,
        parser_signature="synthetic-wide",
        engine="synthetic",
    )
    candidates = collect_visual_assets(parsed, source, kb)
    assert len(candidates) == 1
    VisualAssetStore(kb).publish(candidates)
    data = VisualAssetStore(kb).read(candidates[0].record["asset_id"])[1]
    with Image.open(io.BytesIO(data)) as stored:
        assert max(stored.size) <= 16383
        assert stored.width > stored.height


def test_manifest_records_encoder_versions_and_per_image_rule(tmp_path: Path):
    kb, source, assets = _fixture(tmp_path)
    figure = assets / "figure.png"
    figure.write_bytes(_png(_clean_figure()))
    parsed = ParsedDocument(
        markdown="",
        blocks=[{"type": "image", "img_path": str(figure), "page_idx": 0}],
        asset_dir=assets,
        parser_signature="synthetic-manifest",
        engine="synthetic",
    )
    VisualAssetStore(kb).publish(collect_visual_assets(parsed, source, kb))
    manifest = json.loads((kb / "visual_assets" / "manifest.json").read_text("utf-8"))
    (record,) = manifest["assets"].values()
    encoder = record["webp_encoder"]
    assert encoder["pillow"]
    assert encoder["libwebp"]
    assert encoder["rule"] == WEBP_RULE
    assert record["webp_rule"] == "lossless"
    assert record["webp_lossless"] is True
    # The ingest-byte digest is what question identity compares across reindex.
    assert record["input_sha256"] == hashlib.sha256(figure.read_bytes()).hexdigest()


def _knowledge_router(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import importlib

    import deeptutor.services.config as config_module

    monkeypatch.setattr(config_module, "load_config_with_main", lambda *_args: {})
    module = importlib.import_module("deeptutor.api.routers.knowledge")
    kb = tmp_path / "kb"
    monkeypatch.setattr(module, "_resolve_kb_raw_dir", lambda _name: kb / "raw")

    async def inline(func, *args, **kwargs):
        # The sandbox's thread pool is unavailable; the off-loop behaviour is
        # covered by tests/api/test_visual_asset_route_status.py.
        return func(*args, **kwargs)

    monkeypatch.setattr(module.asyncio, "to_thread", inline)
    return module, kb


def test_visual_asset_route_serves_webp_media_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    kb, source, assets = _fixture(tmp_path)
    figure = assets / "figure.png"
    figure.write_bytes(_png(_clean_figure()))
    parsed = ParsedDocument(
        markdown="",
        blocks=[{"type": "image", "img_path": str(figure), "page_idx": 0}],
        asset_dir=assets,
        parser_signature="synthetic-route",
        engine="synthetic",
    )
    candidate = collect_visual_assets(parsed, source, kb)[0]
    VisualAssetStore(kb).publish([candidate])
    module, _ = _knowledge_router(tmp_path, monkeypatch)
    response = asyncio.run(module.serve_kb_visual_asset("kb", candidate.record["asset_id"]))
    assert response.media_type == "image/webp"
    assert response.body == candidate.data
    assert response.headers["x-content-type-options"] == "nosniff"


def test_existing_png_asset_is_still_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    module, kb = _knowledge_router(tmp_path, monkeypatch)
    kb.joinpath("raw").mkdir(parents=True)
    (kb / "raw" / "book.pdf").write_bytes(b"%PDF-1.4 synthetic")
    data = _png(Image.new("RGB", (12, 12), (9, 8, 7)))
    digest = hashlib.sha256(data).hexdigest()
    root = kb / "visual_assets"
    root.mkdir()
    (root / f"{digest}.png").write_bytes(data)
    record = {
        "asset_id": digest,
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": digest,
        "source_path": "book.pdf",
        "managed_source": False,
        "caption": "",
    }
    (root / "manifest.json").write_text(
        json.dumps({"version": 1, "assets": {digest: record}}), encoding="utf-8"
    )
    response = asyncio.run(module.serve_kb_visual_asset("kb", digest))
    assert response.media_type == "image/png"
    assert response.body == data


def test_source_page_is_rendered_and_served_as_webp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    kb, _source, _assets = _fixture(tmp_path)
    module, _ = _knowledge_router(tmp_path, monkeypatch)
    response = asyncio.run(module.kb_source_page("kb", source_path="book.pdf", page=1))
    assert response.media_type == "image/webp"
    assert _chunk(response.body) in {b"VP8L", b"VP8 "}

    record, data = page_image(kb, "book.pdf", 1)
    assert record["mime_type"] == "image/webp"
    assert record["webp_encoder"]["rule"] == WEBP_RULE
    assert _chunk(data) in {b"VP8L", b"VP8 "}


def test_asset_id_uses_source_bytes_not_encoder_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    kb, source, assets = _fixture(tmp_path)
    figure = assets / "figure.png"
    figure.write_bytes(_png(_clean_figure()))
    parsed = ParsedDocument(
        markdown="",
        blocks=[{"type": "image", "img_path": str(figure), "page_idx": 0}],
        asset_dir=assets,
        parser_signature="synthetic-stable-id",
        engine="synthetic",
    )
    clean = _clean_figure()
    first, second = io.BytesIO(), io.BytesIO()
    clean.save(first, "WEBP", lossless=True, method=4)
    clean.save(second, "WEBP", quality=40, method=0)
    first_bytes, second_bytes = first.getvalue(), second.getvalue()
    assert first_bytes != second_bytes

    monkeypatch.setattr(
        WebpEncoder,
        "encode",
        staticmethod(lambda image, kind="image": (first_bytes, True)),
    )
    first_candidate = collect_visual_assets(parsed, source, kb)[0]
    monkeypatch.setattr(
        WebpEncoder,
        "encode",
        staticmethod(lambda image, kind="image": (second_bytes, False)),
    )
    second_candidate = collect_visual_assets(parsed, source, kb)[0]

    assert first_candidate.record["asset_id"] == second_candidate.record["asset_id"]
    assert first_candidate.input_sha256 == second_candidate.input_sha256
    assert (
        first_candidate.record["image_sha256"]
        == hashlib.sha256(first_bytes).hexdigest()
    )
    assert (
        second_candidate.record["image_sha256"]
        == hashlib.sha256(second_bytes).hexdigest()
    )
    assert (
        first_candidate.record["image_sha256"]
        != second_candidate.record["image_sha256"]
    )


def test_png_era_asset_id_is_preserved_after_reindex(tmp_path: Path):
    kb, source, assets = _fixture(tmp_path)
    figure = assets / "figure.png"
    figure.write_bytes(_png(_clean_figure()))
    parsed = ParsedDocument(
        markdown="",
        blocks=[{"type": "image", "img_path": str(figure), "page_idx": 0}],
        asset_dir=assets,
        parser_signature="synthetic-legacy-id",
        engine="synthetic",
    )
    candidate = collect_visual_assets(parsed, source, kb)[0]
    png_digest = hashlib.sha256(figure.read_bytes()).hexdigest()
    legacy_id = hashlib.sha256(
        "\0".join(
            (
                visual_assets.source_key_for(kb, source),
                visual_assets._sha256_file(source),
                parsed.parser_signature,
                candidate.record["source_locator"],
                png_digest,
            )
        ).encode()
    ).hexdigest()

    assert candidate.record["asset_id"] == legacy_id
    assert candidate.record["image_sha256"] != png_digest


def test_tm_blocks_over_limit_falls_back_to_source_bytes(
    monkeypatch: pytest.MonkeyPatch,
):
    from deeptutor.services.rag.tm_blocks.visuals import TmVisualAssetCandidateFactory

    png = _png(_clean_figure())
    oversized = b"x" * (visual_assets.MAX_IMAGE_BYTES + 1)
    monkeypatch.setattr(
        WebpEncoder,
        "encode",
        staticmethod(lambda image, kind="image": (oversized, True)),
    )

    stored, mime, lossless = TmVisualAssetCandidateFactory._as_webp(
        png, "image/png", "image"
    )

    assert (stored, mime, lossless) == (png, "image/png", None)


def test_encode_limited_downscales_to_fit_budget():
    image = _photo()
    full, _ = WebpEncoder.encode(image, "image")
    encoded = WebpEncoder.encode_limited(image, "image", max_bytes=len(full) - 1)

    assert encoded is not None
    data, _ = encoded
    assert len(data) <= len(full) - 1
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.width < image.width and stored.height < image.height


def test_encode_limited_returns_none_when_budget_is_impossible():
    assert WebpEncoder.encode_limited(_photo(), "image", max_bytes=1) is None


def test_normalize_falls_back_when_encoding_fails(monkeypatch: pytest.MonkeyPatch):
    png = _png(_clean_figure())

    def fail(image, kind="image"):
        raise ValueError("encoder unavailable")

    monkeypatch.setattr(WebpEncoder, "encode", staticmethod(fail))
    assert visual_assets.StoredImage.normalize(png, "image/png", "image") == (
        png,
        "image/png",
        None,
    )


def test_normalize_falls_back_to_png_without_libwebp(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    buffer = io.BytesIO()
    _photo().save(buffer, "JPEG", quality=80)
    jpeg = buffer.getvalue()
    monkeypatch.setattr(visual_assets.StoredImage, "_webp_unavailable_logged", False)

    def missing(image, kind="image"):
        # A Pillow build without libwebp raises KeyError, not OSError.
        raise KeyError("WEBP")

    monkeypatch.setattr(WebpEncoder, "encode", staticmethod(missing))
    with caplog.at_level(
        logging.WARNING, logger="deeptutor.services.rag.visual_assets"
    ):
        first = visual_assets.StoredImage.normalize(jpeg, "image/jpeg", "image")
        second = visual_assets.StoredImage.normalize(jpeg, "image/jpeg", "image")

    data, mime, lossless = first
    assert (mime, lossless) == ("image/png", None)
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.format == "PNG"
    assert second == first
    logged = [r for r in caplog.records if "cannot encode WebP" in r.getMessage()]
    assert len(logged) == 1


def _legacy_png_manifest(kb: Path, data: bytes) -> dict:
    """A manifest version from the PNG era: the file and record both say PNG."""
    root = kb / "visual_assets"
    root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    (root / f"{digest}.png").write_bytes(data)
    record = {
        "asset_id": digest,
        "mime_type": "image/png",
        "size": len(data),
        "image_sha256": digest,
        "input_sha256": digest,
        "source_path": "book.pdf",
        "managed_source": True,
    }
    (root / "manifest.json").write_text(
        json.dumps({"version": 1, "assets": {digest: record}}), encoding="utf-8"
    )
    return record


def test_republishing_an_id_in_a_new_format_removes_the_old_file(tmp_path: Path):
    from deeptutor.services.rag.visual_assets import VisualAssetCandidate

    kb, _source, assets = _fixture(tmp_path)
    figure = assets / "figure.png"
    png = _png(_clean_figure())
    figure.write_bytes(png)
    old = _legacy_png_manifest(kb, png)
    root = kb / "visual_assets"
    assert (root / f"{old['asset_id']}.png").exists()

    webp, lossless = WebpEncoder.encode(_clean_figure(), "image")
    record = {
        **old,
        "mime_type": "image/webp",
        "size": len(webp),
        "image_sha256": hashlib.sha256(webp).hexdigest(),
        "webp_lossless": lossless,
    }
    VisualAssetStore(kb).publish(
        [VisualAssetCandidate(path=figure, record=record, data=webp, input_sha256=old["input_sha256"])]
    )

    assert not (root / f"{old['asset_id']}.png").exists()
    assert (root / f"{old['asset_id']}.webp").read_bytes() == webp
    manifest = json.loads((root / "manifest.json").read_text("utf-8"))
    assert manifest["assets"][old["asset_id"]]["mime_type"] == "image/webp"


def test_remove_source_deletes_files_under_a_stale_extension(tmp_path: Path):
    kb, _source, _assets = _fixture(tmp_path)
    root = kb / "visual_assets"
    root.mkdir(parents=True)
    webp, _ = WebpEncoder.encode(_clean_figure(), "image")
    digest = hashlib.sha256(webp).hexdigest()
    # The record still says PNG while the bytes on disk are WebP; removal must
    # not depend on the recorded extension.
    (root / f"{digest}.webp").write_bytes(webp)
    record = {
        "asset_id": digest,
        "mime_type": "image/png",
        "size": len(webp),
        "image_sha256": digest,
        "source_path": "book.pdf",
        "managed_source": True,
    }
    (root / "manifest.json").write_text(
        json.dumps({"version": 1, "assets": {digest: record}}), encoding="utf-8"
    )

    VisualAssetStore(kb).remove_source("book.pdf")

    assert not list(root.glob(f"{digest}.*"))
    assert json.loads((root / "manifest.json").read_text("utf-8"))["assets"] == {}


def _noise_pdf(tmp_path: Path) -> tuple[Path, Path]:
    """A page whose legacy PNG render exceeds the 5 MiB model byte budget."""
    kb = tmp_path / "noise-kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "noise.pdf"
    rng = random.Random(11)
    noise = Image.frombytes("RGB", (1224, 1584), rng.randbytes(1224 * 1584 * 3))
    buffer = io.BytesIO()
    noise.save(buffer, "PNG")
    with PDFBuilder() as pdf:
        page = pdf.add_page(width=612, height=792)
        page.image((0, 0, 612, 792), stream=buffer.getvalue())
        pdf.write(source)
    return kb, source


def test_normalize_applies_the_exif_orientation():
    picture = Image.new("RGB", (40, 20), "white")
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 CW on display.
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", exif=exif)

    data, mime, _ = visual_assets.StoredImage.normalize(
        buffer.getvalue(), "image/jpeg", "image"
    )

    assert mime == "image/webp"
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.size == (20, 40)


def test_normalize_stores_only_the_first_animated_frame():
    frames = [Image.new("RGB", (12, 10), color) for color in ("red", "blue")]
    buffer = io.BytesIO()
    frames[0].save(
        buffer, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0
    )

    data, mime, _ = visual_assets.StoredImage.normalize(
        buffer.getvalue(), "image/gif", "image"
    )

    assert mime == "image/webp"
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.n_frames == 1
        assert stored.size == (12, 10)
