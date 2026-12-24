"""Synthetic photos through the bounded, upright JPEG encoder."""
# MIT-licensed project file (not derived from DeepTutor sources).

import asyncio
import base64
from io import BytesIO
import struct
import threading
import zlib

from PIL import Image
import pytest

from deeptutor.services.rag.attachment_images import (
    MAX_JPEG_BYTES,
    UnreadableImage,
    check_photo,
    on_picture_thread,
    photo_jpeg,
)

ORIENTATION = 0x0112
GPS = 0x8825
# How a camera stores an upright scene for each EXIF orientation value.
STORED = {
    1: None,
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_90,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_270,
}


def scene(width=300, height=200):
    """Red top-left quarter, green top-right, blue bottom-left, white bottom-right."""
    image = Image.new("RGB", (width, height), "white")
    half = (width // 2, height // 2)
    image.paste("red", (0, 0, *half))
    image.paste("lime", (half[0], 0, width, half[1]))
    image.paste("blue", (0, half[1], half[0], height))
    return image


def encoded(image, kind="JPEG", **options):
    output = BytesIO()
    image.save(output, format=kind, **options)
    return output.getvalue()


def decoded(result):
    data = base64.b64decode(result["data_base64"])
    assert result["media_type"] == "image/jpeg" and data.startswith(b"\xff\xd8\xff")
    assert len(data) <= MAX_JPEG_BYTES
    image = Image.open(BytesIO(data))
    image.load()
    assert image.size == (result["width"], result["height"])
    return image


def corners(image):
    w, h = image.size
    points = [
        (w // 4, h // 4),
        (3 * w // 4, h // 4),
        (w // 4, 3 * h // 4),
        (3 * w // 4, 3 * h // 4),
    ]
    return [tuple(round(c / 255) for c in image.convert("RGB").getpixel(p)) for p in points]


UPRIGHT = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1)]


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP", "TIFF"])
@pytest.mark.parametrize("orientation", STORED)
@pytest.mark.parametrize("size", [(300, 200), (2400, 1600)])
def test_every_camera_rotation_is_upright(kind, orientation, size):
    stored = scene(*size)
    if STORED[orientation] is not None:
        stored = stored.transpose(STORED[orientation])
    exif = Image.Exif()
    exif[ORIENTATION] = orientation
    image = decoded(photo_jpeg(encoded(stored, kind, exif=exif), 600))
    assert image.width > image.height
    assert corners(image) == UPRIGHT


def test_never_enlarged_and_metadata_is_dropped():
    exif = Image.Exif()
    exif[ORIENTATION] = 1
    exif[0x010F] = "synthetic camera"
    exif.get_ifd(GPS)[1] = "N"
    image = decoded(photo_jpeg(encoded(scene(), exif=exif), 1600))
    assert image.size == (300, 200)
    assert not image.getexif()


def test_multi_picture_phone_jpeg_uses_the_first_frame():
    data = encoded(scene(), "MPO", save_all=True, append_images=[Image.new("RGB", (300, 200))])
    assert corners(decoded(photo_jpeg(data, 1600))) == UPRIGHT


def test_animated_gif_uses_the_first_frame():
    data = encoded(scene(), "GIF", save_all=True, append_images=[Image.new("RGB", (300, 200))])
    assert corners(decoded(photo_jpeg(data, 1600))) == UPRIGHT


def test_transparent_ink_is_on_white_paper():
    image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    image.paste((0, 0, 0, 255), (0, 0, 50, 100))
    result = decoded(photo_jpeg(encoded(image, "PNG"), 1600)).convert("L")
    assert result.getpixel((10, 50)) < 10 and result.getpixel((90, 50)) > 245


def test_sixteen_bit_scan_keeps_its_gray():
    image = Image.new("I;16", (100, 100), 32768)
    assert (
        120 <= decoded(photo_jpeg(encoded(image, "PNG"), 1600)).convert("L").getpixel((5, 5)) <= 136
    )


def test_worst_case_detail_still_fits_the_byte_limit():
    noise = Image.effect_noise((1600, 1600), 200)
    noise = Image.merge("RGB", (noise, noise.rotate(90), noise.rotate(180)))
    decoded(photo_jpeg(encoded(noise, "PNG"), 1600))


def png_header(width, height, color=2):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
        + (chunk(b"PLTE", bytes(6)) if color == 3 else b"")
        + chunk(b"IDAT", zlib.compress(b""))
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize(
    "width,height,color",
    [(60_000, 60_000, 2), (12_000, 12_000, 2), (9_000, 8_000, 6), (9_000, 8_000, 3)],
)
def test_files_built_to_exhaust_memory_are_refused_from_the_header(
    monkeypatch, width, height, color
):
    monkeypatch.setattr(Image.Image, "load", lambda _self: pytest.fail("pixels were decoded"))
    with pytest.raises(UnreadableImage):
        photo_jpeg(png_header(width, height, color), 1600)


def test_full_resolution_phone_photo_is_accepted():
    # 50 megapixels, the largest common full-resolution mode.
    image = decoded(photo_jpeg(encoded(scene(8192, 6144)), 1600))
    assert image.size == (1600, 1200) and corners(image) == UPRIGHT


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an image",
        b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        encoded(scene())[:900],
    ],
    ids=["empty", "text", "heic", "svg", "truncated"],
)
def test_unreadable_pictures(tmp_path, data):
    with pytest.raises(UnreadableImage):
        photo_jpeg(data, 1600)


def test_header_check_does_not_decode(tmp_path, monkeypatch):
    path = tmp_path / "photo.jpg"
    path.write_bytes(encoded(scene()))
    Image.init()  # an unknown file loads every plugin, and one of them decodes its own sample
    monkeypatch.setattr(Image.Image, "load", lambda _self: pytest.fail("pixels were decoded"))
    check_photo(path)
    path.write_bytes(b"not an image")
    with pytest.raises(UnreadableImage):
        check_photo(path)


def test_webp_too_large_for_memory_is_refused_before_decoding(monkeypatch):
    data = encoded(Image.new("L", (7000, 5600)).convert("RGB"), "WEBP", method=0)
    monkeypatch.setattr(Image.Image, "load", lambda _self: pytest.fail("pixels were decoded"))
    with pytest.raises(UnreadableImage):
        photo_jpeg(data, 1600)


def test_waiting_pictures_use_no_shared_thread_and_can_be_cancelled():
    gate, ran = threading.Event(), []

    async def scenario():
        first = asyncio.create_task(on_picture_thread(gate.wait, 20))
        waiting = [asyncio.create_task(on_picture_thread(ran.append, n)) for n in range(60)]
        await asyncio.sleep(0.05)
        async with asyncio.timeout(5):
            await asyncio.to_thread(ran.append, "shared")
        for task in waiting[1:]:
            task.cancel()
        await asyncio.gather(*waiting[1:], return_exceptions=True)
        gate.set()
        await asyncio.gather(first, waiting[0])
        await on_picture_thread(ran.append, "last")

    asyncio.run(scenario())
    assert ran == ["shared", 0, "last"]


@pytest.mark.parametrize(
    "rotate,seen",
    [
        (0, [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1)]),
        (90, [(0, 0, 1), (1, 0, 0), (1, 1, 1), (0, 1, 0)]),
        (180, [(1, 1, 1), (0, 0, 1), (0, 1, 0), (1, 0, 0)]),
        (270, [(0, 1, 0), (1, 1, 1), (1, 0, 0), (0, 0, 1)]),
    ],
)
def test_requested_turn_is_clockwise_after_the_camera_mark(rotate, seen):
    exif = Image.Exif()
    exif[ORIENTATION] = 6
    stored = encoded(scene().transpose(STORED[6]), exif=exif)
    image = decoded(photo_jpeg(stored, 150, rotate))
    assert image.size == ((150, 100) if rotate % 180 == 0 else (100, 150))
    assert corners(image) == seen


@pytest.mark.parametrize("progressive", [False, True])
def test_a_photo_over_52_megapixels_is_shrunk_not_refused(progressive):
    # 80 megapixels; larger phone modes take the same path and are measured outside the suite.
    data = encoded(scene(10_328, 7_760), quality=60, progressive=progressive)
    image = decoded(photo_jpeg(data, 1600))
    assert image.size == (1600, 1202) and corners(image) == UPRIGHT


def test_a_200_megapixel_phone_photo_passes_the_header_check(tmp_path):
    path = tmp_path / "photo.jpg"
    path.write_bytes(jpeg_claiming(16_320, 12_240))
    check_photo(path)


@pytest.mark.parametrize(
    "size,colors,progressive",
    [((65_000, 65_000), 3, False), ((16_320, 12_240), 1, False), ((16_320, 12_240), 3, True)],
    ids=["pixels", "separate-scans", "progressive"],
)
def test_jpegs_that_keep_the_whole_picture_in_memory_have_a_limit(size, colors, progressive):
    data = jpeg_claiming(*size, colors=colors, progressive=progressive)
    with pytest.raises(UnreadableImage):
        photo_jpeg(data, 1600)


def jpeg_claiming(width, height, *, colors=3, progressive=False):
    """A small real JPEG whose header states another size or number of colors in the first scan."""
    data = bytearray(encoded(scene(16, 16), progressive=progressive, subsampling=0))
    frame = data.index(b"\xff\xc2" if progressive else b"\xff\xc0")
    data[frame + 5 : frame + 9] = struct.pack(">HH", height, width)
    data[data.index(b"\xff\xda") + 4] = colors
    return bytes(data)


def test_large_palette_screenshot_is_shrunk():
    image = decoded(photo_jpeg(encoded(scene(7000, 4400).convert("P"), "PNG"), 1600))
    assert image.size == (1600, 1006) and corners(image) == UPRIGHT
