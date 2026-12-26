"""Checks that contexts.yml and the hand-written pages still match the code.

Each check returns sentences that say what differs and what to edit. They read
the code through Places, so they follow it when it moves.
"""

from __future__ import annotations

import json
import re
from types import ModuleType

MAP = "contexts.yml"
# Places whose top-level contracts/ directory holds published interfaces.
CONTRACT_DIRS = (("contracts", ""), ("ocr", "contracts/"), ("viz", "contracts/"))
VERSIONED = re.compile(r"(.+)\.v(\d+)")
# On hand-written pages: names from code, such as learning_objective, Course or a database file.
CODE_NAME = re.compile(r"[a-z]+(?:_[a-z0-9]+)+|[A-Z][a-z]+(?:[A-Z][a-z]+)*|[a-z_]+\.(?:db|sqlite3)")


def published(places) -> dict[str, str]:
    """Return every published interface as name -> path for readers."""
    found = {}
    for place, folder in CONTRACT_DIRS:
        for path in places.files(place):
            name = path.removeprefix(folder)
            if path.startswith(folder) and "/" not in name and name.endswith(".json"):
                found[name.removesuffix(".json")] = places.shown(place, path)
    return found


def unreadable(domain: dict, places, files: dict[str, str]) -> list[str]:
    """Return interfaces on the map that only a missing repository can confirm.

    A name such as dt.x.v1 is still checked when any other dt.* file was read, so
    a missing repository never hides a deleted interface of this one.
    """
    if not any(places.missing(place) for place, _ in CONTRACT_DIRS):
        return []
    named = {c for r in domain["relations"] for c in r.get("contracts") or []}
    families = {name.partition(".")[0] for name in files}
    wanted = (named | set(domain["contracts_elsewhere"])) - set(files)
    return sorted(name for name in wanted if name.partition(".")[0] not in families)


def contracts(domain: dict, files: dict[str, str], skipped: list[str]) -> list[str]:
    """Compare the interfaces named on the map with the files that exist."""
    named = {c for r in domain["relations"] for c in r.get("contracts") or []}
    elsewhere = set(domain["contracts_elsewhere"])
    problems = []
    for name in sorted((named | elsewhere) - set(files) - set(skipped)):
        base = VERSIONED.fullmatch(name)
        others = sorted(f for f in files if base and VERSIONED.fullmatch(f)[1] == base[1])
        now = f"现在是 {'、'.join(others)}" if others else "已经删除"
        problems.append(f"{MAP}：接口 {name} 对不上，{now}。")
    for name in sorted(set(files) - named - elsewhere):
        problems.append(
            f"{MAP}：新接口 {files[name]} 不在 contexts.yml 里；写进它那条关系的 contracts，"
            "不属于哪条关系就写进 contracts_elsewhere。"
        )
    problems += [
        f"{MAP}：接口 {name} 既在关系里又在 contracts_elsewhere 里，留一处。"
        for name in sorted(named & elsewhere)
    ]
    return problems


def registry(places, module: ModuleType) -> dict[str, list[str]]:
    """Return who owns which paths, as the programs register it."""
    owned: dict[str, list[str]] = {}
    for place in ("app", "tutor"):
        if "contexts.yml" not in places.files(place):
            continue
        text = places.text(place, "contexts.yml")
        if text.lstrip().startswith("{"):
            listed = json.loads(text)
        else:
            listed = {k: v["paths"] for k, v in module.load_yaml(text)["contexts"].items()}
        for name, paths in listed.items():
            owned.setdefault(name, []).extend(places.shown(place, path) for path in paths)
    return owned


def blocks(domain: dict, places, owned: dict[str, list[str]]) -> list[str]:
    """Find blocks that exist only in the code or only on the map."""
    names = {c.get("owned_as", c["名称"]) for c in domain["contexts"]}
    problems = [
        f"{MAP}：根目录的 contexts.yml 登记了“{name}”，这里没有这一块；补上，或用 owned_as 写明是哪一块。"
        for name in owned
        if name not in names
    ]
    problems += [
        f"{MAP}：{c['名称']}的 owned_as 是“{c['owned_as']}”，根目录的 contexts.yml 里没有这个登记。"
        for c in domain["contexts"]
        if c.get("owned_as", c["名称"]) not in owned and c.get("owned_as")
    ]
    guides = set()
    for context in domain["contexts"]:
        place, _, path = (context.get("pack") or "").partition(" ")
        if not path or places.missing(place):
            continue
        real = places.real(place, path)
        guides.add(real)
        if not real:
            problems.append(f"{MAP}：{context['名称']}的 {places.shown(place, path)} 已经不在了。")
    for place in places.names():
        for path in places.files(place):
            real = places.real(place, path) if path.endswith("/AGENTS.md") else None
            if real and real not in guides:
                problems.append(
                    f"{MAP}：{places.shown(place, path)} 是一块的说明，没有哪一块的 pack 指向它。"
                )
    return sorted(set(problems))


def still_true(domain: dict, places) -> list[str]:
    """Find gaps and unfinished steps whose evidence is no longer in the code."""
    claims = [(gap["label"], gap) for gap in domain["deviations"]]
    claims += [(f"{r['from']} → {r['to']} 还没做", r) for r in domain["relations"]]
    claims += [(f"流程“{f['title']}”的一步", step) for f in domain["flows"] for step in f["steps"]]
    problems = []
    for label, claim in claims:
        if not claim.get("still"):
            continue
        where, words = claim["still"]
        place, _, path = where.partition("/")
        if places.missing(place):
            continue
        if path not in places.files(place) or words not in places.text(place, path):
            problems.append(
                f"{MAP}：“{label}”可能过时了，{places.shown(place, path)} 里已经没有“{words}”；"
                "核对后删掉或改写。"
            )
    return problems


def flows(domain: dict) -> list[str]:
    """Every step needs modules that exist and, between two, a relation on the map."""
    known = {frozenset((r["from"], r["to"])) for r in domain["relations"]}
    names = {c["id"]: c["名称"] for c in domain["contexts"]}
    unknown = [
        f"{MAP}：流程“{flow['title']}”第 {n} 步的 {key} 不是任何一块的 id。"
        for flow in domain["flows"]
        for n, s in enumerate(flow["steps"], 1)
        for key in dict.fromkeys((s["from"], s["to"]))
        if key not in names
    ]
    if unknown:
        return unknown
    problems = [
        f"{MAP}：流程“{flow['title']}”里有{names[s['from']]} → {names[s['to']]}，"
        "relations 里这两块没有关系。"
        for flow in domain["flows"]
        for s in flow["steps"]
        if s["from"] != s["to"] and frozenset((s["from"], s["to"])) not in known
    ]
    problems += [
        f"{MAP}：“{gap['label']}”的两块之间没有关系，在 relations 里补上。"
        for gap in domain["deviations"]
        if frozenset(gap["between"]) not in known
    ]
    return problems


def code_names(pages: dict[str, str], places) -> list[str]:
    """Find names quoted from the code on hand-written pages that the code no longer has."""
    quoted: dict[str, set[str]] = {}
    for page, text in pages.items():
        marked = re.findall(
            r'<code[^>]*>([^<]+)</code>|<text class="[^"]*\bcode"[^>]*>([^<]+)', text
        )
        for name in {a or b for a, b in marked}:
            if CODE_NAME.fullmatch(name):
                quoted.setdefault(name, set()).add(page)
    missing = set(quoted) - places.words_in_use(set(quoted))
    absent = "、".join(places.missing_repos())
    hint = f"没有读 {absent}；它要是在那里，在页面上写成路径。" if absent else ""
    return [f"{'、'.join(sorted(quoted[n]))}：代码里已经没有 {n}。{hint}" for n in sorted(missing)]


def commands(pages: dict[str, str], places) -> list[str]:
    """Find files named in the commands of a page that no longer exist."""
    problems = []
    for page, text in pages.items():
        for block in re.findall(r"<pre>(.*?)</pre>", text, re.S):
            for path in re.findall(
                r"(?<=[\s=:])[a-z][\w.-]*/[\w./-]+|\brequirements[\w-]*\.txt", block
            ):
                top = path.partition("/")[0]
                near = [
                    p for p in ("app", "tutor") if any(f.startswith(top) for f in places.files(p))
                ]
                if near and not any(places.real(p, path) for p in near):
                    problems.append(f"{page}：命令里的 {path} 已经不在了。")
    return problems
