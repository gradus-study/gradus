"""Tests for the intent-aware DeepTutor retrieval bridge."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
import shutil
import socket
import threading
from types import SimpleNamespace
from typing import Any, ClassVar, Self
from unittest.mock import patch

from dialogue_tool_protocol import WRITER_MARK, is_planner
from fake_retrieval import FakeRetrieval
from fastapi.testclient import TestClient
from local_teaching_backend import LocalTeachingBackend
import pytest
from test_tm_service import JEV_KEY, MODEL_KEY, TOKEN
from virtual_time import HANG_GUARD_S

from plugin.tm.host.ports import BridgeError as PluginBridgeError
from plugin.tm.services.bridge import (
    BridgeRetrievalFlow,
    BridgeSource,
    BridgeSourceFormatter,
    TopKPolicy,
)
from plugin.tm.services.citation_sources import number_bundle, render_citations
from service.tm_service import app as app_module
from service.tm_service.app import ProductionBridgeLoader, create_app
from service.tm_service.bridge import (
    BridgeSettings,
    DeepTutorBridgeClient,
    DeepTutorBridgeFactory,
)
from service.tm_service.config import ServiceConfig
from tm.host.ports import BridgeError
from tm.services.dialogue_planner import SEARCH_FAILED

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"

RETRIEVAL_TOKEN = "synthetic-retrieval-token-for-tests"
GRANT = "synthetic-retrieval-grant-for-tests"


def _row(index: int, *, title: str = "数学分析") -> dict[str, Any]:
    return {
        "title": title,
        "page": index,
        "section": None,
        "chunk_type": "例题",
        "score": 0.85,
        "jev_score": 2.41,
        "bm25_score": 99.0,
        "chunk_id": f"chunk-{index}",
        "block_ids": [f"block-{index}"],
        "text": f"第 {index} 条教材正文。",
        "source_identity": "course_material",
        "material_role": "question_with_answer",
        "library_ref": "kb-math",
    }


class _LoopbackHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0") or "0")
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        if self.path == "/internal/tm/learning/about_me":
            # Saved learner reads have their own ledger: retrieval scripts/counts concern evidence only.
            self.server.about_me_requests.append(
                {"path": self.path, "headers": dict(self.headers), "body": body}
            )
            data = json.dumps(self.server.about_me_payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.server.record(
            {
                "path": self.path,
                "headers": dict(self.headers),
                "body": body,
            }
        )
        if self.server.hold is not None:
            self.server.hold.wait(HANG_GUARD_S)
        payload = self.server.payload
        status = self.server.status
        responder = getattr(self.server, "responder", None)
        if responder is not None:
            payload = responder(self.path, body)
            if isinstance(payload, tuple):  # (status, payload): a per-request HTTP status
                status, payload = payload
        elif self.server.payloads:
            index = min(
                len(self.server.requests) - 1,
                len(self.server.payloads) - 1,
            )
            payload = self.server.payloads[index]
        data = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )
        try:
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args: Any) -> None:
        return


class _LoopbackRetrieval:
    def __init__(
        self,
        payload: Any,
        *,
        status: int = 200,
        hold: threading.Event | None = None,
        payloads: list[Any] | None = None,
        responder: Callable[[str, dict[str, Any]], Any] | None = None,
        about_me: dict[str, Any] | None = None,
    ) -> None:
        self.payload = payload
        self.payloads = payloads
        self.status = status
        self.hold = hold
        self.requests: list[dict[str, Any]] = []
        self.about_me_requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
        self.server.payload = self.payload
        self.server.payloads = payloads
        self.server.responder = responder
        self.server.requests = self.requests
        self.server.about_me_requests = self.about_me_requests
        self.server.about_me_payload = about_me or {
            "schema_version": "dt.about_me.v1",
            "address": "",
            "free_text": "",
        }
        self.server.status = status
        self.server.hold = hold
        self.server.record = self._record
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _record(self, request: dict[str, Any]) -> None:
        with self._lock:
            self.requests.append(request)

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        if self.hold is not None:
            self.hold.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


@pytest.fixture(scope="module")
def model_backend() -> Iterator[LocalTeachingBackend]:
    previous = {
        name: __import__("os").environ.get(name)
        for name in ("TM_MODEL_TEST_KEY", "TM_JEV_TEST_KEY")
    }
    __import__("os").environ["TM_MODEL_TEST_KEY"] = MODEL_KEY
    __import__("os").environ["TM_JEV_TEST_KEY"] = JEV_KEY
    backend = LocalTeachingBackend().start()
    try:
        yield backend
    finally:
        backend.stop()
        for name, value in previous.items():
            if value is None:
                __import__("os").environ.pop(name, None)
            else:
                __import__("os").environ[name] = value


@pytest.fixture
def service_files(tmp_path: Path, model_backend: LocalTeachingBackend) -> SimpleNamespace:
    runtime = tmp_path / "runtime"
    # Other tests may have written journals beside source prompts; never inherit them.
    shutil.copytree(PLUGIN / "runtime", runtime, ignore=shutil.ignore_patterns("logs"))
    valves = tmp_path / "valves.json"
    valves.write_text(
        json.dumps(
            {
                "enable_retrieval": True,
                "enable_kev_discipline": True,
                "debug": True,
                "status_feedback": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    config = ServiceConfig(
        token=TOKEN,
        retrieval_token=RETRIEVAL_TOKEN,
        runtime_dir=runtime,
        valves_path=valves,
        model_registry_path=runtime / "model_registry.json",
        model_base_url=model_backend.base_url + "/v1",
        model_api_key_env="TM_MODEL_TEST_KEY",
        jev_url=model_backend.jev_url,
        jev_api_key_env="TM_JEV_TEST_KEY",
        jev_model="stub/jev",
        secret_environ={
            "TM_MODEL_TEST_KEY": MODEL_KEY,
            "TM_JEV_TEST_KEY": JEV_KEY,
        },
    )
    return SimpleNamespace(root=tmp_path, config=config, backend=model_backend)


def test_service_files_excludes_prior_runtime_logs(tmp_path, monkeypatch, request):
    source = tmp_path / "source-plugin"
    shutil.copytree(PLUGIN / "runtime", source / "runtime", ignore=shutil.ignore_patterns("logs"))
    old_log = source / "runtime" / "logs" / "tm.log"
    old_log.parent.mkdir()
    old_log.write_text('{"code":"synthetic-prior-turn"}\n', encoding="utf-8")
    monkeypatch.setitem(globals(), "PLUGIN", source)

    isolated = request.getfixturevalue("service_files")

    assert (isolated.config.runtime_dir / "model_registry.json").is_file()
    assert not (isolated.config.runtime_dir / "logs").exists()
    assert old_log.read_text(encoding="utf-8") == '{"code":"synthetic-prior-turn"}\n'


def _turn_body(
    *,
    turn_id: str = "bridge-turn",
    grant: str | None = GRANT,
    knowledge_bases: list[str] | None = None,
) -> dict[str, Any]:
    body = {
        "schema_version": "tm.turn_request.v10",
        "handoff_allowed": False,
        "attachments": [],
        "earlier_turns": [],
        "style_card": {"description": "", "example": ""},
        "session_id": "bridge-session",
        "turn_id": turn_id,
        "user": {
            "id": "u1",
            "role": "user",
        },
        "messages": [{"role": "user", "content": "请讲解数学中的二次函数并示范"}],
        "metadata": {
            "tm_params": {"course": "数学"},
        },
        "knowledge_bases": (["kb-math"] if knowledge_bases is None else knowledge_bases),
        "workspace": "math-workspace",
    }
    if grant is not None:
        body["retrieval_grant"] = grant
    return body


def _events(response_text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in response_text.splitlines() if line.strip()]


def _bridge_factory(url: str, timeout: float = 1.0) -> DeepTutorBridgeFactory:
    return DeepTutorBridgeFactory(
        BridgeSettings(
            url=url,
            token=RETRIEVAL_TOKEN,
            timeout_seconds=timeout,
        )
    )


def _success_payload(count: int) -> dict[str, Any]:
    return {
        "schema_version": "dt.retrieval_search.v6",
        "outcome": "results" if count else "weak",
        "reason_code": "retrieved" if count else "no_sources",
        "notes": [],
        "query": "quadratic function",
        "requested_top_k": 10,
        "returned_count": count,
        "sources": [_row(index) for index in range(1, count + 1)],
    }


def _configure_service_valves(service_files: SimpleNamespace, **updates: Any) -> None:
    path = service_files.config.valves_path
    valves = json.loads(path.read_text(encoding="utf-8"))
    valves.update(updates)
    path.write_text(
        json.dumps(valves, ensure_ascii=False),
        encoding="utf-8",
    )


class TestBridgeSourceContract:
    @pytest.mark.parametrize(
        ("scores", "expected"),
        [
            pytest.param({"score": 0.75}, 0.75, id="contract-only"),
            pytest.param(
                {"score": 0.75, "jev_score": 2.41, "bm25_score": 99.0},
                0.75,
                id="contract-wins",
            ),
            pytest.param({"score": 0.0, "jev_score": 2.41}, 0.0, id="contract-zero"),
            pytest.param({"score": None, "jev_score": 2.41}, None, id="contract-null"),
            pytest.param(
                {"score": "invalid", "jev_score": 2.41},
                None,
                id="contract-invalid",
            ),
            pytest.param({"jev_score": 2.41, "bm25_score": 99.0}, None, id="legacy-jev-ignored"),
            pytest.param({"bm25_score": 99.0}, None, id="legacy-bm25-ignored"),
            pytest.param(
                {"jev_score": "invalid", "bm25_score": 99.0},
                None,
                id="legacy-invalid-jev",
            ),
            pytest.param({}, None, id="no-score"),
            pytest.param({"score": True}, None, id="boolean"),
            pytest.param({"score": float("nan")}, None, id="nan"),
            pytest.param({"score": float("inf")}, None, id="infinite"),
            pytest.param({"score": -0.1}, None, id="negative"),
            pytest.param({"score": 1.25}, None, id="out-of-range"),
        ],
    )
    def test_source_reads_only_valid_contract_scores(
        self, scores: dict[str, Any], expected: float | None
    ) -> None:
        source = BridgeSource.from_row({"chunk_id": "chunk-score", "text": "正文", **scores})
        assert source is not None
        assert source.score == expected

    def test_source_keeps_normalized_locator_and_types(self) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "chunk-meta",
                "text": "正文",
                "page_index": "06",
                "document_id": "fallback-document-id",
                "chunk_types": ["定义", "定义", "例题"],
            }
        )
        assert source is not None
        assert source.page_index == 6
        assert source.document_key == "fallback-document-id"
        assert source.chunk_types == ("定义", "例题")
        assert source.chunk_type == "定义"
        assert source.text == "正文"

    def test_chunk_types_do_not_overwrite_row_text(self) -> None:
        full = "完整正文：牛顿第二定律 F=ma，质量越大加速度越小。"
        source = BridgeSource.from_row(
            {
                "chunk_id": "chunk-full",
                "text": full,
                "title": "力学",
                "page": 3,
                "chunk_types": ["定义", "应用"],
            }
        )
        assert source is not None
        assert source.text == full
        assert source.chunk_types == ("定义", "应用")
        formatted = BridgeSourceFormatter.format(source)
        assert formatted.endswith("] " + full)
        assert formatted != "[来源: 力学, p.3; 定义; -; chunk-full] 应用"

    def test_web_source_with_chunk_types_keeps_text(self) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "web-ct",
                "text": "网页摘要正文",
                "title": "页面",
                "source_identity": "web",
                "url": "https://example.edu/x",
                "chunk_types": ["应用", "例题"],
            }
        )
        assert source is not None
        assert source.text == "网页摘要正文"
        assert source.chunk_types == ("应用", "例题")
        assert BridgeSourceFormatter.format(source).endswith(" — 网页摘要正文")

    def test_web_source_with_chunk_types_and_empty_text_is_dropped(self) -> None:
        assert (
            BridgeSource.from_row(
                {
                    "chunk_id": "web-empty",
                    "text": "   ",
                    "source_identity": "web",
                    "url": "https://example.edu/x",
                    "chunk_types": ["应用"],
                }
            )
            is None
        )

    def test_web_source_keeps_its_url_and_encodes_wire_format(
        self,
    ) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "web-1",
                "text": "第一行\n第二行",
                "title": "可信页面",
                "source_identity": "web",
                "url": "https://example.edu/a]b",
            }
        )
        assert source is not None
        assert source.is_web
        assert source.url == "https://example.edu/a]b"
        assert BridgeSourceFormatter.format(source) == (
            "[来源: web|https://example.edu/a%5Db] 可信页面 — 第一行 第二行"
        )

    def test_web_text_neutralizes_markup_controls_and_truncates(self) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "web-unsafe",
                "text": "前\x00\x1b\x85\u2028\u2029  后 " + "摘" * 900,
                "title": ("[来源: x][S:1][c:2]\x1b\u2028 **[bad](https://bad) " + "题" * 130),
                "source_identity": "web",
                "url": "https://example.edu/a[b] c",
            }
        )
        assert source is not None
        formatted = BridgeSourceFormatter.format(source)
        assert formatted.startswith("[来源: web|https://example.edu/a%5Bb%5D%20c]")
        title = formatted.split("] ", 1)[1].split(" — ", 1)[0]
        summary = formatted.split(" — ", 1)[1]
        assert "［来源: x］［S:1］［c:2］" in title
        assert "**[bad](https://bad)" not in title
        assert "\x00" not in formatted
        assert "\x1b" not in formatted
        assert "\x85" not in formatted
        assert "\u2028" not in formatted
        assert "\u2029" not in formatted
        assert "  " not in title
        assert "  " not in summary
        assert len(title) == 121
        assert title.endswith("…")
        assert len(summary) == 801
        assert summary.startswith("前 后 ")
        assert summary.endswith("…")

    @pytest.mark.parametrize(
        "url",
        [
            "javascript:alert(1)",
            "ftp://example.edu/a",
            "https://user@example.edu/a",
            "https://user:secret@example.edu/a",
            "https://example.edu/" + "a" * 2000,
        ],
    )
    def test_web_source_rejects_unsafe_or_overlong_url(self, url: str) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "web-invalid",
                "text": "摘要",
                "title": "页面",
                "source_identity": "web",
                "url": url,
            }
        )
        assert source is None

    def test_web_source_rejects_summary_empty_after_sanitizing(self) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "web-empty",
                "text": "\x00\x1b\u200b\u202a ",
                "title": "页面",
                "source_identity": "web",
                "url": "https://example.edu/q",
            }
        )
        assert source is None

    def test_web_text_replaces_directional_and_zero_width_controls(
        self,
    ) -> None:
        source = BridgeSource.from_row(
            {
                "chunk_id": "web-bidi",
                "text": ("a\u202ab\u202ec\u2066d\u2069e\u200bf\u200cg\u200dh\u2060i\ufeffj"),
                "title": "页面",
                "source_identity": "web",
                "url": "https://example.edu/q",
            }
        )
        assert source is not None
        formatted = BridgeSourceFormatter.format(source)
        assert "a b c d e f g h i j" in formatted

    def test_only_a_web_page_keeps_a_url(self) -> None:
        row = {
            **_row(1),
            "source_identity": "public_reference",
            "url": "https://example.edu/ignored",
        }
        source = BridgeSource.from_row(row)
        assert source is not None
        assert not source.is_web and source.url is None
        assert BridgeSourceFormatter.format(source).startswith(
            "[来源: 数学分析, p.1; 例题; 0.85; chunk-1] "
        )

    def test_render_citations_labels_web_sources_by_hostname(self) -> None:
        owner = SimpleNamespace(
            _loc_cleanup=lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(),
            CIT_MARK_RE=re.compile(
                r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*"
                r"(?:,\s*([^\]]*?))?\]"
            ),
            _bundle_meta={
                1: {"src": "web|https://docs.example.edu/a%5Db"},
                2: {"src": "path/to/数学分析.pdf", "source_identity": "public_reference"},
                3: {"src": "web|http://[bad"},
            },
        )
        rendered = render_citations(
            owner,
            "正文 [c:1,2,3]\n\n[动作] 结束",
            "math",
        )
        assert '::ref[docs.example.edu（网络）]{n="1"}' in rendered
        assert '::ref[数学分析（公共参考书）]{n="2"}' in rendered
        assert r'::ref[http://\[bad（网络）]{n="3"}' in rendered
        assert "a%5Db（公共参考书）" not in rendered

    def test_writer_keeps_encoded_web_url_in_bundle_metadata(self) -> None:
        owner = SimpleNamespace(_bundle_meta={})
        source = "[来源: web|https://example.edu/a%5Db] 页面 — 摘要"
        numbered = number_bundle(owner, [source])
        assert owner._bundle_meta == {1: {"src": "web|https://example.edu/a%5Db"}}
        assert numbered == ("[S:1|来源: web|https://example.edu/a%5Db] 页面 — 摘要")


@pytest.mark.parametrize(
    ("value", "expected"),
    [(7, 8), (8, 8), (10, 10), (12, 12), (13, 12), (0, 8)],
)
def test_top_k_policy_clamps(value: int, expected: int) -> None:
    assert TopKPolicy.clamp(value) == expected


def test_source_formatter_cannot_break_number_bundle_regex() -> None:
    source = BridgeSource.from_row(_row(1, title="线]性\n代数;教材"))
    assert source is not None
    rendered = BridgeSourceFormatter.format(source)
    match = re.match(r"^\[来源: ([^\]]+)\]\s*", rendered)
    assert match is not None
    assert "]" not in match.group(1)
    assert "\n" not in match.group(1)
    assert source.title == "线]性\n代数;教材"
    assert "线)性 代数,教材," in match.group(1)


def test_source_formatter_keeps_integer_page_zero() -> None:
    source = BridgeSource.from_row(
        {
            "chunk_id": "c",
            "text": "正文",
            "page": 0,
            "locator_kind": "page",
        }
    )
    assert source is not None
    rendered = BridgeSourceFormatter.format(source)
    assert source.page == 0
    assert ", p.0;" in rendered
    assert "p.;" not in rendered


_INVALID_NEED_MORE = [
    ("not_object", "例题"),
    ("missing_types", {"query": "q"}),
    ("empty_types", {"types": []}),
    ("invalid_type", {"types": ["例题", "传说"]}),
]


def test_retrieve_recognizes_bridge_error_by_type() -> None:
    emitted: list[str] = []

    class Port:
        kb_names: ClassVar[list[str]] = ["kb-math"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            raise PluginBridgeError("grant_expired")

    async def emit(text: str) -> None:
        emitted.append(text)

    flow = BridgeRetrievalFlow(
        Port(),
        TopKPolicy,
        emit,
        lambda *args, **kwargs: None,
    )
    outcome = asyncio.run(flow.retrieve(query="q"))

    assert outcome.error_code == "grant_expired"
    assert outcome.note.startswith("检索桥接失败 retrieval_error:grant_expired")
    assert emitted == ["retrieval_error:grant_expired"]
    assert "retrieval_error:bridge_protocol" not in emitted


def _bridge_turn(
    service_files: SimpleNamespace, *, bridge: Any, retrieval: Any = None
) -> tuple[list[Any], list[Any]]:
    """One turn through the service; returns its events and the model calls it made."""
    before = len(service_files.backend.model_requests())
    app = create_app(service_files.config, retrieval=retrieval or FakeRetrieval(), bridge=bridge)
    with TestClient(app) as client:
        response = client.post(
            "/v1/turns", json=_turn_body(), headers={"Authorization": f"Bearer {TOKEN}"}
        )
    assert response.status_code == 200
    return _events(response.text), [
        row["body"] for row in service_files.backend.model_requests()[before:]
    ]


def test_bridge_success_uses_endpoint_only_and_planner_and_writer_see_all_ten(
    service_files: SimpleNamespace,
) -> None:
    retrieval = FakeRetrieval(query_result=[{"content": "LOCAL MUST NOT RUN", "source": "local"}])
    with _LoopbackRetrieval(_success_payload(10)) as endpoint:
        events, calls = _bridge_turn(
            service_files, bridge=_bridge_factory(endpoint.url), retrieval=retrieval
        )
    assert events[-1]["type"] == "done"
    assert not any(event["type"] == "error" for event in events)
    (request,) = endpoint.requests
    assert request["path"] == "/internal/tm/retrieval/search"
    assert request["headers"]["Authorization"] == f"Bearer {RETRIEVAL_TOKEN}"
    body = request["body"]
    assert body["grant"] == GRANT
    assert body["workspace"] == "math-workspace"
    assert body["user_id"] == "u1"
    assert body["turn_id"] == "bridge-turn"
    assert body["kb_names"] == ["kb-math"]
    # The wire keeps this intent id for every search a turn asks for.
    assert body["intent"]["intent_id"] == "request_forming"
    assert body["top_k"] == 10
    assert retrieval.queries == []
    planners = [call for call in calls if is_planner(call)]
    results = [
        item["output"]
        for item in planners[-1]["input"]
        if item.get("type") == "function_call_output"
    ]
    assert len(planners) == 2 and len(results) == 1
    assert re.findall(r'<source id="(\d+)"', json.loads(results[0])["sources"]) == [
        str(n) for n in range(1, 11)
    ]
    # The writer core mentions the tag too; count the sources of this turn by their ids.
    writer = json.dumps(calls[-1], ensure_ascii=False)
    assert WRITER_MARK in writer
    assert set(re.findall(r'<source id=\\"(\d+)\\"', writer)) == {str(n) for n in range(1, 11)}


@pytest.mark.parametrize("record_outcome", ["ok", "not_found", "invalid"])
def test_v4_and_read_record_details_do_not_reach_writer(
    service_files: SimpleNamespace, monkeypatch, caplog, record_outcome,
) -> None:
    import logging

    import snapshot_v4 as V4
    from test_dialogue_turn import Script, _dialogue, plan

    contracts = ROOT.parent / "contracts/examples"
    record = json.loads(
        (contracts / "deeptutor.learner_record.v1/record.course.json").read_text("utf-8")
    )
    detail = json.loads(
        (contracts / "dt.learner_record_detail.v1/response.trait.json").read_text("utf-8")
    )
    record["traits"][0]["situation"] = "SUMMARY_PRIVATE_SENTINEL"
    detail["detail"]["situation"] = "DETAIL_PRIVATE_SENTINEL"
    snapshot = V4.example("mid_course")
    snapshot["current"]["conditions"][0]["text"] = "CONDITION_PRIVATE_SENTINEL"
    body = _turn_body()
    body["metadata"]["deeptutor"] = {"mastery_snapshot": snapshot, "learner_record": record}

    class RecordScript(Script):
        opened = False

        def planning_events(self, request):
            named = request.get("tool_choice")
            forced = isinstance(named, dict) and named.get("name") == "search_material"
            if not self.opened and not forced:
                self.opened = True
                self.calls.append(("record", json.dumps(request, ensure_ascii=False)))
                item = {
                    "type": "function_call", "id": "fc_record", "call_id": "call_record",
                    "name": "read_learner_record", "arguments": '{"ref":"t1"}',
                }
                return [
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed",
                     "response": {"status": "completed", "output": [item]}},
                ]
            return super().planning_events(request)

    def respond(path, _body):
        if path != "/internal/tm/learning/record":
            return _success_payload(1)
        if record_outcome == "not_found":
            return {"schema_version": "dt.learner_record_detail.v1", "outcome": "not_found"}
        if record_outcome == "invalid":
            return {"private": "DETAIL_PRIVATE_SENTINEL"}
        return detail

    caplog.set_level(logging.INFO)
    script = RecordScript([plan()], writer=["合成讲解正文。"])
    _configure_service_valves(service_files, **_dialogue())
    monkeypatch.setattr("local_teaching_backend._model_reply", script.model_reply)
    monkeypatch.setattr("dialogue_tool_protocol.planning_events", script.planning_events)
    log_path = service_files.config.runtime_dir / "logs" / "tm.log"
    log_offset = log_path.stat().st_size if log_path.exists() else 0
    with _LoopbackRetrieval(_success_payload(1), responder=respond) as endpoint:
        app = create_app(service_files.config, retrieval=FakeRetrieval(),
                         bridge=_bridge_factory(endpoint.url))
        with TestClient(app) as http:
            response = http.post(
                "/v1/turns", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
            )
    assert response.status_code == 200
    events = _events(response.text)
    assert events[-1]["type"] == "done"
    assert any(event["type"] == "content" for event in events)
    assert not any(event["type"] == "error" for event in events)
    assert "SUMMARY_PRIVATE_SENTINEL" in "".join(script.bodies("record"))
    assert "CONDITION_PRIVATE_SENTINEL" in "".join(script.bodies("record"))
    planner = "".join(script.bodies("planner"))
    if record_outcome == "ok":
        assert "DETAIL_PRIVATE_SENTINEL" in planner
    elif record_outcome == "not_found":
        assert "not_found" in planner
    else:
        assert "could not be read" in planner
    assert script.bodies("writer")
    for private in (
        "SUMMARY_PRIVATE_SENTINEL", "DETAIL_PRIVATE_SENTINEL", "CONDITION_PRIVATE_SENTINEL",
        "dt.learner_record_detail", "deeptutor.learner_record", "<learner_record>",
    ):
        assert private not in "".join(script.bodies("writer"))
        assert private not in response.text
        assert private not in caplog.text
        with log_path.open() as handle:
            handle.seek(log_offset)
            assert private not in handle.read()
    record_requests = [
        request for request in endpoint.requests
        if request["path"] == "/internal/tm/learning/record"
    ]
    assert len(record_requests) == 1
    assert record_requests[0]["body"] == {
        "schema_version": "dt.learner_record_detail.v1", "grant": GRANT, "ref": "t1",
    }
    assert record_requests[0]["headers"]["Authorization"] == f"Bearer {RETRIEVAL_TOKEN}"


def test_without_a_bridge_a_search_fails_and_the_turn_is_answered(
    service_files: SimpleNamespace,
) -> None:
    events, calls = _bridge_turn(service_files, bridge=None)
    assert not any(event["type"] == "error" for event in events)
    assert any(event["type"] == "content" and event["data"]["content"] for event in events)
    assert SEARCH_FAILED in json.dumps(
        [call for call in calls if is_planner(call)][-1], ensure_ascii=False
    )


@pytest.mark.parametrize(
    ("status", "wire_code", "expected"),
    [
        (401, "upstream_401", "unauthorized"),
        (403, "grant_invalid", "grant_invalid"),
        (400, "no_kb", "no_kb"),
        (400, "multi_kb_unsupported", "multi_kb_unsupported"),
        (409, "fts_schema_mismatch", "fts_schema_mismatch"),
        (503, "judge_not_configured", "judge_not_configured"),
        (504, "search_timeout", "search_timeout"),
        (500, "fts_query_failed", "fts_query_failed"),
    ],
)
def test_http_error_full_turn_continues_with_own_knowledge(
    service_files: SimpleNamespace,
    status: int,
    wire_code: str,
    expected: str,
) -> None:
    payload = {"error": {"code": wire_code, "message": "safe failure"}}
    with _LoopbackRetrieval(payload, status=status) as endpoint:
        events, calls = _bridge_turn(service_files, bridge=_bridge_factory(endpoint.url))
    assert not any(event["type"] == "error" for event in events)
    assert f"retrieval_error:{expected}" in [
        event["data"]["description"] for event in events if event["type"] == "status"
    ]
    content = "".join(event["data"]["content"] for event in events if event["type"] == "content")
    assert "它还是二次函数吗？" in content and expected not in content
    assert SEARCH_FAILED in json.dumps(
        [call for call in calls if is_planner(call)][-1], ensure_ascii=False
    )
    logs = [
        json.loads(line)
        for line in (service_files.config.runtime_dir / "logs" / "tm.log").read_text().splitlines()
    ]
    assert [row["error_code"] for row in logs if row["code"] == "retrieval_bridge_failed"][
        -1
    ] == expected


def test_connection_refused_maps_to_bridge_unreachable() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = BridgeSettings(
        f"http://127.0.0.1:{port}",
        RETRIEVAL_TOKEN,
        timeout_seconds=HANG_GUARD_S,
    )

    async def call() -> None:
        client = DeepTutorBridgeClient(settings, GRANT, "", "u1", "turn-1", ["kb-math"])
        with pytest.raises(BridgeError) as caught:
            await client.search(
                query="q",
                material_kind="reference",
                intent={"intent_id": "intent_unlimited"},
                top_k=10,
            )
        assert caught.value.code == "bridge_unreachable"

    asyncio.run(call())


def test_response_timeout_maps_to_bridge_timeout() -> None:
    payload = _success_payload(1)
    with _LoopbackRetrieval(payload, hold=threading.Event()) as endpoint:
        settings = BridgeSettings(endpoint.url, RETRIEVAL_TOKEN, timeout_seconds=0.05)

        async def call() -> None:
            client = DeepTutorBridgeClient(settings, GRANT, "", "u1", "turn-1", ["kb-math"])
            with pytest.raises(BridgeError) as caught:
                await client.search(
                    query="q",
                    material_kind="reference",
                    intent={"intent_id": "intent_unlimited"},
                    top_k=10,
                )
            assert caught.value.code == "bridge_timeout"

        asyncio.run(call())


def test_2xx_non_json_maps_to_bridge_protocol() -> None:
    with _LoopbackRetrieval(b"not-json") as endpoint:
        client = DeepTutorBridgeClient(
            BridgeSettings(endpoint.url, RETRIEVAL_TOKEN),
            GRANT,
            "",
            "u1",
            "turn-1",
            ["kb-math"],
        )
        with pytest.raises(BridgeError) as caught:
            asyncio.run(
                client.search(
                    query="q",
                    material_kind="reference",
                    intent={"intent_id": "intent_unlimited"},
                    top_k=10,
                )
            )
    assert caught.value.code == "bridge_protocol"


@pytest.mark.parametrize("missing", ["grant", "kb"])
def test_missing_grant_or_kb_fails_without_http(missing: str) -> None:
    with _LoopbackRetrieval(_success_payload(1)) as endpoint:
        client = DeepTutorBridgeClient(
            BridgeSettings(endpoint.url, RETRIEVAL_TOKEN),
            None if missing == "grant" else GRANT,
            "",
            "u1",
            "turn-1",
            [] if missing == "kb" else ["kb-math"],
        )
        if missing == "grant":
            with pytest.raises(BridgeError) as caught:
                asyncio.run(
                    client.search(
                        query="q",
                        material_kind="reference",
                        intent={"intent_id": "intent_unlimited"},
                        top_k=10,
                    )
                )
            assert caught.value.code == "grant_missing"
            assert endpoint.requests == []
        else:
            payload = asyncio.run(
                client.search(
                    query="q",
                    material_kind="reference",
                    intent={"intent_id": "intent_unlimited"},
                    top_k=10,
                )
            )
            assert payload["sources"]
            assert endpoint.requests[0]["body"]["kb_names"] == []


def test_weak_retains_sources_and_notes_without_emitting_status() -> None:
    emitted: list[str] = []
    payload = _success_payload(2)
    payload.update(outcome="weak", reason_code="match_unmeasured", notes=["judge_unavailable"])

    class Port:
        kb_names: ClassVar[list[str]] = ["kb-math"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return payload

    async def emit(text: str) -> None:
        emitted.append(text)

    flow = BridgeRetrievalFlow(
        Port(),
        TopKPolicy,
        emit,
        lambda *args, **kwargs: None,
    )
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert len(outcome.sources) == 2
    assert outcome.notes == ["judge_unavailable"]
    assert outcome.outcome == "weak"
    assert emitted == []


def test_empty_success_and_dropped_rows_are_explicit_refusals() -> None:
    emitted: list[str] = []
    payload = {
        "outcome": "weak",
        "reason_code": "no_sources",
        "notes": [],
        "requested_top_k": 10,
        "returned_count": 2,
        "sources": [
            {"title": "A", "chunk_id": "", "text": "missing id"},
            {"title": "A", "chunk_id": "c2", "text": ""},
        ],
    }

    class Port:
        kb_names: ClassVar[list[str]] = ["kb-math"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return payload

    async def emit(text: str) -> None:
        emitted.append(text)

    outcome = asyncio.run(
        BridgeRetrievalFlow(
            Port(),
            TopKPolicy,
            emit,
            lambda *args, **kwargs: None,
        ).retrieve(query="q")
    )
    assert outcome.sources == []
    assert outcome.items == []
    assert outcome.dropped_count == 2
    assert outcome.error_code is None
    assert "凭自身知识讲解并注明" in outcome.note
    assert emitted == []


@pytest.mark.parametrize(
    "sources",
    [
        [],
        [
            {
                "chunk_id": "web-invalid",
                "title": "无效",
                "text": "摘要",
                "source_identity": "web",
                "url": "javascript:alert(1)",
            }
        ],
    ],
)
def test_an_empty_answer_or_an_unusable_web_row_is_no_material(
    sources: list[dict[str, Any]],
) -> None:
    emitted: list[str] = []
    payload = _success_payload(0)
    payload["sources"] = sources

    class Port:
        kb_names: ClassVar[list[str]] = ["kb-math"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return payload

    async def emit(text: str) -> None:
        emitted.append(text)

    outcome = asyncio.run(
        BridgeRetrievalFlow(
            Port(),
            TopKPolicy,
            emit,
            lambda *args, **kwargs: None,
        ).retrieve(query="q")
    )
    assert outcome.sources == []
    assert outcome.fallback_final == "none"
    assert "凭自身知识讲解并注明" in outcome.note
    assert emitted == []


def test_a_web_page_among_the_sources_is_recorded() -> None:
    book = BridgeSource.from_row(_row(1))
    web = BridgeSource.from_row(
        {
            "chunk_id": "web-1",
            "text": "摘要",
            "title": "页面",
            "source_identity": "web",
            "url": "https://example.edu/q",
        }
    )
    assert book is not None and web is not None
    assert BridgeRetrievalFlow._source_origin([book]) == "kb"
    assert BridgeRetrievalFlow._source_origin([book, web]) == "web"
    assert BridgeRetrievalFlow._source_origin([]) == "none"


def test_no_kb_flow_issues_request_for_endpoint_routing() -> None:
    emitted: list[str] = []

    class Port:
        kb_names: ClassVar[list[str]] = []
        calls: ClassVar[int] = 0

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            self.calls += 1
            return _success_payload(1)

    port = Port()

    async def emit(text: str) -> None:
        emitted.append(text)

    outcome = asyncio.run(
        BridgeRetrievalFlow(
            port,
            TopKPolicy,
            emit,
            lambda *args, **kwargs: None,
        ).retrieve(query="q")
    )
    assert port.calls == 1
    assert outcome.error_code is None
    assert outcome.sources
    assert emitted == []


def test_bridge_error_messages_redact_token_grant_and_bearer() -> None:
    payload = {
        "error": {
            "code": "fts_query_failed",
            "message": (f"Authorization: Bearer {RETRIEVAL_TOKEN} grant={GRANT}"),
        }
    }
    with _LoopbackRetrieval(payload, status=500) as endpoint:
        client = DeepTutorBridgeClient(
            BridgeSettings(endpoint.url, RETRIEVAL_TOKEN),
            GRANT,
            "",
            "u1",
            "turn-1",
            ["kb-math"],
        )
        with pytest.raises(BridgeError) as caught:
            asyncio.run(
                client.search(
                    query="q",
                    material_kind="reference",
                    intent={"intent_id": "intent_unlimited"},
                    top_k=10,
                )
            )
    assert caught.value.code == "fts_query_failed"
    assert RETRIEVAL_TOKEN not in caught.value.message
    assert GRANT not in caught.value.message
    assert "bearer" not in caught.value.message.lower()


def test_token_grant_and_secrets_do_not_leak_to_stream_logs_or_files(
    service_files: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _LoopbackRetrieval(_success_payload(3)) as endpoint:
        app = create_app(
            service_files.config,
            retrieval=FakeRetrieval(),
            bridge=_bridge_factory(endpoint.url),
        )
        with caplog.at_level(logging.DEBUG), TestClient(app) as client:
            response = client.post(
                "/v1/turns",
                json=_turn_body(),
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
    secrets = (
        RETRIEVAL_TOKEN,
        GRANT,
        TOKEN,
        MODEL_KEY,
        JEV_KEY,
    )
    for secret in secrets:
        assert secret not in response.text
        assert secret not in caplog.text
    for path in service_files.root.rglob("*"):
        if not path.is_file():
            continue
        payload = path.read_bytes()
        for secret in secrets:
            assert secret.encode() not in payload, str(path)


def test_bridge_settings_and_factory_startup_policy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    common = {
        "TM_SERVICE_TOKEN": TOKEN,
        "TM_RETRIEVAL_URL": "http://127.0.0.1:9000",
        "TM_RETRIEVAL_TOKEN": RETRIEVAL_TOKEN,
    }
    factory = DeepTutorBridgeFactory.from_env(common, allow_null=False)
    assert factory is not None
    assert RETRIEVAL_TOKEN not in repr(factory)
    assert DeepTutorBridgeFactory.from_env({}, allow_null=True) is None
    with pytest.raises(RuntimeError, match="are required"):
        DeepTutorBridgeFactory.from_env({}, allow_null=False)
    for environ in (
        {"TM_RETRIEVAL_URL": common["TM_RETRIEVAL_URL"]},
        {"TM_RETRIEVAL_TOKEN": RETRIEVAL_TOKEN},
    ):
        with pytest.raises(RuntimeError) as caught:
            DeepTutorBridgeFactory.from_env(environ, allow_null=True)
        assert RETRIEVAL_TOKEN not in str(caught.value)
        assert common["TM_RETRIEVAL_URL"] not in str(caught.value)
    with pytest.raises(RuntimeError) as caught:
        DeepTutorBridgeFactory.from_env(
            {**common, "TM_RETRIEVAL_TOKEN": TOKEN},
            allow_null=False,
        )
    assert TOKEN not in str(caught.value)
    with caplog.at_level(logging.WARNING, logger="tm_service"):
        assert ProductionBridgeLoader.load({"TM_ALLOW_NULL_RETRIEVAL": "1"}) is None
    assert "NullRetrieval" in caplog.text


def test_production_app_requires_complete_bridge_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = {
        "TM_SERVICE_TOKEN": TOKEN,
        "TM_RUNTIME_DIR": str(PLUGIN / "runtime"),
        "TM_VALVES_PATH": str(ROOT / "service/tm_service/valves.json"),
        "TM_MODEL_REGISTRY_PATH": str(PLUGIN / "runtime/model_registry.json"),
    }
    with (
        patch.dict("os.environ", base, clear=True),
        pytest.raises(RuntimeError, match="are required"),
    ):
        app_module.app()
    with patch.dict(
        "os.environ",
        {
            **base,
            "TM_ALLOW_NULL_RETRIEVAL": "1",
        },
        clear=True,
    ):
        runtime_app = app_module.app()
        assert runtime_app.state.bridge is None
    with patch.dict(
        "os.environ",
        {
            **base,
            "TM_RETRIEVAL_URL": "http://127.0.0.1:9000",
            "TM_RETRIEVAL_TOKEN": RETRIEVAL_TOKEN,
        },
        clear=True,
    ):
        runtime_app = app_module.app()
        assert runtime_app.state.bridge is not None
        assert isinstance(runtime_app.state.bridge, DeepTutorBridgeFactory)


# ── Per-step figure endpoint client (POST /internal/tm/retrieval/figures) ──

_FIG_RESPONSE = {
    "schema_version": "dt.retrieval_figures.v4",
    "status": "ok",
    "figures": [
        {
            "asset_id": "a" * 64,
            "document_id": "book-document-id",
            "library_ref": "kb-math",
            "page": 12,
            "label": "图1-1",
            "caption": "示意",
            "probability": 0.8,
            "origin": "kb",
            "forced": False,
            "borrowed": False,
            "cite_label": True,
            "source_identity": "course_material",
            "material_role": "question_with_answer",
        }
    ],
    "discipline": {"labels": ["math"], "route": "math"},
    "viz_suggested": True,
    "unresolved_refs": [],
}


def _fig_client(url: str, timeout: float = HANG_GUARD_S) -> DeepTutorBridgeClient:
    return DeepTutorBridgeClient(
        BridgeSettings(
            url, RETRIEVAL_TOKEN, timeout_seconds=150.0, figures_timeout_seconds=timeout
        ),
        GRANT,
        "math-workspace",
        "u1",
        "turn-fig",
        ["kb-math"],
    )


def test_figures_client_success_posts_same_auth_and_returns_payload() -> None:
    with _LoopbackRetrieval(_FIG_RESPONSE) as endpoint:
        client = _fig_client(endpoint.url)
        payload = asyncio.run(
            client.figures(
                query="什么是抛物线",
                step_text="讲顶点",
                ref_chunk_ids=["m2", "m1", " ", "c9"],
                discipline={"main": "math", "source": "jev"},
            )
        )
    assert payload["viz_suggested"] is True
    assert payload["figures"][0]["asset_id"] == "a" * 64
    request = endpoint.requests[0]
    assert request["path"] == "/internal/tm/retrieval/figures"
    assert request["headers"]["Authorization"] == f"Bearer {RETRIEVAL_TOKEN}"
    assert request["body"] == {
        "schema_version": "dt.retrieval_figures.v4",
        "grant": GRANT,
        "user_id": "u1",
        "workspace": "math-workspace",
        "turn_id": "turn-fig",
        "kb_names": ["kb-math"],
        "query": "什么是抛物线",
        "step_text": "讲顶点",
        "ref_chunk_ids": ["m2", "m1", "c9"],
        "mode": "select",
        "discipline": {"main": "math", "source": "jev"},
    }
    assert "discipline_route" not in request["body"]


def test_figures_client_sends_mode_on_every_request() -> None:
    with _LoopbackRetrieval(_FIG_RESPONSE) as endpoint:
        client = _fig_client(endpoint.url)
        asyncio.run(client.figures(query="q", step_text="s", ref_chunk_ids=["c1"]))
        asyncio.run(
            client.figures(query="q", step_text="s", ref_chunk_ids=["c1"], mode="candidates")
        )
    assert [r["body"]["mode"] for r in endpoint.requests] == ["select", "candidates"]


def test_figures_client_caps_ref_chunk_ids_at_endpoint_limit() -> None:
    with _LoopbackRetrieval(_FIG_RESPONSE) as endpoint:
        asyncio.run(
            _fig_client(endpoint.url).figures(
                query="q",
                step_text="s",
                ref_chunk_ids=[f"c{i}" for i in range(20)],
            )
        )
    assert endpoint.requests[0]["body"]["ref_chunk_ids"] == [f"c{i}" for i in range(16)]


def test_figures_client_keeps_the_code_of_a_400() -> None:
    body = {"error": {"code": "unknown_chunk_id", "message": "Unknown chunk id"}}
    with _LoopbackRetrieval(body, status=400) as endpoint:
        client = _fig_client(endpoint.url)
        with pytest.raises(BridgeError) as caught:
            asyncio.run(client.figures(query="q", step_text="s", ref_chunk_ids=["x"]))
    assert caught.value.code == "unknown_chunk_id"
    assert caught.value.status == 400


def test_figures_client_keeps_the_code_and_status_of_a_5xx() -> None:
    with _LoopbackRetrieval({"error": {"code": "retrieval_failed"}}, status=503) as endpoint:
        client = _fig_client(endpoint.url)
        with pytest.raises(BridgeError) as caught:
            asyncio.run(client.figures(query="q", step_text="s", ref_chunk_ids=["x"]))
    assert caught.value.code == "retrieval_failed"
    assert caught.value.status == 503


def test_figures_client_timeout_is_a_bridge_error() -> None:
    with _LoopbackRetrieval(_FIG_RESPONSE, hold=threading.Event()) as endpoint:
        client = _fig_client(endpoint.url, timeout=0.05)
        with pytest.raises(BridgeError) as caught:
            asyncio.run(client.figures(query="q", step_text="s", ref_chunk_ids=["x"]))
    assert caught.value.code == "bridge_timeout"


def test_figures_client_response_without_figures_list_is_protocol_error() -> None:
    invalid_figures_response = {
        "schema_version": "dt.retrieval_figures.v4",
        "status": "ok",
        "viz_suggested": False,
    }
    with (
        _LoopbackRetrieval(invalid_figures_response) as endpoint,
        pytest.raises(BridgeError) as caught,
    ):
        asyncio.run(
            _fig_client(endpoint.url).figures(query="q", step_text="s", ref_chunk_ids=["x"])
        )
    assert caught.value.code == "bridge_protocol"


def test_figures_client_without_grant_or_refs_fails_without_http() -> None:
    with _LoopbackRetrieval(_FIG_RESPONSE) as endpoint:
        no_grant = DeepTutorBridgeClient(
            BridgeSettings(endpoint.url, RETRIEVAL_TOKEN), None, "", "u1", "t", ["kb-math"]
        )
        with pytest.raises(BridgeError) as caught:
            asyncio.run(no_grant.figures(query="q", step_text="s", ref_chunk_ids=["x"]))
        assert caught.value.code == "grant_missing"
        with pytest.raises(BridgeError) as caught2:
            asyncio.run(
                _fig_client(endpoint.url).figures(query="q", step_text="s", ref_chunk_ids=[" "])
            )
        assert caught2.value.code == "ref_chunk_ids_missing"
        assert endpoint.requests == []


def test_bridge_source_reads_window_members_and_flow_maps_sources_to_items() -> None:
    row = dict(_row(1), chunk_id="win-1", window_of=["m2", "m1", "m2", ""])
    source = BridgeSource.from_row(row)
    assert source is not None
    assert source.window_of == ("m2", "m1")
    assert BridgeSource.from_row(_row(2)).window_of == ()

    class Port:
        kb_names: ClassVar[list[str]] = ["kb-math"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "sources": [row, _row(2)],
                "outcome": "results",
                "reason_code": "retrieved",
                "notes": [],
            }

    async def emit(text: str) -> None:
        del text

    flow = BridgeRetrievalFlow(Port(), TopKPolicy, emit, lambda *a, **k: None)
    outcome = asyncio.run(flow.retrieve(query="q"))
    assert flow.item_for(outcome.sources[0]).window_of == ("m2", "m1")
    assert flow.item_for(outcome.sources[1]).chunk_id == "chunk-2"
    assert flow.item_for("unknown") is None
    assert [item.library_ref for item in outcome.items] == ["kb-math", "kb-math"]


def test_figures_timeout_setting_is_separate_from_search() -> None:
    env = {"TM_RETRIEVAL_URL": "http://127.0.0.1:9", "TM_RETRIEVAL_TOKEN": RETRIEVAL_TOKEN}
    settings = BridgeSettings.from_env(env)
    assert settings.timeout_seconds == 150.0
    assert settings.figures_timeout_seconds == 15.0
    assert (
        BridgeSettings.from_env(
            {**env, "TM_FIGURES_TIMEOUT_SECONDS": "4.5"}
        ).figures_timeout_seconds
        == 4.5
    )
    for bad in ("x", "0", "-1", "nan"):
        with pytest.raises(RuntimeError, match="TM_FIGURES_TIMEOUT_SECONDS"):
            BridgeSettings.from_env({**env, "TM_FIGURES_TIMEOUT_SECONDS": bad})
    # The figures call has a long timeout and gets its answer; the search has a short one and the
    # endpoint, held from then on, never answers it in time.
    hold = threading.Event()
    hold.set()
    with _LoopbackRetrieval(_FIG_RESPONSE, hold=hold) as endpoint:
        client = DeepTutorBridgeClient(
            BridgeSettings(
                endpoint.url,
                RETRIEVAL_TOKEN,
                timeout_seconds=0.05,
                figures_timeout_seconds=HANG_GUARD_S,
            ),
            GRANT,
            "",
            "u1",
            "t",
            ["kb-math"],
        )
        payload = asyncio.run(client.figures(query="q", step_text="s", ref_chunk_ids=["x"]))
        assert payload["figures"]
        hold.clear()
        with pytest.raises(BridgeError) as caught:
            asyncio.run(
                client.search(
                    query="q", material_kind="reference", intent={"intent_id": "x"}, top_k=10
                )
            )
        assert caught.value.code == "bridge_timeout"
        assert "Retrieval endpoint" in caught.value.message
    with (
        _LoopbackRetrieval(_FIG_RESPONSE, hold=threading.Event()) as endpoint,
        pytest.raises(BridgeError) as caught2,
    ):
        asyncio.run(
            _fig_client(endpoint.url, timeout=0.05).figures(
                query="q", step_text="s", ref_chunk_ids=["x"]
            )
        )
    assert caught2.value.code == "bridge_timeout"
    assert caught2.value.message == "Figures endpoint timed out"


def test_figures_error_messages_name_the_figures_endpoint() -> None:
    with (
        _LoopbackRetrieval({"error": {"code": "boom"}}, status=502) as endpoint,
        pytest.raises(BridgeError) as caught,
    ):
        asyncio.run(
            _fig_client(endpoint.url).figures(query="q", step_text="s", ref_chunk_ids=["x"])
        )
    assert caught.value.message == "Figures endpoint returned HTTP 502"
    with (
        _LoopbackRetrieval(b"not-json") as endpoint,
        pytest.raises(BridgeError) as caught2,
    ):
        asyncio.run(
            _fig_client(endpoint.url).figures(query="q", step_text="s", ref_chunk_ids=["x"])
        )
    assert caught2.value.message == "Figures endpoint returned invalid JSON"


def test_bundle_meta_carries_what_a_source_is_to_the_student() -> None:
    owner = SimpleNamespace(_bundle_meta={})
    web = BridgeSource.from_row(
        {
            "chunk_id": "w",
            "text": "t",
            "source_identity": "web",
            "url": "https://e.org/a",
            "title": "W",
        }
    )
    kb = BridgeSource.from_row(_row(1))
    number_bundle(owner, ["[来源: web|https://e.org/a] W — t", "[来源: x] y"], items=[web, kb])
    assert owner._bundle_meta[1]["source_identity"] == "web"
    assert owner._bundle_meta[2]["source_identity"] == "course_material"
