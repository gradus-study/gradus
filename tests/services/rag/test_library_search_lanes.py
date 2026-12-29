# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import sqlite3
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("library_search")

from deeptutor.services.rag.pipelines.library_search import writer_llm
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType, RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import (
    JudgeResult,
)
from deeptutor.services.rag.pipelines.library_search.lanes import (
    ExpanderLaneAdapter,
    LaneFeedback,
    LaneProposal,
    LaneQuery,
    LaneQueryWriter,
    LanguageLane,
    LLMLaneQueryWriter,
    QueryFeedback,
    SourceLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import (
    QueryText,
    SpanKind,
    SpanSplitter,
)
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries

_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def _config(**overrides: object) -> LibrarySearchConfig:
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
    return LibrarySearchConfig(**values)  # type: ignore[arg-type]


class _RoundWriter(LaneQueryWriter):
    def __init__(
        self,
        language: str,
        rounds: dict[int, list[str]],
        events: list[tuple[str, str]] | None = None,
    ) -> None:
        self.language = language
        self.rounds = rounds
        self.calls: list[tuple[int, list[LaneQuery], LaneFeedback | None]] = []
        self.events = events if events is not None else []
        self.entered: list[str] = []
        self.exited: list[str] = []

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
        self.entered.append(self.language)
        self.events.append(("entered", self.language))
        self.calls.append((round_no, list(used), feedback))
        await asyncio.sleep(0)
        self.exited.append(self.language)
        self.events.append(("exited", self.language))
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
        self.entered.append(self.language)
        self.events.append(("entered", self.language))
        await asyncio.sleep(0)
        self.exited.append(self.language)
        self.events.append(("exited", self.language))
        values = self.rounds.get(round_no, [])
        return LaneProposal(values[:limit], "llm")


class _CandidateExecutor:
    def __init__(self, database) -> None:
        self.database = database
        self.queries: list[str] = []

    async def execute(self, query: str) -> list[dict[str, Any]]:
        self.queries.append(query)
        return storage.search_connection(self.database, query, top_k=5)


@pytest.fixture
def executor():
    database = storage.create_memory_database()
    try:
        yield _CandidateExecutor(database)
    finally:
        database.close()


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


def _run_lanes(
    tmp_path: Path,
    original: str,
    writers: dict[str, LaneQueryWriter],
    *,
    config: LibrarySearchConfig | None = None,
) -> dict[str, Any]:
    """Write and run the queries of one question as the knowledge base search does."""
    pipeline = _build_pipeline(
        tmp_path, config=config or _config(), writers=writers, judge=_Judge(lambda rows: [])
    )
    return asyncio.run(pipeline.search(original, "books"))["retrieval"]


def test_query_limit_is_shared_by_the_two_lanes(tmp_path) -> None:
    zh = _RoundWriter("zh", {1: ["特征值甲", "特征值乙", "特征值丙"]})
    en = _RoundWriter("en", {1: ["eigenvalue one", "eigenvalue two", "eigenvalue three"]})
    retrieval = _run_lanes(tmp_path, "特征值 eigenvalue", {"zh": zh, "en": en})
    assert len(retrieval["queries"]) == 4
    assert {lane["language"]: len(lane["queries"]) for lane in retrieval["lanes"]} == {
        "zh": 2,
        "en": 2,
    }


def test_lane_writers_enter_and_exit_concurrently(tmp_path) -> None:
    events: list[tuple[str, str]] = []
    zh = _SlowRoundWriter("zh", {1: []}, events)
    en = _SlowRoundWriter("en", {1: []}, events)
    _run_lanes(tmp_path, "特征值 eigenvalue", {"zh": zh, "en": en})
    assert [kind for kind, _language in events[:2]] == ["entered", "entered"]
    assert {language for _kind, language in events[:2]} == {"zh", "en"}
    assert all(kind == "exited" for kind, _language in events[2:])


def test_a_query_that_already_ran_is_not_executed_again(executor) -> None:
    lane = LanguageLane(
        "zh",
        _RoundWriter("zh", {1: ["特征值"], 2: ["特征值"]}),
        QueryText("特征值"),
        per_round_limit=2,
    )

    async def run() -> Any:
        assert await lane.generate_round(1, executor, None) is not None
        return await lane.generate_round(2, executor, None)

    assert asyncio.run(run()) is None
    assert executor.queries == ["特征值"]


def test_lane_drops_cross_language_words_before_executing(executor) -> None:
    class ReplacingWriter(_RoundWriter):
        @property
        def replaces_source_render(self) -> bool:
            return True

    lane = LanguageLane(
        "en",
        ReplacingWriter("en", {1: ["eigenvalue 特征值"]}),
        QueryText("特征值 eigenvalue"),
        per_round_limit=2,
    )
    assert asyncio.run(lane.generate_round(1, executor, None)) is not None
    assert executor.queries == ["eigenvalue"]
    assert "cross_language_dropped" in lane.state.warnings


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


def test_max_queries_one_runs_only_the_primary_lane(tmp_path) -> None:
    zh = _RoundWriter("zh", {1: ["矩阵"]})
    en = _RoundWriter("en", {1: ["matrix"]})
    retrieval = _run_lanes(tmp_path, "特征值", {"zh": zh, "en": en}, config=_config(max_queries=1))
    assert [lane["language"] for lane in retrieval["lanes"]] == ["zh"]
    assert retrieval["queries"] and all(_HAN.search(query) for query in retrieval["queries"])


def test_source_render_is_omitted_when_lane_has_no_language_content(tmp_path) -> None:
    retrieval = _run_lanes(
        tmp_path,
        "矩阵 A 的特征值",
        {"zh": SourceLaneQueryWriter("zh"), "en": SourceLaneQueryWriter("en")},
    )
    states = {lane["language"]: lane for lane in retrieval["lanes"]}
    assert retrieval["queries"] == ["矩阵 A 的特征值"]
    assert states["zh"]["queries"][0]["sources"] == ["source"]
    assert states["en"]["queries"] == []


def test_a_cancelled_round_marks_its_unfinished_queries_cancelled(tmp_path) -> None:
    from deeptutor.services.rag.pipelines.library_search.lanes import FtsQueryExecutor

    database = tmp_path / "locked.sqlite3"
    lock = storage.create_database(database)
    lock.execute("PRAGMA journal_mode=DELETE")
    lock.execute("BEGIN EXCLUSIVE")

    def search(_directory, *, queries, **kwargs):
        return storage.search_database(database, queries[0], top_k=5)

    executor = FtsQueryExecutor(search, storage_dir=None, per_query_limit=5, document_keys=None)

    lane = LanguageLane("zh", SourceLaneQueryWriter("zh"), QueryText("特征值"), per_round_limit=2)

    async def run() -> None:
        try:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(lane.generate_round(1, executor, None), 0.05)
        finally:
            lock.rollback()
            lock.close()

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
    config: LibrarySearchConfig,
    writers: dict[str, LaneQueryWriter],
    judge: _Judge,
) -> LibrarySearchPipeline:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    source = raw / "source.md"
    source.write_text(
        "# Source\n\n特征值 eigenvalue matrix conformal 共形映射.",
        encoding="utf-8",
    )
    fts = FulltextIndex(str(base))
    assert asyncio.run(fts.initialize("books", [str(source)]))
    return LibrarySearchPipeline(
        str(base),
        config=config,
        lane_writers=writers,
        judge=judge,
        fts_pipeline=fts,
    )


def test_real_pipeline_spy_records_language_clean_fts_queries(
    tmp_path: Path,
) -> None:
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
    for query in result["retrieval"]["queries"]:
        spans = SpanSplitter().split(query)
        assert not (
            any(span.kind is SpanKind.HAN for span in spans)
            and any(span.kind is SpanKind.EN for span in spans)
        )
    assert any(r"\lambda" in query for query in result["retrieval"]["queries"])


def test_real_pipeline_formula_warning_and_language_metadata(
    tmp_path: Path,
) -> None:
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
) -> None:
    class BrokenClient:
        async def complete(self, *_args, **_kwargs):
            raise RuntimeError("synthetic writer failure")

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
) -> None:
    writers = {
        "zh": _SlowRoundWriter("zh", {1: ["特征值"]}),
        "en": _SlowRoundWriter("en", {1: ["eigenvalue"]}),
    }
    pipeline = _build_pipeline(
        tmp_path,
        config=_config(search_timeout_seconds=5.0),
        writers=writers,
        judge=_Judge(lambda rows: [0.2 for _ in rows]),
    )
    for database in tmp_path.rglob(storage.DB_FILENAME):
        with sqlite3.connect(database) as connection:
            connection.execute("PRAGMA user_version=0")
    result = asyncio.run(pipeline.search("特征值 eigenvalue", "books"))
    assert result["error_type"] == "fts_schema_mismatch"


def _deadline_timeout_result(
    tmp_path: Path,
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
            await asyncio.sleep(0)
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
            await asyncio.Event().wait()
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
) -> None:
    result = _deadline_timeout_result(tmp_path, score=1.5)

    assert result["error_type"] == "search_timeout"
    assert result["sources"] == []


def test_timeout_with_intent_rejects_wrong_type_high_score(
    tmp_path: Path,
) -> None:
    result = _deadline_timeout_result(
        tmp_path,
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
    tmp_path,
    monkeypatch,
) -> None:
    config = LibrarySearchConfig.from_env({})
    assert config.query_provider == "deepseek"
    assert config.query_model == "deepseek-flash"
    assert config.query_reasoning_effort == "none"
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    pipeline = _build_pipeline(tmp_path, config=config, writers={}, judge=_Judge(lambda rows: []))
    retrieval = asyncio.run(pipeline.search("特征值 eigenvalue", "books"))["retrieval"]
    assert retrieval["queries"] == ["特征值", "eigenvalue"]
    assert retrieval["query_generation"] == "fallback"
    assert retrieval["query_warnings"] == ["writer_unconfigured"]

    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-writer-key")
    prompts = []

    async def complete(self, prompt, **kwargs):
        prompts.append(prompt)
        return '{"queries": ["矩阵"]}' if "in Chinese (zh)" in prompt else '{"queries": ["matrix"]}'

    monkeypatch.setattr(writer_llm.DeepSeekResponsesClient, "complete", complete)
    retrieval = asyncio.run(pipeline.search("特征值 eigenvalue", "books"))["retrieval"]
    assert retrieval["query_warnings"] == []
    assert retrieval["query_generation"] == "llm"
    assert len(prompts) == 2
    assert set(retrieval["queries"]) == {"特征值", "eigenvalue", "矩阵", "matrix"}
    assert "synthetic-writer-key" not in repr(config)


def test_invalid_writer_configuration_never_uses_an_llm(
    tmp_path,
    monkeypatch,
) -> None:
    config = LibrarySearchConfig.from_env(
        {
            "DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER": "deep-tutor",
            "DEEPTUTOR_LIBRARY_SEARCH_QUERY_REASONING_EFFORT": "medium",
        }
    )
    assert config.query_provider == "invalid"
    assert config.query_reasoning_effort == "invalid"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-writer-key")

    async def forbidden(self, *args, **kwargs):
        pytest.fail("An invalid writer configuration must not call a model")

    monkeypatch.setattr(writer_llm.DeepSeekResponsesClient, "complete", forbidden)
    pipeline = _build_pipeline(tmp_path, config=config, writers={}, judge=_Judge(lambda rows: []))
    retrieval = asyncio.run(pipeline.search("特征值 eigenvalue", "books"))["retrieval"]
    assert retrieval["query_generation"] == "fallback"
    assert retrieval["query_warnings"] == ["writer_provider_invalid", "writer_effort_invalid"]

    effort_only = LibrarySearchConfig.from_env(
        {
            "DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER": "deepseek",
            "DEEPTUTOR_LIBRARY_SEARCH_QUERY_REASONING_EFFORT": "medium",
        }
    )
    pipeline = _build_pipeline(
        tmp_path, config=effort_only, writers={}, judge=_Judge(lambda rows: [])
    )
    retrieval = asyncio.run(pipeline.search("特征值 eigenvalue", "books"))["retrieval"]
    assert retrieval["query_generation"] == "fallback"
    assert retrieval["query_warnings"] == ["writer_effort_invalid"]
