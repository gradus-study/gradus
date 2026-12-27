# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path
import zipfile

import pytest

from deeptutor.core.tool_protocol import ToolResult
from deeptutor.services.path_service import PathService
from deeptutor.services.sandbox.backends import RestrictedSubprocessBackend
from deeptutor.services.session.artifact_attachments import fill_preview_text
from deeptutor.services.workspace import ContentWorkspaceService
from deeptutor.services.workspace.execution import prepare_workspace_execution_env
from deeptutor.tools.exec_tool import ExecTool
from deeptutor.tools.workspace import WorkspacePresentTool


def test_pptx_skill_teaches_only_unified_exec_and_logical_output_paths() -> None:
    root = Path(__file__).parents[2]
    skill = (root / "deeptutor" / "skills" / "builtin" / "pptx" / "SKILL.md").read_text()

    for removed_tool in ("code_execution", "run_code", "code_execute"):
        assert removed_tool not in skill
    assert "Use `exec` with complete Python source" in skill
    assert "`language: python`" in skill
    assert "**User workspace**" in skill
    assert "DEEPTUTOR_WORKSPACE_ROOT" not in skill
    assert "python -c" not in skill
    assert "heredoc" not in skill
    assert "$PWD" not in skill
    assert "command -v" not in skill
    assert "with your image-view capability" not in skill
    assert "`workspace_present` only presents a file to the user" in skill


def test_pptx_dependency_is_packaged_for_pip_source_and_docker_runner() -> None:
    root = Path(__file__).parents[2]

    assert '"python-pptx>=1.0.0"' in (root / "pyproject.toml").read_text()
    assert "python-pptx" in (root / "Dockerfile.runner").read_text()


CREATE_DECK = (
    "from pptx import Presentation\n"
    "from pptx.util import Inches\n"
    "import zipfile\n"
    "prs = Presentation()\n"
    "slide = prs.slides.add_slide(prs.slide_layouts[0])\n"
    "slide.shapes.title.text = 'DeepTutor PPTX smoke test'\n"
    "slide.placeholders[1].text = 'Generated through unified exec'\n"
    "path = 'deeptutor_smoke.pptx'\n"
    "prs.save(path)\n"
    "reopened = Presentation(path)\n"
    "assert len(reopened.slides) == 1\n"
    "assert reopened.slides[0].shapes.title.text == 'DeepTutor PPTX smoke test'\n"
    "with zipfile.ZipFile(path) as package:\n"
    "    assert 'ppt/presentation.xml' in package.namelist()\n"
    "print('verified deeptutor_smoke.pptx')\n"
)
REVISE_DECK = (
    "from pptx import Presentation\n"
    "prs = Presentation('deeptutor_smoke.pptx')\n"
    "slide = prs.slides.add_slide(prs.slide_layouts[5])\n"
    "slide.shapes.title.text = 'Verified revision'\n"
    "prs.save('deeptutor_smoke.pptx')\n"
    "reopened = Presentation('deeptutor_smoke.pptx')\n"
    "assert len(reopened.slides) == 2\n"
    "print('revised deeptutor_smoke.pptx')\n"
)


class DeckWorkspace:
    """One turn of a chat that writes a deck with the real sandbox runner."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.workspace_id = (
            ContentWorkspaceService().current_binding(ensure_output=True).workspace_id
        )
        self.turn_dir = root / "outputs" / "chat" / "session" / "turn"
        self.code_workdir = self.turn_dir / "code_runs"
        self.code_workdir.mkdir(parents=True)
        self.deck = self.code_workdir / "deeptutor_smoke.pptx"

    async def run(self, code: str) -> ToolResult:
        return await ExecTool().execute(
            code=code,
            language="python",
            _sandbox_user_id="pptx-test",
            _sandbox_code_workdir=str(self.code_workdir),
            _sandbox_env=prepare_workspace_execution_env(self.turn_dir, workspace_root=self.root),
            _workspace_id=self.workspace_id,
            _workspace_root=str(self.root),
        )

    async def present(self, result: ToolResult) -> ToolResult:
        path = result.metadata["artifacts"][0]["relative_path"]
        return await WorkspacePresentTool().execute(
            items=[{"path": path}], _workspace_id=self.workspace_id
        )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DeckWorkspace:
    import deeptutor.services.sandbox as sandbox_package
    import deeptutor.services.workspace as workspace_package
    from deeptutor.services.workspace import service as workspace_service_module
    import deeptutor.tools.workspace as workspace_tools

    runtime_paths = PathService(workspace_root=tmp_path / "runtime")
    runtime_paths.ensure_all_directories()
    monkeypatch.setattr(workspace_service_module, "get_path_service", lambda: runtime_paths)
    root = tmp_path / "chosen-workspace"
    root.mkdir()
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ROOT", str(root))
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(tmp_path))
    service = ContentWorkspaceService()

    class DirectSandboxService:
        async def run(self, request, *, user_id: str):
            return await RestrictedSubprocessBackend().exec(request)

    monkeypatch.setattr(sandbox_package, "get_sandbox_service", lambda: DirectSandboxService())
    monkeypatch.setattr(workspace_package, "get_content_workspace_service", lambda: service)
    monkeypatch.setattr(workspace_tools, "get_content_workspace_service", lambda: service)
    return DeckWorkspace(root)


@pytest.mark.asyncio
async def test_a_deck_can_be_revised_and_stays_in_outputs(workspace: DeckWorkspace) -> None:
    await workspace.run(CREATE_DECK)

    # The same turn-local folder: the model revises the deck without knowing a host path.
    result = await workspace.run(REVISE_DECK)

    assert result.success is True
    assert str(workspace.root) not in result.content
    assert not (workspace.root / "deeptutor_smoke.pptx").exists()
    workspace.deck.relative_to(workspace.root / "outputs")
    assert workspace.deck.stat().st_size > 1_000
    with zipfile.ZipFile(workspace.deck) as package:
        assert package.testzip() is None
        assert "[Content_Types].xml" in package.namelist()
        assert "ppt/slides/slide1.xml" in package.namelist()
        assert "ppt/slides/slide2.xml" in package.namelist()


@pytest.mark.asyncio
async def test_a_written_deck_is_reported_but_not_yet_presented(workspace: DeckWorkspace) -> None:
    result = await workspace.run(CREATE_DECK)

    [artifact] = result.metadata["artifacts"]
    assert artifact["filename"] == "deeptutor_smoke.pptx"
    assert artifact["relative_path"].startswith("outputs/")
    assert artifact["mime_type"] == (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )
    assert result.metadata["workspace_items"] == []
    assert result.sources == []
    assert "not yet presented" in result.content


@pytest.mark.asyncio
async def test_presenting_a_revised_deck_shows_the_new_content(workspace: DeckWorkspace) -> None:
    first = await workspace.present(await workspace.run(CREATE_DECK))
    revised = await workspace.run(REVISE_DECK)

    presentation = await workspace.present(revised)

    [shown] = presentation.metadata["workspace_items"]
    [artifact] = revised.metadata["artifacts"]
    assert revised.metadata["workspace_items"] == []
    assert revised.sources == []
    assert shown["relative_path"] == artifact["relative_path"]
    assert shown["generated"] is True
    assert shown["url"].startswith("/files/workspace-items/")
    assert presentation.sources == [{"type": "workspace_item", **shown}]
    assert first.metadata["workspace_items"][0]["workspace_item_id"] != shown["workspace_item_id"]
    preview = [{key: shown[key] for key in ("filename", "url", "mime_type")}]
    await fill_preview_text(preview)
    assert "DeepTutor PPTX smoke test" in preview[0]["extracted_text"]
    assert "Verified revision" in preview[0]["extracted_text"]
