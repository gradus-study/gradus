#!/usr/bin/env python3
"""Rule checks validate docs/rules wording and internal links.

Run with Python 3.11+ from any directory. The default root is this repository.
All checks use the standard library and require neither network nor tokens.
"""

import argparse
import os
from pathlib import Path
import re
import sys

RULES = Path("docs/rules")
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


def main(argv: list[str] | None = None) -> int:
    """Run the wording and link checks on the working tree.

    Args:
        argv: CLI arguments, or None to read the process arguments.

    Returns:
        Zero on success, one on check failure. Prints actionable diagnostics.
    """
    parser = argparse.ArgumentParser(description="检查规则文件的写法和文档内部链接。")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="仓库根目录（默认使用脚本所在仓库）",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    errors = check_wording(root) + check_links(root)
    if errors:
        for error in errors:
            print(f"失败：{error}", file=sys.stderr)
        return 1
    print("通过：规则写法与文档链接。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
