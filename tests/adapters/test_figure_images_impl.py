"""Figure images in a retrieval reply (normalizer max side, image attach, concept coverage)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import io
import random
from types import SimpleNamespace
from typing import Any

from PIL import Image
import pytest

from deeptutor.adapters.tm_service import retrieval_service as rs
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.figure_vision import (
    FigureImageNormalizer,
    FigureVisionLimits,
)
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ConceptPlan
from tests.acceptance.figure_images.helpers import (
    FIG_ROUTE,
    auth_headers,
    candidate,
    figure_body,
    figure_client,
    valid_grant,
)
from tests.adapters.test_tm_retrieval_endpoint import purpose_kb  # noqa: F401 - autouse fixture


def _png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (10, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_default_normalize_is_unchanged_and_now_reports_size() -> None:
    data = _png(2000, 1000)
    asset = FigureImageNormalizer.normalize(data)
    assert asset is not None
    assert (asset.width, asset.height) == (1568, 784)
    assert FigureVisionLimits.side_bounds(None) == (280, 1568)
    assert "<redacted>" in repr(asset) and asset.data_base64 not in repr(asset)


def test_small_image_is_still_padded_to_the_jev_minimum_by_default() -> None:
    asset = FigureImageNormalizer.normalize(_png(100, 100))
    assert asset is not None and (asset.width, asset.height) == (280, 280)


def test_max_side_clamps_longest_side_and_lowers_the_minimum() -> None:
    asset = FigureImageNormalizer.normalize(_png(1200, 800), max_side=256)
    assert asset is not None
    assert max(asset.width, asset.height) == 256
    assert FigureVisionLimits.side_bounds(256) == (256, 256)
    assert FigureVisionLimits.side_bounds(1024) == (280, 1024)


def test_active_statuses_match_the_pipeline() -> None:
    assert rs.CONCEPT_ACTIVE_STATUSES == LibrarySearchPipeline.CONCEPT_ACTIVE_STATUSES


def test_source_errors_count_as_fallbacks_and_third_figure_is_not_attempted() -> None:
    calls: list[str] = []

    class Exploding:
        def load(self, kb_name, cand):
            calls.append(cand.asset_id)
            raise OSError("disk")

    figures = [{}, {}, {}]
    chosen = [candidate("a1"), candidate("b1"), candidate("c1")]
    fallbacks = rs.attach_figure_images(
        figures, chosen, kb_name="kb", source=Exploding(), max_side=512
    )
    assert fallbacks == 2
    assert calls == ["a1", "b1"]
    assert [figure["image"] for figure in figures] == [None, None, None]


def test_empty_bytes_are_a_fallback() -> None:
    assert rs.figure_image_payload(b"", max_side=512) is None
    assert rs.figure_image_payload(None, max_side=512) is None


def test_default_request_never_calls_the_image_source() -> None:
    class Recording:
        calls = 0

        def load(self, kb_name, cand):
            Recording.calls += 1
            return _png(300, 300)

    client = figure_client((candidate("a1"),), image_source=Recording())
    payload = client.post(FIG_ROUTE, headers=auth_headers(), json=figure_body(valid_grant())).json()
    assert Recording.calls == 0
    assert "image_fallbacks" not in payload


def test_visual_asset_source_returns_none_when_the_kb_does_not_resolve(monkeypatch) -> None:
    import deeptutor.access.knowledge as access

    def fail(*_args, **_kwargs):
        raise RuntimeError("no kb")

    monkeypatch.setattr(access, "resolve_kb", fail)
    assert rs.VisualAssetFigureImageSource().load("kb-a", candidate("a1")) is None


def _coverage(status, candidates, selected, gate=None):
    plan = ConceptPlan(status=status, concepts=("甲", "乙"))
    return LibrarySearchPipeline._public_concept_coverage(
        plan, {("k3",): "乙"}, candidates, selected, gate, LibrarySearchConfig()
    )


def test_concept_coverage_absent_when_plan_inactive() -> None:
    assert _coverage("skipped", [], []) is None
    assert _coverage("failed", [], []) is None


def test_concept_coverage_counts_qualified_and_returned_per_concept() -> None:
    rows = [
        {"_key": ("k1",), "concept": "甲", "score": 0.9},
        {"_key": ("k2",), "concept": "甲", "score": 0.2},
        # No explicit label: recall owner and rerank score apply.
        {"_key": ("k3",), "score": 0.8},
        {"_key": ("k4",), "concept": None, "score": 0.9},
    ]
    coverage = _coverage("used", rows, [rows[1], rows[2]])
    assert coverage == [
        {"concept": "甲", "qualified": 0, "returned": 1, "covered": False},
        {"concept": "乙", "qualified": 1, "returned": 1, "covered": True},
    ]
    assert "qualified" not in rows[2] and "concept" not in rows[2]


def test_concept_coverage_ignores_legacy_gate_and_uses_hybrid_threshold(monkeypatch) -> None:
    monkeypatch.setenv("DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD", "0.7")
    gate = SimpleNamespace(qualifies=lambda row: row["_key"] == ("k1",))
    rows = [
        {"_key": ("k1",), "concept": "甲", "score": 0.6},
        {"_key": ("k2",), "concept": "甲", "score": 0.7},
    ]
    coverage = _coverage("fallback_split", rows, rows, gate)
    assert coverage[0] == {"concept": "甲", "qualified": 1, "returned": 2, "covered": True}
    assert _coverage("fallback_split", rows, [], gate)[0]["qualified"] == 0


def test_multi_mode_qualified_uses_returned_rerank_scores() -> None:
    plan = ConceptPlan(status="used", concepts=("甲", "乙"))
    coverage = SimpleNamespace(owner=lambda key: pytest.fail("legacy coverage must not be read"))
    rows = [
        {"_key": ("a",), "concept": "甲", "qualified": False, "score": 0.8},
        {"_key": ("b",), "concept": "甲", "score": 0.9},
        {"_key": ("bridge",), "_concepts": ("甲", "乙"), "score": 0.5},
        {"_key": ("c",), "score": 0.2},
    ]
    result = LibrarySearchPipeline._public_concept_coverage(
        plan, {("c",): "乙"}, rows, [rows[0], rows[2], rows[3]], None, LibrarySearchConfig(), coverage
    )
    assert result == [
        {"concept": "甲", "qualified": 2, "returned": 2, "covered": True},
        {"concept": "乙", "qualified": 1, "returned": 2, "covered": True},
    ]


def test_writer_cap_retries_jpeg_and_keeps_the_jev_path() -> None:
    noisy = Image.frombytes("RGB", (900, 900), random.Random(3).randbytes(900 * 900 * 3))
    buffer = io.BytesIO()
    noisy.save(buffer, format="PNG")
    data = buffer.getvalue()
    capped = FigureImageNormalizer.normalize(data, max_side=1024, max_bytes=1024 * 1024)
    assert (
        capped is not None and capped.image_format == "jpg" and capped.encoded_size <= 1024 * 1024
    )
    payload = rs.figure_image_payload(data, max_side=1024)
    assert payload is not None and payload["format"] == "jpg"
    jev = FigureImageNormalizer.normalize(data)
    assert jev is not None and jev.image_format == "png"  # 16 MiB JEV limit: PNG kept, unchanged


def test_visual_asset_source_reads_the_store_inside_the_user_scope(tmp_path, monkeypatch) -> None:
    import asyncio
    import hashlib

    from deeptutor.access.account import get_current_user_or_none
    import deeptutor.access.knowledge as access
    from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope

    data = _png(300, 200)
    sha = hashlib.sha256(data).hexdigest()
    root = tmp_path / "kb-a" / "visual_assets"
    root.mkdir(parents=True)
    (root / f"{sha}.png").write_bytes(data)
    seen: list[Any] = []

    def resolve(kb_ref, *, require_write=False):
        user = get_current_user_or_none()
        seen.append((kb_ref, require_write, getattr(user, "id", None)))
        return SimpleNamespace(base_dir=tmp_path, name="kb-a")

    monkeypatch.setattr(access, "resolve_kb", resolve)
    cand = candidate(sha)
    cand.image_sha256, cand.mime_type, cand.size = sha, "image/png", len(data)

    async def run() -> bytes | None:
        with InternalUserScope("test-admin", ""):
            return await asyncio.to_thread(rs.VisualAssetFigureImageSource().load, "kb-a", cand)

    assert asyncio.run(run()) == data
    assert seen == [("kb-a", False, "test-admin")]


def test_concept_coverage_is_dropped_for_web_fallback() -> None:
    from deeptutor.adapters.tm_service.retrieval_search_v5_runtime import (
        classify_kb_search,
        finalize_search_response,
    )
    from deeptutor.services.rag.pipelines.library_search.web_fallback import WebResult

    result = {
        "retrieval": {
            "concept_plan": {"status": "used"},
            "concept_coverage": [{"concept": "甲", "qualified": 1, "returned": 1}],
        }
    }
    response = finalize_search_response(
        kb_response=classify_kb_search(result=result, sources=[], threshold=0.5),
        web_result=WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-1",
                    "text": "Synthetic material",
                    "url": "https://example.edu",
                    "relevance": 0.8,
                }
            ],
        ),
        web_note=None,
        threshold=0.5,
    )
    assert response.outcome == "results"
    assert "retrieval" not in response.model_dump()


def test_empty_kb_search_reports_no_sources_without_internal_coverage() -> None:
    from tests.acceptance.figure_images.helpers import (
        SEARCH_ROUTE,
        search_client,
        search_request_body,
    )

    result = {
        "provider": "library_search",
        "sources": [],
        "retrieval": {
            "degraded": False,
            "warnings": [],
            "qgate": {"status": "passed"},
            "concept_plan": {"status": "used"},
            "concept_coverage": [],
        },
    }
    response = search_client(result).post(
        SEARCH_ROUTE, headers=auth_headers(), json=search_request_body(valid_grant())
    )
    assert response.status_code == 200
    payload = response.json()
    assert "final" not in result["retrieval"]
    assert payload["reason_code"] == "no_sources"
    assert "retrieval" not in payload
