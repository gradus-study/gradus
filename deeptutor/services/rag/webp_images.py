"""Shared WebP encoding rule for reader crops.

The rule is deliberately one implementation: OCR pre-crops, parser-extracted
figure/table assets and live PDF page renders all store the same bytes a
reader would see.  Formula crops stay bit-exact; few-colour tables and
figures compress losslessly; scans and photos use lossy q90.

Pillow and its libwebp are imported lazily so this module stays importable in
installations that never request a crop.
"""

from __future__ import annotations

from typing import Any


class WebpEncoder:
    """Encode reader crops as WebP.

    Formula crops stay bit-exact; few-colour tables and figures compress
    losslessly; scans and photos use lossy q90.  Pillow and its libwebp are
    imported lazily so this module stays importable in installations that
    never request a crop.
    """

    #: Identifier recorded in the asset manifest.  Keep it stable: it names the
    #: exact decision a stored image was produced under.
    RULE = (
        "webp-v2:formula=lossless;"
        "table,image=lossless-if-<=4096-colors-else-lossy-q90;method=4"
    )
    MAX_SIDE = 16383  # libwebp limit per side
    COLOR_LIMIT = 4096
    QUALITY = 90
    _FORMULA_KINDS = frozenset(
        {"formula", "equation", "display_formula", "inline_formula", "math"}
    )

    @classmethod
    def kind(cls, kind: str | None) -> str:
        """Normalize a block/asset kind to ``formula``, ``table`` or ``image``."""
        value = str(kind or "").strip().casefold()
        if value in cls._FORMULA_KINDS:
            return "formula"
        if value == "table":
            return "table"
        return "image"

    @staticmethod
    def _ready(image: Any) -> Any:
        """Return a mode libwebp can encode without losing transparency."""
        mode = getattr(image, "mode", "")
        if mode in {"RGB", "RGBA"}:
            return image
        has_alpha = mode in {"PA", "LA"} or (
            mode == "P" and "transparency" in getattr(image, "info", {})
        )
        return image.convert("RGBA" if has_alpha else "RGB")

    @classmethod
    def fit(cls, image: Any, max_side: int | None = None) -> Any:
        """Scale an image down to libwebp's per-side limit, preserving aspect ratio."""
        limit = cls.MAX_SIDE if max_side is None else max_side
        width, height = image.size
        longest = max(width, height)
        if longest <= limit:
            return image
        scale = limit / float(longest)
        return image.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            cls._resample(),
        )

    @classmethod
    def encode(cls, image: Any, kind: str = "image") -> tuple[bytes, bool]:
        """WebP bytes for a rendered crop and whether they are lossless.

        Formula crops are always lossless (bit-exact text).  Table and figure
        crops are lossless when the render has at most 4096 distinct colours and
        lossy q90 otherwise (scans, photos).  ``method=4`` trades CPU for size.
        """
        import io

        image = cls.fit(cls._ready(image))
        normalized = cls.kind(kind)
        lossless = normalized == "formula" or image.getcolors(cls.COLOR_LIMIT) is not None
        buffer = io.BytesIO()
        if lossless:
            image.save(buffer, format="WEBP", lossless=True, method=4)
        else:
            image.save(buffer, format="WEBP", quality=cls.QUALITY, method=4)
        return buffer.getvalue(), lossless

    @classmethod
    def encode_limited(
        cls,
        image: Any,
        kind: str = "image",
        *,
        max_bytes: int,
    ) -> tuple[bytes, bool] | None:
        """Encode under a byte budget, shrinking the render if q90 is still too big."""
        data, lossless = cls.encode(image, kind)
        if len(data) <= max_bytes:
            return data, lossless
        current = image
        for _ in range(4):
            width, height = current.size
            scale = 0.8
            current = cls._ready(current).resize(
                (max(1, round(width * scale)), max(1, round(height * scale))),
                cls._resample(),
            )
            data, lossless = cls.encode(current, kind)
            if len(data) <= max_bytes:
                return data, lossless
        return None

    @staticmethod
    def _resample() -> Any:
        try:
            from PIL import Image

            return Image.Resampling.LANCZOS
        except AttributeError:  # pragma: no cover - Pillow < 9.1
            return 1  # Image.LANCZOS

    @staticmethod
    def lossless(data: bytes) -> bool | None:
        """Whether WebP bytes use a lossless chunk, or ``None`` when unparseable."""
        if len(data) < 16 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return None
        fourcc = data[12:16]
        if fourcc == b"VP8L":
            return True
        if fourcc == b"VP8 ":
            return False
        # Extended (VP8X) files put the bitstream in a following chunk.
        offset = 12
        while offset + 8 <= len(data):
            chunk = data[offset : offset + 4]
            size = int.from_bytes(data[offset + 4 : offset + 8], "little")
            if chunk == b"VP8L":
                return True
            if chunk == b"VP8 ":
                return False
            offset += 8 + size + (size & 1)
        return None

    @classmethod
    def encoder_info(cls) -> dict[str, str]:
        """Pillow/libwebp versions and the rule an image was encoded under."""
        import PIL
        from PIL import features

        return {
            "pillow": PIL.__version__,
            "libwebp": features.version("webp") or "",
            "rule": cls.RULE,
        }

    @classmethod
    def rule_name(cls, lossless: bool) -> str:
        """Per-image rule label recorded next to the encoder versions."""
        return "lossless" if lossless else f"lossy-q{cls.QUALITY}"


# Module constants keep the manifest rule and existing imports readable.
WEBP_RULE = WebpEncoder.RULE
WEBP_MAX_SIDE = WebpEncoder.MAX_SIDE
WEBP_COLOR_LIMIT = WebpEncoder.COLOR_LIMIT
WEBP_QUALITY = WebpEncoder.QUALITY

__all__ = [
    "WEBP_COLOR_LIMIT",
    "WEBP_MAX_SIDE",
    "WEBP_QUALITY",
    "WEBP_RULE",
    "WebpEncoder",
]
