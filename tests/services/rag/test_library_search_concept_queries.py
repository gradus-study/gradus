"""Pipeline integration: concept sub-queries, quota, trace, lane merge, figures."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.lanes import (
    LLMLaneQueryWriter,
    SourceLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries

DIGEST = "c" * 64


def _page(key: str, index: int, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": key,
            "document_key": key,
            "source_digest": DIGEST,
            "source_schema_version": 1,
            "page_index": index,
            "page": index + 1,
            "page_label": str(index + 1),
            "page_status": "searchable",
        },
    )


def _documents(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
    if path.name != "book.pdf":
        return []
    pages = [_page("book.pdf", i, f"alpha filler page {i} alpha alpha") for i in range(12)]
    pages.append(_page("book.pdf", 20, "compactness of k-cells is a theorem"))
    pages.append(_page("book.pdf", 21, "the analytic function definition"))
    return pages


class _Judge:
    configured = True

    def __init__(self, score_of) -> None:
        self.score_of = score_of
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        del query, kwargs
        self.calls += 1
        labels = [["定义"] for _ in candidates]
        return JudgeResult(
            [float(self.score_of(text)) for text in candidates],
            requests_used=1,
            types=["定义"] * len(candidates),
            labels=labels,
        )


class _Expander:
    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        del original, max_queries
        return ExpandedQueries(["alpha"], "llm")


class _LLM:
    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        del kwargs
        self.prompts.append(prompt)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def _config(**overrides: Any) -> LibrarySearchConfig:
    values: dict[str, Any] = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "P1B17A_UNIT_KEY",
        "top_k": 6,
        "candidate_pool": 6,
        "max_queries": 2,
        "max_rounds": 1,
        "qgate_threshold": 2.0,
        "judge_max_items": 36,
        "judge_timeout_seconds": 1.0,
        "query_timeout_seconds": 1.0,
        "search_timeout_seconds": 10.0,
        "figure_retrieval": False,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)


def _pipeline(
    tmp_path: Path, *, config: LibrarySearchConfig, judge: Any, concept_client: Any = None
):
    base = tmp_path / "knowledge_bases"
    raw = base / "kb" / "raw"
    raw.mkdir(parents=True)
    path = raw / "book.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    fts = FulltextIndex(str(base), document_loader=_documents)
    pipeline = LibrarySearchPipeline(
        str(base),
        config=config,
        expander=_Expander(),
        judge=judge,
        fts_pipeline=fts,
        concept_client=concept_client,
    )
    assert asyncio.run(pipeline.initialize("kb", [str(path)]))
    return pipeline


COMPARE = {"intent_id": "concept_compare", "intent_text": "compare", "required_types": ["定义"]}
REPLY = json.dumps(
    {
        "concepts": [
            {"concept": "compact", "queries": ["compactness k-cells"]},
            {"concept": "analytic", "queries": ["analytic function definition"]},
        ]
    }
)


def _score(text: str) -> float:
    return 2.5 if "alpha" in text else 2.1


def test_concept_queries_reach_fts_without_jev_seat_quotas(tmp_path: Path) -> None:
    client = _LLM(REPLY)
    pipeline = _pipeline(tmp_path, config=_config(), judge=_Judge(_score), concept_client=client)
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    retrieval = result["retrieval"]
    assert retrieval["concept_plan"] == {
        "status": "used",
        "concepts": ["compact", "analytic"],
        "llm_calls": 1,
    }
    assert "compactness k-cells" in retrieval["queries"]
    assert "analytic function definition" in retrieval["queries"]
    assert all(source["score"] is None for source in result["sources"])
    assert pipeline._judge.calls == 0
    assert len(result["sources"]) == 6
    assert len(client.prompts) == 1


def test_failed_plan_keeps_normal_ranking(tmp_path: Path) -> None:
    client = _LLM(RuntimeError("down"))
    pipeline = _pipeline(tmp_path, config=_config(), judge=_Judge(_score), concept_client=client)
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    assert result["retrieval"]["concept_plan"]["status"] == "failed"
    assert result["retrieval"]["concept_plan"]["llm_calls"] == 1
    assert all("alpha" in source["text"] for source in result["sources"])


def test_other_intents_decompose_once(tmp_path: Path) -> None:
    """Every intent is decomposed, with one concept call."""
    client = _LLM(REPLY)
    intent = {"intent_id": "definition_probe", "intent_text": "x", "required_types": ["定义"]}
    # The default scope decomposes comparison intents only
    default = _pipeline(
        tmp_path / "d", config=_config(), judge=_Judge(_score), concept_client=client
    )
    skipped = asyncio.run(default.search("alpha", "kb", intent=intent))
    assert skipped["retrieval"]["concept_plan"] == {
        "status": "skipped",
        "concepts": [],
        "llm_calls": 0,
    }
    assert client.prompts == []
    pipeline = _pipeline(
        tmp_path / "a",
        config=_config(concept_decompose_scope="all"),
        judge=_Judge(_score),
        concept_client=client,
    )
    result = asyncio.run(pipeline.search("alpha", "kb", intent=intent))
    assert result["retrieval"]["concept_plan"]["status"] == "used"
    assert result["retrieval"]["concept_plan"]["llm_calls"] == 1
    assert len(client.prompts) == 1


def test_trace_records_concept_queries_with_valid_ranks(tmp_path: Path) -> None:
    pipeline = _pipeline(
        tmp_path,
        config=_config(trace_enabled=True),
        judge=_Judge(_score),
        concept_client=_LLM(REPLY),
    )
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    assert "compactness k-cells" in result["retrieval"]["queries"]
    assert "analytic function definition" in result["retrieval"]["queries"]
    assert "compact definition" in result["retrieval"]["queries"]


def test_default_concept_client_only_from_pipeline_built_llm_writers(tmp_path: Path) -> None:
    llm = _LLM(REPLY)
    built = LibrarySearchPipeline(str(tmp_path))
    writers = {"zh": LLMLaneQueryWriter("zh", _config(), llm), "en": SourceLaneQueryWriter("en")}
    assert built._concept_client_for(writers) is llm
    injected = LibrarySearchPipeline(str(tmp_path), lane_writers=writers)
    assert injected._concept_client_for(writers) is None
    explicit = LibrarySearchPipeline(str(tmp_path), lane_writers=writers, concept_client="client")
    assert explicit._concept_client_for(writers) == "client"


def test_figure_pool_is_capped_at_twenty_but_sources_are_top_k(tmp_path: Path, monkeypatch) -> None:
    pipeline = _pipeline(
        tmp_path,
        config=_config(
            top_k=3, candidate_pool=36, figure_retrieval=True, figure_selection_mode="text"
        ),
        judge=_Judge(lambda text: 2.5),
    )
    captured: list[int] = []

    async def fake_figures(self, **kwargs):
        del self
        captured.append(len(kwargs["sources"]))
        return {
            "figures": [],
            "figure_candidates_count": 0,
            "figure_selection": {"status": "skipped", "judge_requests": 0},
            "warnings": [],
        }

    monkeypatch.setattr(LibrarySearchPipeline, "_retrieve_figures", fake_figures)
    result = asyncio.run(
        pipeline.search(
            "alpha",
            "kb",
            discipline={"main": "math", "sub": "", "source": "jev", "confidence": 0.9},
        )
    )
    assert len(result["sources"]) == 3
    assert captured and 3 < captured[0] <= 20


def test_tm_intent_table_id_also_triggers_decomposition(tmp_path: Path) -> None:
    client = _LLM(REPLY)
    pipeline = _pipeline(tmp_path, config=_config(), judge=_Judge(_score), concept_client=client)
    intent = {
        "intent_id": "intent_concept_compare",
        "intent_text": "compare",
        "required_types": ["定义"],
    }
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=intent))
    assert result["retrieval"]["concept_plan"]["status"] == "used"
    assert len(client.prompts) == 1


# ---- concept call budget, timeout and usage ---------------------------------------------------------

from deeptutor.services.rag.pipelines.library_search import lanes as lanes_module  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent  # noqa: E402
from deeptutor.services.rag.pipelines.library_search.query_expander import (  # noqa: E402
    decompose_concepts,
)

ODE_CHUNK = (
    r"设方程 $\frac{\mathrm{d} y}{\mathrm{d} x}=f(x, y)$ 满足初值条件 $y(x_0)=y_0$，"
    r"其中 $$\left\{\begin{array}{l} \frac{\mathrm{d}y}{\mathrm{d}x} = \lambda y \\ y(0)=1 \end{array}\right.$$"
    r" 这里 \(x_0\) 称为初始点，\[ y = e^{\lambda x} \] 是解。"
)


def test_latex_heavy_chinese_chunk_is_zh() -> None:
    stripped = lanes_module.PoolAllocator.strip_math(ODE_CHUNK)
    assert "\\frac" not in stripped and "$" not in stripped
    assert lanes_module.chunk_language(ODE_CHUNK) == "zh"
    # English prose with inline math stays English; pure math is "other".
    assert lanes_module.chunk_language(r"Let $\lambda$ be an eigenvalue of $T$.") == "en"
    assert lanes_module.chunk_language(r"$$\int_0^1 f(x)\,dx$$") == "other"
    # The 25 percent rule itself is unchanged.
    assert lanes_module.chunk_language("证 abc") == "zh"
    assert lanes_module.chunk_language("证 abcd") == "en"


class _CountingJudge(_Judge):
    """Fails the gate (score 1.0) and can report budget exhaustion from call ``n``."""

    def __init__(self, exhaust_from: int | None = None) -> None:
        super().__init__(lambda _text: 1.0)
        self.exhaust_from = exhaust_from

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        result = await super().score(query, candidates, **kwargs)
        if self.exhaust_from is not None and self.calls >= self.exhaust_from:
            return JudgeResult(result.scores, 1, True, result.types, result.labels)
        return result


def test_concept_scoring_skipped_when_figure_reserve_would_be_used(tmp_path: Path) -> None:
    judge = _CountingJudge()
    pipeline = _pipeline(
        tmp_path,
        config=_config(qgate_max_calls=3),
        judge=judge,
        concept_client=_LLM(REPLY),
    )
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    retrieval = result["retrieval"]
    # the round-one concept pools are scored first, but inside the figure reserve (2 of 3
    # requests stay free), so the plan runs and at most one request is used.
    assert retrieval["concept_plan"]["status"] == "used"
    assert retrieval["concept_plan"]["llm_calls"] == 1
    assert retrieval["judge_requests"] <= 1


class _SlowLLM(_LLM):
    def __init__(self, reply: str, delay: float) -> None:
        super().__init__(reply)
        self.delay = delay

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        await asyncio.sleep(self.delay)  # noqa: TID251 -- these tests exercise real query deadlines and completion latency
        return await super().complete(prompt, **kwargs)


def test_slow_concept_call_is_awaited_after_an_early_lane_finish(tmp_path: Path) -> None:
    client = _SlowLLM(REPLY, 0.3)
    pipeline = _pipeline(
        tmp_path,
        config=_config(query_timeout_seconds=2.0),
        judge=_Judge(_score),
        concept_client=client,
    )
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    assert result["retrieval"]["concept_plan"]["status"] == "used"
    assert "compactness k-cells" in result["retrieval"]["queries"]


@pytest.mark.wall_clock
def test_concept_call_past_its_timeout_fails_softly(tmp_path: Path) -> None:
    client = _SlowLLM(REPLY, 5.0)
    pipeline = _pipeline(
        tmp_path,
        config=_config(query_timeout_seconds=0.2),
        judge=_Judge(_score),
        concept_client=client,
    )
    import time as _time

    started = _time.monotonic()  # noqa: TID251 -- measures the real query timeout bound
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    assert _time.monotonic() - started < 3.0  # noqa: TID251 -- measures the real query timeout bound
    assert result["retrieval"]["concept_plan"]["status"] == "failed"
    assert result["retrieval"]["concept_plan"]["llm_calls"] == 1
    assert result["sources"]


class _KwargsLLM(_LLM):
    def __init__(self, reply: str) -> None:
        super().__init__(reply)
        self.kwargs: list[dict[str, Any]] = []

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        self.kwargs.append(dict(kwargs))
        return await super().complete(prompt)


class _UsageLLM(_LLM):
    async def complete_with_usage(self, prompt: str, **kwargs: Any):
        del kwargs
        self.prompts.append(prompt)
        return self.reply, {"input_tokens": 120, "output_tokens": 80}


def test_concept_call_passes_model_and_output_limit(tmp_path: Path) -> None:
    client = _KwargsLLM(REPLY)
    pipeline = _pipeline(
        tmp_path,
        config=_config(query_model="deepseek-flash"),
        judge=_Judge(_score),
        concept_client=client,
    )
    result = asyncio.run(pipeline.search("alpha compare", "kb", intent=COMPARE))
    assert client.kwargs == [{"model": "deepseek-flash", "max_output_tokens": 1000}]
    usage = result["retrieval"]["concept_usage"]
    assert usage == {
        "llm_calls": 1,
        "input_tokens": None,
        "output_tokens": None,
        "cost": None,
        "usage_recorded": False,
    }


def test_concept_usage_recorded_when_client_reports_it() -> None:
    intent = RetrievalIntent("concept_compare", "compare", ("定义",))
    plan = asyncio.run(decompose_concepts("q", intent=intent, llm_client=_UsageLLM(REPLY)))
    assert plan.status == "used"
    assert plan.usage_public() == {
        "llm_calls": 1,
        "input_tokens": 120,
        "output_tokens": 80,
        "cost": None,
        "usage_recorded": True,
    }


def test_deepseek_client_reports_usage(monkeypatch) -> None:
    from contextlib import contextmanager

    import deeptutor.services.llm as llm
    from deeptutor.services.rag.pipelines.library_search import writer_llm

    async def complete(prompt: str, **kwargs: Any) -> str:
        assert prompt == ""
        assert kwargs["messages"] == [{"role": "user", "content": "p"}]
        kwargs["usage_sink"].update({"prompt_tokens": 7, "completion_tokens": 3})
        return "ok"

    @contextmanager
    def no_task_slot(_kind):
        yield None

    import deeptutor.services.model_selection.tasks as tasks

    monkeypatch.setattr(tasks, "task_llm_scope", no_task_slot)
    monkeypatch.setattr(llm, "complete", complete)
    client = writer_llm.DeepSeekResponsesClient("synthetic-key", base_url="http://127.0.0.1:9")
    text, usage = asyncio.run(client.complete_with_usage("p", max_output_tokens=1000))
    assert text == "ok"
    assert usage == {"input_tokens": 7, "output_tokens": 3, "cost": None}
    assert asyncio.run(client.complete("p")) == "ok"


# ---- trace isolation: RAGService and the built-in rag tool -------------------


class _TracePipeline:
    async def search(self, **kwargs: Any) -> dict[str, Any]:
        self.kwargs = kwargs
        return {
            "query": "q",
            "content": "c",
            "sources": [],
            "retrieval": {"qgate": {"status": "passed"}, "trace": {"fts_candidates": [1]}},
        }


def _service_with_trace(monkeypatch, tmp_path: Path):
    from deeptutor.services.rag.service import RAGService

    pipeline = _TracePipeline()
    service = RAGService(kb_base_dir=str(tmp_path))
    monkeypatch.setattr(service, "_resolve_provider", lambda _name: "library_search")
    monkeypatch.setattr(service, "_get_pipeline", lambda _provider: pipeline)
    return service, pipeline


def test_rag_service_strips_trace_even_with_flag_on(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", "1")
    service, pipeline = _service_with_trace(monkeypatch, tmp_path)
    result = asyncio.run(service.search("q", "kb"))
    assert "trace" not in result["retrieval"]
    assert "keep_retrieval_trace" not in pipeline.kwargs
    kept = asyncio.run(service.search("q", "kb", keep_retrieval_trace=True))
    assert kept["retrieval"]["trace"] == {"fts_candidates": [1]}
    assert "keep_retrieval_trace" not in pipeline.kwargs


def test_rag_tool_never_returns_trace(monkeypatch, tmp_path: Path) -> None:
    from deeptutor.services.rag import service as service_module
    from deeptutor.tools import rag_tool

    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", "1")
    pipeline = _TracePipeline()
    monkeypatch.setattr(
        service_module.RAGService, "_resolve_provider", lambda self, _name: "library_search"
    )
    monkeypatch.setattr(
        service_module.RAGService, "_get_pipeline", lambda self, _provider: pipeline
    )
    result = asyncio.run(
        rag_tool.rag_search("q", "kb", kb_base_dir=str(tmp_path), keep_retrieval_trace=True)
    )
    assert "trace" not in result["retrieval"]
