"""A tool that catches its own failure shows the learner no address, path or exception.

Each case runs a real tool through the dispatcher and reads the live events, then
the same events from a reopened store.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from mcp import types
import pytest

from deeptutor.capabilities.ima import tools as ima_tools
from deeptutor.capabilities.marginnote4 import tools as marginnote_tools
from deeptutor.capabilities.obsidian import tools as obsidian_tools
from deeptutor.capabilities.subagent.tools import ConsultSubagentTool
from deeptutor.core.context import UnifiedContext
from deeptutor.core.tool_protocol import BaseTool, ToolResult
from deeptutor.runtime.agentic.tool_dispatch import dispatch_tool_calls
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services import sandbox
from deeptutor.services.mcp.config import MCPServerConfig
from deeptutor.services.mcp.manager import (
    MCPConnectionManager,
    MCPToolAdapter,
    _ServerConnection,
)
from deeptutor.services.rag.pipelines.ima.envelope import ImaAPIError
from deeptutor.services.sandbox.backends import RestrictedSubprocessBackend, RunnerSidecarBackend
from deeptutor.services.sandbox.spec import ExecRequest, ExecResult
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.subagent.codex import CodexBackend
from deeptutor.tools import question_bank, research_tools
from deeptutor.tools.builtin import GithubTool, QuestionBankTool, RAGTool
from deeptutor.tools.exec_tool import ExecTool
from deeptutor.tools.file_tools import EditFileTool, ListDirTool, ReadFileTool, WriteFileTool

_SECRET = "s3cr3t-value-0042"
_URL = f"http://bot:{_SECRET}@10.0.0.7:8900/exec?sig={_SECRET}"
_RAW = f"Server error '500' for url '{_URL}' while opening /srv/app/data/vault"
_FORBIDDEN = ("10.0.0.7", "/srv/", _SECRET, "Error", "Exception")


def _boom(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError(_RAW)


async def _aboom(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError(_RAW)


@pytest.fixture(autouse=True)
def _chinese(monkeypatch) -> None:
    monkeypatch.setattr("deeptutor.services.i18n.current_language", lambda default="en": "zh")


async def _run(tool: BaseTool, injected: dict[str, Any], store_path: Path) -> tuple[list, str]:
    """``(events, model text)`` of one call of ``tool``, the events read back from a store."""

    class Registry:
        async def execute(self, _name: str, **kwargs: Any) -> ToolResult:
            return await tool.execute(**kwargs, **injected)

    bus = StreamBus()
    live: list[dict] = []

    async def consume() -> None:
        async for event in bus.subscribe():
            live.append(event.to_dict())

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0)
    outcome = await dispatch_tool_calls(
        tool_calls=[{"id": "c1", "name": tool.name, "arguments": "{}"}],
        context=UnifiedContext(session_id="s", user_message="hi"),
        stream=bus,
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=Registry(),
        kwarg_augmenter=lambda _name, args, _context: args,
    )
    await bus.close()
    await consumer
    store = SQLiteSessionStore(store_path)
    session = await store.create_session("s")
    turn = await store.begin_turn(session["session_id"], "chat")
    await store.append_turn_events(turn["id"], live)
    reopened = await SQLiteSessionStore(store_path).get_turn_events(turn["id"])
    assert outcome.failed_tool_call_ids == {"c1"}
    results = [event for event in live if event["type"] == "tool_result"]
    assert [e["content"] for e in reopened if e["type"] == "tool_result"] == [
        event["content"] for event in results
    ]
    return [*live, *reopened], outcome.tool_messages[0]["content"]


def _mcp(session: Any) -> MCPToolAdapter:
    manager = MCPConnectionManager()
    manager._connections[("u", "maps")] = _ServerConnection(
        name="maps",
        config=MCPServerConfig(url="https://maps.example/mcp"),
        signature="sig",
        owner="u",
        status="connected",
        session=session,
    )
    return MCPToolAdapter(
        manager=manager,
        server_name="maps",
        original_name="route",
        description="",
        input_schema=None,
        tool_timeout=5,
        owner="u",
    )


def _exec(monkeypatch, _tmp: Path):
    class Service:
        async def run(self, _request, *, user_id):
            return ExecResult(error=f"runner unavailable: {_RAW}")

    monkeypatch.setattr(sandbox, "get_sandbox_service", Service)
    return ExecTool(), {"code": "ls", "language": "shell"}, "代码没能运行，请稍后重试。"


def _mcp_call(_monkeypatch, _tmp: Path):
    return _mcp(SimpleNamespace(call_tool=_aboom)), {}, "外部工具 maps 运行失败，请重试。"


def _mcp_lost(monkeypatch, _tmp: Path):
    from deeptutor.services.mcp.manager import ConnectionLost

    async def lost(*_args, **_kwargs):
        raise ConnectionLost(_RAW)

    monkeypatch.setattr(MCPConnectionManager, "_call_watching_connection", lost)
    return _mcp(object()), {}, "和外部工具 maps 的连接断开了"


def _mcp_reported(_monkeypatch, _tmp: Path):
    async def refused(*_args, **_kwargs):
        raw = _RAW.replace("' while", "&page=0' while")
        text = types.TextContent(type="text", text=f"Tool route failed: {raw}")
        return types.CallToolResult(content=[text], isError=True)

    return _mcp(SimpleNamespace(call_tool=refused)), {}, "外部工具 maps 运行失败，请重试。"


def _search(sentence: str, **failure: Any):
    def case(monkeypatch, _tmp: Path):
        async def failed(*_args, event_sink=None, **_kwargs):
            answer = f"Search failed: {_RAW}"
            if event_sink is not None:
                details = {"call_state": "error", "kb_name": "kb", **failure}
                await event_sink("status", answer, details)
                rewrite = {"rewritten": "q", "error": f"RuntimeError: {_RAW}"}
                await event_sink("status", "Rewritten query: q", {"rewrite_outcome": rewrite})
            return {"answer": answer, "content": answer, "error": _RAW, "sources": [], **failure}

        monkeypatch.setattr("deeptutor.tools.rag_tool.rag_search", failed)
        return RAGTool(), {"query": "q", "kb_name": "admin:kb:讲义"}, sentence

    return case


def _obsidian(monkeypatch, tmp: Path):
    monkeypatch.setattr(obsidian_tools.vault_ops, "search_notes", _boom)
    tool = obsidian_tools.ObsidianSearchTool()
    monkeypatch.setattr(tool, "_run", _aboom)
    return tool, {"_vault_path": str(tmp)}, "已连接的资料库 Obsidian 没能完成"


def _obsidian_file(monkeypatch, tmp: Path):
    tool = obsidian_tools.ObsidianSearchTool()

    async def denied(*_args):
        raise PermissionError(13, "Permission denied", "/srv/app/data/vault/a.md")

    monkeypatch.setattr(tool, "_run", denied)
    return tool, {"_vault_path": str(tmp)}, "已连接的资料库 Obsidian 没能完成"


def _marginnote(monkeypatch, _tmp: Path):
    monkeypatch.setattr(marginnote_tools, "_store", lambda _kwargs: object())
    tool = marginnote_tools.MarginNoteSearchTool()
    monkeypatch.setattr(tool, "_run", _aboom)
    return tool, {}, "已连接的资料库 MarginNote 4 没能完成"


def _ima(monkeypatch, _tmp: Path):
    binding = SimpleNamespace(name="我的资料", kb_ref="kb")
    monkeypatch.setattr(ima_tools, "_bindings", lambda _kwargs: [binding])
    monkeypatch.setattr(ima_tools, "select_binding", lambda *_args: binding)
    monkeypatch.setattr(ima_tools, "resolve_client", lambda *_args, **_kwargs: object())
    tool = ima_tools.ImaListTool()

    async def refused(*_args):
        raise ImaAPIError(_RAW)

    monkeypatch.setattr(tool, "_run", refused)
    return tool, {}, "已连接的资料库 我的资料 没能完成"


def _file(tool: BaseTool, method: str, shown: str, **arguments: str):
    def case(monkeypatch, tmp: Path):
        root = tmp / "srv" / "work"
        root.mkdir(parents=True)
        (root / "notes.md").write_text("text", encoding="utf-8")

        def denied(self, *_args, **_kwargs):
            raise PermissionError(13, "Permission denied", f"/srv/app{self}")

        monkeypatch.setattr(Path, method, denied)
        injected = {"_workspace_dir": str(root), "_allowed_dir": str(root), **arguments}
        # The model may name the file by its path on the server.
        injected["path"] = str(root / "notes.md") if tool.name != "list_dir" else str(root)
        return tool, injected, shown

    return case


def _question_bank(monkeypatch, _tmp: Path):
    monkeypatch.setattr(question_bank, "_resolve_store", _aboom)
    return QuestionBankTool(), {"action": "overview"}, "题库没能完成这次操作，请重试。"


def _research(monkeypatch, _tmp: Path):
    async def broken(*_args, **_kwargs):
        raise httpx.ConnectError(_RAW)

    monkeypatch.setattr(research_tools, "_read_paper", broken)
    return research_tools.PreprintTool(), {"paper": "2601.00001"}, "没能取到论文"


def _github(monkeypatch, _tmp: Path):
    async def broken(**_kwargs):
        return SimpleNamespace(ok=False, error=_RAW, query_type="repo", target="a/b")

    monkeypatch.setattr("deeptutor.tools.github_query.run_github_query", broken)
    monkeypatch.setattr(
        "deeptutor.access.account.get_current_user_or_none", lambda: SimpleNamespace(is_admin=True)
    )
    return GithubTool(), {"query_type": "repo", "target": "a/b"}, "没能从 GitHub 读到内容"


def _agent(monkeypatch, _tmp: Path):
    async def broken(*_args, **_kwargs):
        raise RuntimeError(_RAW)
        yield

    monkeypatch.setattr("deeptutor.services.subagent.codex.stream_process_lines", broken)
    monkeypatch.setattr("deeptutor.services.subagent.get_backend", lambda _kind: CodexBackend())
    spec = {"kind": "codex", "name": "x", "budget": 3, "state": {}}
    return ConsultSubagentTool(), {"question": "q", "_subagent": spec}, "服务器出错了，请重试。"


_CASES = {
    "exec": _exec,
    "mcp call": _mcp_call,
    "mcp connection": _mcp_lost,
    "mcp reported": _mcp_reported,
    "search": _search("没能检索这份资料，请重试。", error_type="retrieval_error"),
    "search odd kind": _search("没能检索这份资料，请重试。", error_type=_RAW),
    "search unset": _search("资料库 讲义 拒绝了访问", error_type="not_configured"),
    "search without graphrag": _search(
        "没能检索这份资料，请重试。", error_type="not_configured", provider="graphrag"
    ),
    "search without lightrag": _search(
        "没能检索这份资料，请重试。", error_type="not_configured", provider="lightrag"
    ),
    "search refused": _search("资料库 讲义 拒绝了访问", error_type="authentication_error"),
    "search limited": _search("资料库 讲义 正在限制请求频率", error_type="rate_limited"),
    "search index": _search("请到知识库里重建索引", needs_reindex=True),
    "obsidian": _obsidian,
    "obsidian file": _obsidian_file,
    "marginnote": _marginnote,
    "ima": _ima,
    "read_file": _file(ReadFileTool(), "read_text", "没能读取 notes.md，请重试。"),
    "write_file": _file(WriteFileTool(), "write_text", "没能保存 notes.md，请重试。", content="x"),
    "edit_file": _file(
        EditFileTool(), "write_text", "没能修改 notes.md，请重试。", old_text="text", new_text="x"
    ),
    "list_dir": _file(ListDirTool(), "iterdir", "没能列出 . 里的内容，请重试。"),
    "question bank": _question_bank,
    "research": _research,
    "github": _github,
    "agent": _agent,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES)
async def test_the_learner_reads_a_sentence_live_and_later(
    case, monkeypatch, tmp_path, caplog
) -> None:
    tool, injected, sentence = case(monkeypatch, tmp_path)
    with monkeypatch.context(), caplog.at_level(logging.DEBUG):
        events, model_text = await _run(tool, injected, tmp_path / "chat.db")

    shown = [event["content"] for event in events if event["type"] == "tool_result"]
    assert len(shown) == 2 and sentence in shown[0]
    everything = json.dumps(events, ensure_ascii=False)
    assert [word for word in _FORBIDDEN if word in everything] == []
    assert str(tmp_path) not in everything
    assert _SECRET not in model_text
    assert model_text not in shown
    assert "artifacts" not in shown[0]
    _check_log(caplog)


def _check_log(caplog) -> None:
    """The whole of each line as a handler prints it, its traceback included."""
    formatter = logging.Formatter("%(name)s %(message)s")
    lines = [
        formatter.format(record)
        for record in caplog.records
        if record.name.startswith("deeptutor") and record.levelno >= logging.WARNING
    ]
    raw = ("/srv/", "10.0.0.7", _SECRET, "Permission denied", "Server error")
    assert [line for line in lines if any(word in line for word in raw)] == []


@pytest.mark.asyncio
async def test_a_raised_failure_keeps_its_reason_but_no_credentials_for_the_model(tmp_path) -> None:
    class Raising(ReadFileTool):
        async def execute(self, **_kwargs: Any) -> ToolResult:
            raise RuntimeError(_RAW)

    _events, model_text = await _run(Raising(), {}, tmp_path / "chat.db")
    assert "Server error '500'" in model_text and _SECRET not in model_text


@pytest.mark.asyncio
async def test_a_returned_failure_never_carries_credentials(tmp_path) -> None:
    class Returning(ReadFileTool):
        async def execute(self, **_kwargs: Any) -> ToolResult:
            return ToolResult(content=f"refused: Bearer {_SECRET}", success=False)

    events, model_text = await _run(Returning(), {}, tmp_path / "chat.db")
    assert _SECRET not in model_text and _SECRET not in json.dumps(events)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [ReadFileTool(), EditFileTool(), ListDirTool()])
async def test_file_tools_name_only_paths_of_the_workspace(tool, tmp_path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    injected = {"_workspace_dir": str(root), "_allowed_dir": str(root)}
    missing = await tool.execute(path=str(root / "a" / "b.md"), **injected)
    assert missing.public_result["content"].startswith("没有找到 a/b.md")
    assert str(tmp_path) not in missing.content
    outside = await tool.execute(path=str(tmp_path / "other.md"), **injected)
    assert outside.public_result["content"].startswith("只能使用这次对话工作区里的文件")
    assert str(tmp_path) not in outside.content


@pytest.mark.asyncio
async def test_sandbox_failures_carry_no_address_or_path(monkeypatch, tmp_path) -> None:
    async def refused(self, url, **_kwargs):
        raise httpx.ConnectError(_RAW, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", refused)
    request = ExecRequest(command="ls", workdir=str(tmp_path / "missing"))
    remote = await RunnerSidecarBackend("http://10.0.0.7:8900").exec(request)
    local = await RestrictedSubprocessBackend().exec(request)
    for result in (remote, local):
        assert result.error and str(tmp_path) not in result.error
        assert "10.0.0.7" not in result.error and _SECRET not in result.error


@pytest.mark.asyncio
async def test_the_model_reads_what_an_mcp_server_reported(monkeypatch, tmp_path) -> None:
    tool, injected, _sentence = _mcp_reported(monkeypatch, tmp_path)
    _events, model_text = await _run(tool, injected, tmp_path / "chat.db")
    assert model_text.startswith("Tool route failed: Server error '500'")
    assert _SECRET not in model_text
    assert "/exec?sig=[REDACTED]&page=0" in model_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [[], [types.TextContent(type="text", text=" ")]],
    ids=["nothing", "blank"],
)
async def test_a_failure_without_words_is_still_told_to_the_model(content, tmp_path) -> None:
    async def refused(*_args, **_kwargs):
        return types.CallToolResult(content=content, isError=True)

    tool = _mcp(SimpleNamespace(call_tool=refused))
    _events, model_text = await _run(tool, {}, tmp_path / "chat.db")
    assert model_text == "The tool reported a failure without saying why."


_CODE = "node = Leaf(token=self.tokens[i], password=user_input)"


@pytest.mark.asyncio
async def test_the_output_of_a_failed_program_stays_as_it_is(monkeypatch, tmp_path) -> None:
    printed = (
        f"Traceback (most recent call last):\n    {_CODE}\nIndexError: list index out of range"
    )

    class Service:
        async def run(self, _request, *, user_id):
            return ExecResult(stderr=printed, exit_code=1)

    monkeypatch.setattr(sandbox, "get_sandbox_service", Service)
    injected = {"code": "x", "language": "python", "_sandbox_workdir": str(tmp_path)}
    events, model_text = await _run(ExecTool(), injected, tmp_path / "chat.db")
    assert _CODE in model_text
    assert all(_CODE in e["content"] for e in events if e["type"] == "tool_result")


@pytest.mark.asyncio
async def test_the_nearest_lines_of_a_failed_edit_stay_as_they_are(tmp_path) -> None:
    (tmp_path / "a.py").write_text(f"def f():\n    {_CODE}\n    return node\n", encoding="utf-8")
    injected = {
        "path": "a.py",
        "old_text": f"def f():\n    {_CODE}\n    return nodes\n",
        "new_text": "x",
        "_workspace_dir": str(tmp_path),
        "_allowed_dir": str(tmp_path),
    }
    _events, model_text = await _run(EditFileTool(), injected, tmp_path / "chat.db")
    assert _CODE in model_text and "***" not in model_text


@pytest.mark.asyncio
async def test_the_log_of_a_raised_failure_names_its_kind_and_place(tmp_path, caplog) -> None:
    class Raising(ReadFileTool):
        async def execute(self, **_kwargs: Any) -> ToolResult:
            raise RuntimeError(_RAW)

    with caplog.at_level(logging.DEBUG):
        await _run(Raising(), {}, tmp_path / "chat.db")
    _check_log(caplog)
    assert "RuntimeError at " in caplog.text and f"{Path(__file__).name}:" in caplog.text


@pytest.mark.asyncio
async def test_the_log_of_a_denied_run_and_a_failed_bookmark_quotes_nothing(
    monkeypatch, caplog
) -> None:
    from deeptutor.services.sandbox.service import SandboxService

    service = SandboxService()
    service._healthy, service._backend = True, SimpleNamespace()
    monkeypatch.setattr("deeptutor.access.tools.aexec_override", _aboom)
    with caplog.at_level(logging.DEBUG):
        denied = await service.run(ExecRequest(command="ls"), user_id="u")
        store = SimpleNamespace(update_notebook_entry=_aboom)
        await question_bank._bookmark(store, entry_ids=[7], bookmarked=True)
    assert denied.error
    _check_log(caplog)
    assert caplog.text.count("RuntimeError at ") == 2
