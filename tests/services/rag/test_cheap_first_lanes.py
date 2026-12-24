# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import re
import time
from typing import Any

import pytest

from deeptutor.services.rag.hybrid.search import _lanes, _query_languages, _run_queries
from deeptutor.services.rag.pipelines.cheap_first import lanes as lanes_module
from deeptutor.services.rag.pipelines.cheap_first import language as language_module
from deeptutor.services.rag.pipelines.cheap_first import query_expander, writer_llm
from deeptutor.services.rag.pipelines.cheap_first.config import CheapFirstConfig
from deeptutor.services.rag.pipelines.cheap_first.intent import ChunkType, RetrievalIntent
from deeptutor.services.rag.pipelines.cheap_first.judge import (
    JudgeResult,
)
from deeptutor.services.rag.pipelines.cheap_first.lanes import (
    ExpanderLaneAdapter,
    LaneFeedback,
    LaneProposal,
    LaneQuery,
    LaneQueryWriter,
    LaneState,
    LanguageLane,
    LLMLaneQueryWriter,
    QueryFeedback,
    SourceLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.cheap_first.language import (
    QueryText,
    SpanKind,
    SpanSplitter,
    ValidatedQuery,
)
from deeptutor.services.rag.pipelines.cheap_first.pipeline import CheapFirstPipeline
from deeptutor.services.rag.pipelines.cheap_first.query_expander import ExpandedQueries
from deeptutor.services.rag.pipelines.tm_fts import storage
from deeptutor.services.rag.pipelines.tm_fts.pipeline import TmFtsPipeline

_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_DIGEST = "a" * 64


def _config(**overrides: object) -> CheapFirstConfig:
    values = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "TEST_JEV_KEY",
        "top_k": 5,
        "candidate_pool": 24,
        "max_queries": 4,
        "max_rounds": 2,
        "qgate_threshold": 1.0,
        "qgate_max_calls": 48,
        "judge_max_items": 24,
        "judge_timeout_seconds": 1.0,
        "query_timeout_seconds": 1.0,
        "search_timeout_seconds": 10.0,
    }
    values.update(overrides)
    return CheapFirstConfig(**values)  # type: ignore[arg-type]


class _RoundWriter(LaneQueryWriter):
    def __init__(self, language: str, rounds: dict[int, list[str]]) -> None:
        self.language = language
        self.rounds = rounds
        self.calls: list[tuple[int, list[LaneQuery], LaneFeedback | None]] = []
        self.entered: list[tuple[str, float]] = []
        self.exited: list[tuple[str, float]] = []

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: list[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
    ) -> LaneProposal:
        del question
        self.entered.append((self.language, time.monotonic()))
        self.calls.append((round_no, list(used), feedback))
        await asyncio.sleep(0.03)
        self.exited.append((self.language, time.monotonic()))
        return LaneProposal(self.rounds.get(round_no, [])[:limit], "llm")


class _SlowRoundWriter(_RoundWriter):
    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: list[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
    ) -> LaneProposal:
        del used, feedback
        self.entered.append((self.language, time.monotonic()))
        await asyncio.sleep(0.06)
        self.exited.append((self.language, time.monotonic()))
        values = self.rounds.get(round_no, [])
        return LaneProposal(values[:limit], "llm")


class _CandidateExecutor:
    def __init__(self, mapping: dict[str, float] | None = None) -> None:
        self.mapping = mapping or {}
        self.queries: list[str] = []

    async def execute(self, query: str) -> list[dict[str, Any]]:
        self.queries.append(query)
        score = self.mapping.get(query, 1.0)
        content = f"{query} evidence"
        return [
            {
                "_key": ("doc.md", "section", None, "section", query),
                "file_name": "doc.md",
                "document_key": "doc.md",
                "source_digest": _DIGEST,
                "page": None,
                "page_index": None,
                "page_label": None,
                "section": "section",
                "locator_kind": "section",
                "content": content,
                "snippet": content,
                "score": score,
                "bm25_score": score,
                "query_variant": query,
                "_query_variants": [query],
                "_query_languages": [],
                "_query_language_sources": {},
                "_first_index": 0,
            }
        ]


class _Judge:
    configured = True

    def __init__(self, score_fn) -> None:  # noqa: ANN001
        self.score_fn = score_fn
        self.calls: list[list[str]] = []
        self.max_requests: list[int] = []

    def is_configured(self) -> bool:
        return True

    async def score(
        self,
        _query: str,
        candidates: list[str],
        *,
        max_requests: int | None = None,
        **_kwargs,
    ) -> JudgeResult:
        self.calls.append(list(candidates))
        self.max_requests.append(int(max_requests or 0))
        values = self.score_fn(candidates)
        if isinstance(values, Exception):
            raise values
        return JudgeResult(list(values), requests_used=1)


def _row(query: str, *, score: float = 1.0, key: str | None = None) -> dict[str, Any]:
    stable_key = key or query
    content = f"{stable_key} evidence"
    return {
        "_key": ("doc.md", "section", None, "section", stable_key),
        "file_name": "doc.md",
        "document_key": "doc.md",
        "source_digest": _DIGEST,
        "page": None,
        "page_index": None,
        "page_label": None,
        "section": "section",
        "locator_kind": "section",
        "content": content,
        "snippet": content,
        "score": score,
        "bm25_score": score,
        "query_variant": query,
        "_query_variants": [query],
        "_query_languages": [],
        "_query_language_sources": {},
        "_first_index": 0,
    }


def _run_lanes(
    original: str,
    writers: dict[str, LaneQueryWriter],
    executor: Any,
    *,
    config: CheapFirstConfig | None = None,
) -> dict[str, LaneState]:
    """Write and run the queries of one question as the knowledge base search does."""
    question = QueryText(original)
    config = config or _config()
    lanes = _lanes(_query_languages(question, config, []), writers, question, config, intent=None)
    asyncio.run(_run_queries(lanes, executor, time.monotonic() + 10))
    return {lane.language: lane.state for lane in lanes}


def test_query_limit_is_shared_by_the_two_lanes() -> None:
    zh = _RoundWriter("zh", {1: ["特征值甲", "特征值乙", "特征值丙"]})
    en = _RoundWriter("en", {1: ["eigenvalue one", "eigenvalue two", "eigenvalue three"]})
    executor = _CandidateExecutor()
    states = _run_lanes("特征值 eigenvalue", {"zh": zh, "en": en}, executor)
    assert len(executor.queries) == 4
    assert {language: len(state.trace) for language, state in states.items()} == {"zh": 2, "en": 2}


def test_lane_writers_enter_and_exit_concurrently() -> None:
    zh = _SlowRoundWriter("zh", {1: []})
    en = _SlowRoundWriter("en", {1: []})
    _run_lanes("特征值 eigenvalue", {"zh": zh, "en": en}, _CandidateExecutor())
    assert max(zh.entered[0][1], en.entered[0][1]) < min(zh.exited[0][1], en.exited[0][1])


def test_a_query_that_already_ran_is_not_executed_again() -> None:
    lane = LanguageLane(
        "zh",
        _RoundWriter("zh", {1: ["特征值"], 2: ["特征值"]}),
        QueryText("特征值"),
        per_round_limit=2,
    )
    executor = _CandidateExecutor()

    async def run() -> Any:
        assert await lane.generate_round(1, executor, None) is not None
        return await lane.generate_round(2, executor, None)

    assert asyncio.run(run()) is None
    assert executor.queries == ["特征值"]


def test_lane_guard_drops_a_final_string_that_crosses_language() -> None:
    class ReplacingWriter(_RoundWriter):
        @property
        def replaces_source_render(self) -> bool:
            return True

    class PermissiveValidator:
        warnings: list[str] = []

        def validate(self, candidate: str) -> ValidatedQuery:
            return ValidatedQuery(candidate, ())

    lane = LanguageLane(
        "en",
        ReplacingWriter("en", {1: ["eigenvalue 特征值"]}),
        QueryText("特征值 eigenvalue"),
        per_round_limit=2,
    )
    lane.validator = PermissiveValidator()  # type: ignore[assignment]
    executor = _CandidateExecutor()
    assert asyncio.run(lane.generate_round(1, executor, None)) is None
    assert executor.queries == []
    assert "isolation_guard:en" in lane.state.warnings


def test_later_round_prompt_carries_the_hit_counts_of_earlier_queries() -> None:
    class PromptCapture:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete(self, prompt: str, **_kwargs) -> str:
            self.prompts.append(prompt)
            return '{"queries": ["矩阵"]}'

    client = PromptCapture()
    writer = LLMLaneQueryWriter("zh", _config(), client)
    asyncio.run(
        writer.propose(
            QueryText("特征值"),
            round_no=2,
            used=[LaneQuery("zh", "特征值", frozenset({"llm"}), 1)],
            feedback=LaneFeedback((QueryFeedback("特征值", 1, 0.2),)),
            limit=2,
        )
    )
    assert "hits" in client.prompts[0]


def test_max_queries_one_runs_only_the_primary_lane() -> None:
    zh = _RoundWriter("zh", {1: ["矩阵"]})
    en = _RoundWriter("en", {1: ["matrix"]})
    executor = _CandidateExecutor()
    states = _run_lanes(
        "特征值", {"zh": zh, "en": en}, executor, config=_config(max_queries=1)
    )
    assert list(states) == ["zh"]
    assert executor.queries and all(_HAN.search(query) for query in executor.queries)


def test_source_render_is_omitted_when_lane_has_no_language_content() -> None:
    executor = _CandidateExecutor()
    states = _run_lanes(
        "矩阵 A 的特征值",
        {"zh": SourceLaneQueryWriter("zh"), "en": SourceLaneQueryWriter("en")},
        executor,
    )
    assert executor.queries == ["矩阵 A 的特征值"]
    assert states["zh"].trace[0]["sources"] == ["source"]
    assert states["en"].trace == []


def test_a_cancelled_round_marks_its_unfinished_queries_cancelled() -> None:
    class SlowExecutor(_CandidateExecutor):
        async def execute(self, query: str) -> list[dict[str, Any]]:
            self.queries.append(query)
            await asyncio.sleep(10)
            return []

    lane = LanguageLane(
        "zh", SourceLaneQueryWriter("zh"), QueryText("特征值"), per_round_limit=2
    )

    async def run() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(lane.generate_round(1, SlowExecutor(), None), 0.05)

    asyncio.run(run())
    assert [entry["status"] for entry in lane.state.trace] == ["cancelled"]


def test_expander_adapter_is_called_once_per_round_and_splits_mixed_queries() -> None:
    class Expander:
        def __init__(self) -> None:
            self.calls = 0

        async def expand(self, _original: str, *, max_queries: int) -> ExpandedQueries:
            del max_queries
            self.calls += 1
            return ExpandedQueries(
                ["特征值 eigenvalue", "矩阵A"],
                "llm",
            )

    expander = Expander()
    adapter = ExpanderLaneAdapter(expander, _config())
    zh = adapter.for_language("zh")
    en = adapter.for_language("en")

    async def run():
        return await asyncio.gather(
            zh.propose(
                QueryText("特征值 eigenvalue"),
                round_no=1,
                used=[],
                feedback=None,
                limit=2,
            ),
            en.propose(
                QueryText("特征值 eigenvalue"),
                round_no=1,
                used=[],
                feedback=None,
                limit=2,
            ),
        )

    zh_result, en_result = asyncio.run(run())
    assert expander.calls == 1
    assert "特征值" in zh_result.queries
    assert "eigenvalue" in en_result.queries
    assert all(not _HAN.search(value) for value in en_result.queries)


def _build_pipeline(
    tmp_path: Path,
    *,
    config: CheapFirstConfig,
    writers: dict[str, LaneQueryWriter],
    judge: _Judge,
) -> CheapFirstPipeline:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "source.md"
    source.write_text(
        "# Source\n\n特征值 eigenvalue matrix conformal 共形映射.",
        encoding="utf-8",
    )
    fts = TmFtsPipeline(str(base))
    assert asyncio.run(fts.initialize("books", [str(source)]))
    return CheapFirstPipeline(
        str(base),
        config=config,
        lane_writers=writers,
        judge=judge,
        fts_pipeline=fts,
    )


def test_real_pipeline_spy_records_language_clean_fts_queries(
    tmp_path: Path,
    monkeypatch,
) -> None:
    queries: list[str] = []
    original = storage.search_database

    def spy(db_path, query, **kwargs):  # noqa: ANN001
        queries.append(query)
        return original(db_path, query, **kwargs)

    monkeypatch.setattr(storage, "search_database", spy)
    pipeline = _build_pipeline(
        tmp_path,
        config=_config(max_rounds=1),
        writers={
            "zh": _RoundWriter("zh", {1: ["特征值 eigenvalue"]}),
            "en": _RoundWriter("en", {1: ["eigenvalue 特征值"]}),
        },
        judge=_Judge(lambda rows: [0.2 for _ in rows]),
    )
    result = asyncio.run(pipeline.search("设$\\lambda$为特征值 eigenvalue", "books"))
    assert result["retrieval"]["lanes"]
    for query in queries:
        spans = SpanSplitter().split(query)
        assert not (
            any(span.kind is SpanKind.HAN for span in spans)
            and any(span.kind is SpanKind.EN for span in spans)
        )
    assert any(r"\lambda" in query for query in queries)


def test_real_pipeline_formula_warning_and_language_metadata(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(storage, "search_database", lambda *_args, **_kwargs: [])
    pipeline = _build_pipeline(
        tmp_path,
        config=_config(max_rounds=1),
        writers={
            "zh": SourceLaneQueryWriter("zh"),
            "en": SourceLaneQueryWriter("en"),
        },
        judge=_Judge(lambda rows: [0.2 for _ in rows]),
    )
    result = asyncio.run(pipeline.search("x^2+1=0", "books"))
    retrieval = result["retrieval"]
    assert retrieval["omitted_languages"] == ["zh"]
    assert "neutral_only" in retrieval["query_warnings"]
    assert retrieval["lanes"][0]["queries"][0]["query"] == "x^2+1=0"


def test_llm_writer_failure_keeps_the_source_render_in_the_pipeline(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class BrokenClient:
        async def complete(self, *_args, **_kwargs):
            raise RuntimeError("synthetic writer failure")

    monkeypatch.setattr(storage, "search_database", lambda *_args, **_kwargs: [])
    config = _config(max_rounds=1)
    client = BrokenClient()
    pipeline = _build_pipeline(
        tmp_path,
        config=config,
        writers={
            "zh": LLMLaneQueryWriter("zh", config, client),
            "en": LLMLaneQueryWriter("en", config, client),
        },
        judge=_Judge(lambda rows: [0.2 for _ in rows]),
    )
    result = asyncio.run(pipeline.search("eigenvalue", "books"))
    lanes = {lane["language"]: lane for lane in result["retrieval"]["lanes"]}
    assert lanes["en"]["queries"][0]["query"] == "eigenvalue"
    assert lanes["en"]["queries"][0]["sources"] == ["source"]
    assert "writer_failed:RuntimeError" in lanes["en"]["warnings"]
    assert lanes["zh"]["gate"]["status"] == "no_query"
    assert "zh" in result["retrieval"]["missing_languages"]


def test_schema_error_in_one_lane_returns_pipeline_error_and_cancels_sibling(
    tmp_path: Path,
    monkeypatch,
) -> None:
    started = time.monotonic()

    def fail(*_args, **_kwargs):
        raise storage.FtsSchemaMismatch("old schema")

    monkeypatch.setattr(storage, "search_database", fail)
    pipeline = _build_pipeline(
        tmp_path,
        config=_config(search_timeout_seconds=5.0),
        writers={
            "zh": _SlowRoundWriter("zh", {1: ["特征值"]}),
            "en": _SlowRoundWriter("en", {1: ["eigenvalue"]}),
        },
        judge=_Judge(lambda rows: [0.2 for _ in rows]),
    )
    result = asyncio.run(pipeline.search("特征值 eigenvalue", "books"))
    assert result["error_type"] == "fts_schema_mismatch"
    assert time.monotonic() - started < 2.0


def _deadline_timeout_result(
    tmp_path: Path,
    monkeypatch,
    *,
    score: float,
    intent: RetrievalIntent | None = None,
    chunk_type: str | None = None,
):
    class IntentRoundWriter(LaneQueryWriter):
        async def propose(
            self,
            question: QueryText,
            *,
            round_no: int,
            used: list[LaneQuery],
            feedback: LaneFeedback | None,
            limit: int,
            intent: RetrievalIntent | None = None,
        ) -> LaneProposal:
            del question, used, feedback, limit, intent
            await asyncio.sleep(0.03)
            return LaneProposal(
                ["特征值"] if round_no == 1 else [],
                "llm",
            )

    class SlowWriter(LaneQueryWriter):
        async def propose(
            self,
            question: QueryText,
            *,
            round_no: int,
            used: list[LaneQuery],
            feedback: LaneFeedback | None,
            limit: int,
            intent: RetrievalIntent | None = None,
        ) -> LaneProposal:
            del question, round_no, used, feedback, limit, intent
            await asyncio.sleep(10)
            return LaneProposal()

    class TypedJudge(_Judge):
        async def score(
            self,
            _query: str,
            candidates: list[str],
            *,
            max_requests: int | None = None,
            type_flags: list[bool] | None = None,
            **_kwargs,
        ) -> JudgeResult:
            self.calls.append(list(candidates))
            self.max_requests.append(int(max_requests or 0))
            flags = list(type_flags or [False] * len(candidates))
            return JudgeResult(
                [score for _candidate in candidates],
                requests_used=1,
                types=[chunk_type if flag else None for flag in flags],
            )

    monkeypatch.setattr(
        storage,
        "search_database",
        lambda _db_path, query, **_kwargs: (
            [_row("特征值", score=2.0, key="zh-partial")] if query == "特征值" else []
        ),
    )
    pipeline = _build_pipeline(
        tmp_path,
        config=_config(
            max_rounds=2,
            qgate_threshold=2.0,
            search_timeout_seconds=2.05,
        ),
        writers={
            "zh": IntentRoundWriter(),
            "en": SlowWriter(),
        },
        judge=TypedJudge(lambda _rows: []),
    )
    return asyncio.run(pipeline.search("特征值 eigenvalue", "books", intent=intent))


def test_timeout_without_intent_and_scored_1_5_stays_timeout_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    result = _deadline_timeout_result(tmp_path, monkeypatch, score=1.5)

    assert result["error_type"] == "search_timeout"
    assert result["sources"] == []


def test_timeout_with_intent_rejects_wrong_type_high_score(
    tmp_path: Path,
    monkeypatch,
) -> None:
    result = _deadline_timeout_result(
        tmp_path,
        monkeypatch,
        score=2.5,
        chunk_type=ChunkType.EXAMPLE,
        intent=RetrievalIntent(
            intent_id="explain_definition",
            required_types=(ChunkType.DEFINITION,),
        ),
    )

    assert result["error_type"] == "search_timeout"
    assert result["sources"] == []


def test_config_defaults_and_missing_deepseek_key_use_source_writers(
    monkeypatch,
) -> None:
    config = CheapFirstConfig.from_env({})
    assert config.query_provider == "deepseek"
    assert config.query_model == "deepseek-flash"
    assert config.query_reasoning_effort == "none"
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    pipeline = CheapFirstPipeline(config=config)
    writers, warnings = pipeline._lane_writer_map(config)
    assert {type(writer) for writer in writers.values()} == {SourceLaneQueryWriter}
    assert warnings == ["writer_unconfigured"]

    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-writer-key")
    writers, warnings = pipeline._lane_writer_map(config)
    assert warnings == []
    assert all(isinstance(writer, LLMLaneQueryWriter) for writer in writers.values())
    assert writers["zh"].llm_client is writers["en"].llm_client
    assert "synthetic-writer-key" not in repr(config)


def test_invalid_writer_configuration_never_uses_an_llm(
    monkeypatch,
) -> None:
    config = CheapFirstConfig.from_env(
        {
            "DEEPTUTOR_CHEAP_FIRST_QUERY_PROVIDER": "deep-tutor",
            "DEEPTUTOR_CHEAP_FIRST_QUERY_REASONING_EFFORT": "medium",
        }
    )
    assert config.query_provider == "invalid"
    assert config.query_reasoning_effort == "invalid"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-writer-key")

    pipeline = CheapFirstPipeline(config=config)
    writers, warnings = pipeline._lane_writer_map(config)
    assert {type(writer) for writer in writers.values()} == {SourceLaneQueryWriter}
    assert warnings == ["writer_provider_invalid", "writer_effort_invalid"]

    effort_only = CheapFirstConfig.from_env(
        {
            "DEEPTUTOR_CHEAP_FIRST_QUERY_PROVIDER": "deepseek",
            "DEEPTUTOR_CHEAP_FIRST_QUERY_REASONING_EFFORT": "medium",
        }
    )
    writers, warnings = pipeline._lane_writer_map(effort_only)
    assert {type(writer) for writer in writers.values()} == {SourceLaneQueryWriter}
    assert warnings == ["writer_effort_invalid"]


def test_new_language_and_lane_modules_keep_module_functions_small() -> None:
    for module in (
        language_module,
        lanes_module,
        query_expander,
        writer_llm,
    ):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        functions = [
            node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        assert len(functions) <= 5
        for function in functions:
            assert function.end_lineno is not None
            assert function.end_lineno - function.lineno + 1 <= 10
    for module in (language_module, lanes_module, writer_llm):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        for function in (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ):
            assert function.end_lineno is not None
            assert function.end_lineno - function.lineno + 1 <= 80

