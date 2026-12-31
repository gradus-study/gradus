"""Focused figure unit checks that do not require the external visible gate."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from deeptutor.services.rag.pipelines.library_search import lanes as lanes_module
from deeptutor.services.rag.pipelines.library_search import pipeline as pipeline_module
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.figures import (
    FigureCandidate,
    FigureCandidateBuilder,
    FigureCandidateSet,
)
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import (
    FigureJudgeRequestBuilder,
    FigureJudgeResult,
    JudgeNotConfigured,
    JudgeUnavailable,
)
from deeptutor.services.rag.pipelines.library_search.lanes import JudgeLedger
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.source_visuals import (
    FigureLabelParser,
    figure_references,
)
from deeptutor.services.rag.tm_blocks.chunker import TmBlocksChunker
from deeptutor.services.rag.tm_blocks.models import (
    AdapterIdentity,
    DerivationRule,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
)
from deeptutor.services.rag.tm_blocks.page_text import PageTextBuilder
from deeptutor.services.rag.tm_blocks.visuals import (
    TmVisualAssetCandidateFactory,
    TmVisualBlockAssembler,
)


class TestFigures:
    @staticmethod
    def _fake_clock(monkeypatch, now: float = 100.0):
        clock = SimpleNamespace(monotonic=lambda: now)
        monkeypatch.setattr(lanes_module, "time", clock)
        monkeypatch.setattr(pipeline_module, "time", clock)
        return clock

    def test_reference_kinds_cover_textbook_forms(self) -> None:
        assert "figure:6-1" in figure_references("图(6.1)")
        assert "figure:a-1" in [
            value.casefold() for value in figure_references("图(A.1)")
        ]
        assert any(value.startswith("figure:绪-") for value in figure_references("绪图-1"))
        assert "table:3-2" in figure_references("续表 3.2")
        assert not figure_references("图书馆与表格")

    def test_english_reference_prefixes_require_word_boundary(self) -> None:
        assert figure_references("portable 2 is suitable 3") == []
        assert figure_references("see Table 2.1 and Fig. 3") == [
            "table:2-1",
            "figure:3",
        ]
        assert figure_references("Figure 1a") == ["figure:1a"]
        assert figure_references("图 2a") == ["figure:2a"]
        assert figure_references("Table 2.1a") == ["table:2-1a"]

    def test_continued_table_keeps_marker_in_display(self) -> None:
        reference = FigureLabelParser.references("续表 6-1")[0]
        assert reference.kind == "table"
        assert reference.label == "6-1"
        assert reference.display == "续表 6-1"

    def test_config_defaults_on_and_reads_environment_switch(self) -> None:
        assert LibrarySearchConfig().figure_retrieval is True
        config = LibrarySearchConfig.from_env(
            {"DEEPTUTOR_LIBRARY_SEARCH_FIGURE_RETRIEVAL": "off"}
        )
        assert config.figure_retrieval is False

    def test_figure_request_builder_compacts_without_dropping(self) -> None:
        candidates = [
            SimpleNamespace(
                caption=f"图{index}-1 " + ("很长的图注" * 200),
                page_context="页上下文" * 200,
                visual_kind="image",
            )
            for index in range(1, 13)
        ]
        batches = FigureJudgeRequestBuilder.build("解释这些图", candidates, None)
        assert len(batches) == 2
        indexes = sorted(index for _state, values in batches for index in values)
        assert indexes == list(range(1, 13))
        assert all(len(state) <= 4000 for state, _values in batches)

    def test_short_caption_uses_nearest_page_context(self) -> None:
        short = SimpleNamespace(
            caption="图2",
            page_context="邻近图注与正文",
            visual_kind="image",
        )
        long = SimpleNamespace(
            caption="这是一段已经足够具体说明图像用途的完整图注文字",
            page_context="不应发送的页面上下文",
            visual_kind="image",
        )
        batches = FigureJudgeRequestBuilder.build("解释图像", [short, long], None)
        state = "\n".join(value for value, _items in batches)
        assert "图2 | 页上下文：邻近图注与正文" in state
        assert "不应发送的页面上下文" not in state

    def test_figure_request_marks_empty_intent_types_as_unrestricted(self) -> None:
        candidate = SimpleNamespace(
            caption="合成图注",
            page_context="合成上下文",
            visual_kind="image",
        )
        intent = RetrievalIntent(intent_id="general_figure", intent_text="解释配图")

        batches = FigureJudgeRequestBuilder.build("解释配图", [candidate], intent)

        assert len(batches) == 1
        assert "检索意图：解释配图" in batches[0][0]
        assert "所需片段类型：不限" in batches[0][0]

    def test_tm_visual_asset_identity_is_stable(self, tmp_path: Path) -> None:
        kb = tmp_path / "kb"
        raw = kb / "raw"
        images = tmp_path / "cache" / "images"
        raw.mkdir(parents=True)
        images.mkdir(parents=True)
        source = raw / "book.pdf"
        source.write_bytes(b"source")
        image_path = images / "figure.png"
        buffer = BytesIO()
        Image.new("RGB", (4, 3), color=(10, 20, 30)).save(buffer, format="PNG")
        image_path.write_bytes(buffer.getvalue())
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name="mineru", version="2"),
            source=SourceIdentity(
                source_hash="a" * 64,
                parser_signature="sig",
                engine="mineru",
                file_name=source.name,
            ),
            locator_kind="page",
            page_count=1,
            pages=[
                TmPage(
                    page_index=0,
                    page_label="1",
                    visual_status="present",
                    blocks=[
                        TmBlock(
                            block_id="p0-b0",
                            kind="image",
                            caption=["图1-1 测试"],
                            image_path="figure.png",
                            origin="mineru",
                        )
                    ],
                )
            ],
            derivations={
                "search_view": DerivationRule(name="search_view", version="1")
            },
        )
        visual = TmVisualBlockAssembler(images).build(
            document,
            document.pages[0],
            source_path=source,
            document_key=source.name,
        )[0]
        factory = TmVisualAssetCandidateFactory()
        first = factory.candidate(visual, kb_dir=kb)
        second = factory.candidate(visual, kb_dir=kb)
        assert first is not None and second is not None
        assert first.record["asset_id"] == second.record["asset_id"]
        assert first.record["source_hash"] == "a" * 64
        assert first.record["caption"] == "图1-1 测试"

    def test_page_context_prefers_adjacent_blocks(self, tmp_path: Path) -> None:
        images = tmp_path / "images"
        images.mkdir()
        image_path = images / "figure.png"
        buffer = BytesIO()
        Image.new("RGB", (4, 3), color=(1, 2, 3)).save(buffer, format="PNG")
        image_path.write_bytes(buffer.getvalue())
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name="mineru", version="2"),
            source=SourceIdentity(
                source_hash="b" * 64,
                parser_signature="sig",
                engine="mineru",
                file_name="book.pdf",
            ),
            locator_kind="page",
            page_count=1,
            pages=[
                TmPage(
                    page_index=0,
                    page_label="1",
                    visual_status="present",
                    blocks=[
                        TmBlock(
                            block_id="p0-b0",
                            kind="text",
                            text="页首远端文字",
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b1",
                            kind="text",
                            text="紧邻图块之前的文字",
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b2",
                            kind="image",
                            caption=["图2"],
                            image_path="figure.png",
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b3",
                            kind="text",
                            text="紧邻图块之后的文字",
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b4",
                            kind="text",
                            text="页尾远端文字",
                            origin="mineru",
                        ),
                    ],
                )
            ],
            derivations={
                "search_view": DerivationRule(name="search_view", version="1")
            },
        )
        source = tmp_path / "book.pdf"
        source.write_bytes(b"source")
        visual = TmVisualBlockAssembler(images).build(
            document,
            document.pages[0],
            source_path=source,
            document_key=source.name,
        )[0]
        assert visual.page_context.startswith(
            "紧邻图块之前的文字 紧邻图块之后的文字"
        )

    def test_symlinked_images_are_not_publishable(self, tmp_path: Path) -> None:
        images = tmp_path / "images"
        images.mkdir()
        safe = images / "safe.png"
        outside = tmp_path / "outside.png"
        buffer = BytesIO()
        Image.new("RGB", (4, 3), color=(5, 6, 7)).save(buffer, format="PNG")
        safe.write_bytes(buffer.getvalue())
        outside.write_bytes(buffer.getvalue())
        (images / "inside-link.png").symlink_to(safe)
        (images / "outside-link.png").symlink_to(outside)
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name="mineru", version="2"),
            source=SourceIdentity(
                source_hash="c" * 64,
                parser_signature="sig",
                engine="mineru",
                file_name="book.pdf",
            ),
            locator_kind="page",
            page_count=1,
            pages=[
                TmPage(
                    page_index=0,
                    page_label="1",
                    visual_status="present",
                    blocks=[
                        TmBlock(
                            block_id="p0-b0",
                            kind="image",
                            image_path="inside-link.png",
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b1",
                            kind="image",
                            image_path="outside-link.png",
                            origin="mineru",
                        ),
                    ],
                )
            ],
            derivations={
                "search_view": DerivationRule(name="search_view", version="1")
            },
        )
        source = tmp_path / "book.pdf"
        source.write_bytes(b"source")
        visuals = TmVisualBlockAssembler(images).build(
            document,
            document.pages[0],
            source_path=source,
            document_key=source.name,
        )
        factory = TmVisualAssetCandidateFactory()
        assert all(item.image_path is None for item in visuals)
        assert all(
            factory.candidate(item, kb_dir=tmp_path) is None
            for item in visuals
        )

    def test_figure_selection_payload_has_safe_reason(self, tmp_path: Path) -> None:
        class UnavailableJudge:
            async def select_figures(self, *_args, **_kwargs):
                raise JudgeUnavailable("body must not be exposed")

        candidate = FigureCandidate(
            asset_id="a" * 64,
            document_key="book.pdf",
            source_hash="b" * 64,
            file_name="book.pdf",
            visual_kind="image",
            figure_label="图2",
            caption="图2",
            page_context="邻近正文",
            page=1,
            page_index=0,
            block_id="p0-b1",
            block_order=1,
        )
        pipeline = LibrarySearchPipeline(
            str(tmp_path / "knowledge_bases"),
            config=LibrarySearchConfig(figure_selection_mode="text"),
        )
        monkeypatch_result = FigureCandidateSet(
            candidates=(candidate,),
            candidate_count=1,
        )
        pipeline._figure_candidate_set = lambda *_args: monkeypatch_result
        result = asyncio.run(
            pipeline._retrieve_figures(
                query="解释图像",
                storage_dir=tmp_path,
                sources=[],
                ledger=JudgeLedger(
                    UnavailableJudge(),
                    request_budget=48,
                ),
                config=LibrarySearchConfig(figure_selection_mode="text"),
            )
        )
        selection = dict(result["figure_selection"])
        assert isinstance(selection.pop("candidate_scores"), list)  # judge scores
        assert selection == {
            "status": "degraded",
            "judge_requests": 0,
            "reason": "unavailable",
        }

    def test_ledger_runtime_not_configured_reason_is_unavailable(self) -> None:
        class UnconfiguredJudge:
            async def select_figures(self, *_args, **_kwargs):
                raise JudgeNotConfigured("not configured")

        result = asyncio.run(
            JudgeLedger(
                UnconfiguredJudge(),
                request_budget=48,
            ).select_figures([object()], query="q")
        )
        assert result.reason == "unavailable"

    def test_ledger_reports_budget_reason(self) -> None:
        result = asyncio.run(
            JudgeLedger(
                object(),
                request_budget=0,
            ).select_figures([object()], query="q")
        )
        assert result.reason == "budget"

    def test_ledger_reports_deadline_before_request(self, monkeypatch) -> None:
        now = 100.0
        self._fake_clock(monkeypatch, now)
        result = asyncio.run(
            JudgeLedger(
                object(),
                request_budget=48,
            ).select_figures(
                [object()],
                query="q",
                deadline=now - 1,
            )
        )
        assert result.reason == "deadline"
        assert result.requests_used == 0

    def test_ledger_counts_request_cancelled_by_deadline(self, monkeypatch) -> None:
        class SlowJudge:
            figure_requests_issued = 0
            request_cancelled = False

            async def select_figures(self, *_args, **_kwargs):
                self.figure_requests_issued += 1
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.request_cancelled = True
                    raise
                raise AssertionError("deadline should cancel this request")

        class ImmediateTimeout:
            async def __aenter__(self):
                self.task = asyncio.current_task()
                asyncio.get_running_loop().call_soon(self.task.cancel)

            async def __aexit__(self, exc_type, exc, traceback):
                if exc_type is asyncio.CancelledError:
                    self.task.uncancel()
                    raise TimeoutError from exc
                return False

        class AsyncioWithImmediateTimeout:
            def __getattr__(self, name):
                return getattr(asyncio, name)

            def timeout(self, _delay):
                return ImmediateTimeout()

        now = 100.0
        self._fake_clock(monkeypatch, now)
        monkeypatch.setattr(lanes_module, "asyncio", AsyncioWithImmediateTimeout())
        judge = SlowJudge()
        ledger = JudgeLedger(judge, request_budget=48)
        result = asyncio.run(
            ledger.select_figures(
                [object()],
                query="q",
                deadline=now + 0.05,
            )
        )
        assert result.reason == "unavailable"
        assert judge.request_cancelled
        assert judge.figure_requests_issued == 1
        assert ledger.requests_used == 1

    def test_ledger_counts_request_before_external_cancellation(self) -> None:
        class BlockingJudge:
            figure_requests_issued = 0

            async def select_figures(self, *_args, **_kwargs):
                self.figure_requests_issued += 1
                await asyncio.Event().wait()

        async def run() -> None:
            ledger = JudgeLedger(BlockingJudge(), request_budget=48)
            task = asyncio.create_task(
                ledger.select_figures([object()], query="q")
            )
            await asyncio.sleep(0)
            task.cancel()
            with self.assert_raises_cancelled():
                await task
            assert ledger.requests_used == 1

        asyncio.run(run())

    class assert_raises_cancelled:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, _exc, _traceback) -> bool:
            if exc_type is not asyncio.CancelledError:
                raise AssertionError("expected task cancellation")
            return True

    def test_deadline_skips_before_requesting_judge(self, tmp_path: Path, monkeypatch) -> None:
        now = 100.0
        self._fake_clock(monkeypatch, now)
        candidate = FigureCandidate(
            asset_id="d" * 64,
            document_key="book.pdf",
            source_hash="e" * 64,
            file_name="book.pdf",
            visual_kind="image",
            figure_label="图2",
            caption="图2",
            page_context="邻近正文",
            page=1,
            page_index=0,
            block_id="p0-b1",
            block_order=1,
        )
        pipeline = LibrarySearchPipeline(
            str(tmp_path / "knowledge_bases"),
            config=LibrarySearchConfig(),
        )
        pipeline._figure_candidate_set = lambda *_args: FigureCandidateSet(
            candidates=(candidate,),
            candidate_count=1,
        )
        result = asyncio.run(
            pipeline._retrieve_figures(
                query="解释图像",
                storage_dir=tmp_path,
                sources=[],
                ledger=JudgeLedger(object(), request_budget=48),
                config=LibrarySearchConfig(),
                deadline=now - 1,
            )
        )
        assert result["figures"] == []
        assert result["figure_selection"] == {
            "status": "skipped",
            "reason": "deadline",
            "judge_requests": 0,
        }

    def test_deadline_rechecked_after_candidate_build(self, tmp_path: Path, monkeypatch) -> None:
        now = 100.0
        clock = self._fake_clock(monkeypatch, now)
        candidate = FigureCandidate(
            asset_id="f" * 64,
            document_key="book.pdf",
            source_hash="g" * 64,
            file_name="book.pdf",
            visual_kind="image",
            figure_label="图2",
            caption="图2",
            page_context="邻近正文",
            page=1,
            page_index=0,
            block_id="p0-b1",
            block_order=1,
        )
        pipeline = LibrarySearchPipeline(
            str(tmp_path / "knowledge_bases"),
            config=LibrarySearchConfig(),
        )

        def slow_candidates(*_args):
            clock.monotonic = lambda: now + 11.0
            return FigureCandidateSet(
                candidates=(candidate,),
                candidate_count=1,
            )

        pipeline._figure_candidate_set = slow_candidates
        result = asyncio.run(
            pipeline._retrieve_figures(
                query="解释图像",
                storage_dir=tmp_path,
                sources=[],
                ledger=JudgeLedger(object(), request_budget=48),
                config=LibrarySearchConfig(),
                deadline=now + 10.0,
            )
        )
        assert result["figures"] == []
        assert result["figure_candidates_count"] == 1
        assert result["figure_selection"] == {
            "status": "skipped",
            "reason": "deadline",
            "judge_requests": 0,
        }

    def test_degraded_reason_is_normalized(self, tmp_path: Path) -> None:
        class WeirdReasonJudge:
            async def select_figures(self, *_args, **_kwargs):
                return FigureJudgeResult(
                    probabilities=[None],
                    requests_used=0,
                    complete=False,
                    reason="parse",
                )

        candidate = FigureCandidate(
            asset_id="h" * 64,
            document_key="book.pdf",
            source_hash="i" * 64,
            file_name="book.pdf",
            visual_kind="image",
            figure_label="图2",
            caption="图2",
            page_context="邻近正文",
            page=1,
            page_index=0,
            block_id="p0-b1",
            block_order=1,
        )
        pipeline = LibrarySearchPipeline(
            str(tmp_path / "knowledge_bases"),
            config=LibrarySearchConfig(),
        )
        pipeline._figure_candidate_set = lambda *_args: FigureCandidateSet(
            candidates=(candidate,),
            candidate_count=1,
        )
        result = asyncio.run(
            pipeline._retrieve_figures(
                query="解释图像",
                storage_dir=tmp_path,
                sources=[],
                ledger=JudgeLedger(
                    WeirdReasonJudge(),
                    request_budget=48,
                ),
                config=LibrarySearchConfig(),
            )
        )
        assert result["figure_selection"]["status"] == "degraded"
        assert result["figure_selection"]["reason"] == "unavailable"

    def test_explicit_references_ignore_visual_block_captions(self) -> None:
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name="mineru", version="2"),
            source=SourceIdentity(
                source_hash="j" * 64,
                parser_signature="sig",
                engine="mineru",
                file_name="book.pdf",
            ),
            locator_kind="page",
            page_count=1,
            pages=[
                TmPage(
                    page_index=0,
                    page_label="1",
                    visual_status="present",
                    blocks=[
                        TmBlock(
                            block_id="p0-b0",
                            kind="text",
                            text="正文说明如图1-1所示。",
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b1",
                            kind="image",
                            caption=["图1-1 图像图注"],
                            image_path=None,
                            origin="mineru",
                        ),
                        TmBlock(
                            block_id="p0-b2",
                            kind="table",
                            caption=["表1-1 表格图注"],
                            image_path=None,
                            origin="mineru",
                        ),
                    ],
                )
            ],
            derivations={
                "search_view": DerivationRule(name="search_view", version="1")
            },
        )
        page = PageTextBuilder().build(document)[0]
        content, block_ids, reference_text = TmBlocksChunker().chunks(
            page,
            include_reference=True,
        )[0]
        assert "图1-1 图像图注" not in reference_text
        assert "表1-1 表格图注" not in reference_text

        class Reader:
            def __init__(self) -> None:
                self.references = []

            def labels(self, _document_key, _source_hash, references):
                self.references.extend(references)
                return [
                    {
                        "asset_id": "k" * 64,
                        "document_key": "book.pdf",
                        "source_hash": "j" * 64,
                        "file_name": "book.pdf",
                        "kind": "image",
                        "figure_label": "图 1-1",
                        "caption": "图1-1 图像图注",
                        "page_context": "正文说明如图1-1所示。",
                        "page": 1,
                        "page_index": 0,
                        "block_id": "p0-b1",
                        "block_order": 1,
                    }
                ]

            def block_ids(self, *_args):
                return []

            def page_window(self, *_args):
                return []

        reader = Reader()
        result = FigureCandidateBuilder().build(
            [
                {
                    "document_key": "book.pdf",
                    "source_digest": "j" * 64,
                    "chunk_id": "chunk",
                    "block_ids": block_ids,
                    "text": content,
                    "reference_text": reference_text,
                    "page_index": 0,
                }
            ],
            reader,
        )
        assert ("figure", "1-1") in reader.references
        assert ("table", "1-1") not in reader.references
        assert len(result.candidates) == 1
        assert result.candidates[0].visual_kind == "image"

    def test_missing_block_ids_strips_line_start_captions(self) -> None:
        class Reader:
            def __init__(self) -> None:
                self.references = []

            def labels(self, _document_key, _source_hash, references):
                self.references.extend(references)
                return []

            def block_ids(self, *_args):
                return []

            def page_window(self, *_args):
                return []

        reader = Reader()
        FigureCandidateBuilder().build(
            [
                {
                    "document_key": "book.pdf",
                    "source_digest": "l" * 64,
                    "chunk_id": "chunk",
                    "block_ids": [],
                    "text": (
                        "图1-1 图注行\n"
                        "正文引用图2-2，见表3-3"
                    ),
                }
            ],
            reader,
        )
        assert ("figure", "1-1") not in reader.references
        assert ("figure", "2-2") in reader.references
        assert ("table", "3-3") in reader.references
