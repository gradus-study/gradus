#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Build the developer site from the rules, the glossaries and the domain map.

The output is plain files that work from any static host and from file://.
Only the text of the files in SOURCES is published, and the finished pages
are checked for broken links and for internal numbers before the build succeeds.

Where the code is, and how its paths are written, comes from `places` in
contexts.yml. This repository is read from its working tree, the others from
origin/main of the clones under --workspace, so fetch those clones first. The
build fails when the map or a hand-written page no longer matches the code.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass, field
import html
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import posixpath
import re
import shutil
import sys
from types import ModuleType
from urllib.parse import quote, unquote, urlsplit

import diagrams
import drift
from markdown_it import MarkdownIt

HERE = Path(__file__).resolve().parent
RULES = "docs/rules"
DOMAIN = "docs/domain"
# The files whose text is published. Everything else is only searched for names and paths.
SOURCES = (
    f"{RULES}/*.md",
    f"{DOMAIN}/glossary-*.md",
    f"{DOMAIN}/map/contexts.yml",
    f"{DOMAIN}/map/terms.py",
    f"{DOMAIN}/map/places.py",
)
MARKER = ".gradus-site"
GLOSSARY_SECTION = "词的意思在哪查"
START_PAGES = ("blocks", "domains", "run", "dev", "join")
TIERS = {"核心": "最值得花心思", "支撑": "为讲解服务，够用就行", "通用": "用现成的，要能换掉"}

INTERNAL = re.compile(r"(?<![A-Za-z0-9])(?:GR-\d+|D-\d{4})(?![A-Za-z0-9])|\b[a-z-]+#\d+")
# A clause in brackets that only says who confirmed a word, when, or in which ticket.
PROVENANCE = re.compile(
    INTERNAL.pattern
    + r"|20\d\d-\d\d|context-map|待用户审阅|用户[^，]*(?:决定|确认)$|^(?:第 )?[\d–、]+ 条$|^R\d+$"
)

E = html.escape
TANGLED_TAG = f'<span class="tangled">{diagrams.TANGLED}</span>'


class BuildError(Exception):
    """A problem in the sources that must be fixed before publishing."""


@dataclass
class Page:
    """One finished page: its site path, title and the HTML inside <main>."""

    path: str
    title: str
    body: str
    section: str
    # Extra search entries (anchor, title, text); pages without them are indexed by heading.
    entries: list[tuple[str, str, str]] = field(default_factory=list)


@dataclass
class Rule:
    """One rule file and what the index says about it."""

    name: str
    title: str
    summary: str
    text: str
    headings: list[tuple[str, str]] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"rules/{self.name.removesuffix('.md')}.html"


class Sources:
    """Reads files of the repository, refusing anything that is not in SOURCES."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def read(self, relative: str) -> str:
        if not any(Path(relative).match(pattern) for pattern in SOURCES):
            raise BuildError(f"{relative}：不在允许发布的范围里，见 build.py 的 SOURCES。")
        return (self.root / relative).read_text(encoding="utf-8")

    def map_module(self, name: str) -> ModuleType:
        """Load terms.py or places.py, which stay next to the map they read."""
        path = f"{DOMAIN}/map/{name}.py"
        self.read(path)
        spec = importlib.util.spec_from_file_location(f"domain_{name}", self.root / path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


# ---------------------------------------------------------------- text helpers


def slug(text: str) -> str:
    """Return the anchor GitHub gives a heading, so links work in both places."""
    kept = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return kept.replace(" ", "-")


def without_provenance(text: str) -> str:
    """Remove bracketed clauses about who confirmed a word and in which ticket."""

    def keep(match: re.Match[str]) -> str:
        clauses = re.split(r"(?<=[，；、])", match[1])
        kept = "".join(c for c in clauses if not PROVENANCE.search(c.strip("，；、 ")))
        kept = kept.strip("，；、 ")
        return f"（{kept}）" if kept else ""

    return re.sub(r"（([^（）]*)）", keep, text)


def relative(target: str, page: str) -> str:
    """Return the link from one site path to another, keeping the anchor."""
    path, _, anchor = target.partition("#")
    link = posixpath.relpath(path, posixpath.dirname(page) or ".") if path else ""
    return link + (f"#{quote(anchor)}" if anchor else "")


def term_id(context: str, term: str) -> str:
    return f"{context}-{slug(term)}"


# ---------------------------------------------------------------- domain model


def load_domain(sources: Sources, workspace: Path, allow_missing: bool) -> tuple[dict, Pages]:
    """Return the map with its terms and neighbours, and the resolver for paths in pages.

    Raises:
        BuildError: a glossary in a code repository cannot be read, or the map
            no longer matches the code.
    """
    module = sources.map_module("terms")
    domain = module.load_yaml(sources.read(f"{DOMAIN}/map/contexts.yml"))
    places = sources.map_module("places").Places(
        domain["places"], workspace, sources.root, allow_missing
    )
    try:
        owned = drift.registry(places, module)
        interfaces = drift.published(places)
    except FileNotFoundError as error:
        raise BuildError(
            f"{error}；用 --workspace 指向放着各代码仓的目录，并先 git fetch。"
        ) from error
    by_id = {c["id"]: c for c in domain["contexts"]}
    for context in domain["contexts"]:
        glossary = context.get("glossary") or {}
        if glossary.get("place") == "docs":
            sources.read(glossary["path"])
        context["unread"] = bool(glossary) and places.missing(glossary["place"])
        try:
            terms = [] if context["unread"] else module.load_terms(context, places)
        except (OSError, ValueError) as error:
            raise BuildError(
                f"{context['名称']}：读不到词表（{error}）；搬动过就改 contexts.yml 的 places。"
            ) from error
        context["source"] = places.shown(glossary["place"], glossary["path"]) if glossary else ""
        elsewhere = glossary.get("owner_elsewhere")
        context["borrowed"] = [
            t["term"] for t in terms if elsewhere and elsewhere["match"] in t.get("owner", "")
        ]
        context["terms"] = [t for t in terms if t["term"] not in context["borrowed"]]
        for term in context["terms"]:
            term["definition"] = without_provenance(term["definition"])
            term["note"] = without_provenance(term.get("note", ""))
        basis = context.get("边界依据") or ""
        context["rules"] = re.findall(r"[a-z-]+\.md", basis)
        context["status"] = without_provenance(basis.partition("；")[2])
        context["planned"] = re.search("计划中|搁置|不接入", context["职责"]) is not None
        place, _, path = (context.get("pack") or "docs").partition(" ")
        context["code"] = [places.shown(place, path)] if place != "docs" else []
        if not context["code"]:
            # Blocks without a guide of their own: the paths registered in the code repository.
            paths = owned.get(context.get("owned_as", context["名称"]), [])
            plain = (path.removesuffix("**") for path in paths if "/tests/" not in path)
            context["code"] = [path for path in plain if "*" not in path]
        context["short"] = re.sub(r"（.*?）", "", context["名称"])
        context["links"] = []
    for relation in domain["relations"]:
        source, target = by_id[relation["from"]], by_id[relation["to"]]
        source["links"].append((target, relation))
        target["links"].append((source, relation))
    for flow in domain["flows"]:
        used = {step[end] for step in flow["steps"] for end in ("from", "to")}
        if used != set(flow["columns"]) or not used <= set(by_id):
            raise BuildError(f"contexts.yml：流程“{flow['title']}”的 columns 和步骤里的块对不上。")
    domain["by_id"] = by_id
    skipped = drift.unreadable(domain, places, interfaces)
    stale = drift.contracts(domain, interfaces, skipped) + drift.blocks(domain, places, owned)
    stale += drift.still_true(domain, places) + drift.flows(domain)
    if stale:
        raise BuildError("\n".join(stale))
    return domain, Pages(domain, places, interfaces | {name: name for name in skipped})


class Pages:
    """Fills in the hand-written pages: figures, marks, words and paths to code."""

    def __init__(self, domain: dict, places, interfaces: dict[str, str]) -> None:
        self._domain = domain
        self._places = places
        live = {c for r in domain["relations"] for c in r.get("contracts") or []}
        self._interfaces = {name.rpartition(".v")[0]: interfaces[name] for name in live}
        self._raw = {}

    def missing(self) -> list[str]:
        return self._places.missing_repos()

    def problems(self) -> list[str]:
        """Return names and commands on the pages that the code no longer has."""
        return drift.code_names(self._raw, self._places) + drift.commands(self._raw, self._places)

    def _path(self, match: re.Match[str]) -> str:
        """Turn {{place}}/path into the path readers see, once it is known to exist."""
        name, path = match[1], (match[2] or "").rstrip(".")
        if name not in self._places:
            raise BuildError(f"{{{{{name}}}}}：contexts.yml 的 places 里没有这个名字。")
        inside = path.strip("/")
        if inside and not self._places.missing(name) and not self._places.real(name, inside):
            raise BuildError(f"{self._places.shown(name, inside)} 已经不在了。")
        return self._places.shown(name) + match[2]

    def _interface(self, match: re.Match[str]) -> str:
        if match[1] not in self._interfaces:
            raise BuildError(f"contexts.yml 的关系里没有接口 {match[1]}。")
        return self._interfaces[match[1]]

    def page(self, name: str, path: str) -> Page:
        """A page kept as HTML in pages/, with every placeholder filled in."""
        text = (HERE / "pages" / f"{name}.html").read_text(encoding="utf-8")
        title = re.match(r"<!-- title: (.+?) -->\n", text)
        if not title:
            raise BuildError(f"pages/{name}.html：第一行要是 <!-- title: 标题 -->。")

        def figure(match: re.Match[str]) -> str:
            return (HERE / "figures" / f"{match[1]}.svg").read_text(encoding="utf-8").strip()

        def term(match: re.Match[str]) -> str:
            context, word = match[1], match[2]
            owner = self._domain["by_id"][context]
            if owner["unread"]:
                return 'href="#"'
            if word not in {t["term"] for t in owner["terms"]}:
                raise BuildError(f"“{word}”已经不在{owner['名称']}的词表里。")
            return f'href="{relative("glossary.html#" + term_id(context, word), path)}"'

        # Sources and other notes for whoever edits the page stay in the file.
        body = re.sub(r"<!--.*?-->\n?", "", text[title.end() :], flags=re.S)
        try:
            body = re.sub(r"\{\{figure:([a-z-]+)\}\}", figure, body)
            body = body.replace("{{tangled}}", TANGLED_TAG)
            if written := re.search(r"gradus-(?:ocr|viz|internal)", body):
                raise BuildError(
                    f"仓库名 {written[0]} 要写成 {{{{名字}}}}，名字见 contexts.yml 的 places。"
                )
            body = re.sub(r"\{\{interface:([\w.]+)\}\}", self._interface, body)
            body = re.sub(r"\{\{([a-z_]+)\}\}((?:/[\w./-]*)?)", self._path, body)
            body = re.sub(r"\{\{line:([a-z]+)\}\}", lambda m: diagrams.line_sample(m[1]), body)
            body = re.sub(r"\{\{tier:(..)\}\}", lambda m: diagrams.tier_sample(m[1]), body)
            body = re.sub(r'href="term:([a-z_]+):([^"]+)"', term, body)
        except BuildError as error:
            raise BuildError(f"pages/{name}.html：{error}") from error
        self._raw[f"pages/{name}.html"] = body
        used: dict[str, int] = {}

        def heading(match: re.Match[str]) -> str:
            anchor = slug(re.sub("<.*?>", "", match[3]))
            used[anchor] = used.get(anchor, 0) + 1
            if used[anchor] > 1:
                anchor += f"-{used[anchor] - 1}"
            return f'<{match[1]} id="{anchor}"{match[2]}>{match[3]}</{match[1]}>'

        body = re.sub(r"<(h[23])((?: class=\"[^\"]*\")?)>(.*?)</\1>", heading, body)
        return Page(path, title[1], body, "start" if path.startswith("start/") else "home")


# ---------------------------------------------------------------- rules


def load_rules(sources: Sources) -> tuple[list[Rule], str]:
    """Return the rules in the order of the index table, and the index text."""
    index = sources.read(f"{RULES}/README.md")
    listed = re.findall(r"^\| \[([a-z-]+\.md)\]\(\1\) \| (.+?) \|$", index, re.M)
    present = {p.name for p in (sources.root / RULES).glob("*.md")} - {"README.md"}
    if present != {name for name, _ in listed}:
        missing = "、".join(sorted(present ^ {name for name, _ in listed}))
        raise BuildError(
            f"{RULES}/README.md：目录表和文件对不上（{missing}）；请补上或删掉那一行。"
        )
    rules = []
    for name, summary in listed:
        text = sources.read(f"{RULES}/{name}")
        title = re.match(r"# (.+)\n", text)
        if not title:
            raise BuildError(f"{RULES}/{name}：第一行要是“# 标题”。")
        rules.append(Rule(name, title[1].strip(), summary, text[title.end() :]))
    return rules, re.sub(r"\A# .+\n", "", index)


class Markdown:
    """Renders a source file, turning repository links into site links."""

    def __init__(self, root: Path, repo_name: str, routes: dict[str, str]) -> None:
        self._root = root
        self._repo = repo_name
        self._routes = routes
        self._parser = MarkdownIt("commonmark", {"html": False}).enable("table")

    def render(self, text: str, source: str, page: str) -> tuple[str, list[tuple[str, str]]]:
        """Return the HTML and the level-two headings as (anchor, title)."""
        tokens = self._parser.parse(text)
        headings, columns, column = [], [], 0
        for position, token in enumerate(tokens):
            # On a phone the header row is hidden, so each cell carries its column name.
            if token.type == "thead_open":
                columns = []
            elif token.type == "th_open":
                columns.append(re.sub(r"[`*]", "", tokens[position + 1].content))
            elif token.type == "tr_open":
                column = 0
            elif token.type == "td_open":
                if column and columns[column]:
                    token.attrSet("data-l", columns[column])
                column += 1
            if token.type == "heading_open":
                title = re.sub(r"[`*]", "", tokens[position + 1].content)
                token.attrSet("id", slug(title))
                if token.tag == "h2":
                    headings.append((slug(title), title))
            if token.type == "inline":
                self._resolve(token.children, source, page)
        body = self._parser.renderer.render(tokens, self._parser.options, {})
        body = body.replace("<table>", '<div class="scroll"><table>')
        body = body.replace("</table>", "</table></div>")
        # Sources put a space after a bold lead sentence; Chinese text needs none.
        body = re.sub(r"(?<=[。：，？！；])</strong> ", "</strong>", body)
        # The two recurring labels are quieter than the rule they belong to.
        body = re.sub(
            r"<li>(\s*(?:<p>)?)(为什么|没选)：", r'<li class="aside">\1<span>\2：</span>', body
        )
        return body, headings

    def _resolve(self, children: list, source: str, page: str) -> None:
        for position, token in enumerate(children):
            if token.type != "link_open" or urlsplit(token.attrGet("href")).scheme:
                continue
            path, _, anchor = unquote(token.attrGet("href")).partition("#")
            here = posixpath.dirname(source)
            target = posixpath.normpath(posixpath.join(here, path)) if path else source
            full = f"{target}#{anchor}" if anchor else target
            route = self._routes.get(full)
            if not route and target in self._routes:
                route = self._routes[target]
                if anchor and "#" not in route:
                    route = f"{route}#{anchor}"
            if route:
                token.attrSet("href", relative(route, page))
                continue
            if not (self._root / target).exists():
                raise BuildError(f"{source}：链接 {path} 指向不存在的文件。")
            # Not published here: name the repository and path instead of linking.
            close = next(
                i for i in range(position, len(children)) if children[i].type == "link_close"
            )
            token.type, token.tag, token.attrs = "html_inline", "", {}
            token.content = f"<code>{E(self._repo)}/{E(target)}</code>"
            for inner in children[position + 1 : close + 1]:
                inner.type, inner.content = "text", ""


# ---------------------------------------------------------------- pages


def legend() -> str:
    """Explain the marks on the drawings, with the same marks."""
    marks = (
        (diagrams.line_sample("plain"), "已经在用"),
        (diagrams.line_sample("undone"), "计划中，还没接上"),
        (TANGLED_TAG, "两块的代码还缠在一起，要拆开"),
    )
    lines = "".join(f"<div><dt>{sign}</dt><dd>{text}</dd></div>" for sign, text in marks)
    tiers = "".join(
        f"<div><dt>{diagrams.tier_sample(k)}{k}域</dt><dd>{v}</dd></div>" for k, v in TIERS.items()
    )
    return (
        '<details class="legend"><summary>图上的记号</summary>\n'
        f"<div><dl>{lines}</dl><dl>{tiers}</dl></div>\n"
        "<p>两块之间怎么连，写在图下面的“和谁来往”里。为什么这样连，见"
        '<a href="start/domains.html">领域开发入门</a>。</p></details>\n'
    )


def manner(relation: dict, by_id: dict[str, dict]) -> str:
    """Say in a few words how the receiving block connects."""
    down = relation.get("down", "")
    # An adapter is a translation layer under another name.
    if "ACL" in down or "适配" in down:
        words = f"{by_id[relation['to']]['short']}在入口翻译"
    elif down.startswith("订阅") or "事件" in relation.get("up", ""):
        words = "发通知"
    elif relation.get("mid") == "按入口的接口做":
        words = f"{by_id[relation['from']]['short']}照着做"
    else:
        words = f"{by_id[relation['to']]['short']}照着用"
    if relation.get("tells"):
        words += "，另外发通知"
    words = re.sub(r"^([ -~]*[A-Za-z])(?=[^ -~])", r"\1 ", words)
    planned = relation.get("undone") or any(
        by_id[relation[end]]["planned"] for end in ("from", "to")
    )
    return f"计划中 · {words}" if planned else words


def dealings(context: dict, domain: dict) -> str:
    """List every neighbour: what is exchanged, how, and what is still tangled."""
    by_id = domain["by_id"]
    texts: dict[str, list[str]] = {}
    for other, relation in context["links"]:
        files = "".join(f"<code>{E(name)}</code>" for name in relation.get("contracts") or [])
        files = f'<span class="files">{files}</span>' if files else ""
        texts.setdefault(other["id"], []).append(
            f'<p><span class="how">{E(manner(relation, by_id))}</span>'
            f"{E(without_provenance(relation['what']).removeprefix('计划中：'))}。{files}</p>"
        )
    for gap in domain["deviations"]:
        if context["id"] in gap["between"]:
            other = next(key for key in gap["between"] if key != context["id"])
            texts[other].append(f"<p>{TANGLED_TAG}{E(gap['what'])}。</p>")
    return "".join(
        f'<li><a href="#{key}">{E(by_id[key]["short"])}</a>{"".join(parts)}</li>'
        for key, parts in texts.items()
    )


def block_panel(context: dict, domain: dict, handed: list, rules: dict[str, Rule]) -> str:
    """One block: the drawing with its neighbours, then the facts about it."""
    page, by_id = "map.html", domain["by_id"]
    rows = [f"<dt>管什么</dt><dd>{E(context['职责'])}。</dd>"]
    if context["status"]:
        rows.append(f"<dt>进展</dt><dd>{E(context['status'])}</dd>")
    links = "".join(
        f'<a href="{relative(rules[name].url, page)}">{E(rules[name].title)}</a>'
        for name in context["rules"]
    )
    rows.append(f'<dt>规则</dt><dd class="chips">{links}</dd>')
    words = "".join(
        f'<a href="glossary.html#{quote(term_id(context["id"], t["term"]))}">{E(t["term"])}</a>'
        for t in context["terms"]
    )
    none = "不需要，只说技术语言" if context["通用语言"] == "不建" else "还没有"
    rows.append(f'<dt>词表</dt><dd class="chips">{words or none}</dd>')
    if context["code"]:
        code = "".join(f"<code>{E(path)}</code>" for path in context["code"])
        rows.append(f"<dt>代码</dt><dd>{code}</dd>")
    drawing = (context, diagrams.columns(context["id"], handed, by_id), by_id)
    tags = diagrams.tangled(domain)
    return (
        f'<section class="block" id="{context["id"]}">\n<h2 tabindex="-1">{E(context["名称"])}'
        f'<span class="tag">{context["子域"]}域</span></h2>\n'
        f"{diagrams.across(*drawing, tags)}\n{diagrams.down(*drawing, tags)}\n"
        f'<div class="facts"><dl>{"".join(rows)}</dl>\n<dl><dt>和谁来往</dt>'
        f'<dd><ul class="links">{dealings(context, domain)}</ul></dd></dl></div>\n</section>\n'
    )


def flow_panel(flow: dict, domain: dict) -> str:
    """One flow: the drawing, the buttons that step through it, and every step in words."""
    names = {key: context["short"] for key, context in domain["by_id"].items()}
    steps = []
    for step in flow["steps"]:
        ends = names[step["from"]]
        if step["to"] != step["from"]:
            ends += f" → {names[step['to']]}"
        undone = step.get("undone")
        tag = f'<span class="undone">还没做到：{E(undone)}。</span>' if undone else ""
        steps.append(f"<li><b>{E(ends)}</b><p>{E(step['what'])}。{tag}</p></li>")
    return (
        f'<section class="play" id="flow-{flow["id"]}">\n'
        f'<h2 tabindex="-1">{E(flow["title"])}</h2>\n'
        f'<p>{E(flow["says"])}</p>\n<div class="stage"><div class="stay">'
        f"{diagrams.sequence(flow, domain['by_id'])}\n"
        '<div class="keys" hidden><button type="button" data-go="-1">上一步</button>'
        '<span class="count"></span><button type="button" data-go="1">下一步</button></div>'
        '<p class="hidden" role="status"></p></div>\n'
        f"<ol>{''.join(steps)}</ol></div>\n</section>\n"
    )


def map_page(domain: dict, rules: dict[str, Rule]) -> Page:
    """The map in three views; without JavaScript they follow one another on the page."""
    entries = []
    for context in domain["contexts"]:
        said = " ".join(
            f"{other['short']} {without_provenance(relation['what'])}"
            for other, relation in context["links"]
        )
        entries.append((context["id"], context["名称"], f"{context['职责']} {said}"))
    for flow in domain["flows"]:
        text = " ".join(step["what"] for step in flow["steps"])
        entries.append((f"flow-{flow['id']}", flow["title"], f"{flow['says']} {text}"))
    handed = diagrams.handovers(domain)
    panels = "".join(block_panel(c, domain, handed, rules) for c in domain["contexts"])
    flows = "".join(flow_panel(flow, domain) for flow in domain["flows"])
    choices = "".join(
        f'<a href="#flow-{flow["id"]}">{E(flow["title"])}</a>' for flow in domain["flows"]
    )
    cells = "".join(
        f'<li><a href="#{c["id"]}">{diagrams.tier_sample(c["子域"])}{E(c["short"])}</a></li>'
        for c in domain["contexts"]
    )
    first = domain["contexts"][0]["id"]
    body = (
        '<p>第一次看，先读<a href="start/blocks.html">看懂领域图</a>。'
        "图上画的是要做成的样子，还没做的用虚线。</p>\n"
        f'<div class="atlas" data-show="{first}">\n'
        '<nav class="views" aria-label="看法"><a href="#one">看一块</a>'
        '<a href="#flows">看一件事</a><a href="#all">看全部</a></nav>\n'
        f'<section class="view" id="one">\n<p class="hint">左边是它要用的，右边是它交出的。'
        "点旁边的块，它就移到中间。</p>\n"
        f"{legend()}{panels}</section>\n"
        '<section class="view" id="flows">\n'
        f'<nav class="chips" aria-label="选一件事">{choices}</nav>\n'
        f"{flows}</section>\n"
        '<section class="view" id="all">\n<h2 tabindex="-1">全部的块</h2>\n'
        '<p class="hint">点一块，亮起的都和它有来往。</p>\n'
        f"{diagrams.overview(domain, handed)}\n"
        f'<ul class="narrow every">{cells}</ul>\n'
        '<div class="brief" aria-live="polite"></div>\n</section>\n</div>\n'
    )
    return Page("map.html", "领域图", body, "map", entries)


def glossary_page(domain: dict, rules: dict[str, Rule]) -> Page:
    """Every word, grouped by the block that owns it."""
    parts, entries, side = [], [], []
    for context in domain["contexts"]:
        if not context["terms"]:
            continue
        name = context["名称"]
        side.append((f"glossary.html#{context['id']}", f"{name} {len(context['terms'])}"))
        rows = []
        for term in context["terms"]:
            anchor = term_id(context["id"], term["term"])
            note = f'<span class="use">不要混淆：{E(term["note"])}</span>' if term["note"] else ""
            rows.append(
                f'<tr id="{E(anchor)}"><th scope="row">{E(term["term"])}</th>'
                f"<td>{E(term['definition'])}{note}</td></tr>\n"
            )
            entries.append(
                (anchor, f"{term['term']}（{name}）", f"{term['definition']} {term['note']}")
            )
        glossary = context["glossary"]
        borrowed = "、".join(context["borrowed"])
        owner = domain["by_id"].get((glossary.get("owner_elsewhere") or {}).get("context"))
        also = f"也用到别的块的词：{E(borrowed)}。" if owner and borrowed else ""
        parts.append(
            f'<h2 id="{context["id"]}">{E(name)}</h2>\n'
            f'<p class="note"><a href="map.html#{context["id"]}">在领域图里看</a>。{also}'
            f"来源：<code>{E(context['source'])}</code></p>\n"
            f'<table class="words glossary"><tbody>\n{"".join(rows)}</tbody></table>\n'
        )
    empty = "、".join(
        c["short"] for c in domain["contexts"] if not c["terms"] and c["通用语言"] != "不建"
    )
    body = (
        "<p>一个词只有一个意思，讨论、文档、界面和代码都用它。为什么要这样，见"
        '<a href="start/blocks.html#通用语言">看懂领域图</a>。</p>\n'
        f'<p class="note">还没有词表的：{E(empty)}。</p>\n{"".join(parts)}'
    )
    return Page(
        "glossary.html", "词表", with_side(body, side, "", "glossary.html"), "glossary", entries
    )


def with_side(
    body: str, links: Iterable[tuple[str, str]], current: str, page: str, inner: str = ""
) -> str:
    """Put a list of links beside the text; on a phone it folds above it."""
    items = []
    for url, label in links:
        here = url == current
        mark = ' aria-current="page"' if here else ""
        nested = inner if here else ""
        items.append(f'<li><a href="{relative(url, page)}"{mark}>{E(label)}</a>{nested}</li>')
    listing = f"<ul>{''.join(items)}</ul>"
    return (
        f'<div class="with-side">\n<nav class="side" aria-label="目录">{listing}</nav>\n'
        f'<details class="side-fold"><summary>目录</summary>{listing}</details>\n'
        f'<div class="text">\n{body}</div>\n</div>\n'
    )


def rule_pages(rules: list[Rule], index: str, domain: dict, markdown: Markdown) -> list[Page]:
    """The rule index and one page per rule file."""
    side = [("rules/index.html", "全部规则")] + [(r.url, r.title) for r in rules]
    # The table on the index becomes a list with the real titles.
    index = re.sub(r"^\| 文件 \| 管什么 \|\n\|[-|]+\|\n(?:\|.*\n)+", "", index, flags=re.M)
    listing = "".join(
        f'<li><a href="{relative(r.url, "rules/index.html")}">{E(r.title)}</a>'
        f"<span>{E(r.summary)}</span></li>"
        for r in rules
    )
    body, _ = markdown.render(index, f"{RULES}/README.md", "rules/index.html")
    first, cut, rest = body.partition("</p>\n")
    body = f'<h1>规则</h1>\n{first}{cut}<ul class="list">{listing}</ul>\n{rest}'
    pages = [
        Page(
            "rules/index.html",
            "规则",
            with_side(body, side, "rules/index.html", "rules/index.html"),
            "rules",
        )
    ]
    for rule in rules:
        body, rule.headings = markdown.render(rule.text, f"{RULES}/{rule.name}", rule.url)
        covered = [c for c in domain["contexts"] if rule.name in c["rules"]]
        blocks = "".join(
            f'<a href="{relative("map.html#" + c["id"], rule.url)}">{E(c["short"])}</a>'
            for c in covered
        )
        guides = dict.fromkeys(path for c in covered for path in c["code"])
        code = "".join(f"<code>{E(guide)}</code>" for guide in guides)
        covers = ""
        if covered:
            covers = f'<div><span>领域图</span><div class="chips">{blocks}</div></div>'
            covers += f"<div><span>代码</span><div>{code}</div></div>" if code else ""
            covers = f'<nav class="covers" aria-label="相关">{covers}</nav>\n'
        inner = "".join(f'<li><a href="#{quote(a)}">{E(t)}</a></li>' for a, t in rule.headings)
        text = f"<h1>{E(rule.title)}</h1>\n{covers}{body}"
        pages.append(
            Page(
                rule.url,
                rule.title,
                with_side(text, side, rule.url, rule.url, f"<ul>{inner}</ul>"),
                "rules",
            )
        )
    return pages


SEARCH_BODY = """<form class="search big" action="search.html" role="search">
<input name="q" type="search" aria-label="搜索" autocomplete="off" autofocus>
</form>
<p id="count" class="note" role="status"></p>
<ol id="results" class="results"></ol>
<noscript><p>搜索要打开 JavaScript。也可以从
<a href="rules/index.html">规则</a>和<a href="glossary.html">词表</a>里找。</p></noscript>
"""


def shell(page: Page) -> str:
    """Wrap a page in the common header."""
    nav = "".join(
        f'<a href="{relative(url, page.path)}"'
        f"{' aria-current=true' if page.section == key else ''}>{label}</a>"
        for key, url, label in (
            ("start", "start/blocks.html", "上手"),
            ("map", "map.html", "领域图"),
            ("rules", "rules/index.html", "规则"),
            ("glossary", "glossary.html", "词表"),
        )
    )
    search = (
        ""
        if page.path == "search.html"
        else f'<form class="search" action="{relative("search.html", page.path)}" role="search">'
        '<input name="q" type="search" placeholder="搜索" aria-label="搜索"></form>'
    )
    title = page.title if page.path == "index.html" else f"{page.title} · Gradus"
    steps = ""
    if page.section == "start":
        steps = (
            '<nav class="steps-nav" aria-label="上手">' + page.body.partition("\0")[0] + "</nav>\n"
        )
    body = page.body.partition("\0")[2] if page.section == "start" else page.body
    heading = "" if "<h1>" in body else f"<h1>{E(page.title)}</h1>\n"
    index = '<script src="search-index.js" defer></script>\n' if page.path == "search.html" else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(title)}</title>
<link rel="stylesheet" href="{relative("site.css", page.path)}">
{index}<script src="{relative("site.js", page.path)}" defer></script>
</head>
<body>
<header><div>
<a class="home" href="{relative("index.html", page.path)}">Gradus 开发文档</a>
<nav aria-label="全站">{nav}</nav>
{search}
</div></header>
<main>
{steps}{heading}{body}</main>
</body>
</html>
"""


# ---------------------------------------------------------------- checks and search


class Reader(HTMLParser):
    """Collects links, anchors and text per heading from a finished page."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.ids: list[str] = []
        self.sections: list[list[str]] = []
        self.text = ""
        self._main = self._heading = False
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.append(values["id"])
        self.links += [v for k, v in attrs if k in ("href", "src", "action") and v]
        if tag == "main":
            self._main = True
        if tag in ("svg", "nav", "details", "noscript"):
            self._skip += 1
        if self._main and not self._skip and tag in ("h1", "h2", "h3"):
            self.sections.append([values.get("id") or "", "", ""])
            self._heading = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("svg", "nav", "details", "noscript"):
            self._skip -= 1
        if tag in ("h1", "h2", "h3"):
            self._heading = False
        if tag in ("p", "li", "td", "th", "dt", "dd", "pre") and self.sections:
            self.sections[-1][2] += " "
        if tag == "main":
            self._main = False

    def handle_data(self, data: str) -> None:
        self.text += data
        if self._main and not self._skip and self.sections:
            self.sections[-1][1 if self._heading else 2] += data


def check(pages: dict[str, str], assets: set[str]) -> list[str]:
    """Return every broken link, repeated anchor and leaked internal number."""
    errors, read = [], {}
    for path, text in pages.items():
        read[path] = Reader()
        read[path].feed(text)
    for path, reader in read.items():
        for repeated in {i for i in reader.ids if reader.ids.count(i) > 1}:
            errors.append(f"{path}：锚点“{repeated}”重复。")
        for leak in sorted({m[0] for m in INTERNAL.finditer(reader.text)}):
            errors.append(f"{path}：出现内部编号 {leak}；请在来源文件里换成原因。")
        for link in reader.links:
            parts = urlsplit(link)
            if parts.scheme:
                continue
            target = posixpath.normpath(
                posixpath.join(posixpath.dirname(path), unquote(parts.path))
            )
            target = target if parts.path else path
            if target not in pages and target not in assets:
                errors.append(f"{path}：链接 {link} 打不开。")
            elif parts.fragment and unquote(parts.fragment) not in read[target].ids:
                errors.append(f"{path}：链接 {unquote(link)} 的锚点不存在。")
    return errors


def search_index(pages: list[Page], finished: dict[str, str]) -> str:
    """Return the script that hands the search page one entry per section or word."""
    entries = []
    for page in pages:
        if page.entries:
            entries += [
                [f"{page.path}#{quote(anchor)}", page.title, title, text]
                for anchor, title, text in page.entries
            ]
            continue
        reader = Reader()
        reader.feed(finished[page.path])
        for anchor, title, text in reader.sections:
            url = page.path + (f"#{quote(anchor)}" if anchor else "")
            entries.append([url, page.title, title.strip(), re.sub(r"\s+", " ", text).strip()])
    return (
        "window.SEARCH = " + json.dumps(entries, ensure_ascii=False, separators=(",", ":")) + ";\n"
    )


def prepare(out: Path) -> None:
    """Empty the output directory, but only one that an earlier build made."""
    if out.exists() and any(out.iterdir()):
        if not (out / MARKER).is_file():
            raise BuildError(f"{out}：不是空目录，也不是以前生成的网站；请换一个 --out。")
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text("", encoding="utf-8")


def build(root: Path, workspace: Path, out: Path, allow_missing: bool = False) -> str:
    """Generate the whole site and return a one-line summary.

    With allow_missing, code repositories that are not in the workspace are
    skipped and nothing is written, because the pages would have holes.
    """
    sources = Sources(root)
    domain, written = load_domain(sources, workspace, allow_missing)
    rules, index = load_rules(sources)
    by_name = {rule.name: rule for rule in rules}
    for context in domain["contexts"]:
        for name in context["rules"]:
            if name not in by_name:
                raise BuildError(f"contexts.yml：{context['名称']}依据的 {name} 不存在。")

    routes = {f"{RULES}/{rule.name}": rule.url for rule in rules}
    routes[f"{RULES}/README.md"] = "rules/index.html"
    routes[f"{RULES}/README.md#{slug(GLOSSARY_SECTION)}"] = "glossary.html"
    routes[f"{DOMAIN}/map/contexts.yml"] = "map.html"
    for context in reversed(domain["contexts"]):
        glossary = context.get("glossary") or {}
        if glossary.get("place") == "docs":
            routes[glossary["path"]] = f"glossary.html#{context['id']}"

    pages = [written.page("home", "index.html")]
    start = [written.page(name, f"start/{name}.html") for name in START_PAGES]
    for page in start:
        tabs = "".join(
            f'<a href="{relative(p.path, page.path)}"'
            f"{' aria-current=page' if p is page else ''}>{E(p.title)}</a>"
            for p in start
        )
        page.body = f"{tabs}\0{page.body}"
    pages += start
    pages.append(map_page(domain, by_name))
    pages.append(glossary_page(domain, by_name))
    pages += rule_pages(
        rules, index, domain, Markdown(root, domain["places"]["docs"]["shown"], routes)
    )

    finished = {page.path: shell(page) for page in pages}
    script = search_index(pages, finished)
    finished["search.html"] = shell(Page("search.html", "搜索", SEARCH_BODY, "search"))
    errors = check(finished, {"site.css", "site.js", "search-index.js"})
    errors += written.problems()
    if errors:
        raise BuildError("\n".join(errors))

    words = sum(len(c["terms"]) for c in domain["contexts"])
    counts = f"{len(rules)} 份规则，{len(domain['contexts'])} 块，{words} 个词"
    if allow_missing:
        absent = written.missing()
        note = (
            f"没有 {'、'.join(absent)}，只跳过了关于它们的词表、接口和路径" if absent else "全查了"
        )
        return f"通过：{len(finished)} 页，{counts}。{note}；没有写出网站。"

    prepare(out)
    for path, text in finished.items():
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    (out / "search-index.js").write_text(script, encoding="utf-8")
    for name in ("site.css", "site.js"):
        shutil.copyfile(HERE / name, out / name)
    return f"通过：{len(finished)} 页，{counts} → {out}"


def main() -> int:
    parser = argparse.ArgumentParser(description="生成开发者网站")
    parser.add_argument(
        "--root", type=Path, default=HERE.parents[1], help="放着 docs/rules 和 docs/domain 的仓库"
    )
    parser.add_argument(
        "--workspace", type=Path, help="放着 repos/<别的代码仓> 的目录，默认从 --root 往上找"
    )
    parser.add_argument("--out", type=Path, default=HERE / "dist", help="生成到哪里")
    parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="读不到别的代码仓时，跳过关于它们的部分，其余照查；只检查，不写出网站",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    workspace = args.workspace or next(
        (p for p in (root, *root.parents) if (p / "repos").is_dir()), root
    )
    try:
        print(build(root, workspace.resolve(), args.out.resolve(), args.allow_missing))
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
