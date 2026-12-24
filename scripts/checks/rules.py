#!/usr/bin/env python3
"""Rule checks validate docs/rules wording, internal links and PR review labels.

Run with Python 3.11+ from any directory. The default root is this repository.
An event file supplied by --event-path or GITHUB_EVENT_PATH enables the PR
label check; without one, only the working tree is checked.
All checks use the standard library and require neither network nor tokens.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

RULES = Path("docs/rules")
# Rules, glossaries and context maps constrain several contexts at once, so a
# wrong change is hard to take back and the user reviews every one of them.
REVIEWED = (RULES, Path("docs/domain"))
REVIEW_LABEL = "待用户审阅"
PENDING_HEADING = "## 还没做到"
# Never entered when looking for AGENTS.md files; data/ holds private user files.
SKIPPED_DIRS = {"data", "dist", "node_modules", "venv"}

HISTORY_FIX = "只写现在怎么做，直接写原因；改了什么、为什么改写在 PR 里。"
# \b treats Chinese characters as word characters, so boundaries are spelled out.
FORBIDDEN = (
    (
        "编号",
        re.compile(
            r"(?<![A-Za-z0-9])(?:D-[0-9]+|D[0-9]{2,4}|GR-[0-9]+|PR ?#?[0-9]+)(?![A-Za-z0-9])"
            r"|(?<!&)#[0-9]+(?![A-Za-z0-9-])"
        ),
    ),
    (
        "日期",
        re.compile(
            r"(?<![0-9])20[0-9]{2}[-/.][0-9]{1,2}(?:[-/.][0-9]{1,2})?(?![0-9])"
            r"|(?<![0-9])20[0-9]{2} ?年|(?<![0-9])[0-9]{1,2} ?月 ?[0-9]{1,2} ?日"
        ),
    ),
    ("记录改动的字样", re.compile(r"修订|原为|原文为|原写|已取代|已被取代|补记|已作废")),
)
LINK = re.compile(
    r"(?<!!)\[[^\]]*\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)|!\[[^\]]*\]\(<?([^)\s>]+)>?\)"
)
FENCE = re.compile(r"^ {0,3}(```|~~~)")
SCHEME = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:")


def _lines(text: str, *, skip_code: bool) -> list[tuple[int, str]]:
    """Return numbered lines, optionally without fenced code blocks."""
    kept, fence = [], None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if skip_code and match:
            if fence is None:
                fence = match[1]
            elif fence == match[1]:
                fence = None
            continue
        if fence is None:
            kept.append((number, line))
    return kept


def _without_section(text: str, heading: str) -> str:
    """Drop one level-two section, from its heading to the next one."""
    kept, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.strip() == heading
        if not inside:
            kept.append(line)
    return "\n".join(kept).rstrip()


def check_wording(root: Path) -> list[str]:
    """Reject identifiers, dates and change notes in rule files.

    Args:
        root: Repository containing docs/rules.

    Returns:
        Chinese diagnostics with file, line and remediation, or an empty list.
        Link targets are exempt.
    """
    files = sorted((root / RULES).glob("**/*.md"))
    if not files:
        return [f"{RULES}/：没有规则文件；请恢复该目录，或用 --root 指向仓库根目录。"]
    errors = []
    for path in files:
        relative = path.relative_to(root)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            errors.append(f"{relative}：无法读取 UTF-8 文本；请恢复文件并保存为 UTF-8。")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            visible = re.sub(r"\]\([^)]*\)", "]", line)
            for name, pattern in FORBIDDEN:
                match = pattern.search(visible)
                if match:
                    errors.append(
                        f"{relative}:{number}：出现{name}「{match[0]}」；请删掉。{HISTORY_FIX}"
                    )
    return errors


def _linked_files(root: Path) -> list[Path]:
    """Return docs/ Markdown and every AGENTS.md of the repository."""
    found = {root / "AGENTS.md", *(root / "docs").glob("**/*.md")}
    for directory, children, files in os.walk(root):
        children[:] = [c for c in children if c not in SKIPPED_DIRS and not c.startswith(".")]
        if "AGENTS.md" in files:
            found.add(Path(directory) / "AGENTS.md")
    return sorted(path for path in found if path.is_file())


def check_links(root: Path) -> list[str]:
    """Check that relative Markdown links point to files inside the repository.

    Args:
        root: Repository whose docs/ Markdown and AGENTS.md files are read.

    Returns:
        Chinese diagnostics with file, line and remediation, or an empty list.
        External links, in-page anchors and fenced code are not checked.
    """
    errors = []
    for path in _linked_files(root):
        relative = path.relative_to(root)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            errors.append(f"{relative}：无法读取 UTF-8 文本；请恢复文件并保存为 UTF-8。")
            continue
        for number, line in _lines(text, skip_code=True):
            for match in LINK.finditer(re.sub(r"`[^`]*`(?!\]\()", "", line)):
                target = (match[1] or match[2]).split("#", 1)[0]
                if not target or SCHEME.match(target):
                    continue
                resolved = (path.parent / target).resolve()
                if not resolved.is_relative_to(root.resolve()) or not resolved.exists():
                    errors.append(
                        f"{relative}:{number}：链接「{target}」指向的文件不存在或在仓库外；"
                        "请改成现有文件的相对路径，文件已删除就连同这句话一起改。"
                    )
    return errors


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run a read-only Git command in root and capture its raw output."""
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        timeout=30,
        check=False,
    )


def _only_pending_section_changed(root: Path, base: str, head: str, path: str) -> bool:
    """Tell whether a rule file changed only in its closing 还没做到 section.

    Recording what the code has caught up with does not change any rule. Added
    and deleted files never qualify.
    """
    versions = [_git(root, "show", f"{commit}:{path}") for commit in (base, head)]
    if any(version.returncode for version in versions):
        return False
    before, after = (
        _without_section(version.stdout.decode("utf-8", "replace"), PENDING_HEADING)
        for version in versions
    )
    return before == after


def check_review_label(root: Path, event_path: Path) -> list[str]:
    """Require the user-review label when rules, glossaries or maps change.

    Args:
        root: Git checkout with the event's base and head history available.
        event_path: GitHub pull_request JSON payload with labels and commit SHAs.

    Returns:
        Chinese diagnostics for invalid events, missing history or missing labels.
        Changes use the merge-base diff, including removals and rename sources,
        so moving a rule elsewhere cannot bypass review.
    """
    try:
        event = json.loads(event_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return [
            (
                f"{event_path}：无法读取 PR 事件 JSON；"
                "请将 --event-path 或 GITHUB_EVENT_PATH 指向有效的 pull_request 事件文件。"
            )
        ]
    pr = event.get("pull_request") if isinstance(event, dict) else None
    if not isinstance(pr, dict):
        return [f"{event_path}：缺少 pull_request；请提供完整的 pull_request 事件 JSON。"]
    labels = pr.get("labels")
    if not isinstance(labels, list) or any(
        not isinstance(label, dict) or not isinstance(label.get("name"), str) for label in labels
    ):
        return [f"{event_path}：缺少有效的 pull_request.labels；请提供含标签列表的 PR 事件。"]
    shas = []
    for side in ("base", "head"):
        commit = pr.get(side)
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40,64}", sha):
            return [
                (
                    f"{event_path}：缺少有效的 pull_request.{side}.sha；"
                    "请提供含 base/head 完整提交 SHA 的 PR 事件。"
                )
            ]
        shas.append(sha)
    if REVIEW_LABEL in {label["name"] for label in labels}:
        return []
    try:
        merge_base = _git(root, "merge-base", *shas)
        if merge_base.returncode:
            return [
                (
                    "无法找到 PR 的 base 与 head 的共同祖先；"
                    "请将 actions/checkout 的 fetch-depth 设为 0，获取两端完整历史后重跑检查。"
                )
            ]
        base, head = merge_base.stdout.decode().strip(), shas[1]
        # Disable rename detection so moves out of these directories stay visible.
        diff = _git(
            root, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
            base, head, "--", *(f"{directory}/" for directory in REVIEWED),
        )  # fmt: skip
        if diff.returncode:
            return ["无法比较 PR 的改动；请确认 --root 指向完整的 Git 仓库后重跑检查。"]
        changed = [os.fsdecode(path) for path in diff.stdout.split(b"\0") if path]
        return [
            f"{path}：PR 改了规则、词表或领域图，但缺少「{REVIEW_LABEL}」标签；"
            f"请为 PR 添加「{REVIEW_LABEL}」标签，并等项目负责人在 PR 评论中同意。"
            f"只改规则文件末尾的“{PENDING_HEADING.removeprefix('## ')}”不需要标签。"
            for path in changed
            if not (
                path.startswith(f"{RULES}/")
                and _only_pending_section_changed(root, base, head, path)
            )
        ]
    except (OSError, subprocess.TimeoutExpired):
        return ["无法运行 git；请安装 Git、确认 --root 指向仓库后重跑检查。"]


def main(argv: list[str] | None = None) -> int:
    """Run working-tree checks and, when an event is present, the PR label check.

    Args:
        argv: CLI arguments, or None to read the process arguments.

    Returns:
        Zero on success, one on check failure. Prints actionable diagnostics.
    """
    parser = argparse.ArgumentParser(description="检查规则文件的写法、文档内部链接和 PR 审阅标签。")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="仓库根目录（默认使用脚本所在仓库）",
    )
    parser.add_argument(
        "--event-path",
        type=Path,
        default=os.environ.get("GITHUB_EVENT_PATH"),
        help="PR 事件 JSON（默认读取 GITHUB_EVENT_PATH；未提供时只检查当前树）",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    errors = check_wording(root) + check_links(root)
    if args.event_path is not None:
        errors.extend(check_review_label(root, args.event_path))
    if errors:
        for error in errors:
            print(f"失败：{error}", file=sys.stderr)
        return 1
    suffix = "；PR 审阅标签检查通过" if args.event_path else "；未提供 PR 事件，未检查标签"
    print(f"通过：规则写法与文档链接{suffix}。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
