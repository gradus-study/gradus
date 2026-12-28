"""Read a PR's labels, description and paths without accessing application data."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


def git(repo: Path, *args: str) -> str:
    """Run Git in the given repository; production checks use read-only commands."""
    result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout


# The published interfaces of both programs.
CONTRACTS = "contracts/"


def default_base_ref() -> str | None:
    """Name the branch a change is judged against.

    In a pull request that is its target branch, which GitHub Actions names in GITHUB_BASE_REF.
    On a push or manually dispatched run, compare against the pushed commit's parent when
    GitHub provides one.  Elsewhere it is the remote's default branch.
    """
    if os.environ.get("GITHUB_EVENT_NAME") in {"push", "workflow_dispatch"}:
        before = os.environ.get("GITHUB_EVENT_BEFORE", "").strip()
        if not before or set(before) == {"0"}:
            return None
        return before
    return f"origin/{os.environ.get('GITHUB_BASE_REF') or 'HEAD'}"


def incremental_base(repo: Path, base_ref: str | None) -> tuple[str | None, str | None]:
    """Resolve an incremental base, allowing push events without usable history to skip."""
    if base_ref is None:
        return None, "push event has no previous commit"
    try:
        return merge_base(repo, base_ref), None
    except ValueError:
        if os.environ.get("GITHUB_EVENT_NAME") in {"push", "workflow_dispatch"}:
            return None, f"push baseline {base_ref} is not present in the checkout"
        raise


def merge_base(repo: Path, base_ref: str) -> str:
    """Find the common ancestor, failing closed when history is missing."""
    try:
        return git(repo, "merge-base", "HEAD", base_ref).strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            f"{base_ref}：无法计算 merge-base；请运行 git fetch --no-tags origin，"
            "浅克隆还需 git fetch --unshallow；没有 origin/HEAD 时运行 "
            "git remote set-head origin --auto，然后重跑检查。"
        ) from exc


def changed_files(repo: Path, base: str) -> dict[str, str]:
    """Return statuses against base, including local edits and untracked files."""
    # Disabling rename detection counts both owners when a file crosses contexts.
    fields = git(repo, "diff", "--name-status", "--no-renames", "-z", base, "--").split("\0")
    changes = dict(zip(fields[1::2], fields[0::2]))
    for path in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if path:
            changes[path] = "A"
    return changes


def _pull_request(event_path: str | None) -> dict:
    """The pull request in the GitHub event payload, or an empty one for local runs."""
    if not event_path:
        return {}
    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    pr = event.get("pull_request", {}) if isinstance(event, dict) else None
    if not isinstance(pr, dict):
        raise ValueError(f"{event_path}：事件必须是 JSON 对象；请提供 GitHub PR 事件文件。")
    return pr


def labels_from_event(event_path: str | None) -> set[str]:
    """Read label names from the GitHub event payload, or none for local runs."""
    labels = _pull_request(event_path).get("labels", [])
    if not isinstance(labels, list) or not all(
        isinstance(label, dict) and isinstance(label.get("name"), str) for label in labels
    ):
        raise ValueError(f"{event_path}：labels 格式错误；请提供含 name 字段的 PR 标签列表。")
    return {label["name"] for label in labels}


def body_from_event(event_path: str | None) -> str:
    """Read the pull request's description, or an empty one for local runs."""
    # GitHub sends null for an empty description and CRLF line ends.
    body = _pull_request(event_path).get("body") or ""
    if not isinstance(body, str):
        raise ValueError(f"{event_path}：body 格式错误；请提供 GitHub PR 事件文件。")
    return body.replace("\r\n", "\n")


def without_script_comments(source: str) -> str:
    """JavaScript or TypeScript with its comments left out and its strings kept.

    Regular expression literals are not recognised; a `//` inside one ends the line early.
    """
    out: list[str] = []
    index, quote = 0, ""
    while index < len(source):
        char = source[index]
        if quote:
            out.append(char)
            if char == "\\" and index + 1 < len(source):
                out.append(source[index + 1])
                index += 1
            elif char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
            out.append(char)
        elif source.startswith("//", index):
            end = source.find("\n", index)
            index = len(source) if end == -1 else end
            continue
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            index = len(source) if end == -1 else end + 2
            continue
        else:
            out.append(char)
        index += 1
    return "".join(out)
