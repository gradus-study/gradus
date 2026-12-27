"""Regression checks for the figure-caption vision pass."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import (
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.figure_vision import (
    FigureImageNormalizer,
    FigureVisionAsset,
    FigureVisionAssetLoader,
    FigureVisionRequestBuilder,
)
from deeptutor.services.rag.pipelines.library_search.figures import (
    FigureCandidate,
    FigureCandidateSet,
)
from deeptutor.services.rag.pipelines.library_search.judge import (
    FigureJudgeResult,
)
from deeptutor.services.rag.pipelines.library_search.lanes import JudgeLedger
from deeptutor.services.rag.pipelines.library_search.pipeline import (
    LibrarySearchPipeline,
)
from deeptutor.services.rag.visual_assets import VisualAssetStore, _image_bytes

_IMAGE_MIMES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp"}
)


def test_figure_selection_defaults_to_image_uncaptioned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(
        "DEEPTUTOR_LIBRARY_SEARCH_FIGURE_SELECTION_MODE",
        raising=False,
    )
    assert LibrarySearchConfig().figure_selection_mode == "image_uncaptioned"
    assert (
        LibrarySearchConfig.from_env().figure_selection_mode
        == "image_uncaptioned"
    )
    assert (
        LibrarySearchConfig(
            figure_selection_mode="text"
        ).figure_selection_mode
        == "text"
    )


def test_undecodable_images_are_never_treated_as_assets(
    tmp_path: Path,
) -> None:
    assets = tmp_path / "parse" / "signature" / "images"
    assets.mkdir(parents=True)
    (assets.parent / "manifest.json").write_text("{}", encoding="utf-8")
    for name in ("asset.png", "asset.jpg", "asset.bin"):
        path = assets / name
        path.write_bytes(b"not decodable image bytes")
        assert _image_bytes(path) is None


@pytest.mark.parametrize("error", [OSError("read failed"), RuntimeError("bad")])
def test_loader_turns_store_read_errors_into_fallback(
    tmp_path: Path,
    error: Exception,
) -> None:
    loader = FigureVisionAssetLoader(tmp_path)

    class BrokenStore:
        def read(self, _asset_id: str) -> Any:
            raise error

    loader.store = BrokenStore()
    assert loader.load("a" * 64) is None
    candidate = SimpleNamespace(
        asset_id="a" * 64,
        caption="图1",
        page_context="页面上下文",
        visual_kind="image",
        image_asset=None,
    )
    assert FigureVisionRequestBuilder.prepare(
        [candidate],
        mode="image_all",
        loader=loader,
    ) == 1


def test_loader_missing_or_corrupt_store_file_is_a_fallback(
    tmp_path: Path,
) -> None:
    loader = FigureVisionAssetLoader(tmp_path)

    class MissingStore:
        def read(self, _asset_id: str) -> None:
            return None

    loader.store = MissingStore()
    assert loader.load("b" * 64) is None


def test_loader_normalization_failure_is_a_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loader = FigureVisionAssetLoader(tmp_path)

    class ReadableStore:
        def read(self, asset_id: str) -> tuple[dict[str, Any], bytes]:
            return {"asset_id": asset_id}, b"stored bytes"

    loader.store = ReadableStore()
    monkeypatch.setattr(
        FigureImageNormalizer,
        "normalize",
        staticmethod(lambda _data: None),
    )
    assert loader.load("c" * 64) is None
    candidate = SimpleNamespace(
        asset_id="c" * 64,
        caption="图1",
        page_context="页面上下文",
        visual_kind="image",
        image_asset=None,
    )
    assert FigureVisionRequestBuilder.prepare(
        [candidate],
        mode="image_all",
        loader=loader,
    ) == 1


def test_missing_kb_name_counts_only_eligible_image_fallbacks(
    tmp_path: Path,
) -> None:
    captions = [
        "这是一段足够长并且不需要附图的完整图注说明",
        "图2",
        "",
    ]
    candidates = [
        SimpleNamespace(
            asset_id=f"{index}" * 64,
            caption=caption,
            page_context="页面上下文",
            visual_kind="image",
            image_asset=None,
        )
        for index, caption in enumerate(captions, 1)
    ]

    class AcceptingJudge:
        async def select_figures(
            self,
            _query: str,
            figures: list[Any],
            **_kwargs: Any,
        ) -> FigureJudgeResult:
            return FigureJudgeResult(
                probabilities=[0.0] * len(figures),
                requests_used=1,
                complete=True,
            )

    pipeline = LibrarySearchPipeline(
        str(tmp_path / "knowledge_bases"),
        config=LibrarySearchConfig(figure_selection_mode="image_uncaptioned"),
    )
    pipeline._figure_candidate_set = lambda *_args: FigureCandidateSet(
        candidates=tuple(candidates),
        candidate_count=len(candidates),
    )
    result = asyncio.run(
        pipeline._retrieve_figures(
            query="解释插图",
            storage_dir=tmp_path,
            sources=[],
            ledger=JudgeLedger(AcceptingJudge(), request_budget=48),
            config=LibrarySearchConfig(
                figure_selection_mode="image_uncaptioned"
            ),
        )
    )
    assert result["figure_selection"]["image_fallbacks"] == 2


def test_image_asset_reprs_redact_base64() -> None:
    secret = "c2VjcmV0LWJhc2U2NC1ieXRlcw=="
    asset = FigureVisionAsset(
        image_format="png",
        encoded_size=20,
        data_base64=secret,
    )
    assert secret not in repr(asset)
    assert "data_base64=<redacted>" in repr(asset)

    candidate = FigureCandidate(
        asset_id="a" * 64,
        document_key="book.pdf",
        source_hash="b" * 64,
        file_name="book.pdf",
        visual_kind="image",
        figure_label="图1",
        caption="图1",
        page_context="页面上下文",
        page=1,
        page_index=0,
        block_id="p0-b1",
        block_order=1,
        image_asset=asset,
    )
    assert secret not in repr(candidate)
