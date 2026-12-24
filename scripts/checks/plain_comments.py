"""Keep internal numbers and per-version change notes out of the repository.

Readers of the repository cannot open our tickets, so a line has to give the reason
itself. By default only the lines a change adds are read. A line that merely moved or was
re-indented is not new, and neither is a number that already stood in the line being edited.
With --all every line of every file counts.
This file has no local imports: copy it with plain_comments.toml to use it elsewhere.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterator
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import subprocess
import tomllib
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).with_suffix(".toml")
# Git's fixed id of a tree without files. Against it, every line of the repository is an added one.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

# Ticket, decision, then pull request. The lookarounds leave part numbers and UUIDs alone.
REFERENCE = re.compile(
    r"(?<![A-Za-z0-9_-])GR-\d+"
    r"|(?<![A-Za-z0-9_-])D-\d{4}(?![A-Za-z0-9_]|-\d)"
    r"|(?<![A-Za-z0-9_-])(?:gradus-)?(?:app|tutor|ocr|viz|governance|gov)#\d+"
    r"|(?<![A-Za-z0-9_-])PR ?#\d+"
)

_DATE = r"20\d\d-\d\d-\d\d"
# Whole numbers only: "v0.3.0: uploads" in a roadmap names a release, not a rewrite of the text.
_START = rf"(?:v\d+|{_DATE})"
# A change note opens with a version or a date, then punctuation: "v12: ...", "2026-01-31 (...)".
_ENTRY = rf"[*_`]*{_START}[*_`]*\s*(?:[:：(（—–]|-\s)"
# Outside Markdown the entry must sit in a comment, so `v1: number` in a type stays legal.
COMMENT_ENTRY = re.compile(rf"^\s*(?:<!--|/?\*+|//+|#+|--)\s*(?:[-*]\s+)?{_ENTRY}")
# Bare Markdown prose needs the colon: "**v0.3.0** (in progress)" describes the present.
MARKDOWN_ENTRY = re.compile(rf"^\s*(?:(?:<!--\s*|#+\s+|[-*+>]\s+){_ENTRY}|{_START}\s*[:：])")
# These two forms are change notes wherever they stand, including docstrings.
DATED_ENTRY = re.compile(rf"^\W*v\d+(?:\.\d+)*\s*[(（]\s*{_DATE}")
VERSION_WITH_NOTE = re.compile(r"<!--\s*version:\s*\d+\s*(?!-->|\s|\d)")
HISTORY_HEADING = re.compile(
    r"^#+\s*(?:[\d.]+\s*)?(?:version history|revision history|change ?log"
    r"|修订记录|更改记录|变更记录|修改记录|更新日志)\s*$",
    re.IGNORECASE,
)

REFERENCE_HELP = "读者打不开内部编号；请把编号写进提交信息和 PR，这里直接写原因。"
LICENCE_HELP = "修改声明只写固定的一行，运行 python scripts/licence_notices.py 会改好；原因和编号写进提交信息和 PR。"
CHANGE_NOTE_HELP = "这里只写现在怎么做和为什么；请把这次改了什么写进提交信息和 PR。"


def git(repo: Path, *args: str) -> str:
    """Run a read-only Git command and keep line endings exactly as stored."""
    result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return result.stdout.decode("utf-8", errors="replace")


def merge_base(repo: Path, base_ref: str) -> str:
    """Find the common ancestor, failing closed when history is missing."""
    try:
        return git(repo, "merge-base", "HEAD", base_ref).strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            f"无法计算与 {base_ref} 的共同祖先；请先取回完整 Git 历史；"
            "没有 origin/HEAD 时运行 git remote set-head origin --auto"
        ) from exc


def load_config(path: Path, whole: bool = False) -> list[str]:
    """Return the exempt path globs; every exemption needs a reason.

    Paths under standing_text may keep the numbers they have, so only a whole read skips them.
    """
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    globs: list[str] = []
    for kind in ("exempt", "standing_text"):
        for rule in raw.get(kind, []):
            if not rule.get("paths") or not str(rule.get("reason", "")).strip():
                raise ValueError(f"{path}：每条 {kind} 都要写 paths 和 reason")
            if kind == "exempt" or whole:
                globs += rule["paths"]
    return globs


def read_diff(repo: Path, base: str, head: str | None = None) -> str:
    """Diff base against head, or against the working tree with untracked files."""
    # Fixed options keep a developer's own Git settings from changing the format.
    options = ["--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--unified=0"]
    options += ["--src-prefix=a/", "--dst-prefix=b/"]
    quiet = ["-c", "core.quotePath=false"]
    diff = git(repo, *quiet, "diff", *options, base, *([head] if head else []), "--")
    if head:
        return diff
    for name in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if name and (repo / name).is_file():
            text = (repo / name).read_bytes().decode("utf-8", errors="replace")
            lines = text.removesuffix("\n").split("\n")
            diff += f"+++ b/{name}\n@@ -0,0 +1,{len(lines)} @@\n"
            diff += "".join(f"+{line}\n" for line in lines)
    return diff


class Line(NamedTuple):
    """One added or removed line; hunk ties an edit to the lines it replaced."""

    sign: str
    path: str
    number: int
    hunk: int
    text: str


def changed_lines(diff: str) -> Iterator[Line]:
    """Read a diff by hunk length, so that content is never taken for a header."""
    path, number, index, old_left, new_left = "", 0, 0, 0, 0
    for line in diff.split("\n"):
        if old_left and line.startswith("-"):
            old_left -= 1
            yield Line("-", path, 0, index, line[1:])
        elif new_left and line.startswith("+"):
            new_left -= 1
            yield Line("+", path, number, index, line[1:])
            number += 1
        elif line.startswith("+++ "):
            path = line[4:].removeprefix("b/").rstrip("\t")
        elif hunk := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            old_left, new_left = int(hunk[1] or 1), int(hunk[3] or 1)
            number = int(hunk[2])
            index += 1


def references(text: str) -> list[str]:
    """List the internal numbers a line mentions."""
    return REFERENCE.findall(text)


def change_note(path: str, text: str) -> str | None:
    """Return how a per-version change note opens, or None when the line is not one."""
    if path.endswith((".md", ".mdx")):
        patterns = [MARKDOWN_ENTRY, HISTORY_HEADING, DATED_ENTRY, VERSION_WITH_NOTE]
    else:
        patterns = [COMMENT_ENTRY, DATED_ENTRY, VERSION_WITH_NOTE]
    found = next((match for pattern in patterns if (match := pattern.search(text))), None)
    return found[0].strip() if found else None


def check_diff(diff: str, exempt: list[str]) -> list[str]:
    """Return one message per number or change note that the diff really adds."""
    lines = list(changed_lines(diff))
    # Each removed line excuses one identical added line, and each old number or note
    # excuses itself once within the edit that replaced it.
    moved: Counter[str] = Counter()
    kept: Counter[tuple[int, str]] = Counter()
    for line in lines:
        if line.sign == "-":
            moved[line.text.strip()] += 1
            old = [*references(line.text), change_note(line.path, line.text)]
            kept.update((line.hunk, mark) for mark in old if mark)
    failures = []
    for line in lines:
        if line.sign == "-" or any(fnmatchcase(line.path, glob) for glob in exempt):
            continue
        note = change_note(line.path, line.text)
        marks = references(line.text) + ([note] if note else [])
        if not marks:
            continue
        if moved[line.text.strip()]:
            moved[line.text.strip()] -= 1
            continue
        for mark in marks:
            if kept[line.hunk, mark]:
                kept[line.hunk, mark] -= 1
            elif mark == note:
                failures.append(
                    f"失败：{line.path}:{line.number} 有逐版更改摘要「{mark}」。{CHANGE_NOTE_HELP}"
                )
            else:
                licence = "Modified by the Gradus project" in line.text
                failures.append(
                    f"失败：{line.path}:{line.number} 有内部编号 {mark}。"
                    f"{LICENCE_HELP if licence else REFERENCE_HELP}"
                )
    return failures


def main() -> int:
    """Check what the current checkout adds to its merge base, or all of it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path, default=CONFIG)
    # In a pull request, its target branch; elsewhere, the remote's default branch.
    target = f"origin/{os.environ.get('GITHUB_BASE_REF') or 'HEAD'}"
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--base-ref", default=target)
    scope.add_argument("--all", action="store_true", help="read whole files, not only added lines")
    args = parser.parse_args()
    try:
        exempt = load_config(args.config, args.all)
        base = EMPTY_TREE if args.all else merge_base(args.repo, args.base_ref)
        failures = check_diff(read_diff(args.repo, base), exempt)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"失败：编号与更改摘要检查无法完成：{exc}")
        return 1
    for message in failures:
        print(message)
    if not failures:
        scope_text = "整个仓库" if args.all else f"merge-base {base[:12]}"
        print(f"编号与更改摘要检查通过（{scope_text}）。")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
