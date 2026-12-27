# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.factory import (
    DEFAULT_PROVIDER,
    LIBRARY_SEARCH_PROVIDER,
    get_pipeline,
    list_pipelines,
    provider_uses_embedding_versions,
    version_matches_provider,
)
from deeptutor.services.rag.index_probe import (
    inspect_provider_index,
    latest_ready_provider_version,
)
from deeptutor.services.rag.pipelines.library_search import (
    pipeline as library_search_pipeline_module,
)
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.coverage import (
    LibrarySearchCoverageError,
    audit_kb_coverage,
)
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    BookLabel,
    ScopeBoard,
    ScopeCatalog,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.judge import (
    JevJudge,
    JudgeResult,
    JudgeUnavailable,
)
from deeptutor.services.rag.pipelines.library_search.lanes import (
    LaneProposal,
    LaneQueryWriter,
    LLMLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    ExpandedQueries,
    deterministic_variants,
)
from deeptutor.services.rag.service import RAGService

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64
JEV_TEST_KEY = "test-pipeline-jev-key-not-a-real-secret"


def _state_candidates(body: dict[str, Any]) -> list[str]:
    candidates: list[str] = []
    for line in str(body.get("state") or "").splitlines():
        number, separator, text = line.partition(") ")
        if separator and number.isdigit():
            candidates.append(text)
    return candidates


class _LoopbackJev:
    """Small HTTP server that can fail a later JEV batch deterministically."""

    def __init__(
        self,
        *,
        failure_statuses: tuple[int, ...] = (),
        first_request_delay: float = 0.0,
        score_content: Callable[[str], float] | None = None,
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.failure_statuses = failure_statuses
        self.first_request_delay = first_request_delay
        self.score_content = score_content
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *args: Any) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", "0") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                owner.requests.append(body)
                request_number = len(owner.requests)
                if owner.first_request_delay and request_number == 1:
                    time.sleep(owner.first_request_delay)
                if owner.score_content is not None:
                    status = 200
                    payload = {
                        "answers": {
                            f"item{index}": {"score": owner.score_content(candidate)}
                            for index, candidate in enumerate(_state_candidates(body), 1)
                        }
                    }
                elif request_number == 1:
                    status = 200
                    payload = {
                        "answers": {
                            f"item{index}": {"score": 2.5}
                            for index in range(1, len(body["questions"]) + 1)
                        }
                    }
                elif owner.failure_statuses:
                    status = owner.failure_statuses[
                        min(request_number - 2, len(owner.failure_statuses) - 1)
                    ]
                    payload = {"error": f"synthetic HTTP {status}"}
                else:
                    status = 200
                    payload = {
                        "answers": {
                            f"item{index}": {"score": 0.5}
                            for index in range(1, len(body["questions"]) + 1)
                        }
                    }
                data = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/decisions"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def __enter__(self) -> _LoopbackJev:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _page_document(*, key: str, digest: str, page_index: int, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": Path(key).name,
            "document_key": key,
            "source_digest": digest,
            "source_schema_version": 1,
            "page_index": page_index,
            "page": page_index + 1,
            "page_label": str(page_index + 1),
            "page_status": "searchable",
        },
    )


def _section_document(*, key: str, digest: str, section: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": Path(key).name,
            "document_key": key,
            "source_digest": digest,
            "section": section,
            "locator_kind": "section",
        },
    )


def _documents(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
    if path.name == "complex.pdf":
        return [
            _page_document(
                key=path.name,
                digest=DIGEST_A,
                page_index=6,
                text="共形映射保持角度不变。conformal mapping preserves angles.",
            )
        ]
    if path.name == "linear.pdf":
        return [
            _page_document(
                key=path.name,
                digest=DIGEST_B,
                page_index=23,
                text="The eigenvalue is a scalar associated with a linear operator.",
            )
        ]
    if path.name == "guide.md":
        return [
            _section_document(
                key=path.name,
                digest=DIGEST_C,
                section="Detail",
                text="Gamma values and eigenvalue examples live in this section.",
            )
        ]
    return []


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
        # These tests predate the final-source floor; it is tested separately.
        "final_jev_floor": 0.0,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)  # type: ignore[arg-type]


class FakeExpander:
    def __init__(self, responses: list[ExpandedQueries]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, int]] = []

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        self.calls.append((original, max_queries))
        if self.responses:
            return self.responses.pop(0)
        return ExpandedQueries([original], "fallback")


class FakeJudge:
    configured = True

    def __init__(self, scores_fn) -> None:  # noqa: ANN001
        self.scores_fn = scores_fn
        self.calls: list[tuple[str, list[str]]] = []

    def is_configured(self) -> bool:
        return self.configured

    async def score(
        self,
        query: str,
        candidates: list[str],
        *,
        max_requests: int | None = None,
    ) -> JudgeResult:
        del max_requests
        self.calls.append((query, list(candidates)))
        values = self.scores_fn(query, candidates)
        if isinstance(values, Exception):
            raise values
        return JudgeResult(list(values), requests_used=1)


def _build(
    tmp_path: Path,
    files: list[str],
    *,
    kb_name: str = "books",
) -> tuple[LibrarySearchPipeline, Path, Path]:
    base = tmp_path / "knowledge_bases"
    raw = base / kb_name / "raw"
    raw.mkdir(parents=True)
    paths: list[Path] = []
    for name in files:
        path = raw / name
        if name.endswith(".pdf"):
            path.write_bytes(b"%PDF-1.4 fake test document")
        else:
            path.write_text(f"# Heading\n\n{name} alpha gamma eigenvalue.\n", encoding="utf-8")
        paths.append(path)
    fts = FulltextIndex(str(base), document_loader=_documents)
    pipeline = LibrarySearchPipeline(
        str(base),
        config=_config(),
        expander=FakeExpander([ExpandedQueries(["eigenvalue"], "llm")]),
        judge=FakeJudge(lambda _q, rows: [2.0 for _ in rows]),
        fts_pipeline=fts,
    )
    assert asyncio.run(pipeline.initialize(kb_name, [str(path) for path in paths]))
    return pipeline, base / kb_name, raw


def _scores_by_text(mapping: dict[str, float]):
    def score(_query: str, candidates: list[str]) -> list[float]:
        return [mapping.get(text, 0.0) for text in candidates]

    return score


def _install_two_round_candidates(
    pipeline: LibrarySearchPipeline,
    *,
    old_jev: float,
    old_bm25: float,
    new_jev: float,
    new_bm25: float,
) -> None:
    pipeline._config = _config(candidate_pool=1, max_rounds=2)
    pipeline._expander = FakeExpander(
        [
            ExpandedQueries(["old"], "llm"),
            ExpandedQueries(["new"], "llm"),
        ]
    )
    pipeline._judge = FakeJudge(
        _scores_by_text(
            {
                "old evidence": old_jev,
                "new evidence": new_jev,
            }
        )
    )

    def fake_fts_queries(
        _storage_dir: Path,
        *,
        queries: list[str],
        per_query_limit: int,
        document_keys: list[str] | None,
    ) -> list[dict[str, object]]:
        del per_query_limit, document_keys
        query = queries[0]
        text = f"{query} evidence"
        row = {
            "file_name": f"{query}.md",
            "document_key": f"{query}.md",
            "source_digest": DIGEST_A,
            "page": None,
            "page_index": None,
            "page_label": None,
            "section": query,
            "locator_kind": "section",
            "content": text,
            "snippet": text,
            "score": old_bm25 if query == "old" else new_bm25,
        }
        return [LibrarySearchPipeline._as_candidate(row, query)]

    pipeline._fts_queries = fake_fts_queries  # type: ignore[method-assign]


def _install_24_long_candidates(pipeline: LibrarySearchPipeline) -> None:
    pipeline._config = _config(
        top_k=20,
        candidate_pool=24,
        max_queries=1,
        max_rounds=2,
        qgate_max_calls=48,
        judge_max_items=24,
    )
    pipeline._expander = FakeExpander([ExpandedQueries(["candidate"], "fallback")])

    def fake_fts_queries(
        _storage_dir: Path,
        *,
        queries: list[str],
        per_query_limit: int,
        document_keys: list[str] | None,
    ) -> list[dict[str, object]]:
        del queries, per_query_limit, document_keys
        rows = []
        for index in range(24):
            prefix = f"candidate-{index:02d} "
            content = prefix + ("x" * (700 - len(prefix)))
            row = {
                "file_name": f"candidate-{index:02d}.md",
                "document_key": f"candidate-{index:02d}.md",
                "source_digest": DIGEST_A,
                "page": None,
                "page_index": None,
                "page_label": None,
                "section": "candidate",
                "locator_kind": "section",
                "content": content,
                "snippet": content,
                "score": float(24 - index),
            }
            rows.append(LibrarySearchPipeline._as_candidate(row, "candidate"))
        return rows

    pipeline._fts_queries = fake_fts_queries  # type: ignore[method-assign]


def test_factory_registers_library_search_without_changing_default() -> None:
    assert LIBRARY_SEARCH_PROVIDER == "library_search"
    assert DEFAULT_PROVIDER == "library_search"
    assert provider_uses_embedding_versions("library_search") is False
    assert version_matches_provider({"provider": "library_search", "signature": "library_search"}, "library_search")
    assert get_pipeline("library_search").__class__.__name__ == "LibrarySearchPipeline"


def test_provider_list_keeps_fts_available_without_jev_key(monkeypatch) -> None:
    monkeypatch.setenv("DEEPTUTOR_JEV_URL", "http://127.0.0.1:9/decisions")
    monkeypatch.setenv("DEEPTUTOR_JEV_API_KEY_ENV", "TEST_JEV_KEY")
    monkeypatch.setenv("TEST_JEV_KEY", "synthetic-key")
    entry = next(item for item in list_pipelines() if item["id"] == "library_search")
    assert entry["name"] == "Library search"
    assert entry["configured"] is True
    assert entry["requires_api_key"] is False

    monkeypatch.delenv("TEST_JEV_KEY")
    entry = next(item for item in list_pipelines() if item["id"] == "library_search")
    assert entry["configured"] is True


@pytest.mark.parametrize(("language", "name"), [("zh", "资料库检索"), ("ja", "資料検索")])
def test_the_engine_name_and_description_are_translated(language: str, name: str) -> None:
    entry = next(item for item in list_pipelines() if item["id"] == "library_search")
    root = Path(__file__).resolve().parents[3] / "web" / "locales"
    english = json.loads((root / "en" / "app.json").read_text(encoding="utf-8"))
    translated = json.loads((root / language / "app.json").read_text(encoding="utf-8"))

    assert english[entry["name"]] == entry["name"]
    assert english[entry["description"]] == entry["description"]
    assert translated[entry["name"]] == name
    assert translated[entry["description"]] not in ("", entry["description"])


def test_existing_fulltext_index_index_is_ready_for_library_search_without_rebuild(
    tmp_path: Path,
) -> None:
    _pipeline, kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf"])
    assert asyncio.run(_pipeline.search("eigenvalue", "books"))["sources"]
    probe = inspect_provider_index("library_search", kb_dir / "version-1")
    assert probe.provider == "library_search"
    assert probe.ready is True
    assert probe.doc_count == 2
    version = latest_ready_provider_version(kb_dir, "library_search")
    assert version is not None
    assert version["provider"] == "library_search"


def test_search_uses_the_same_published_ready_version_as_coverage(tmp_path: Path) -> None:
    pipeline, kb_dir, _raw = _build(tmp_path, ["complex.pdf", "guide.md"])
    old_partial = kb_dir / "version-1"
    new_complete = kb_dir / "version-2"
    shutil.copytree(old_partial, new_complete)
    with sqlite3.connect(old_partial / "fulltext_index.sqlite3") as connection:
        connection.execute("DELETE FROM chunks WHERE document_key = 'guide.md'")
        connection.execute("DELETE FROM chunks_fts WHERE document_key = 'guide.md'")
        connection.commit()

    meta = json.loads((new_complete / "meta.json").read_text(encoding="utf-8"))
    meta.update({"version": "version-2", "state": "published"})
    (new_complete / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    published = asyncio.run(pipeline.search("Gamma", "books"))
    assert published["retrieval"]["coverage"]["storage_dir"] == str(new_complete)
    assert "error_type" not in published
    assert {source["document_key"] for source in published["sources"]} == {"guide.md"}

    meta.update({"state": "building"})
    (new_complete / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    building = asyncio.run(pipeline.search("Gamma", "books"))
    assert building["retrieval"]["coverage"]["storage_dir"] == str(old_partial)
    assert "guide.md" not in {source["document_key"] for source in building["sources"]}


def test_building_partial_does_not_shadow_old_published_complete_version(
    tmp_path: Path,
) -> None:
    pipeline, kb_dir, _raw = _build(tmp_path, ["complex.pdf", "guide.md"])
    old_complete = kb_dir / "version-1"
    new_partial = kb_dir / "version-2"
    shutil.copytree(old_complete, new_partial)
    with sqlite3.connect(new_partial / "fulltext_index.sqlite3") as connection:
        connection.execute("DELETE FROM chunks WHERE document_key = 'guide.md'")
        connection.execute("DELETE FROM chunks_fts WHERE document_key = 'guide.md'")
        connection.commit()

    meta = json.loads((new_partial / "meta.json").read_text(encoding="utf-8"))
    meta.update({"version": "version-2", "state": "building"})
    (new_partial / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    assert not (new_partial / ".building.json").exists()

    audit = audit_kb_coverage(kb_dir)
    assert audit["status"] == "complete"
    assert audit["storage_dir"] == str(old_complete)

    result = asyncio.run(pipeline.search("Gamma", "books"))
    assert "error_type" not in result
    assert result["retrieval"]["coverage"]["status"] == "complete"
    assert result["retrieval"]["coverage"]["storage_dir"] == str(old_complete)
    assert {source["document_key"] for source in result["sources"]} == {"guide.md"}


def test_fts_fallback_returns_stable_source_schema_with_page_provenance(
    tmp_path: Path,
) -> None:
    pipeline, _kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf"])
    result = asyncio.run(pipeline.search("eigenvalue", "books"))

    assert result["provider"] == "library_search"
    assert result["retrieval"]["qgate"]["status"] == "failed"
    assert result["retrieval"]["calibration"] == "unavailable"
    assert result["retrieval"]["degraded"] is True
    assert result["sources"]
    source = result["sources"][0]
    for field in (
        "file_name",
        "title",
        "content",
        "text",
        "snippet",
        "source",
        "page",
        "page_index",
        "page_label",
        "section",
        "locator_kind",
        "document_key",
        "source_digest",
        "chunk_id",
        "bm25_score",
        "score",
        "query_variant",
    ):
        assert field in source
    assert source["file_name"] == "linear.pdf"
    assert source["locator_kind"] == "page"
    assert source["page_index"] == 23
    assert source["page"] == 24
    assert source["page_label"] == "24"
    assert source["source"] == "linear.pdf"
    assert "jev_score" not in source
    assert source["score"] is None
    assert "[linear.pdf · page 24]" in result["answer"]


def test_section_sources_keep_null_pages_and_section_locator(tmp_path: Path) -> None:
    pipeline, _kb_dir, _raw = _build(tmp_path, ["guide.md"])
    pipeline._expander = FakeExpander([ExpandedQueries(["Gamma"], "llm")])
    pipeline._judge = FakeJudge(lambda _q, rows: [2.0 for _ in rows])
    result = asyncio.run(pipeline.search("Gamma", "books"))

    source = result["sources"][0]
    assert source["locator_kind"] == "section"
    assert source["section"] == "Detail"
    assert source["page"] is None
    assert source["page_index"] is None
    assert "[guide.md · section Detail]" in result["answer"]


def test_defaults_and_per_query_limit_are_independent() -> None:
    for config in (LibrarySearchConfig(), LibrarySearchConfig.from_env({})):
        # One unified cap of 72 per question.
        assert config.candidate_pool == 72
        assert config.judge_max_items == 36
        assert config.per_query_limit == 24

    name = "DEEPTUTOR_LIBRARY_SEARCH_PER_QUERY_LIMIT"
    with pytest.raises(ValueError):
        LibrarySearchConfig.from_env({name: "not-an-int"})
    with pytest.raises(ValueError):
        LibrarySearchConfig.from_env({name: "0"})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DEEPTUTOR_LIBRARY_SEARCH_TYPE_SCHEME", "other"),
        ("DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD", "high"),
        ("DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD", "1.5"),
        ("DEEPTUTOR_LIBRARY_SEARCH_FIGURE_SELECTION_MODE", "video"),
    ],
)
def test_a_bad_setting_is_refused_by_its_variable_name(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=f"^{name} must be"):
        LibrarySearchConfig.from_env({name: value})


@pytest.mark.parametrize(
    ("field", "value", "name"),
    [
        ("per_query_limit", True, "DEEPTUTOR_LIBRARY_SEARCH_PER_QUERY_LIMIT"),
        ("per_query_limit", 101, "DEEPTUTOR_LIBRARY_SEARCH_PER_QUERY_LIMIT"),
        ("type_scheme", "other", "DEEPTUTOR_LIBRARY_SEARCH_TYPE_SCHEME"),
        ("type_threshold", True, "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD"),
        ("type_threshold", "high", "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD"),
        ("type_threshold", 0.0, "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD"),
        ("figure_selection_mode", "video", "DEEPTUTOR_LIBRARY_SEARCH_FIGURE_SELECTION_MODE"),
    ],
)
def test_a_bad_setting_given_in_code_names_its_variable(field: str, value: object, name: str) -> None:
    with pytest.raises(ValueError, match=f"^{name} must be"):
        LibrarySearchConfig(**{field: value})


def test_successful_llm_query_expansion_marks_generation_llm() -> None:
    class JsonClient:
        async def complete(self, prompt: str, **_kwargs):
            if "Chinese (zh)" in prompt:
                return '{"queries": ["特征值"]}'
            return '{"queries": ["eigenvalue spectrum", "linear operator"]}'

    async def run():
        question = QueryText("eigenvalue 特征值")
        config = _config(query_model="stub-model")
        zh = await LLMLaneQueryWriter("zh", config, JsonClient()).propose(
            question,
            round_no=1,
            used=[],
            feedback=None,
            limit=2,
        )
        en = await LLMLaneQueryWriter("en", config, JsonClient()).propose(
            question,
            round_no=1,
            used=[],
            feedback=None,
            limit=2,
        )
        return zh, en

    zh, en = asyncio.run(run())
    assert zh.generation == en.generation == "llm"
    assert zh.queries == ["特征值"]
    assert en.queries == ["eigenvalue spectrum", "linear operator"]


def test_add_delete_and_remove_document_delegate_to_real_fulltext_index(tmp_path: Path) -> None:
    pipeline, kb_dir, raw = _build(tmp_path, ["complex.pdf"])
    guide = raw / "guide.md"
    guide.write_text("# Detail\n\nGamma content.", encoding="utf-8")
    assert asyncio.run(pipeline.add_documents("books", [str(guide)]))
    added = asyncio.run(pipeline.search("Gamma", "books"))
    assert added["sources"]
    assert added["sources"][0]["document_key"] == "guide.md"

    assert asyncio.run(pipeline.remove_document("books", "guide.md"))
    with sqlite3.connect(kb_dir / "version-1" / "fulltext_index.sqlite3") as connection:
        keys = {row[0] for row in connection.execute("SELECT DISTINCT document_key FROM chunks")}
    assert keys == {"complex.pdf"}

    assert asyncio.run(pipeline.delete("books"))
    assert not kb_dir.exists()


def test_add_documents_partial_coverage_rolls_back_ready_index(tmp_path: Path) -> None:
    pipeline, kb_dir, raw = _build(tmp_path, ["complex.pdf"])
    db_path = kb_dir / "version-1" / "fulltext_index.sqlite3"
    guide = raw / "guide.md"
    guide.write_text("# Detail\n\nGamma content.", encoding="utf-8")
    pipeline._fts._replace_index_documents = lambda *_args, **_kwargs: None

    with pytest.raises(LibrarySearchCoverageError) as exc_info:
        asyncio.run(pipeline.add_documents("books", [str(guide)]))

    assert exc_info.value.coverage["status"] == "partial"
    assert exc_info.value.rolled_back is True
    with sqlite3.connect(db_path) as connection:
        keys = {row[0] for row in connection.execute("SELECT DISTINCT document_key FROM chunks")}
    assert keys == {"complex.pdf"}


def test_add_documents_false_cleans_ready_index_backup(tmp_path: Path) -> None:
    pipeline, _kb_dir, raw = _build(tmp_path, ["complex.pdf"])
    guide = raw / "guide.md"
    guide.write_text("# Detail\n\nGamma content.", encoding="utf-8")
    backups: list[object] = []
    original_backup = pipeline._backup_ready_index

    def recording_backup(kb_name: str):
        backup = original_backup(kb_name)
        assert backup is not None
        backups.append(backup[2])
        return backup

    class FailingFts:
        async def add_documents(self, *_args, **_kwargs) -> bool:
            return False

    pipeline._backup_ready_index = recording_backup
    pipeline._fts = FailingFts()

    assert asyncio.run(pipeline.add_documents("books", [str(guide)])) is False
    assert backups
    assert all(not Path(backup.name).exists() for backup in backups)


def test_initialize_ignores_a_file_it_was_not_given(tmp_path: Path) -> None:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    first = raw / "a.md"
    first.write_text("# A\n\nalpha", encoding="utf-8")
    second = raw / "b.md"
    second.write_text("# B\n\nbeta", encoding="utf-8")
    pipeline = LibrarySearchPipeline(str(base), config=_config())

    assert asyncio.run(pipeline.initialize("books", [str(first)]))
    assert audit_kb_coverage(base / "books")["missing_document_keys"] == ["b.md"]

    # One that it was given must be in the index.
    pipeline._fts._replace_index_documents = lambda *_args, **_kwargs: None
    with pytest.raises(LibrarySearchCoverageError) as exc_info:
        asyncio.run(pipeline.initialize("books", [str(first)]))
    assert exc_info.value.coverage["missing_document_keys"] == ["a.md"]
    assert not (base / "books" / "version-2").exists()


def test_unsupported_raw_file_does_not_block_the_search(tmp_path: Path) -> None:
    pipeline, _kb_dir, raw = _build(tmp_path, ["complex.pdf"])
    (raw / "table.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    result = asyncio.run(pipeline.search("conformal", "books"))
    assert not result.get("needs_reindex")
    assert result["sources"]


def test_a_deleted_file_in_the_index_is_not_found_and_blocks_nothing(tmp_path: Path) -> None:
    pipeline, _kb_dir, raw = _build(tmp_path, ["complex.pdf", "guide.md"])
    (raw / "guide.md").unlink()
    assert audit_kb_coverage(raw.parent)["stale_document_keys"] == ["guide.md"]
    assert asyncio.run(pipeline.search("Gamma", "books"))["sources"] == []
    found = asyncio.run(pipeline.search("conformal", "books"))
    assert {source["document_key"] for source in found["sources"]} == {"complex.pdf"}

    added = raw / "linear.pdf"
    added.write_bytes(b"%PDF-1.4 fake test document")
    assert asyncio.run(pipeline.add_documents("books", [str(added)]))


def test_llm_expander_failure_falls_back_to_deterministic_variants() -> None:
    class BrokenClient:
        async def complete(self, *_args, **_kwargs):
            raise RuntimeError("synthetic expander failure")

    proposal = asyncio.run(
        LLMLaneQueryWriter(
            "zh",
            _config(query_timeout_seconds=1.0),
            BrokenClient(),
        ).propose(
            QueryText("eigenvalue, 共形映射!"),
            round_no=1,
            used=[],
            feedback=None,
            limit=2,
        )
    )
    assert proposal.generation == "fallback"
    assert proposal.queries == []
    assert proposal.warnings == ["writer_failed:RuntimeError"]


def test_coverage_gate_runs_before_fts_search(tmp_path: Path) -> None:
    kb_dir = tmp_path / "knowledge_bases" / "books"
    (kb_dir / "raw").mkdir(parents=True)
    (kb_dir / "raw" / "a.md").write_text("# A\n\nalpha", encoding="utf-8")
    pipeline = LibrarySearchPipeline(str(tmp_path / "knowledge_bases"), config=_config())

    result = asyncio.run(pipeline.search("alpha", "books"))

    assert result["error_type"] == "fts_index_missing"
    assert result["sources"] == []
    assert result["needs_reindex"] is True
    assert result["coverage"]["status"] == "missing_index"


def test_partial_coverage_and_old_schema_are_explicit(tmp_path: Path) -> None:
    pipeline, kb_dir, raw = _build(tmp_path, ["complex.pdf"])
    (raw / "linear.pdf").write_bytes(b"%PDF-1.4 fake test document")
    partial = asyncio.run(pipeline.search("conformal", "books"))
    assert partial["sources"]
    assert partial["retrieval"]["coverage"]["status"] == "partial"
    assert partial["retrieval"]["coverage"]["missing_document_count"] == 1

    # A schema mismatch must fail closed too, never as an empty hit list.
    db_path = kb_dir / "version-1" / "fulltext_index.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version=1")
        connection.commit()
    _pipeline, _kb_dir, _raw = _build(tmp_path / "other", ["complex.pdf"])
    schema_pipeline = LibrarySearchPipeline(
        str(tmp_path / "other" / "knowledge_bases"),
        config=_config(),
        expander=FakeExpander([ExpandedQueries(["eigenvalue"], "fallback")]),
        judge=FakeJudge(lambda _q, rows: [2.0 for _ in rows]),
    )
    schema_db = tmp_path / "other" / "knowledge_bases" / "books" / "version-1" / "fulltext_index.sqlite3"
    with sqlite3.connect(schema_db) as connection:
        connection.execute("PRAGMA user_version=1")
        connection.commit()
    schema = asyncio.run(schema_pipeline.search("eigenvalue", "books"))
    assert schema["error_type"] == "fts_schema_mismatch"
    assert schema["needs_reindex"] is True
    assert schema["sources"] == []


def test_empty_query_empty_document_scope_and_no_hits_are_empty_success(tmp_path: Path) -> None:
    pipeline, _kb_dir, _raw = _build(tmp_path, ["complex.pdf"])
    for result in (
        asyncio.run(pipeline.search("   ", "books")),
        asyncio.run(pipeline.search("eigenvalue", "books", document_keys=[])),
        asyncio.run(pipeline.search("not-present-anywhere", "books")),
    ):
        assert result["sources"] == []
        assert result.get("needs_reindex") is not True
        assert "error_type" not in result


def test_document_keys_restrict_final_sources(tmp_path: Path) -> None:
    pipeline, _kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf"])
    pipeline._expander = FakeExpander([ExpandedQueries(["conformal eigenvalue"], "llm")])
    pipeline._judge = FakeJudge(lambda _q, rows: [2.0 for _ in rows])
    result = asyncio.run(
        pipeline.search("conformal eigenvalue", "books", document_keys=["linear.pdf"])
    )
    assert result["sources"]
    assert {source["document_key"] for source in result["sources"]} == {"linear.pdf"}


def test_search_timeout_returns_structured_timeout(tmp_path: Path) -> None:
    class SlowExpander:
        async def expand(self, *args, **kwargs):
            await asyncio.sleep(1.0)
            return ExpandedQueries(["conformal"], "fallback")

    pipeline, _kb_dir, _raw = _build(tmp_path, ["complex.pdf"])
    pipeline._config = _config(search_timeout_seconds=0.01)
    pipeline._expander = SlowExpander()
    result = asyncio.run(pipeline.search("conformal", "books"))
    assert result["error_type"] == "search_timeout"
    assert result["sources"] == []


def test_cancellation_propagates(tmp_path: Path) -> None:
    started = asyncio.Event()

    class BlockingExpander:
        async def expand(self, *args, **kwargs):
            started.set()
            await asyncio.Event().wait()

    pipeline, _kb_dir, _raw = _build(tmp_path, ["complex.pdf"])
    pipeline._expander = BlockingExpander()

    async def run() -> None:
        task = asyncio.create_task(pipeline.search("conformal", "books"))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_rag_service_initializes_library_search_without_embedding(tmp_path: Path, monkeypatch) -> None:
    import deeptutor.services.embedding.client as embedding_client
    import deeptutor.services.rag.embedding_binding as embedding_binding

    def forbidden(*_args, **_kwargs):
        raise AssertionError("library_search initialize must not resolve an embedding provider")

    monkeypatch.setattr(embedding_binding, "get_embedding_config", forbidden)
    monkeypatch.setattr(embedding_client, "get_embedding_client", forbidden)
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "guide.md"
    source.write_text("# Detail\n\nGamma content.", encoding="utf-8")
    (base / "kb_config.json").write_text(
        '{"knowledge_bases": {"books": {"rag_provider": "library_search"}}}',
        encoding="utf-8",
    )
    service = RAGService(kb_base_dir=str(base), provider="library_search")

    assert asyncio.run(service.initialize("books", [str(source)]))
    version = latest_ready_provider_version(base / "books", "library_search")
    assert version is not None
    assert version["provider"] == "library_search"


def test_rag_service_searches_real_fts_without_resolving_embedding(
    tmp_path: Path, monkeypatch
) -> None:
    import deeptutor.services.embedding.client as embedding_client
    import deeptutor.services.rag.embedding_binding as embedding_binding

    def forbidden(*_args, **_kwargs):
        raise AssertionError("library_search must not resolve an embedding provider")

    monkeypatch.setattr(embedding_binding, "get_embedding_config", forbidden)
    monkeypatch.setattr(embedding_client, "get_embedding_client", forbidden)
    pipeline, base, _raw = _build(tmp_path, ["complex.pdf"])
    (base / "kb_config.json").write_text(
        '{"knowledge_bases": {"books": {"rag_provider": "library_search"}}}',
        encoding="utf-8",
    )
    service = RAGService(kb_base_dir=str(base), provider="library_search")
    service._pipelines["library_search"] = pipeline
    result = asyncio.run(service.search("conformal", "books"))
    assert result["provider"] == "library_search"
    assert result["sources"]
    assert result["sources"][0]["document_key"] == "complex.pdf"


def test_rag_service_disables_global_rewrite_for_library_search(tmp_path: Path, monkeypatch) -> None:
    class FakePipeline:
        async def search(self, query: str, kb_name: str, **kwargs: object) -> dict[str, object]:
            del kwargs
            return {
                "query": query,
                "answer": "sentinel",
                "content": "sentinel",
                "sources": [],
                "provider": "library_search",
            }

    seen_rewrite: list[bool | None] = []

    async def fake_rewrite(query: str, *, rewrite: bool | None = None):
        seen_rewrite.append(rewrite)
        return query, None

    import deeptutor.services.rag.query_rewrite as query_rewrite

    monkeypatch.setattr(query_rewrite, "maybe_rewrite", fake_rewrite)
    service = RAGService(kb_base_dir=str(tmp_path / "knowledge_bases"), provider="library_search")
    service._pipelines["library_search"] = FakePipeline()
    result = asyncio.run(service.search("query", "books"))
    assert seen_rewrite == [False]
    assert result["provider"] == "library_search"
    assert result["answer"] == "sentinel"


def test_query_fallback_and_no_duplicate_retry_queries() -> None:
    variants = deterministic_variants("eigenvalue, 共形映射!", max_queries=4)
    assert variants[0] == "共形映射"
    assert variants[1] == "eigenvalue"
    assert "eigenvalue, 共形映射!" not in variants
    assert len(variants) == len({value.casefold() for value in variants})


def test_search_wires_a_decided_discipline_into_the_scope_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline, _kb_dir, _raw = _build(tmp_path, ["linear.pdf"])
    catalog = ScopeCatalog({"linear.pdf": BookLabel(main="math", fine="linear algebra")})
    monkeypatch.setattr(pipeline, "_scope_setup", lambda *_a, **_k: (catalog, "on"))
    recorded: dict[str, Any] = {}

    class RecordingBoard(ScopeBoard):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            recorded["given"] = self.given

    from deeptutor.services.rag.hybrid import search as hybrid_search

    monkeypatch.setattr(hybrid_search, "ScopeBoard", RecordingBoard)

    async def run(discipline: dict[str, Any]) -> None:
        await pipeline.search("eigenvalue", "books", discipline=discipline)

    asyncio.run(run({"main": "math", "source": "jev"}))
    given = recorded["given"]
    assert given is not None and given.main == "math" and given.decided

    asyncio.run(run({"main": "math", "source": "none"}))
    assert recorded["given"] is None
