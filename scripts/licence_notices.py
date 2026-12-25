# MIT-licensed project file (not derived from DeepTutor sources).
"""Keep the licence notice of every file in line with where the file came from.

Apache-2.0 section 4(b) asks for a prominent notice in each DeepTutor file we changed. Files are
compared with the upstream release this repository started from:

- changed upstream files, and files that copy upstream code to a new path, carry NOTICE once;
- files of our own never carry it, and the ones that state their licence do so with OWN;
- changed files that cannot hold a comment are listed in THIRD_PARTY_NOTICES.md.

Without --check the script edits files, and a second run changes nothing. Before a file is written, its
code without comments is compared with what it was, so that only notices can change.
licence_notices.toml holds what cannot be worked out from the files.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
import hashlib
from pathlib import Path, PurePosixPath
import re
import subprocess
import tomllib
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
CONFIG = "scripts/licence_notices.toml"
LIST_FILE = "THIRD_PARTY_NOTICES.md"
UPSTREAM = "upstream/deeptutor-v1.7.1"

NOTICE = "Modified by the Gradus project, 2026."
OWN = "MIT-licensed project file (not derived from DeepTutor sources)."
APACHE = "SPDX-License-Identifier: Apache-2.0"

_HASH_SUFFIXES = {".py", ".sh", ".yaml", ".yml", ".toml", ".in", ".gitignore", ".gitattributes"}
_HASH_SUFFIXES |= {".dockerignore"}
_SLASH_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cjs"}
_WRAP = {"hash": ("# ", ""), "slash": ("// ", ""), "css": ("/* ", " */"), "html": ("<!-- ", " -->")}

# A line that opens with the notice, whatever comment marks it. A sentence that only mentions it is not one.
_NOTICE_LINE = re.compile(
    r"^\s*(?P<mark><!--|/\*+|//|#|\*)?\s*(?://\s*)?Modified by the Gradus project\b", re.IGNORECASE
)
_OWN_PHRASE = (
    r"(?:MIT-licensed(?: project (?:file|test))?(?: \(not derived from DeepTutor sources\))?"
    r"|MIT License, Copyright \(c\) 2026 the Gradus project|SPDX-License-Identifier: MIT\b)"
)
_LICENCE_LINE = re.compile(rf"{_OWN_PHRASE}|SPDX-License-Identifier|Derived from DeepTutor:")
# Shebang, Python coding line, Dockerfile syntax line and XML declaration only work at the very top.
_MUST_LEAD = re.compile(r"^(?:#!|#.*?coding[:=]|#\s*syntax\s*=|<\?xml)")
_COMMENT_LINE = re.compile(r"^\s*(?:#|//|/\*|\*|<!--)")
_DIRECTIVE = re.compile(r"""^\s*(['"])use \w+\1;?\s*$""")
_HEADER_LINES = 60

# A file copies upstream when most of its telling lines, or this many of them, stand in upstream files.
_COPIED_SHARE = 0.5
_COPIED_LINES = 10
_COPIED_MANY = 60
_MIN_LINE = 25
_COMMON = 6
_CODE = (".py", ".ts", ".tsx", ".js", ".mjs", ".mts", ".css", ".sh")

# The front end mixes our files with upstream ones in the same directories, so there each source file says which
# it is. Elsewhere a file of our own needs no header.
_WEB_SUFFIXES = _SLASH_SUFFIXES | {".css"}
_WEB_EXCLUDED = ("web/tests/", "web/contracts/", "web/locales/")

_BEGIN = "<!-- Written by scripts/licence_notices.py: begin -->"
_END = "<!-- Written by scripts/licence_notices.py: end -->"


class Config(NamedTuple):
    """The parts of licence_notices.toml."""

    third_party: list[str]
    content: dict[str, str]
    derived: dict[str, str]


class Plan(NamedTuple):
    """What the tree should look like, and how many files of each sort it has."""

    texts: dict[str, str]
    counts: Counter[str]
    problems: list[str]


def git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    """Run a read-only Git command."""
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        input=stdin,
    ).stdout


def upstream_files(repo: Path, base: str) -> dict[str, str]:
    """Map each upstream path to its blob id. A missing base is an error, never a skip."""
    try:
        rows = git(repo, "ls-tree", "-r", "-z", f"{base}^{{commit}}").decode().split("\0")
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            f"找不到上游基点 {base}。先取回这个标签："
            f"git fetch --no-tags --depth=1 origin refs/tags/{base}:refs/tags/{base}"
        ) from exc
    files = {}
    for row in filter(None, rows):
        meta, path = row.split("\t", 1)
        files[path] = meta.split()[2]
    return files


def read_blobs(repo: Path, blobs: Iterable[str]) -> dict[str, bytes]:
    """Read many blobs in one Git call."""
    wanted = sorted(set(blobs))
    raw = git(repo, "cat-file", "--batch", stdin="".join(f"{b}\n" for b in wanted).encode())
    result, start = {}, 0
    for blob in wanted:
        end = raw.index(b"\n", start)
        size = int(raw[start:end].split()[2])
        result[blob] = raw[end + 1 : end + 1 + size]
        start = end + size + 2
    return result


def load_config(path: Path) -> Config:
    """Read the settings; each path left out of the rules needs a reason."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    for section in ("third_party", "content"):
        for rule in raw.get(section, []):
            if not rule.get("paths") or not str(rule.get("reason", "")).strip():
                raise ValueError(f"{path}：每条 {section} 都要写 paths 和 reason")
    return Config(
        [glob for rule in raw.get("third_party", []) for glob in rule["paths"]],
        {glob: rule["reason"] for rule in raw.get("content", []) for glob in rule["paths"]},
        raw.get("derived", {}),
    )


def comment_kind(path: str) -> str | None:
    """Name the comment style of a file, or None when it has none."""
    name = PurePosixPath(path).name
    suffix = PurePosixPath(path).suffix or name
    if suffix in _HASH_SUFFIXES or name.startswith("Dockerfile"):
        return "hash"
    if suffix == ".txt" and (path.startswith("requirements") or name == "constraints.txt"):
        return "hash"
    if suffix in _SLASH_SUFFIXES:
        return "slash"
    return {".css": "css", ".md": "html", ".html": "html", ".svg": "html"}.get(suffix)


def find_notices(lines: list[str], upstream: set[str]) -> list[tuple[int, int]]:
    """Return the line spans of notices, each with the explanation that continues it.

    An explanation runs on while its sentence is unfinished. Lines that upstream wrote are never part of it.
    """
    spans = []
    index = 0
    while index < len(lines):
        match = _NOTICE_LINE.match(lines[index])
        if not match or (match["mark"] is None and not lines[index].startswith("Modified")):
            index += 1
            continue
        end = index + 1
        opener = match["mark"] or ""
        if opener == "<!--" or opener.startswith("/*"):
            close = "-->" if opener == "<!--" else "*/"
            while close not in lines[end - 1] and end < len(lines):
                end += 1
        else:
            while end < len(lines) and not lines[end - 1].rstrip().endswith((".", "。")):
                text = lines[end].strip()
                mark = opener or None
                body = text.removeprefix(mark).strip() if mark and text.startswith(mark) else None
                if mark is None:
                    body = text
                if (
                    not body
                    or body.startswith(("/", '"""'))
                    or text in upstream
                    or _NOTICE_LINE.match(lines[end])
                    or _LICENCE_LINE.search(text)
                ):
                    break
                end += 1
        spans.append((index, end))
        index = end
    return spans


def _cut(lines: list[str], start: int, end: int, *, collapse: bool = True) -> None:
    """Delete lines, and one of the two blank lines that would then meet."""
    del lines[start:end]
    if not collapse:
        return
    before = start == 0 or not lines[start - 1].strip()
    if start and before and start < len(lines) and lines[start].strip() == '"""':
        del lines[start - 1]
        return
    if before and start < len(lines) and not lines[start].strip():
        del lines[start]


def _header_start(lines: list[str]) -> int:
    """Return the first position a comment may take."""
    if lines and lines[0].strip() == "---" and "---" in lines[1:]:
        return lines.index("---", 1) + 1
    index = 0
    while index < min(3, len(lines)) and _MUST_LEAD.match(lines[index]):
        index += 1
    if index < len(lines) and _DIRECTIVE.match(lines[index]):
        index += 1
    return index


def _put(lines: list[str], at: int, kind: str, *texts: str) -> None:
    before, after = _WRAP[kind]
    lines[at:at] = [f"{before}{text}{after}" for text in texts]


def _restore_first_line(lines: list[str], first: str) -> None:
    """Move a shebang that a notice pushed down back to the top, where it works."""
    if first.startswith("#!") and lines and lines[0] != first and first in lines[:_HEADER_LINES]:
        lines.remove(first)
        lines.insert(0, first)


def _without_own(lines: list[str], kind: str | None) -> bool:
    """Remove every statement that a file is ours; return whether there was one.

    kind is the comment style, or None for the text of a docstring.
    """
    found = False
    index = 0
    while index < min(_HEADER_LINES, len(lines)):
        line = lines[index]
        # Python files also state it inside the docstring; in the others only a comment counts.
        prose = _COMMENT_LINE.match(line) or (
            kind in (None, "hash") and not re.match(r"""\s*(?:\w+\s*=|\w+\(|["'](?!""))""", line)
        )
        if not prose or not re.search(_OWN_PHRASE, line):
            index += 1
            continue
        found = True
        text = re.sub(rf"\s*\({_OWN_PHRASE}\)", "", line)
        text = re.sub(rf"; {_OWN_PHRASE}\)", ")", text)
        text = re.sub(rf"\({_OWN_PHRASE}; ", "(", text)
        text = re.sub(rf"(?:(?<=\s)|^){_OWN_PHRASE}[.;]?\s*", "", text).rstrip()
        if re.fullmatch(r"\s*(?:#|//|\*|/\*\s*\*/|<!--\s*-->)?\s*", text):
            _cut(lines, index, index + 1)
        else:
            if text[:1].islower() and not lines[index - 1].strip():
                text = text[0].upper() + text[1:]
            lines[index] = text
            index += 1
    return found


def with_notice(path: str, text: str, original: str) -> str:
    """Return a changed upstream file with NOTICE exactly once, or the original if only notices differ."""
    kind = comment_kind(path)
    assert kind is not None
    lines = text.split("\n")
    upstream = {line.strip() for line in original.split("\n")}
    spans = find_notices(lines, upstream)
    # Many front-end files have it above "use client", which works as well; those stay as they are.
    above = bool(spans) and spans[0][0] == 0
    for start, end in reversed(spans):
        _cut(lines, start, end, collapse=start > _header_start(lines))
    if "\n".join(lines) in (original, f"\n{original}"):
        return original
    _restore_first_line(lines, original.split("\n", 1)[0])
    at = 0 if above and _DIRECTIVE.match(lines[0]) else _header_start(lines)
    _put(lines, at, kind, NOTICE)
    return "\n".join(lines)


def as_derived(path: str, text: str, source: str, original: str) -> str:
    """Return a moved or copied upstream file with its notice, and in the front end with its origin."""
    lines = text.split("\n")
    _without_own(lines, comment_kind(path))
    text = with_notice(path, "\n".join(lines), original)
    if not _states_licence(path) or f"Derived from DeepTutor: {source}." in text:
        return text
    lines = text.split("\n")
    if not find_notices(lines, set()):
        # with_notice leaves an unchanged upstream file alone, but this one stands at another path.
        _put(lines, _header_start(lines), comment_kind(path) or "slash", NOTICE)
    at = next(i for i, line in enumerate(lines) if NOTICE in line) + 1
    _put(lines, at, comment_kind(path) or "slash", APACHE, f"Derived from DeepTutor: {source}.")
    return "\n".join(lines)


def as_own(path: str, text: str) -> str:
    """Return a file of our own without NOTICE, and with OWN once if it states its licence."""
    kind = comment_kind(path)
    if kind is None:
        return text
    lines = text.split("\n")
    before, after = _WRAP[kind]
    canonical = f"{before}{OWN}{after}"
    for start, end in reversed(find_notices(lines, set())):
        _cut(lines, start, end)
    # A stylesheet may state it inside its opening comment block; that is the same statement.
    stated = [i for i, line in enumerate(lines[:_HEADER_LINES]) if line in (canonical, f" * {OWN}")]
    if len(stated) == 1:
        rest = [line for i, line in enumerate(lines) if i != stated[0]]
        if not _without_own(list(rest), kind):
            return "\n".join(lines)
    if _without_own(lines, kind) or _states_licence(path):
        _put(lines, _header_start(lines), kind, OWN)
    return "\n".join(lines)


def _states_licence(path: str) -> bool:
    return (
        path.startswith("web/")
        and PurePosixPath(path).suffix in _WEB_SUFFIXES
        and not path.startswith(_WEB_EXCLUDED)
    )


def _json_notice(text: str) -> str:
    """Shorten the notice that some JSON files hold as a value; the key stays, because readers may expect it."""
    return re.sub(
        r'^(\s*"[^"]+": )"(?:// )?Modified by the Gradus project(?:[^"\\]|\\.)*"',
        rf'\1"{NOTICE}"',
        text,
        flags=re.MULTILINE,
    )


_TOKENS = re.compile(
    r"""(?P<string>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)"""
    r"""|(?P<comment>/\*.*?\*/|//[^\n]*)""",
    re.DOTALL,
)


def _python_code(text: str) -> object:
    """Return the syntax tree, reading a docstring without the statements this script removes from it."""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            if ast.get_docstring(node, clean=False) is None:
                continue
            value = node.body[0].value  # type: ignore[attr-defined]
            lines = value.value.split("\n")
            for start, end in reversed(find_notices(lines, set())):
                _cut(lines, start, end)
            _without_own(lines, None)
            value.value = re.sub(r"\s+", " ", "\n".join(lines)).strip().casefold()
    return ast.dump(tree)


def code_only(path: str, text: str) -> object:
    """Return what a program sees in a file: everything but its comments and blank lines."""
    suffix = PurePosixPath(path).suffix
    kind = comment_kind(path)
    if suffix == ".py":
        return _python_code(text)
    if suffix in (".yaml", ".yml"):
        import yaml

        return list(yaml.safe_load_all(text))
    if suffix == ".toml":
        return tomllib.loads(text)
    if kind in ("slash", "css"):
        text = _TOKENS.sub(lambda m: m[0] if m["string"] else "", text)
    elif kind == "html":
        text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    elif kind == "hash":
        first, _, rest = text.partition("\n")
        text = re.sub(r"^\s*#.*$", "", rest if first.startswith("#!") else text, flags=re.MULTILINE)
    return [line for line in text.split("\n") if line.strip()]


def _telling_lines(text: str) -> set[str]:
    lines = (line.strip() for line in text.split("\n"))
    return {
        line
        for line in lines
        if len(line) >= _MIN_LINE
        and not line.startswith(("import ", "from "))
        and not _NOTICE_LINE.match(line)
        and not _LICENCE_LINE.search(line)
    }


def find_copies(added: dict[str, str], upstream: dict[str, str]) -> dict[str, str]:
    """Map each added file that mostly repeats upstream lines to the upstream file it repeats most.

    Git's rename detection needs the original to be gone and compares whole files; code is also split up and
    copied. Lines that many upstream files share say nothing about origin and are left out.
    """
    homes: dict[str, set[str]] = defaultdict(set)
    for path, text in upstream.items():
        for line in _telling_lines(text):
            homes[line].add(path)
    copies = {}
    for path, text in added.items():
        lines = _telling_lines(text)
        found = [homes[line] for line in lines if line in homes and len(homes[line]) <= _COMMON]
        mostly = len(found) >= _COPIED_LINES and len(found) >= _COPIED_SHARE * len(lines)
        if mostly or len(found) >= _COPIED_MANY:
            origins = Counter(home for places in found for home in places)
            copies[path] = min(origins, key=lambda home: (-origins[home], home))
    return copies


def _decode(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _reason(path: str, content: dict[str, str]) -> str | None:
    """Say why a changed file cannot hold the notice, or None when it can."""
    for glob, reason in content.items():
        if fnmatchcase(path, glob):
            return reason
    suffix = PurePosixPath(path).suffix
    if suffix == ".json":
        return "JSON has no comments."
    return None if comment_kind(path) else "The format has no comments."


def _list_section(listed: dict[str, str], base: str) -> str:
    groups: dict[str, list[str]] = defaultdict(list)
    for path, reason in listed.items():
        groups[reason].append(path)
    parts = [
        _BEGIN,
        "",
        f"Changed since DeepTutor (tag `{base}`), without a notice in the file itself:",
    ]
    for reason in sorted(groups):
        parts += ["", reason, "", *(f"- `{path}`" for path in sorted(groups[reason]))]
    return "\n".join([*parts, "", _END])


def _with_section(text: str, section: str) -> str:
    if _BEGIN not in text or _END not in text:
        raise ValueError(f"{LIST_FILE} 里缺少清单的开始或结束标记，无法写入：{_BEGIN} … {_END}")
    head, rest = text.split(_BEGIN, 1)
    return head + section + rest.split(_END, 1)[1]


def _with_derived(text: str, derived: dict[str, str]) -> str:
    head = text.split("[derived]\n", 1)[0]
    return head + "[derived]\n" + "".join(f'"{p}" = "{s}"\n' for p, s in sorted(derived.items()))


def make_plan(repo: Path, base: str) -> Plan:
    """Work out every text that has to change. Nothing is written."""
    config = load_config(repo / CONFIG)
    blobs = upstream_files(repo, base)
    names = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode()
    current = {
        path: (repo / path).read_bytes()
        for path in sorted(set(filter(None, names.split("\0"))))
        if (repo / path).is_file() and not (repo / path).is_symlink()
    }
    changed = {
        path
        for path, data in current.items()
        if path in blobs
        and hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
        != blobs[path]
    }
    own = {
        path: text
        for path, data in current.items()
        if path not in blobs
        and not any(fnmatchcase(path, glob) for glob in config.third_party)
        and (text := _decode(data)) is not None
    }
    code = {path: blob for path, blob in blobs.items() if path.endswith(_CODE)}
    sources = set(config.derived.values()) & set(blobs)
    content = read_blobs(
        repo, [*code.values(), *(blobs[p] for p in changed), *(blobs[p] for p in sources)]
    )

    def original(path: str) -> str:
        return content[blobs[path]].decode("utf-8", errors="replace")

    copies = find_copies(
        {path: text for path, text in own.items() if path.endswith(_CODE)},
        {path: original(path) for path in code},
    )
    derived = copies | {path: s for path, s in config.derived.items() if path in own}
    plan = Plan({}, Counter(), [])
    listed: dict[str, str] = {}

    def propose(path: str, before: str, change: Callable[[], str]) -> str:
        after = change()
        if after != before:
            same = code_only(path, after) == code_only(path, before)
            if not same and PurePosixPath(path).suffix != ".json":
                plan.problems.append(f"{path}：改声明会改变内容，没有写入；请人工处理这个文件。")
                return before
            plan.texts[path] = after
        return after

    for path in sorted(changed):
        if path == LIST_FILE:
            continue
        reason = _reason(path, config.content)
        if reason:
            listed[path] = reason
            plan.counts["改过的上游文件，写进清单"] += 1
            if path.endswith(".json") and path not in config.content:
                text = current[path].decode("utf-8")
                propose(path, text, lambda text=text: _json_notice(text))
            continue
        text = _decode(current[path])
        if text is None:
            plan.problems.append(
                f"{path}：不是 UTF-8 文本，写不了声明；请在 {CONFIG} 的 content 里登记。"
            )
            continue
        after = propose(path, text, lambda p=path, t=text: with_notice(p, t, original(p)))
        restored = after == original(path)
        plan.counts["只差声明，恢复成上游原文" if restored else "改过的上游文件，文件里有声明"] += 1

    for path, text in own.items():
        source = derived.get(path)
        if source and source not in blobs:
            plan.problems.append(f"{path}：登记的来源 {source} 不在上游基点里；请改 {CONFIG}。")
        elif source and _reason(path, config.content):
            listed[path] = _reason(path, config.content) or ""
            plan.counts["搬动或复制的上游文件，写进清单"] += 1
            propose(path, text, lambda text=text: _json_notice(text))
        elif source:
            propose(path, text, lambda p=path, t=text, s=source: as_derived(p, t, s, original(s)))
            plan.counts["搬动或复制的上游文件，文件里有声明"] += 1
        elif not any(fnmatchcase(path, glob) for glob in config.content):
            after = propose(path, text, lambda p=path, t=text: as_own(p, t))
            if comment_kind(path) and OWN in "\n".join(after.split("\n")[:_HEADER_LINES]):
                plan.counts["自己写的文件，写了 MIT"] += 1

    settings = (repo / CONFIG).read_text(encoding="utf-8")
    if (after := _with_derived(settings, derived)) != settings:
        plan.texts[CONFIG] = after
    before = (repo / LIST_FILE).read_text(encoding="utf-8")
    after = _with_section(before, _list_section(listed, base))
    if LIST_FILE in blobs:
        after = with_notice(LIST_FILE, after, original(LIST_FILE))
    if after != before:
        plan.texts[LIST_FILE] = after
    return plan


def main() -> int:
    """Check the notices, or write them."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查，不改文件")
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--base", default=UPSTREAM)
    args = parser.parse_args()
    try:
        plan = make_plan(args.repo, args.base)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"失败：许可声明检查无法完成：{exc}")
        return 1
    for name, count in sorted(plan.counts.items()):
        print(f"{name}：{count}")
    for problem in plan.problems:
        print(f"失败：{problem}")
    if args.check:
        for path in sorted(plan.texts):
            print(f"失败：{path} 的许可声明不对；请运行 python scripts/licence_notices.py。")
        return bool(plan.texts or plan.problems)
    for path, text in plan.texts.items():
        (args.repo / path).write_bytes(text.encode("utf-8"))
    print(f"改了 {len(plan.texts)} 个文件。")
    return bool(plan.problems)


if __name__ == "__main__":
    raise SystemExit(main())
