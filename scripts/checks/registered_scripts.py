"""Every new script says who runs it, or when it will be deleted.

A file a change adds under scripts/, web/scripts/ or tutor/scripts/ must be referenced by
web/package.json, by CI (.github/workflows/, .github/actions/, .github/scripts/), by
docs/development.md or by the README of its directory.
A one-off script, such as a migration, instead opens with a `Delete when:` line that states the
condition for deleting it. A module that only registered scripts import, and a data file that
one of them reads (a data file of the same name, or any file named in it), count as registered
through that script. Scripts
that were there before this check are handled by the remediation list.
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path, PurePosixPath
import re
import sys
import tokenize

if __package__:
    from ._common import changed_files, default_base_ref, merge_base, without_script_comments
else:
    from _common import changed_files, default_base_ref, merge_base, without_script_comments

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIRS = ("scripts/", "web/scripts/", "tutor/scripts/")
# What CI runs; other files under .github/, such as the pull request template, do not run scripts.
CI_DIRS = (".github/workflows", ".github/actions", ".github/scripts")
CODE = (".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".bat", ".ps1")
# The lines a header may take before the code starts.
HEADER_LINES = 15
DELETE_WHEN = re.compile(r"^\W*Delete when:(?P<condition>.*)$")
HELP = (
    "新脚本要写明谁运行它：在 web/package.json、CI（.github/ 下的工作流和脚本）、docs/development.md 或所在目录的 "
    "README 里引用它。一次性脚本（迁移、数据修复）改为在文件开头写一行 `Delete when: <删除条件>`，"
    "如“生产迁移完成、回退期过后”；条件满足后连同只为它服务的代码和测试一起删。"
)


# The name ends here: `scripts/x.py` is not named by `scripts/x.py.old` or `scripts/x.py-v2`.
END = r"(?![\w-]|\.\w)"


# `#` starts a comment in shell, YAML and TOML at the start of a line or after a space; a
# shebang on the first line is not one.
HASH_COMMENT = re.compile(r"(?m)(?:^|(?<=\s))#.*$")


def _python_code(text: str) -> str:
    """Python with comments left out; the text as it is when it does not tokenize."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError):
        return HASH_COMMENT.sub("", text)
    return tokenize.untokenize(
        (token.type, token.string) for token in tokens if token.type != tokenize.COMMENT
    )


def without_comments(path: str, text: str) -> str:
    """The text that runs: a comment that names a script does not run it."""
    if path.endswith(".py"):
        return _python_code(text)
    if path.endswith((".sh", ".bash", ".yml", ".yaml", ".toml", ".ps1")):
        shebang, rest = (text.split("\n", 1) + [""])[:2] if text.startswith("#!") else ("", text)
        return shebang + "\n" + HASH_COMMENT.sub("", rest)
    if path.endswith((".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")):
        return without_script_comments(text)
    return text


def references(root: Path) -> list[tuple[Path, str]]:
    """The places that register a script, with the text they hold (comments left out)."""
    places = [root / "web/package.json", root / "docs/development.md"]
    for folder in CI_DIRS:
        if (root / folder).is_dir():
            places += sorted(p for p in (root / folder).rglob("*") if p.is_file())
    return [
        (p, without_comments(p.name, p.read_text(encoding="utf-8", errors="replace")))
        for p in places
        if p.is_file()
    ]


def _spellings(path: str) -> set[str]:
    """How other files write the path: from the repository root or from web/ or tutor/."""
    names = {path}
    for prefix in ("web/", "tutor/"):
        if path.startswith(prefix):
            names.add(path.removeprefix(prefix))
    return names


def delete_condition(text: str) -> str | None:
    """The condition after `Delete when:` in the header, '' if empty, None if there is no such line."""
    for line in text.splitlines()[:HEADER_LINES]:
        match = DELETE_WHEN.match(line.strip())
        if match:
            return match["condition"].strip(" */-#>\"'`").strip()
    return None


def is_referenced(root: Path, path: str, places: list[tuple[Path, str]]) -> bool:
    spellings = _spellings(path)
    for place, text in places:
        # `./scripts/x.mjs` names it, `web/scripts/x.mjs` does not name `scripts/x.mjs`.
        if any(
            re.search(rf"(?:(?<![\w./-])|(?<=(?<![\w.])\./)){re.escape(s)}{END}", text)
            for s in spellings
        ):
            return True
    readme = root / PurePosixPath(path).parent / "README.md"
    if readme.is_file():
        name = PurePosixPath(path).name
        return (
            re.search(rf"(?<![\w.-]){re.escape(name)}{END}", readme.read_text("utf-8")) is not None
        )
    return False


def _mentions(text: str, target: str) -> bool:
    """Whether a script imports target (by module name) or names its file."""
    stem = PurePosixPath(target).stem
    name = PurePosixPath(target).name
    if re.search(rf"(?<![\w.-]){re.escape(name)}{END}", text):
        return True
    return (
        re.search(rf"(?:\bimport\s+|\bfrom\s+\.?)(?:[\w.]+\.)?{re.escape(stem)}\b", text)
        is not None
    )


def registered(root: Path, paths: list[str]) -> dict[str, str]:
    """Reason each registered path counts, following imports and data files from registered scripts."""
    places = references(root)
    reasons: dict[str, str] = {}
    texts: dict[str, str] = {}
    candidates = {
        str(p.relative_to(root))
        for d in SCRIPT_DIRS
        if (root / d).is_dir()
        for p in (root / d).rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and "node_modules" not in p.parts
    } | set(paths)
    for path in sorted(candidates):
        if not (root / path).is_file():
            continue
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        texts[path] = without_comments(path, text)
        if is_referenced(root, path, places):
            reasons[path] = "referenced"
        elif delete_condition(text):
            reasons[path] = "delete-when"
    grew = True
    while grew:
        grew = False
        for path in sorted(set(texts) - set(reasons)):
            folder = PurePosixPath(path).parent
            stem = PurePosixPath(path).stem
            for owner in list(reasons):
                if PurePosixPath(owner).parent != folder:
                    continue
                # A data file next to a script it shares a name with; two scripts are unrelated.
                same_stem = (
                    PurePosixPath(owner).stem == stem
                    and owner.endswith(CODE)
                    and not path.endswith(CODE)
                )
                if same_stem or (owner.endswith(CODE) and _mentions(texts[owner], path)):
                    reasons[path] = f"used by {owner}"
                    grew = True
                    break
    return reasons


def check(root: Path, changed: dict[str, str]) -> list[str]:
    new = [
        path
        for path, status in sorted(changed.items())
        # A README is where scripts are registered, not a script.
        if status == "A"
        and path.startswith(SCRIPT_DIRS)
        and (root / path).is_file()
        and "__pycache__" not in path
        and not path.endswith(".md")
    ]
    if not new:
        return []
    reasons = registered(root, new)
    failures = []
    for path in new:
        condition = delete_condition((root / path).read_text(encoding="utf-8", errors="replace"))
        if condition == "":
            failures.append(
                f"{path}：`Delete when:` 后面是空的；写明什么时候可以删，例如“生产迁移完成、回退期过后”。"
            )
        elif path not in reasons:
            failures.append(f"{path}：{HELP}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default=default_base_ref())
    args = parser.parse_args(argv)
    try:
        base = merge_base(ROOT, args.base_ref)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    failures = check(ROOT, changed_files(ROOT, base))
    for message in failures:
        print(f"失败：{message}", file=sys.stderr)
    if failures:
        return 1
    print(f"新脚本都写明了谁运行或什么时候删（merge-base {base[:12]}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
