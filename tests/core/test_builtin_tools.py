# Modified by the Gradus project, 2026.
"""Tests for built-in tools and unified tool registry behavior.

The sandbox runs code in another process, so its service is replaced; so are the outside servers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path
import socket
from typing import Any

import httpx
import pytest

from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.multi_user import paths
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.services.i18n import t
from deeptutor.services.path_service import get_path_service
from deeptutor.services.sandbox.spec import ExecResult
from deeptutor.services.setup import init_user_directories
from deeptutor.tools.builtin import (
    BrainstormTool,
    ExecTool,
    PaperSearchToolWrapper,
    RAGTool,
    ReasonTool,
    WebSearchTool,
)
from tests._support.answering_sources import OutsideServers
from tests._support.chat import model_catalog
from tests._support.library_seed import seed_library
from tests._support.model_server import serve_models


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch) -> None:
    # Read from the environment when the module was imported.
    monkeypatch.setattr(
        "deeptutor.services.config.loader.PROJECT_ROOT", paths.ADMIN_WORKSPACE_ROOT.parent
    )
    init_user_directories()


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> Iterator[OutsideServers]:
    servers = OutsideServers()
    servers.install(monkeypatch)
    yield servers
    assert servers.unserved == []


@pytest.mark.asyncio
async def test_exec_tool_reports_generated_public_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path_service = get_path_service()
    workdir = path_service.get_task_workspace("chat", "turn_1") / "exec"

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            assert user_id == "user-1"
            assert request.command == "python build_pdf.py"
            assert request.workdir == str(workdir)
            work = Path(request.workdir)
            work.mkdir(parents=True, exist_ok=True)
            (work / "report.pdf").write_bytes(b"%PDF-1.4\n")
            (work / "build_pdf.py").write_text("print('internal')", encoding="utf-8")
            return ExecResult(stdout="created report.pdf\n", exit_code=0)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        code="python build_pdf.py",
        language="shell",
        _sandbox_user_id="user-1",
        _sandbox_workdir=str(workdir),
    )

    assert result.success is True
    assert "Generated artifacts" in result.content
    assert "report.pdf" in result.content
    # The model is told to mention the exact filename (the UI linkifies it); the
    # raw download URL is delivered out-of-band (sources/metadata), never in the
    # model-facing text, so the model can't paste it.
    assert "already presented" in result.content
    assert "/files/outputs/" not in result.content
    assert "build_pdf.py" not in result.content
    assert result.metadata["artifacts"][0]["filename"] == "report.pdf"
    # A local artifact URL is pinned to the data scope that produced it — the
    # default workspace is the empty id, so the parameter is present but blank.
    assert (
        result.metadata["artifacts"][0]["url"]
        == "/files/outputs/workspace/chat/chat/turn_1/exec/report.pdf?dt_workspace="
    )
    assert result.sources[0]["url"].endswith("/report.pdf?dt_workspace=")


@pytest.mark.asyncio
async def test_exec_tool_reports_missing_artifacts_after_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path_service = get_path_service()
    workdir = path_service.get_task_workspace("chat", "turn_1") / "exec"
    workdir.mkdir(parents=True, exist_ok=True)

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            return ExecResult(stdout="done\n", exit_code=0)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        code="python build_pdf.py",
        language="shell",
        _sandbox_user_id="user-1",
        _sandbox_workdir=str(workdir),
    )

    assert result.success is True
    assert "No new or changed artifacts were produced by this call." in result.content
    assert result.metadata["artifacts"] == []


@pytest.mark.asyncio
async def test_exec_tool_runs_python_source_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    path_service = get_path_service()
    code_workdir = path_service.get_task_workspace("chat", "turn_1") / "code_runs"
    captured: dict[str, Any] = {}

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            captured["request"] = request
            run_dir = Path(request.workdir)
            assert run_dir == code_workdir
            source = next(run_dir.glob(".deeptutor/exec_calls/python_*/main.py"))
            assert source.read_text(encoding="utf-8") == "print(2 + 2)"
            return ExecResult(stdout="4\n", exit_code=0)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        code="print(2 + 2)",
        _sandbox_user_id="user-1",
        _sandbox_code_workdir=str(code_workdir),
        _sandbox_env={"PIP_TARGET": "/shared/python-packages"},
    )

    assert result.success is True
    assert result.metadata["language"] == "python"
    assert captured["request"].command.startswith("python3 .deeptutor/exec_calls/python_")
    assert captured["request"].command.endswith("/main.py")
    assert captured["request"].env["PIP_TARGET"] == "/shared/python-packages"


@pytest.mark.asyncio
async def test_exec_tool_creates_a_pdf_with_the_real_python_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.services.sandbox.backends import RestrictedSubprocessBackend
    from deeptutor.services.workspace.execution import prepare_workspace_execution_env

    path_service = get_path_service()
    turn_dir = path_service.get_task_workspace("chat", "turn_pdf")
    code_workdir = turn_dir / "code_runs"
    backend = RestrictedSubprocessBackend()

    class DirectSandboxService:
        async def run(self, request, *, user_id: str):
            return await backend.exec(request)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: DirectSandboxService())

    result = await ExecTool().execute(
        code=(
            "from reportlab.pdfgen import canvas\n"
            "pdf = canvas.Canvas('deeptutor_intro.pdf')\n"
            "pdf.drawString(72, 760, 'DeepTutor')\n"
            "pdf.save()\n"
            "print('created deeptutor_intro.pdf')\n"
        ),
        _sandbox_code_workdir=str(code_workdir),
        _sandbox_env=prepare_workspace_execution_env(turn_dir),
    )

    pdf_path = code_workdir / "deeptutor_intro.pdf"
    assert result.success is True
    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert [row["filename"] for row in result.metadata["artifacts"]] == ["deeptutor_intro.pdf"]


@pytest.mark.asyncio
async def test_exec_tool_hides_physical_workspace_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    path_service = get_path_service()
    workspace_root = path_service.workspace_root.resolve()
    workdir = workspace_root / "outputs" / "chat" / "session" / "turn" / "exec"
    workdir.mkdir(parents=True)

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            return ExecResult(
                stderr=f'Traceback: File "{workspace_root}/outputs/chat/job.py"\n',
                exit_code=1,
                error=f"failed below {workspace_root}/outputs/chat/job.py",
            )

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        code="exit 1",
        language="shell",
        _sandbox_workdir=str(workdir),
        _workspace_root=str(workspace_root),
    )

    assert str(workspace_root) not in result.content
    assert "outputs/chat/job.py" in result.content
    assert str(workspace_root) not in result.metadata["sandbox_error"]


@pytest.mark.asyncio
async def test_brainstorm_tool_passes_llm_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    _tutor, model = serve_models(monkeypatch)
    model.answer = "## 1. Test idea\n- Rationale: worth exploring\n"

    result = await BrainstormTool().execute(
        topic="agent-native tutoring",
        context="Focus on fast ideation",
        model="gpt-test",
    )

    assert result.content == "## 1. Test idea\n- Rationale: worth exploring"
    [request] = model.requests
    assert request["model"] == "gpt-test"
    assert "breadth-first brainstorming engine" in model.prompt
    assert model.prompt.endswith(
        "## Topic\nagent-native tutoring\n\n## Context\nFocus on fast ideation"
    )


@pytest.mark.asyncio
async def test_rag_tool_forwards_query_and_extra_kwargs(servers: OutsideServers) -> None:
    servers.lightrag_server("demo-kb", "grounded answer", "book.pdf", search_mode="naive")

    result = await RAGTool().execute(
        query="what is a tensor",
        kb_name="demo-kb",
        mode="hybrid",
        only_need_context=True,
    )

    assert result.content == "grounded answer"
    assert result.metadata["provider"] == "lightrag-server"
    assert servers.lightrag_server_requests == [
        {"query": "what is a tensor", "mode": "hybrid", "only_need_context": True}
    ]


@pytest.mark.asyncio
async def test_rag_tool_forwards_the_number_of_passages(servers: OutsideServers) -> None:
    servers.ima("ima-kb", ("Chapter 3", "tensors"), ("tensor", "rank"))

    result = await RAGTool().execute(query="what is a tensor", kb_name="ima-kb", top_k=1)

    assert [row["title"] for row in result.sources] == ["Chapter 3"]


@pytest.mark.asyncio
async def test_rag_tool_cites_retrieved_sources(servers: OutsideServers) -> None:
    """The retrieval's own provenance must reach the citation stream — echoing
    the query back was all a grounded answer used to carry (issue #694)."""
    servers.ima("demo-kb", ("Chapter 3", "…tensors…"), ("tensor", "…rank…"))

    result = await RAGTool().execute(query="what is a tensor", kb_name="demo-kb")

    assert [s["chunk_id"] for s in result.sources] == ["demo-kb-0", "demo-kb-1"]
    assert [s["title"] for s in result.sources] == ["Chapter 3", "tensor"]
    assert all(s["type"] == "rag" and s["kb_name"] == "demo-kb" for s in result.sources)
    assert "…tensors…" in result.sources[0]["content"]
    assert "…rank…" in result.sources[1]["content"]
    assert "…tensors…" in result.content and "…rank…" in result.content


@pytest.mark.asyncio
async def test_rag_tool_falls_back_to_query_echo(servers: OutsideServers) -> None:
    """An engine that surfaces no provenance still names the KB it consulted."""
    servers.lightrag_server("demo-kb", "grounded answer")

    result = await RAGTool().execute(query="what is a tensor", kb_name="demo-kb")

    assert result.content == "grounded answer"
    assert result.sources == [{"type": "rag", "query": "what is a tensor", "kb_name": "demo-kb"}]


@pytest.mark.asyncio
async def test_rag_tool_reports_successful_empty_retrieval(servers: OutsideServers) -> None:
    """A no-hit search must remain visible instead of becoming empty tool output."""
    servers.lightrag_server("demo-kb", "")

    result = await RAGTool().execute(query="what is a tensor", kb_name="demo-kb")

    assert len(servers.lightrag_server_requests) == 1
    assert result.content == (
        "No matching content was found in knowledge base 'demo-kb'. "
        "The search completed successfully."
    )
    assert result.sources == []
    assert result.success is True
    assert "error_type" not in result.metadata


@pytest.mark.asyncio
async def test_rag_tool_does_not_disguise_errors_as_empty_results(servers: OutsideServers) -> None:
    servers.lightrag_server("demo-kb", "")
    # httpx gives a time-out no text, so the engine has none to pass on.
    servers.failure = httpx.ReadTimeout("")

    result = await RAGTool().execute(query="what is a tensor", kb_name="demo-kb")

    assert result.content == "Knowledge base 'demo-kb' search failed (retrieval_error)."
    assert result.sources == []
    assert result.success is False
    assert result.metadata["error_type"] == "retrieval_error"


@pytest.mark.asyncio
async def test_rag_tool_preserves_ima_failure_message_without_claiming_a_source(
    servers: OutsideServers,
) -> None:
    """A failed remote search is not a completed retrieval or a citable match."""
    servers.ima("demo-kb", ("Chapter 3", "…tensors…"))
    servers.failure = httpx.ConnectError("connection refused")

    result = await RAGTool().execute(query="multiplication", kb_name="demo-kb")

    assert result.content == ("Tencent IMA could not be reached. Check the connection and retry.")
    assert result.sources == []
    assert result.success is False


@pytest.mark.asyncio
async def test_rag_tool_does_not_report_reindex_required_as_no_matches(
    libraries, library_search
) -> None:
    libraries.site("demo-kb", {"notes.md": "Multiplication is repeated addition."})

    result = await RAGTool().execute(query="multiplication", kb_name="demo-kb")

    assert result.metadata["needs_reindex"] is True
    assert result.sources == []
    assert result.success is False
    assert result.public_result["content"] == t("tool.library_needs_reindex")


@pytest.mark.asyncio
async def test_rag_tool_searches_a_ready_library_without_reindexing(
    libraries, library_search
) -> None:
    library = libraries.site("demo-kb", {"notes.md": "Multiplication is repeated addition."})
    await asyncio.to_thread(
        seed_library,
        library.folder,
        library_search.fresh_label(),
        {"notes.md": "Multiplication is repeated addition."},
    )

    result = await RAGTool().execute(query="multiplication", kb_name="demo-kb")

    assert result.success is True
    assert "Multiplication is repeated addition." in result.content
    assert result.sources[0]["document_key"] == "notes.md"
    assert result.metadata.get("needs_reindex", False) is False


@pytest.mark.asyncio
async def test_rag_tool_says_itself_that_a_library_needs_reindexing(
    libraries, library_search
) -> None:
    libraries.site("demo-kb", {"notes.md": "Multiplication is repeated addition."})

    result = await RAGTool().execute(query="multiplication", kb_name="demo-kb")

    assert result.content == "Knowledge base FTS index needs rebuilding."
    assert result.sources == []
    assert result.success is False
    assert result.public_result["content"] == t("tool.library_needs_reindex")


@pytest.mark.asyncio
async def test_rag_tool_rejects_empty_query(servers: OutsideServers) -> None:
    servers.lightrag_server("demo-kb", "should not run")

    with pytest.raises(ValueError, match="RAG query must be a non-empty string"):
        await RAGTool().execute(query="  ", kb_name="demo-kb")

    assert servers.lightrag_server_requests == []


@pytest.mark.real_llm_resolver
@pytest.mark.asyncio
async def test_web_search_tool_cites_the_answer(
    servers: OutsideServers, casdoor_models, tmp_path
) -> None:
    catalog = model_catalog()
    catalog["services"]["search"] = {
        "active_profile_id": "s",
        "profiles": [{"id": "s", "name": "Serper", "provider": "serper", "api_key": "k"}],
    }
    casdoor_models(catalog)
    servers.web_results = [
        {"title": "Example", "snippet": "web summary", "link": "https://example.com"}
    ]

    result = await WebSearchTool().execute(query="latest benchmark", output_dir=str(tmp_path))

    assert servers.asked == [("web", "latest benchmark")]
    assert "**[1] Example**\nweb summary\n" in result.content
    assert result.sources == [{"type": "web", "url": "https://example.com", "title": "Example"}]
    [saved] = tmp_path.glob("search_serper_*.json")
    assert json.loads(saved.read_text(encoding="utf-8"))["answer"] == result.content


@pytest.mark.asyncio
async def test_exec_tool_runs_python_via_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    path_service = get_path_service()
    workdir = path_service.get_task_workspace("chat", "turn_1") / "code_runs"

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            assert user_id == "user-1"
            assert request.command.startswith("python3 .deeptutor/exec_calls/python_")
            run_dir = Path(request.workdir)
            assert run_dir == workdir
            source = next(run_dir.glob(".deeptutor/exec_calls/python_*/main.py"))
            assert source.read_text(encoding="utf-8") == "print(2 + 2)"
            (run_dir / "result.txt").write_text("ok", encoding="utf-8")
            return ExecResult(stdout="4\n", exit_code=0)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        language="python",
        code="print(2 + 2)",
        _sandbox_user_id="user-1",
        _sandbox_code_workdir=str(workdir),
    )

    assert result.success is True
    assert "4" in result.content
    assert result.metadata["language"] == "python"
    assert result.metadata["command"].startswith("python3 .deeptutor/exec_calls/python_")
    # The program-generated file surfaces; the source file we wrote is filtered.
    artifact_names = [row["filename"] for row in result.metadata["artifacts"]]
    assert "result.txt" in artifact_names
    assert "main.py" not in artifact_names


@pytest.mark.asyncio
async def test_exec_tool_warns_when_no_artifacts_are_generated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path_service = get_path_service()
    workdir = path_service.get_task_workspace("chat", "turn_1") / "code_runs"

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            return ExecResult(stdout="PDF created\n", exit_code=0)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        language="python",
        code="print('PDF created')",
        _sandbox_user_id="user-1",
        _sandbox_code_workdir=str(workdir),
    )

    assert result.success is True
    assert "No new or changed artifacts were produced by this call." in result.content
    assert result.metadata["artifacts"] == []
    assert result.sources == []


@pytest.mark.asyncio
async def test_exec_tool_compiles_cpp(monkeypatch: pytest.MonkeyPatch) -> None:
    path_service = get_path_service()
    workdir = path_service.get_task_workspace("chat", "turn_1") / "code_runs"
    captured: dict[str, Any] = {}

    class FakeSandboxService:
        async def run(self, request, *, user_id: str):
            captured["command"] = request.command
            run_dir = Path(request.workdir)
            assert run_dir == workdir
            assert next(run_dir.glob(".deeptutor/exec_calls/cpp_*/main.cpp")).exists()
            return ExecResult(stdout="hi\n", exit_code=0)

    import deeptutor.services.sandbox as sandbox_pkg

    monkeypatch.setattr(sandbox_pkg, "get_sandbox_service", lambda: FakeSandboxService())

    result = await ExecTool().execute(
        language="cpp",
        code="int main(){}",
        _sandbox_code_workdir=str(workdir),
    )

    assert result.success is True
    assert captured["command"].startswith("c++ -std=c++17 .deeptutor/exec_calls/cpp_")
    assert " -O2 -o .deeptutor/exec_calls/cpp_" in captured["command"]


def test_exec_tool_uses_windows_shell_syntax(monkeypatch: pytest.MonkeyPatch) -> None:
    import deeptutor.tools.exec_tool as exec_module

    monkeypatch.setattr(exec_module.sys, "platform", "win32")

    assert ExecTool._command_for_platform("python", has_stdin=False) == "python main.py"
    assert (
        ExecTool._command_for_platform("cpp", has_stdin=True)
        == "$stdinText = Get-Content -Raw stdin.txt; g++ -std=c++17 -O2 main.cpp -o prog.exe; if ($LASTEXITCODE -eq 0) { $stdinText | & .\\prog.exe }"
    )
    command = ExecTool._command_for_platform(
        "python",
        has_stdin=True,
        call_dir="C:/Deep Tutor/runtime/exec_calls/python_1",
    )
    assert command == (
        "Get-Content 'C:\\Deep Tutor\\runtime\\exec_calls\\python_1\\stdin.txt' | "
        "python 'C:\\Deep Tutor\\runtime\\exec_calls\\python_1\\main.py'"
    )


@pytest.mark.asyncio
async def test_exec_tool_rejects_bad_input() -> None:
    tool = ExecTool()
    with pytest.raises(ValueError, match="Unsupported exec language"):
        await tool.execute(language="ruby", code="puts 1")
    with pytest.raises(ValueError, match="non-empty 'code'"):
        await tool.execute(language="python", code="   ")


@pytest.mark.asyncio
async def test_reason_tool_passes_llm_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    _tutor, model = serve_models(monkeypatch)
    model.answer = "reasoned"

    result = await ReasonTool().execute(
        query="derive the formula",
        context="prior work",
        api_key="key",
        base_url="https://models.test/v1",
        model="gpt-test",
    )

    assert result.content == "reasoned"
    [request] = model.requests
    assert request["model"] == "gpt-test"
    assert model.urls == ["https://models.test/v1/chat/completions"]
    assert "deep reasoning engine" in model.prompt
    assert model.prompt.endswith("## Context\nprior work\n\n## Reasoning Focus\nderive the formula")


@pytest.mark.asyncio
async def test_paper_search_tool_formats_papers(
    servers: OutsideServers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 0))]
    )
    # Another test may have searched within the interval that arXiv asks for.
    monkeypatch.setattr("deeptutor.services.search.sources.arxiv._NEXT_API", 0.0)
    servers.arxiv_feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        "<id>http://arxiv.org/abs/2401.05678v2</id><title>Graph Learning 101</title>"
        "<summary>A compact abstract.</summary>"
        "<author><name>Ada</name></author><author><name>Grace</name></author>"
        "<published>2024-01-02T03:04:05Z</published></entry></feed>"
    )

    result = await PaperSearchToolWrapper().execute(query="graph learning", years_limit=None)

    [(server, asked)] = servers.asked
    assert (server, asked) == ("arxiv", "graph learning")
    assert result.content == (
        "**Graph Learning 101** (2024)\nAuthors: Ada, Grace\narXiv: 2401.05678\n"
        "URL: https://arxiv.org/abs/2401.05678v2\nAbstract: A compact abstract.\n"
    )
    [source] = result.sources
    assert source["provider"] == "arxiv"
    assert source["title"] == "Graph Learning 101"


@pytest.mark.asyncio
async def test_tool_registry_exposes_no_legacy_execution_aliases() -> None:
    class DummyTool(BaseTool):
        def __init__(self, tool_name: str) -> None:
            self._tool_name = tool_name
            self.calls: list[dict[str, Any]] = []

        def get_definition(self) -> ToolDefinition:
            param_name = {
                "rag": "query",
                "exec": "code",
            }[self._tool_name]
            return ToolDefinition(
                name=self._tool_name,
                description="dummy",
                parameters=[ToolParameter(name=param_name, type="string")],
            )

        async def execute(self, **kwargs: Any) -> ToolResult:
            self.calls.append(kwargs)
            return ToolResult(content=self._tool_name)

    rag = DummyTool("rag")
    code = DummyTool("exec")

    registry = ToolRegistry()
    registry.register(rag)
    registry.register(code)

    rag_result = await registry.execute("rag_hybrid", query="find this")
    code_result = await registry.execute("exec", language="python", code="print(1)")

    assert rag_result.content == "rag"
    assert rag.calls[0]["mode"] == "hybrid"
    assert rag.calls[0]["query"] == "find this"
    assert code_result.content == "exec"
    assert code.calls[0]["code"] == "print(1)"
    assert code.calls[0]["language"] == "python"
    for removed_name in ("code_execution", "run_code", "code_execute"):
        assert registry.get(removed_name) is None
        with pytest.raises(KeyError, match="Unknown tool"):
            await registry.execute(removed_name, code="print(2)")
