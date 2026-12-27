"""Check the entry list: code the product uses that no static import reaches.

Every entry must name one existing file (and, if it gives a symbol, a name defined there), say
which of the three kinds it is, and name its real caller; paths the caller quotes in backticks
must exist. The dead-code checks read the list through load_entries().
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path(__file__).with_suffix(".toml")

CROSS_REPO = "给其他仓库用的接口"
KINDS = ("动态加载", "运维时手动执行", CROSS_REPO)
FIELDS = {"path", "kind", "caller", "symbol"}
WILDCARD = re.compile(r"[*?\[\]{}]")
QUOTED = re.compile(r"`([^`\s]+)`")
# A quoted token is a path when it has a slash and a file extension, e.g. `web/app/page.tsx`.
QUOTED_PATH = re.compile(r"^[\w.-]+(?:/[\w.-]+)+\.\w+$")
TS_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".mjs", ".cjs", ".jsx")


@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    caller: str
    symbol: str | None = None


def load_entries(manifest: Path = MANIFEST) -> list[Entry]:
    """Read the entries without checking them; run check() before trusting them."""
    raw = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return [
        Entry(
            path=str(item.get("path", "")),
            kind=str(item.get("kind", "")),
            caller=str(item.get("caller", "")),
            symbol=item.get("symbol"),
        )
        for item in raw.get("entry", [])
    ]


def _python_defines(source: str, symbol: str) -> bool:
    """Whether a module defines symbol at top level, or as Class.member."""
    head, _, member = symbol.partition(".")
    for node in ast.parse(source).body:
        names: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        if head not in names:
            continue
        if not member:
            return True
        if isinstance(node, ast.ClassDef):
            return any(
                getattr(child, "name", None) == member
                or (
                    isinstance(child, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == member for t in child.targets)
                )
                for child in node.body
            )
    return False


def _ts_exports(source: str, symbol: str) -> bool:
    name = re.escape(symbol)
    declared = re.compile(
        rf"^\s*export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
        rf"(?:function\*?|const|let|var|class|interface|type|enum)\s+{name}\b",
        re.MULTILINE,
    )
    listed = re.compile(rf"^\s*export\s*\{{[^}}]*\b{name}\b[^}}]*\}}", re.MULTILINE)
    return bool(declared.search(source) or listed.search(source))


def _caller_evidence(entry: Entry, root: Path, where: str) -> list[str]:
    """The caller must name, in backticks, a file that uses the entry or the folder it sits in.

    A file uses the entry when it spells the entry's file stem (and its symbol, if there is one)
    as a word; a folder counts for code the framework loads by its place in that folder.
    """
    stem = PurePosixPath(entry.path).stem
    names = [stem] + ([entry.symbol.rsplit(".", 1)[-1]] if entry.symbol else [])
    for quoted in QUOTED.findall(entry.caller):
        place = root / quoted
        if quoted.endswith("/") and place.is_dir():
            if PurePosixPath(entry.path).is_relative_to(quoted.rstrip("/")):
                return []
        elif QUOTED_PATH.match(quoted) and place.is_file() and quoted != entry.path:
            text = place.read_text(encoding="utf-8", errors="replace")
            if all(re.search(rf"\b{re.escape(name)}\b", text) for name in names):
                return []
    wanted = "、".join(names)
    return [
        f"{where}：caller 里没有用反引号写出真正用到它的文件（文件里要出现 {wanted}），"
        "或框架按位置加载它的目录（以 / 结尾）。写不出来，它就是死代码，删掉。"
    ]


def check(entries: list[Entry], root: Path = ROOT) -> list[str]:
    """Return one actionable message per problem in the entries."""
    failures: list[str] = []
    seen: set[tuple[str, str | None]] = set()
    for number, entry in enumerate(entries, 1):
        where = f"entrypoints.toml 第 {number} 条（{entry.path or '没写 path'}）"
        before = len(failures)
        if not entry.path:
            failures.append(f"{where}：缺 path；写明是哪一个文件。")
            continue
        if WILDCARD.search(entry.path) or (root / entry.path).is_dir():
            failures.append(
                f"{where}：不能用通配符或整个目录豁免；逐个文件登记，写明各自的调用方。"
            )
            continue
        target = root / entry.path
        if not target.is_file():
            failures.append(f"{where}：文件不存在；它被删了或改名了，就删掉这一条或改成新路径。")
            continue
        if entry.kind not in KINDS:
            failures.append(f"{where}：kind 必须是 {'、'.join(KINDS)} 之一。")
        if not entry.caller.strip():
            failures.append(
                f"{where}：缺 caller；写明哪个文件、哪段配置或哪份操作手册会用到它。"
                "写不出调用方，它就是死代码，删掉。"
            )
        for quoted in QUOTED.findall(entry.caller):
            if QUOTED_PATH.match(quoted) and not (root / quoted).exists():
                failures.append(f"{where}：caller 里写的 {quoted} 不存在；改成真实的调用方。")
        if entry.symbol:
            source = target.read_text(encoding="utf-8")
            if entry.path.endswith(".py"):
                found = _python_defines(source, entry.symbol)
            elif entry.path.endswith(TS_SUFFIXES):
                found = _ts_exports(source, entry.symbol)
            else:
                found = entry.symbol in source
            if not found:
                failures.append(
                    f"{where}：{entry.symbol} 在文件里找不到；改成现在的名字，或删掉这一条。"
                )
        # Only an entry that is otherwise right is checked against its caller.
        if len(failures) == before and entry.kind != CROSS_REPO:
            failures += _caller_evidence(entry, root, where)
        key = (entry.path, entry.symbol)
        if key in seen:
            failures.append(f"{where}：和前面的条目重复；合成一条。")
        seen.add(key)
    return failures


def check_manifest(manifest: Path, root: Path) -> list[str]:
    """Check the file's shape as well as each entry."""
    try:
        raw = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        return [f"{manifest.name}：不是合法的 TOML（{exc}）。"]
    failures = [f"{manifest.name}：只允许 [[entry]] 表。" for key in raw if key != "entry"]
    for number, item in enumerate(raw.get("entry", []), 1):
        extra = sorted(set(item) - FIELDS)
        if extra:
            failures.append(
                f"entrypoints.toml 第 {number} 条：不认识的字段 {', '.join(extra)}；"
                f"只用 {', '.join(sorted(FIELDS))}。"
            )
    return failures + check(load_entries(manifest), root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args(argv)
    failures = check_manifest(args.manifest, ROOT)
    for message in failures:
        print(f"失败：{message}", file=sys.stderr)
    if failures:
        return 1
    print(f"入口清单检查通过（{len(load_entries(args.manifest))} 条）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
