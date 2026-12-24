# Modified by the Gradus project, 2026.
"""Workspace file tools for chat skill/script workflows."""

from __future__ import annotations

from contextlib import suppress
import difflib
from pathlib import Path
from typing import Any

from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.services.i18n import t
from deeptutor.services.public_errors import failed_tool_result
from deeptutor.tools.prompting import load_prompt_hints


class _OutsideWorkspace(PermissionError):
    """A path these tools may not touch, unlike one the system refuses."""


def _resolve_workspace_path(path: str, workspace: str, allowed_dir: str) -> Path:
    if not workspace or not allowed_dir:
        raise _OutsideWorkspace("workspace file tools are not available for this turn")
    raw = Path(str(path or ".")).expanduser()
    root = Path(workspace).expanduser().resolve()
    allowed = Path(allowed_dir).expanduser().resolve()
    candidate = raw if raw.is_absolute() else root / raw
    resolved = candidate.resolve()
    try:
        resolved.relative_to(allowed)
    except ValueError as exc:
        raise _OutsideWorkspace("path is outside the turn workspace") from exc
    return resolved


class _WorkspaceTool(BaseTool):
    def get_prompt_hints(self, language: str = "en"):
        return load_prompt_hints(self.name, language=language)

    @staticmethod
    def _resolve(kwargs: dict[str, Any], path: str) -> Path:
        return _resolve_workspace_path(
            path,
            str(kwargs.get("_workspace_dir") or ""),
            str(kwargs.get("_allowed_dir") or ""),
        )

    @staticmethod
    def _shown_path(kwargs: dict[str, Any], path: str) -> str:
        """``path`` as the learner knows it; the server's own directories stay out."""
        raw = Path(path or ".")
        if not raw.is_absolute():
            return raw.as_posix()
        for root in (kwargs.get("_workspace_dir"), kwargs.get("_allowed_dir")):
            with suppress(OSError, RuntimeError, ValueError):
                if root:
                    base = Path(root).expanduser().resolve()
                    return raw.resolve().relative_to(base).as_posix()
        return raw.name

    def _missing(self, content: str, path: str) -> ToolResult:
        return ToolResult(
            content=content,
            success=False,
            public_result={"content": t("file.not_found", path=path)},
        )

    def _failed(self, exc: Exception, key: str, action: str, path: str) -> ToolResult:
        if isinstance(exc, _OutsideWorkspace):
            return ToolResult(
                content=f"Error: {exc}",
                success=False,
                public_result={"content": t("file.outside")},
            )
        # An OSError's own text names the file by its path on the server.
        reason = (isinstance(exc, OSError) and exc.strerror) or type(exc).__name__
        return failed_tool_result(
            exc, key, tool=self.name, content=f"Error {action} {path}: {reason}", path=path
        )


class ReadFileTool(_WorkspaceTool):
    _DEFAULT_LIMIT = 2000
    _MAX_CHARS = 128_000

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="read_file",
            description="Read a text file from this turn's workspace with line pagination.",
            parameters=[
                ToolParameter(name="path", type="string", description="Path inside the workspace."),
                ToolParameter(
                    name="offset",
                    type="integer",
                    description="1-indexed line number to start from.",
                    required=False,
                ),
                ToolParameter(
                    name="limit",
                    type="integer",
                    description="Maximum lines to return.",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        path = str(kwargs.get("path") or "")
        shown = self._shown_path(kwargs, path)
        try:
            fp = self._resolve(kwargs, path)
            if not fp.exists():
                return self._missing(f"Error: file not found: {shown}", shown)
            if not fp.is_file():
                return self._missing(f"Error: not a file: {shown}", shown)
            try:
                offset = max(1, int(kwargs.get("offset") or 1))
            except (TypeError, ValueError):
                offset = 1
            try:
                limit = max(1, int(kwargs.get("limit") or self._DEFAULT_LIMIT))
            except (TypeError, ValueError):
                limit = self._DEFAULT_LIMIT
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
            total = len(lines)
            if total == 0:
                return ToolResult(content=f"(empty file: {shown})")
            if offset > total:
                return ToolResult(
                    content=f"Error: offset {offset} is beyond end of file ({total} lines)",
                    success=False,
                )
            start = offset - 1
            end = min(start + limit, total)
            numbered = [f"{start + i + 1}| {line}" for i, line in enumerate(lines[start:end])]
            text = "\n".join(numbered)
            if len(text) > self._MAX_CHARS:
                text = text[: self._MAX_CHARS].rstrip() + "\n...[truncated]"
            suffix = (
                f"\n\n(showing lines {offset}-{end} of {total}; use offset={end + 1} to continue)"
                if end < total
                else f"\n\n(end of file; {total} lines total)"
            )
            return ToolResult(content=text + suffix)
        except Exception as exc:
            return self._failed(exc, "file.read_failed", "reading file", shown)


class WriteFileTool(_WorkspaceTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="write_file",
            description="Write a UTF-8 text file inside this turn's workspace.",
            parameters=[
                ToolParameter(name="path", type="string", description="Path inside the workspace."),
                ToolParameter(name="content", type="string", description="File contents."),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        path = str(kwargs.get("path") or "")
        shown = self._shown_path(kwargs, path)
        content = str(kwargs.get("content") or "")
        try:
            fp = self._resolve(kwargs, path)
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
            return ToolResult(content=f"Successfully wrote {len(content)} bytes to {shown}")
        except Exception as exc:
            return self._failed(exc, "file.write_failed", "writing file", shown)


class EditFileTool(_WorkspaceTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="edit_file",
            description="Edit a workspace text file by replacing old_text with new_text.",
            parameters=[
                ToolParameter(name="path", type="string", description="Path inside the workspace."),
                ToolParameter(name="old_text", type="string", description="Text to replace."),
                ToolParameter(name="new_text", type="string", description="Replacement text."),
                ToolParameter(
                    name="replace_all",
                    type="boolean",
                    description="Replace all occurrences instead of one.",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        path = str(kwargs.get("path") or "")
        shown = self._shown_path(kwargs, path)
        old_text = str(kwargs.get("old_text") or "")
        new_text = str(kwargs.get("new_text") or "")
        replace_all = bool(kwargs.get("replace_all") or False)
        try:
            fp = self._resolve(kwargs, path)
            if not fp.exists():
                return self._missing(f"Error: file not found: {shown}", shown)
            content = fp.read_text(encoding="utf-8", errors="replace")
            if old_text not in content:
                return ToolResult(
                    content=_not_found_message(shown, old_text, content),
                    success=False,
                    keep_content=True,
                )
            count = content.count(old_text)
            if count > 1 and not replace_all:
                return ToolResult(
                    content=(
                        f"Warning: old_text appears {count} times. Provide more context "
                        "or set replace_all=true."
                    ),
                    success=False,
                )
            updated = (
                content.replace(old_text, new_text)
                if replace_all
                else content.replace(old_text, new_text, 1)
            )
            fp.write_text(updated, encoding="utf-8")
            return ToolResult(content=f"Successfully edited {shown}")
        except Exception as exc:
            return self._failed(exc, "file.edit_failed", "editing file", shown)


class ListDirTool(_WorkspaceTool):
    _DEFAULT_MAX = 200
    _IGNORE = {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        ".pytest_cache",
        ".ruff_cache",
    }

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="list_dir",
            description="List files under this turn's workspace.",
            parameters=[
                ToolParameter(
                    name="path",
                    type="string",
                    description="Directory path inside the workspace.",
                    required=False,
                    default=".",
                ),
                ToolParameter(
                    name="recursive",
                    type="boolean",
                    description="Recursively list nested paths.",
                    required=False,
                ),
                ToolParameter(
                    name="max_entries",
                    type="integer",
                    description="Maximum entries to return.",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        path = str(kwargs.get("path") or ".")
        shown = self._shown_path(kwargs, path)
        recursive = bool(kwargs.get("recursive") or False)
        try:
            cap = max(1, int(kwargs.get("max_entries") or self._DEFAULT_MAX))
        except (TypeError, ValueError):
            cap = self._DEFAULT_MAX
        try:
            dp = self._resolve(kwargs, path)
            if not dp.exists():
                return self._missing(f"Error: directory not found: {shown}", shown)
            if not dp.is_dir():
                return self._missing(f"Error: not a directory: {shown}", shown)
            items: list[str] = []
            total = 0
            iterator = dp.rglob("*") if recursive else dp.iterdir()
            for item in sorted(iterator):
                if any(part in self._IGNORE for part in item.relative_to(dp).parts):
                    continue
                total += 1
                if len(items) < cap:
                    rel = item.relative_to(dp)
                    rel_posix = rel.as_posix()
                    items.append(f"{rel_posix}/" if item.is_dir() else rel_posix)
            if not items and total == 0:
                return ToolResult(content=f"Directory {shown} is empty")
            text = "\n".join(items)
            if total > cap:
                text += f"\n\n(truncated, showing first {cap} of {total} entries)"
            return ToolResult(content=text)
        except Exception as exc:
            return self._failed(exc, "file.list_failed", "listing directory", shown)


def _not_found_message(path: str, old_text: str, content: str) -> str:
    lines = content.splitlines(keepends=True)
    old_lines = old_text.splitlines(keepends=True)
    window = max(1, len(old_lines))
    best_ratio = 0.0
    best_start = 0
    for idx in range(max(1, len(lines) - window + 1)):
        ratio = difflib.SequenceMatcher(None, old_lines, lines[idx : idx + window]).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_start = idx
    if best_ratio > 0.5:
        diff = "\n".join(
            difflib.unified_diff(
                old_lines,
                lines[best_start : best_start + window],
                fromfile="old_text",
                tofile=f"{path} actual line {best_start + 1}",
                lineterm="",
            )
        )
        return f"Error: old_text not found. Best match ({best_ratio:.0%} similar):\n{diff}"
    return "Error: old_text not found. Verify the file content."


__all__ = ["EditFileTool", "ListDirTool", "ReadFileTool", "WriteFileTool"]
