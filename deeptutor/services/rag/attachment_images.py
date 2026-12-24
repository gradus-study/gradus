"""Prepare a student's photo or one attachment page for the tutor's picture channel."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import TypeVar

from PIL import Image, JpegImagePlugin

MAX_JPEG_BYTES = 1_500_000
#: Large photos are shrunk. These two limits stop small files built to expand into gigabytes, and
#: are checked before any pixel is decoded. The web page shrinks big pictures before upload, so
#: formats that must be decoded at full size (WebP, PNG, progressive JPEG) rarely reach them.
#: Twice the largest phone photo: decoding 200 megapixels takes 1 to 4 seconds.
MAX_SOURCE_PIXELS = 400_000_000
#: The web service may use 2.5 GB in production and one picture is decoded at a time per process.
MAX_DECODE_BYTES = 640_000_000
# Other formats, opened by name; JPEG has its own path below.
_FORMATS = ("PNG", "WEBP", "GIF", "BMP", "TIFF")
_QUALITIES = (90, 80, 70)
_ORIENTATION = 0x0112
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
# Pillow turns counterclockwise; the contract counts clockwise.
CLOCKWISE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}
_Result = TypeVar("_Result")
# Several photos arrive together: one thread of their own decodes them in turn, so their memory
# never adds up and waiting photos never occupy the threads every other request shares.
_picture_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="attachment-picture")


class UnreadableImage(ValueError):
    """The picture has an unsupported format, is damaged, or is too large to decode."""


async def on_picture_thread(work: Callable[..., _Result], *args) -> _Result:
    """Run picture work in turn; a cancelled caller's work is dropped if it has not started."""
    return await asyncio.get_running_loop().run_in_executor(_picture_thread, work, *args)


def check_photo(source: Path) -> None:
    """Read only the header; raise ``UnreadableImage`` when the photo cannot be offered."""
    _open(source, 1600).close()


def photo_jpeg(source: Path | bytes, max_side: int, rotate: int = 0) -> dict:
    """First frame, upright, at most ``max_side`` pixels and ``MAX_JPEG_BYTES``, without metadata.

    ``rotate`` turns the result clockwise by 90, 180 or 270 degrees after the camera's own mark.
    """
    with _open(source, max_side) as opened:
        try:
            opened.load()
            upright = _UPRIGHT.get(opened.getexif().get(_ORIENTATION, 1))
            image = _plain(opened)
        except (OSError, SyntaxError, ValueError, EOFError) as exc:
            raise UnreadableImage from exc
        # Shrink first, so rotating and flattening never copy a full-size photo.
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        for turn in (upright, CLOCKWISE.get(rotate)):
            if turn is not None:
                image = image.transpose(turn)
        image = _on_paper(image)
    data = _encode(image)
    while len(data) > MAX_JPEG_BYTES:
        image = image.resize((max(1, image.width * 4 // 5), max(1, image.height * 4 // 5)))
        data = _encode(image)
    return {
        "media_type": "image/jpeg",
        "data_base64": base64.b64encode(data).decode(),
        "width": image.width,
        "height": image.height,
    }


def _open(source: Path | bytes, max_side: int) -> Image.Image:
    """Open the header, choose a reduced JPEG scale, and refuse what is unsafe to decode."""
    data = BytesIO(source) if isinstance(source, bytes) else source.open("rb")
    try:
        jpeg = data.read(3) == b"\xff\xd8\xff"
        data.seek(0)
        # Image.open refuses any picture over 179 megapixels. A phone's JPEG may be larger and is
        # cheap to decode at a reduced scale, so it is opened directly. This also reads the first
        # frame of the multi-picture files many phones write.
        opened = JpegImagePlugin.JpegImageFile(data) if jpeg else Image.open(data, formats=_FORMATS)
        pixels = opened.width * opened.height
        if jpeg:
            cost = _jpeg_decode_bytes(opened, data, max_side)
        else:
            cost = pixels * _bytes_per_pixel(opened)
    except (OSError, SyntaxError, ValueError, IndexError, Image.DecompressionBombError) as exc:
        data.close()
        raise UnreadableImage from exc
    if pixels > MAX_SOURCE_PIXELS or cost > MAX_DECODE_BYTES:
        opened.close()
        data.close()
        raise UnreadableImage
    # The image reads ``data`` until it is loaded and closes it together with itself.
    opened._exclusive_fp = True
    return opened


def _bytes_per_pixel(opened: Image.Image) -> int:
    """Peak memory measured on 50-200 megapixel pictures, rounded up."""
    if opened.format == "WEBP":
        return 17
    return 6 if opened.mode in {"RGB", "L", "CMYK"} else 10


def _jpeg_decode_bytes(opened: JpegImagePlugin.JpegImageFile, data, max_side: int) -> float:
    """Select 1/2, 1/4 or 1/8 decoding where the target allows it, and estimate its memory."""
    width, height = opened.size
    # The reader stopped at the first scan: two length bytes, then its number of colors.
    colors = data.read(3)[2]
    whole = opened.info.get("progressive") or colors < opened.layers
    share = min(1.0, max_side / max(width, height))
    opened.draft("RGB", (max(1, int(width * share)), max(1, int(height * share))))
    cost = opened.width * opened.height * 6
    if whole:
        # Such files keep the coefficients of the full picture in memory at any scale.
        areas = [layer[1] * layer[2] for layer in opened.layer]
        cost += width * height * 2.2 * sum(areas) / max(areas)
    return cost


def _plain(opened: Image.Image) -> Image.Image:
    """A mode that can be resized smoothly; transparency is kept until it is put on paper."""
    if opened.mode in {"RGB", "RGBA", "L", "CMYK"}:
        return opened
    if opened.mode.startswith("I;16"):
        # Converting 16-bit gray directly clips almost everything to white.
        return opened.point(lambda value: value / 256, "L")
    if opened.mode in {"I", "F"}:
        raise UnreadableImage
    return opened.convert("RGBA" if opened.has_transparency_data else "RGB")


def _on_paper(image: Image.Image) -> Image.Image:
    if image.has_transparency_data:
        rgba = image.convert("RGBA")
        paper = Image.new("RGB", rgba.size, "white")
        paper.paste(rgba, mask=rgba.getchannel("A"))
        return paper
    return image.convert("RGB")


def _encode(image: Image.Image) -> bytes:
    """Best quality that fits; the lowest one when none does, for the caller to shrink."""
    # A fresh image carries no EXIF, so the student's camera and location data are never sent.
    clean = Image.new("RGB", image.size)
    clean.paste(image)
    for quality in _QUALITIES:
        output = BytesIO()
        clean.save(output, format="JPEG", quality=quality, optimize=True)
        if output.tell() <= MAX_JPEG_BYTES:
            break
    return output.getvalue()
