"""Image normalization and request planning for optional figure vision input."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from io import BytesIO
import json
import math
from pathlib import Path
from typing import Any, ClassVar
import warnings

from PIL import Image, ImageOps

from deeptutor.services.rag.visual_assets import VisualAssetStore

from .intent import RetrievalIntent
from .judge import FigureJudgeRequestBuilder
from .prompt_pack import LibrarySearchPrompts


@dataclass(frozen=True, slots=True)
class FigureVisionLimits:
    """Documented JEV image and request limits used by the experiment."""

    MIN_SIDE: ClassVar[int] = 280
    MAX_SIDE: ClassVar[int] = 1568
    MIN_PIXELS: ClassVar[int] = 78_400
    MAX_PIXELS: ClassVar[int] = 2_458_624
    MAX_IMAGE_BYTES: ClassVar[int] = 16 * 1024 * 1024
    MAX_REQUEST_BYTES: ClassVar[int] = 32 * 1024 * 1024

    @classmethod
    def dimensions_valid(cls, width: int, height: int) -> bool:
        return bool(
            cls.MIN_SIDE <= int(width) <= cls.MAX_SIDE
            and cls.MIN_SIDE <= int(height) <= cls.MAX_SIDE
            and cls.MIN_PIXELS <= int(width) * int(height) <= cls.MAX_PIXELS
        )

    @classmethod
    def side_bounds(cls, max_side: int | None) -> tuple[int, int]:
        """``(min_side, max_side)``; ``None`` keeps the JEV bounds exactly."""
        if max_side is None:
            return cls.MIN_SIDE, cls.MAX_SIDE
        upper = max(1, min(cls.MAX_SIDE, int(max_side)))
        return min(cls.MIN_SIDE, upper), upper


@dataclass(frozen=True, slots=True)
class FigureVisionAsset:
    """One normalized image held only in process memory."""

    image_format: str
    encoded_size: int
    data_base64: str = field(repr=False)
    # Pixel size of the encoded canvas (0 when built without it).
    width: int = 0
    height: int = 0

    def __repr__(self) -> str:
        return (
            "FigureVisionAsset("
            f"image_format={self.image_format!r}, "
            f"encoded_size={self.encoded_size}, "
            f"width={self.width}, height={self.height}, "
            "data_base64=<redacted>)"
        )


@dataclass(frozen=True, slots=True)
class FigureVisionBatch:
    """One physical JEV request worth of figure questions and images."""

    state: str
    indexes: tuple[int, ...]
    assets: dict[str, dict[str, str]]
    body_size: int


@dataclass(frozen=True, slots=True)
class FigureVisionPlan:
    """The complete, bounded image-selection plan."""

    batches: tuple[FigureVisionBatch, ...]
    image_fallbacks: int
    single_batch: FigureVisionBatch | None = None
    single_fallbacks: int = 0

    @property
    def has_assets(self) -> bool:
        return any(batch.assets for batch in self.batches)


class FigureImageNormalizer:
    """Decode, scale, pad, and encode one source image for JEV."""

    @classmethod
    def _scaled_size(
        cls,
        width: int,
        height: int,
        max_side: int | None = None,
    ) -> tuple[int, int]:
        if width <= 0 or height <= 0:
            raise ValueError("image dimensions must be positive")
        min_side, top_side = FigureVisionLimits.side_bounds(max_side)
        minimum = max(
            min_side / width,
            min_side / height,
        )
        maximum = min(
            top_side / width,
            top_side / height,
            math.sqrt(FigureVisionLimits.MAX_PIXELS / (width * height)),
        )
        if minimum <= maximum:
            scale = 1.0
            if minimum > 1.0:
                scale = minimum
            elif maximum < 1.0:
                scale = maximum
            scale = min(maximum, max(minimum, scale))
        else:
            scale = maximum
        scaled_width = max(1, min(top_side, round(width * scale)))
        scaled_height = max(
            1,
            min(top_side, round(height * scale)),
        )
        return scaled_width, scaled_height

    @classmethod
    def _canvas(
        cls,
        image: Image.Image,
        max_side: int | None = None,
    ) -> Image.Image:
        min_side, _top_side = FigureVisionLimits.side_bounds(max_side)
        width, height = cls._scaled_size(*image.size, max_side=max_side)
        resized = image.resize((width, height), Image.Resampling.LANCZOS)
        canvas_width = max(min_side, width)
        canvas_height = max(min_side, height)
        canvas = Image.new("RGB", (canvas_width, canvas_height), "white")
        canvas.paste(
            resized.convert("RGB"),
            ((canvas_width - width) // 2, (canvas_height - height) // 2),
        )
        return canvas

    # JPEG qualities tried under a caller byte cap.
    CAPPED_JPEG_QUALITIES: ClassVar[tuple[int, ...]] = (85, 75)

    @classmethod
    def _encode(cls, image: Image.Image, max_bytes: int | None = None) -> tuple[str, bytes] | None:
        limit = FigureVisionLimits.MAX_IMAGE_BYTES
        qualities: tuple[int, ...] = (92, 85, 75)
        if max_bytes is not None:
            limit = min(limit, int(max_bytes))
            qualities = cls.CAPPED_JPEG_QUALITIES
        png = BytesIO()
        image.save(png, format="PNG", optimize=True)
        encoded = png.getvalue()
        if len(encoded) <= limit:
            return "png", encoded
        for quality in qualities:
            jpeg = BytesIO()
            image.save(jpeg, format="JPEG", quality=quality, optimize=True)
            encoded = jpeg.getvalue()
            if len(encoded) <= limit:
                return "jpg", encoded
        return None

    @classmethod
    def normalize(
        cls, data: bytes, *, max_side: int | None = None, max_bytes: int | None = None
    ) -> FigureVisionAsset | None:
        """Normalized image, or ``None``.

        ``max_side`` (optional) caps the longest side below ``MAX_SIDE``; the
        minimum side then becomes ``min(MIN_SIDE, max_side)``. ``max_bytes`` (optional)
        caps the encoded size: a larger PNG is re-encoded as JPEG at quality 85, then 75,
        and the result is ``None`` when none fits. Without both the result is unchanged
        (JEV bounds and qualities).
        """
        min_side, top_side = FigureVisionLimits.side_bounds(max_side)
        byte_limit = (
            FigureVisionLimits.MAX_IMAGE_BYTES
            if max_bytes is None
            else min(FigureVisionLimits.MAX_IMAGE_BYTES, int(max_bytes))
        )
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(data)) as source:
                    source.load()
                    oriented = ImageOps.exif_transpose(source)
                    if oriented.mode in {"RGBA", "LA"} or (
                        oriented.mode == "P" and "transparency" in oriented.info
                    ):
                        rgba = oriented.convert("RGBA")
                        flattened = Image.new("RGB", rgba.size, "white")
                        flattened.paste(rgba, mask=rgba.getchannel("A"))
                        oriented = flattened
                    else:
                        oriented = oriented.convert("RGB")
                    canvas = cls._canvas(oriented, max_side=max_side)
            encoded = cls._encode(canvas, max_bytes)
            if encoded is None:
                return None
            image_format, payload = encoded
            width, height = canvas.size
            if max_side is None:
                if not FigureVisionLimits.dimensions_valid(width, height):
                    return None
            elif not (
                min_side <= width <= top_side
                and min_side <= height <= top_side
                and width * height <= FigureVisionLimits.MAX_PIXELS
            ):
                return None
            if len(payload) > byte_limit:
                return None
            return FigureVisionAsset(
                image_format=image_format,
                data_base64=b64encode(payload).decode("ascii"),
                encoded_size=len(payload),
                width=width,
                height=height,
            )
        except Exception:  # noqa: BLE001 - malformed images are a per-candidate fallback
            return None


class FigureVisionAssetLoader:
    """Resolve configured candidates through VisualAssetStore."""

    def __init__(self, kb_dir: str | Path) -> None:
        self.store = VisualAssetStore(kb_dir)

    def load(self, asset_id: str, row: Mapping[str, Any] | None = None) -> FigureVisionAsset | None:
        try:
            loaded = self.store.read(str(asset_id), row=row)
        except Exception:  # noqa: BLE001 - one unreadable image is a text fallback
            return None
        if loaded is None:
            return None
        _record, data = loaded
        return FigureImageNormalizer.normalize(data)


class FigureVisionRequestBuilder:
    """Apply image eligibility, references, and bounded request partitioning."""

    REFERENCE_STEM = "figure-image"

    @classmethod
    def should_attach(cls, candidate: Any, mode: str) -> bool:
        if mode == "image_all":
            return True
        if mode == "image_uncaptioned":
            return (
                FigureJudgeRequestBuilder.caption_class(candidate)
                in {"short", "none"}
            )
        return False

    @classmethod
    def prepare(
        cls,
        candidates: Sequence[Any],
        *,
        mode: str,
        loader: FigureVisionAssetLoader | None,
    ) -> int:
        """Attach normalized images and return the number of failed candidates."""
        fallbacks = 0
        for candidate in candidates:
            candidate.image_asset = None
            if not cls.should_attach(candidate, mode):
                continue
            row = {
                "mime_type": getattr(candidate, "mime_type", None),
                "size": getattr(candidate, "size", None),
                "image_sha256": getattr(candidate, "image_sha256", None),
            }
            asset = loader.load(candidate.asset_id, row) if loader is not None else None
            if asset is None:
                fallbacks += 1
                continue
            candidate.image_asset = asset
        return fallbacks

    @classmethod
    def _references(
        cls,
        query: str,
        candidates: Sequence[Any],
        indexes: Sequence[int],
        intent: RetrievalIntent | None,
    ) -> dict[int, str]:
        width = max(4, len(str(max(indexes))))
        evidence = [
            FigureJudgeRequestBuilder._header(query, intent),
            *(
                FigureJudgeRequestBuilder._evidence(candidates[index - 1])
                for index in indexes
            ),
        ]
        haystack = "\n".join(evidence)
        for namespace in range(len(haystack) + 2):
            references = {
                index: (
                    f"[[{cls.REFERENCE_STEM}-v{namespace:02d}-"
                    f"{index:0{width}d}]]"
                )
                for index in indexes
            }
            if not any(reference in haystack for reference in references.values()):
                return references
        raise ValueError("cannot allocate collision-free figure image references")

    @classmethod
    def _state(
        cls,
        query: str,
        candidates: Sequence[Any],
        indexes: Sequence[int],
        attached: Mapping[int, FigureVisionAsset],
        intent: RetrievalIntent | None,
        references: Mapping[int, str],
    ) -> str:
        header = FigureJudgeRequestBuilder._header(query, intent)
        candidates_header = LibrarySearchPrompts.render(
            LibrarySearchPrompts.candidate_header()["candidates_header"],
            label="候选插图",
        )
        lines = [header, "", candidates_header]
        for index in indexes:
            candidate = candidates[index - 1]
            suffix = (
                f" | 图片引用：{references[index]}"
                if index in attached
                else ""
            )
            lines.append(
                f"{index}) {candidate.visual_kind} | "
                f"{FigureJudgeRequestBuilder._evidence(candidate)}{suffix}"
            )
        state = "\n".join(lines)
        if len(state) <= FigureJudgeRequestBuilder.state_limit():
            return state
        overflow = len(state) - FigureJudgeRequestBuilder.state_limit()
        clip = max(
            80,
            FigureJudgeRequestBuilder.EVIDENCE_CHARS
            - overflow // max(1, len(indexes))
            - 2,
        )
        lines = [header, "", candidates_header]
        for index in indexes:
            candidate = candidates[index - 1]
            suffix = (
                f" | 图片引用：{references[index]}"
                if index in attached
                else ""
            )
            lines.append(
                f"{index}) {candidate.visual_kind} | "
                f"{FigureJudgeRequestBuilder._evidence(candidate, clip)}{suffix}"
            )
        return "\n".join(lines)

    @classmethod
    def _body(
        cls,
        query: str,
        candidates: Sequence[Any],
        indexes: Sequence[int],
        attached: Mapping[int, FigureVisionAsset],
        intent: RetrievalIntent | None,
    ) -> dict[str, Any]:
        references = cls._references(query, candidates, indexes, intent)
        state = cls._state(
            query,
            candidates,
            indexes,
            attached,
            intent,
            references,
        )
        wanted = set(indexes)
        body: dict[str, Any] = {
            "model": "",
            "state": state,
            "questions": FigureJudgeRequestBuilder.questions(indexes),
        }
        if attached:
            body["assets"] = {
                references[index]: {
                    "type": "image",
                    "format": asset.image_format,
                    "data_base64": asset.data_base64,
                }
                for index, asset in attached.items()
                if index in wanted
            }
        return body

    @classmethod
    def _body_size(
        cls,
        query: str,
        candidates: Sequence[Any],
        indexes: Sequence[int],
        attached: Mapping[int, FigureVisionAsset],
        intent: RetrievalIntent | None,
        model: str,
    ) -> int:
        body = cls._body(query, candidates, indexes, attached, intent)
        body["model"] = model
        return len(json.dumps(body, ensure_ascii=False).encode("utf-8"))

    @classmethod
    def _batch(
        cls,
        query: str,
        candidates: Sequence[Any],
        indexes: Sequence[int],
        attached: Mapping[int, FigureVisionAsset],
        intent: RetrievalIntent | None,
        model: str,
    ) -> tuple[FigureVisionBatch, int]:
        wanted = set(indexes)
        current = {
            index: asset
            for index, asset in attached.items()
            if index in wanted
        }
        size = cls._body_size(
            query,
            candidates,
            indexes,
            current,
            intent,
            model,
        )
        fallbacks = 0
        while size > FigureVisionLimits.MAX_REQUEST_BYTES and current:
            largest = max(
                current,
                key=lambda index: current[index].encoded_size,
            )
            current.pop(largest)
            fallbacks += 1
            size = cls._body_size(
                query,
                candidates,
                indexes,
                current,
                intent,
                model,
            )
        body = cls._body(query, candidates, indexes, current, intent)
        batch = FigureVisionBatch(
            state=str(body["state"]),
            indexes=tuple(indexes),
            assets=dict(body.get("assets") or {}),
            body_size=size,
        )
        return batch, fallbacks

    @classmethod
    def build_plan(
        cls,
        query: str,
        candidates: Sequence[Any],
        *,
        mode: str,
        intent: RetrievalIntent | None,
        model: str,
        normalizer_fallbacks: int = 0,
    ) -> FigureVisionPlan | None:
        if mode == "text" or not candidates:
            return None
        all_indexes = tuple(range(1, len(candidates) + 1))
        attached = {
            index: candidates[index - 1].image_asset
            for index in all_indexes
            if candidates[index - 1].image_asset is not None
        }
        one_size = cls._body_size(
            query,
            candidates,
            all_indexes,
            attached,
            intent,
            model,
        )
        if one_size <= FigureVisionLimits.MAX_REQUEST_BYTES:
            batch, fallbacks = cls._batch(
                query,
                candidates,
                all_indexes,
                attached,
                intent,
                model,
            )
            return FigureVisionPlan(
                batches=(batch,),
                image_fallbacks=normalizer_fallbacks + fallbacks,
                single_batch=batch,
                single_fallbacks=normalizer_fallbacks + fallbacks,
            )
        best: tuple[int, int, int] | None = None
        for split in range(1, len(all_indexes)):
            first = all_indexes[:split]
            second = all_indexes[split:]
            first_size = cls._body_size(
                query,
                candidates,
                first,
                attached,
                intent,
                model,
            )
            second_size = cls._body_size(
                query,
                candidates,
                second,
                attached,
                intent,
                model,
            )
            score = (max(first_size, second_size), abs(first_size - second_size), split)
            if best is None or score < best:
                best = score
        if best is None:
            batch, fallbacks = cls._batch(
                query,
                candidates,
                all_indexes,
                attached,
                intent,
                model,
            )
            return FigureVisionPlan(
                batches=(batch,),
                image_fallbacks=normalizer_fallbacks + fallbacks,
                single_batch=batch,
                single_fallbacks=normalizer_fallbacks + fallbacks,
            )
        split = best[2]
        first_batch, first_fallbacks = cls._batch(
            query,
            candidates,
            all_indexes[:split],
            attached,
            intent,
            model,
        )
        second_batch, second_fallbacks = cls._batch(
            query,
            candidates,
            all_indexes[split:],
            attached,
            intent,
            model,
        )
        single_batch, single_fallbacks = cls._batch(
            query,
            candidates,
            all_indexes,
            attached,
            intent,
            model,
        )
        return FigureVisionPlan(
            batches=(first_batch, second_batch),
            image_fallbacks=(
                normalizer_fallbacks + first_fallbacks + second_fallbacks
            ),
            single_batch=single_batch,
            single_fallbacks=normalizer_fallbacks + single_fallbacks,
        )


__all__ = [
    "FigureImageNormalizer",
    "FigureVisionAsset",
    "FigureVisionAssetLoader",
    "FigureVisionBatch",
    "FigureVisionLimits",
    "FigureVisionPlan",
    "FigureVisionRequestBuilder",
]
