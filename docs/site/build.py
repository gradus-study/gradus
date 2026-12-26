#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Build the developer site from the architecture page, the rules and the glossaries.

The output is plain files that work from any static host and from file://.
Only the text of the files in SOURCES and of pages/ is published, and the
finished pages are checked for broken links and for internal numbers before
the build succeeds.

docs/domain/map/contexts.yml lists the modules, what they hand each other,
the interfaces between them and where the code is. The build checks it against
the code and draws the module pictures from it. This repository is read from its
working tree, the others from origin/main of the clones under --workspace, so
fetch those clones first.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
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
from markdown_it.token import Token

HERE = Path(__file__).resolve().parent
RULES = "docs/rules"
DOMAIN = "docs/domain"
ARCHITECTURE = "docs/architecture.md"
ARCHITECTURE_PAGE = "architecture.html"
# The files whose text is published. Everything else is only searched for names and paths.
SOURCES = (ARCHITECTURE, f"{RULES}/*.md", f"{DOMAIN}/glossary-*.md")
MARKER = ".gradus-site"
GLOSSARY_SECTION = "词的意思在哪查"
# The drawings in figures/ that stand for the Mermaid diagrams of the architecture page, in order.
FIGURES = ("outside", "programs", "turn")
# The pages in pages/, with the address they are published at.
HAND_WRITTEN = {"home": "index.html", "dev": "dev.html", "join": "join.html"}
# The tabs on top, with the page each one opens.
NAV = (
    ("start", ARCHITECTURE_PAGE, "上手"),
    ("modules", "modules.html", "模块"),
    ("rules", "rules/index.html", "规则"),
    ("glossary", "glossary.html", "术语表"),
)
# The pages under 上手, in reading order.
START = ((ARCHITECTURE_PAGE, "架构"), ("dev.html", "本机开发"), ("join.html", "怎么参与"))

INTERNAL = re.compile(r"(?<![A-Za-z0-9])(?:GR-\d+|D-\d{4})(?![A-Za-z0-9])|\b[a-z-]+#\d+")
# A clause in brackets that only says who confirmed a word, when, or in which ticket.
PROVENANCE = re.compile(
    INTERNAL.pattern
    + r"|20\d\d-\d\d|context-map|用户[^，]*(?:决定|确认)$|^(?:第 )?[\d–、]+ 条$|^R\d+$"
)

E = html.escape


class BuildError(Exception):
    """A problem in the sources that must be fixed before publishing."""


@dataclass
class Page:
    """One finished page: its site path, title and the HTML inside <main>."""

    path: str
    title: str
    body: str
    # The tab on top that this page belongs to.
    section: str = ""
    # Extra search entries (anchor, title, text); pages without them are indexed by heading.
    entries: list[tuple[str, str, str]] = field(default_factory=list)


@dataclass
class Rule:
    """One rule file and what the index says about it."""

    name: str
    title: str
    summary: str
    text: str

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


# ---------------------------------------------------------------- the modules


def map_module(root: Path, name: str) -> ModuleType:
    """Load terms.py or places.py, which stay next to the map they read."""
    path = root / DOMAIN / f"map/{name}.py"
    spec = importlib.util.spec_from_file_location(f"domain_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_map(sources: Sources, workspace: Path, allow_missing: bool) -> tuple[dict, object]:
    """Return the modules with their words, code and neighbours, and where the code is read from.

    Raises:
        BuildError: a glossary cannot be read, or the map no longer matches the code.
    """
    module = map_module(sources.root, "terms")
    text = (sources.root / DOMAIN / "map/contexts.yml").read_text(encoding="utf-8")
    domain = module.load_yaml(text)
    places = map_module(sources.root, "places").Places(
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
        context["short"] = re.sub(r"（.*?）", "", context["名称"])
        place, _, path = (context.get("pack") or "docs").partition(" ")
        context["code"] = [places.shown(place, path)] if place != "docs" else []
        if not context["code"]:
            # Modules without a guide of their own: the paths registered in the code repository.
            paths = owned.get(context.get("owned_as", context["名称"]), [])
            plain = (path.removesuffix("**") for path in paths if "/tests/" not in path)
            context["code"] = [path for path in plain if "*" not in path]
        context["links"] = []
    for relation in domain["relations"]:
        source, target = by_id[relation["from"]], by_id[relation["to"]]
        source["links"].append((target, relation))
        target["links"].append((source, relation))
    domain["by_id"] = by_id
    skipped = drift.unreadable(domain, places, interfaces)
    stale = drift.contracts(domain, interfaces, skipped) + drift.blocks(domain, places, owned)
    stale += drift.still_true(domain, places) + drift.flows(domain)
    if stale:
        raise BuildError("\n".join(stale))
    return domain, places


def drawn(draw: Callable[..., str], *given: object) -> str:
    """Draw a picture; what it has no room for is a mistake in contexts.yml."""
    try:
        return draw(*given)
    except diagrams.DrawingError as error:
        raise BuildError(str(error)) from error


def duties(context: dict) -> tuple[str, str]:
    """Split what a module on the overview does from what it leaves to others."""
    does, _, leaves = without_provenance(context["职责"]).rpartition("。")
    if not does or "不" not in leaves:
        raise BuildError(
            f"contexts.yml：{context['名称']}的“职责”最后一句要写不管什么，总图旁边分开显示。"
        )
    return does, leaves


def exchanges(context: dict, domain: dict) -> str:
    """What a module uses and hands out today, in two short lines."""
    lines = []
    for column in diagrams.columns(context["id"], diagrams.handovers(domain), domain["by_id"]):
        if column.ready:
            said = "、".join(
                f"{gives}（{domain['by_id'][key]['short']}）" for key, gives in column.ready
            )
            lines.append(f"<p>{column.title}：{E(said)}。</p>")
    return "".join(lines)


# From the overview to the picture of every module.
WHOLE = '<a href="modules.html#all">看全部</a>'


def overview(domain: dict) -> str:
    """The overview, with what the chosen module does beside it."""
    page = ARCHITECTURE_PAGE
    own, shared = diagrams.overview_parts(domain)
    panels = []
    for context in own:
        does, leaves = duties(context)
        code = "".join(f"<code>{E(path)}</code>" for path in context["code"])
        panels.append(
            f'<section class="block" id="map-{context["id"]}">\n<h4>{E(context["short"])}</h4>\n'
            f"<dl><dt>管什么</dt><dd>{E(does)}。</dd><dt>不管什么</dt><dd>{E(leaves)}。</dd>"
            f"<dt>和谁来往</dt><dd>{exchanges(context, domain)}</dd><dt>代码</dt><dd>{code}</dd></dl>"
            f'\n<p><a href="modules.html#{context["id"]}">看这一块</a></p>\n</section>\n'
        )
    parts = "".join(
        f'<div><dt><a href="modules.html#{c["id"]}">{E(c["short"])}</a></dt>'
        f"<dd>{E(diagrams.one_line(c))}</dd></div>"
        for c in shared
    )
    panels.append(
        f'<section class="block" id="map-{diagrams.SHARED}">\n<h4>{diagrams.SHARED_NAME}</h4>\n'
        f'<dl class="parts">{parts}</dl>\n</section>\n'
    )
    drawing = drawn(diagrams.overview, domain, lambda key: f"#map-{key}")
    return (
        f'<p class="note">点一块，看它管什么。{WHOLE}</p>\n<div class="map" data-show="map-{own[1]["id"]}">\n'
        f"<div>{drawing}\n{line_key()}</div>\n"
        f'<div aria-live="polite">\n{"".join(panels)}</div>\n</div>\n'
    )


def line_key() -> str:
    """Say what a solid and a dashed line mean, with the same lines."""
    return (
        f'<p class="key">{diagrams.line_sample()}已经在用'
        f"{diagrams.line_sample(dashed=True)}还没接上</p>"
    )


class HandWritten:
    """Fills in the pages in pages/: figures and paths to code."""

    def __init__(self, places, domain: dict) -> None:
        self._places = places
        self._domain = domain
        self._raw: dict[str, str] = {}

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

    def page(self, name: str, path: str) -> Page:
        """A page kept as HTML in pages/, with every placeholder filled in."""
        text = (HERE / "pages" / f"{name}.html").read_text(encoding="utf-8")
        title = re.match(r"<!-- title: (.+?) -->\n", text)
        if not title:
            raise BuildError(f"pages/{name}.html：第一行要是 <!-- title: 标题 -->。")

        def figure(match: re.Match[str]) -> str:
            if match[1] == "modules":
                shared = f"{ARCHITECTURE_PAGE}#map-{diagrams.SHARED}"
                drawing = drawn(
                    diagrams.overview,
                    self._domain,
                    lambda key: shared if key == diagrams.SHARED else f"modules.html#{key}",
                )
                return f'<div>{drawing}\n{line_key()}\n<p class="note">{WHOLE}</p></div>'
            return figure_file(match[1])[1]

        # Sources and other notes for whoever edits the page stay in the file.
        body = re.sub(r"<!--.*?-->\n?", "", text[title.end() :], flags=re.S)
        try:
            if written := re.search(r"gradus-(?:ocr|viz|internal)", body):
                raise BuildError(
                    f"仓库名 {written[0]} 要写成 {{{{名字}}}}，名字见 contexts.yml 的 places。"
                )
            body = re.sub(r"\{\{([a-z_]+)\}\}((?:/[\w./-]*)?)", self._path, body)
            self._raw[f"pages/{name}.html"] = body
            body = re.sub(r"\{\{figure:([a-z-]+)\}\}", figure, body)
        except BuildError as error:
            raise BuildError(f"pages/{name}.html：{error}") from error
        used: dict[str, int] = {}

        def heading(match: re.Match[str]) -> str:
            plain = re.sub("<.*?>", "", match[3])
            anchor = slug(plain)
            used[anchor] = used.get(anchor, 0) + 1
            if used[anchor] > 1:
                anchor += f"-{used[anchor] - 1}"
            return f'<{match[1]} id="{anchor}"{match[2]}>{match[3]}</{match[1]}>'

        body = re.sub(r"<(h[23])((?: class=\"[^\"]*\")?)>(.*?)</\1>", heading, body)
        return Page(path, title[1], body, "" if name == "home" else "start")


def figure_file(name: str) -> tuple[str, str]:
    """Return the Mermaid digest a drawing was made from, and the drawing itself."""
    text = (HERE / "figures" / f"{name}.svg").read_text(encoding="utf-8")
    digest = re.match(r"<!-- mermaid: ([0-9a-f]+) -->\n", text)
    svg = re.sub(r"<!--.*?-->\n?", "", text, flags=re.S).strip()
    return (digest[1] if digest else ""), svg


# ---------------------------------------------------------------- markdown


# (level, anchor, title) of the level-two and level-three headings of a page.
Headings = list[tuple[int, str, str]]


class Markdown:
    """Renders a source file, turning repository links into site links."""

    def __init__(self, root: Path, repo_name: str, routes: dict[str, str]) -> None:
        self._root = root
        self._repo = repo_name
        self._routes = routes
        self._parser = MarkdownIt("commonmark", {"html": False}).enable("table")
        # Module names in the architecture page, mapped to their section of the modules page.
        self.modules: dict[str, str] = {}

    def render(self, text: str, source: str, page: str) -> tuple[str, Headings]:
        """Return the HTML and the headings."""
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
                if token.tag in ("h2", "h3"):
                    headings.append((int(token.tag[1]), slug(title), title))
            if token.type == "inline":
                self._resolve(token.children, source, page)
        tokens = self._entries(tokens, page)
        tokens = self._pairs(tokens)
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

    def _inline(self, token: Token) -> str:
        return self._parser.renderer.renderInline(token.children, self._parser.options, {})

    def _entries(self, tokens: list[Token], page: str) -> list[Token]:
        """Turn tables of four or more columns into one entry per row.

        The first column names the thing; the column that says what it does comes
        first, the rest as labelled lines. Rows of a module table link to the
        module's section on the modules page.
        """
        out, i = [], 0
        while i < len(tokens):
            if tokens[i].type != "table_open":
                out.append(tokens[i])
                i += 1
                continue
            end = next(j for j in range(i, len(tokens)) if tokens[j].type == "table_close")
            cells: list[list[Token]] = [[]]
            for token in tokens[i:end]:
                if token.type == "tr_close":
                    cells.append([])
                elif token.type == "inline":
                    cells[-1].append(token)
            rows = [row for row in cells if row]
            header = [t.content for t in rows[0]]
            if len(header) < 4:
                out += tokens[i : end + 1]
                i = end + 1
                continue
            lead = next((n for n, h in enumerate(header) if h in ("负责什么", "做什么")), None)
            modules = header[0] == "模块"
            items = []
            for row in rows[1:]:
                name = re.sub(r"[`*]", "", row[0].content)
                said = f"<p>{self._inline(row[lead])}</p>" if lead else ""
                facts = "".join(
                    f"<dt>{E(header[n])}</dt><dd>{self._inline(cell)}</dd>"
                    for n, cell in enumerate(row)
                    if n not in (0, lead) and cell.content.strip()
                )
                title, anchor = E(name), ""
                if modules:
                    key = self.modules.get(name)
                    if not key:
                        raise BuildError(
                            f"{ARCHITECTURE}：第 3 节的模块“{name}”在 contexts.yml 里找不到；"
                            "在归它的那一块写上“架构里叫”。"
                        )
                    anchor = f' id="模块-{E(slug(name))}"'
                    title = f'<a href="{relative(f"modules.html#{key}", page)}">{title}</a>'
                items.append(
                    f"<section{anchor}><h4>{title}</h4>\n<div>{said}<dl>{facts}</dl></div></section>\n"
                )
            block = Token("html_block", "", 0)
            kind = " modules" if modules else ""
            block.content = f'<div class="entries{kind}">\n{"".join(items)}</div>\n'
            out.append(block)
            i = end + 1
        return out

    def _pairs(self, tokens: list[Token]) -> list[Token]:
        """Turn a list whose every item starts with a short bold label into labelled facts."""
        out, i = [], 0
        while i < len(tokens):
            token = tokens[i]
            if token.type != "bullet_list_open":
                out.append(token)
                i += 1
                continue
            end = next(
                j
                for j in range(i + 1, len(tokens))
                if tokens[j].type == "bullet_list_close" and tokens[j].level == token.level
            )
            items = []
            for n in range(i + 1, end):
                if tokens[n].type != "list_item_open" or tokens[n].level != token.level + 1:
                    continue
                text = tokens[n + 2]
                kids = text.children if text.type == "inline" else []
                while kids and kids[0].type == "text" and not kids[0].content:
                    kids = kids[1:]
                bold = len(kids) > 3 and kids[0].type == "strong_open"
                label = kids[1].content if bold and kids[2].type == "strong_close" else ""
                if not re.fullmatch(r"[^：]{1,4}：", label):
                    items = []
                    break
                items.append((label.rstrip("："), text, kids[3:]))
            if not items:
                out.append(token)
                i += 1
                continue
            rows = []
            for label, text, rest in items:
                text.children = rest
                if text.children and text.children[0].type == "text":
                    text.children[0].content = text.children[0].content.lstrip()
                rows.append(f"<div><dt>{E(label)}</dt><dd>{self._inline(text)}</dd></div>")
            block = Token("html_block", "", 0)
            block.content = f'<dl class="labelled">{"".join(rows)}</dl>\n'
            out.append(block)
            i = end + 1
        return out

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


def drawings(body: str, text: str) -> str:
    """Put the drawings from figures/ where the Mermaid diagrams are.

    Raises:
        BuildError: a diagram changed and its drawing did not.
    """
    diagrams_text = re.findall(r"```mermaid\n(.*?)```", text, re.S)
    if len(diagrams_text) != len(FIGURES):
        raise BuildError(
            f"{ARCHITECTURE} 有 {len(diagrams_text)} 张 Mermaid 图，网站有 {len(FIGURES)} 张："
            "在 docs/site/figures/ 里画好对应的图，再改 build.py 的 FIGURES。"
        )
    found = iter(zip(FIGURES, diagrams_text, strict=True))

    def swap(match: re.Match[str]) -> str:
        name, source = next(found)
        digest, svg = figure_file(name)
        now = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
        if digest != now:
            raise BuildError(
                f"{ARCHITECTURE} 的第 {FIGURES.index(name) + 1} 张 Mermaid 图改了，"
                f"网站上的 docs/site/figures/{name}.svg 还是旧的：照新的 Mermaid 改这张图，"
                f"再把它第一行换成 <!-- mermaid: {now} -->。"
            )
        caption = f"<figcaption>{match[1]}</figcaption>\n" if match[1] else ""
        if source.startswith("sequenceDiagram"):
            svg = f'<div class="stage">{svg}\n<div>{steps(source)}</div></div>'
        return f'<figure class="{name}">\n{caption}{svg}\n</figure>\n'

    return re.sub(
        r'(?:<p>(图[一二三四五六七八九十]+：[^<]*)</p>\n)?<pre><code class="language-mermaid">'
        r".*?</code></pre>\n",
        swap,
        body,
        flags=re.S,
    )


def steps(source: str) -> str:
    """The arrows of a Mermaid sequence in words, numbered as they are in the drawing."""
    names = dict(re.findall(r"participant (\w+) as (.+)", source))
    frames = {"loop": "重复", "alt": "分支", "else": "否则"}
    items, number = [], 0
    for line in source.splitlines():
        if arrow := re.match(r"\s+(\w+)--?>>(\w+): (.+)", line):
            number += 1
            ends = " → ".join(dict.fromkeys(names[key] for key in arrow.group(1, 2)))
            items.append(f'<li value="{number}"><b>{E(ends)}</b><p>{E(arrow[3])}</p></li>')
        elif frame := re.match(r"\s+(loop|alt|else) (.+)", line):
            said = f"{frames[frame[1]]}：{frame[2]}"
            items.append(f'</ol>\n<p class="note">{E(said)}</p>\n<ol>')
    return f"<ol>{''.join(items)}</ol>"


def architecture_page(sources: Sources, markdown: Markdown, domain: dict) -> Page:
    """The architecture document, with the overview at the start of its module section."""
    text = sources.read(ARCHITECTURE)
    title = re.match(r"# (.+)\n", text)
    if not title:
        raise BuildError(f"{ARCHITECTURE}：第一行要是“# 标题”。")
    body, headings = markdown.render(text[title.end() :], ARCHITECTURE, ARCHITECTURE_PAGE)
    body = drawings(body, text)
    # An upright drawing leaves room beside it for the notes that follow it.
    body = re.sub(
        r'(<figure class="outside">.*?</figure>\n)(<ul>.*?</ul>\n)',
        r'<div class="pair top">\n<div>\2</div>\n\1</div>\n',
        body,
        flags=re.S,
    )
    # The turn is drawn by program here; the modules page follows the same question by module.
    asking = next(flow for flow in domain["flows"] if flow["id"] == "ask")
    body = re.sub(
        r'(<figure class="turn">.*?</figure>\n)',
        rf'\1<p class="note"><a href="modules.html#flow-{asking["id"]}">看一件事：'
        rf"{E(asking['title'])}</a></p>\n",
        body,
        flags=re.S,
    )
    # The bold first sentence of a section is what to remember from it.
    body = re.sub(r"(</h2>\n)<p><strong>", r'\1<p class="lead"><strong>', body)
    first = body.find('<div class="entries modules">')
    if first < 0:
        raise BuildError(f"{ARCHITECTURE}：找不到模块表（第一列叫“模块”的表）。")
    start = body.rfind("<h2", 0, first)
    after = body.find("</p>\n", start) + len("</p>\n")
    body = body[:after] + overview(domain) + body[after:]
    body = f"<h1>{E(title[1])}</h1>\n{body}"
    return Page(
        ARCHITECTURE_PAGE,
        title[1],
        with_side(body, contents(headings), "long"),
        "start",
    )


TANGLED_TAG = f'<span class="tangled">{diagrams.TANGLED}</span>'


def dealings(context: dict, domain: dict) -> str:
    """List every neighbour: what is exchanged, through which interfaces, and what is tangled."""
    by_id = domain["by_id"]
    texts: dict[str, list[str]] = {}
    for other, relation in context["links"]:
        planned = relation.get("undone") or other["planned"] or context["planned"]
        said = without_provenance(relation["what"]).removeprefix("计划中：")
        tag = '<span class="undone">还没接上</span>' if planned else ""
        files = "".join(f"<code>{E(name)}</code>" for name in relation.get("contracts") or [])
        files = f'<span class="files">{files}</span>' if files else ""
        texts.setdefault(other["id"], []).append(f"<p>{tag}{E(said)}。{files}</p>")
    for gap in domain["deviations"]:
        if context["id"] in gap["between"]:
            other = next(key for key in gap["between"] if key != context["id"])
            texts[other].append(f"<p>{TANGLED_TAG}{E(gap['what'])}。</p>")
    return "".join(
        f'<li><a href="#{key}">{E(by_id[key]["short"])}</a>{"".join(parts)}</li>'
        for key, parts in texts.items()
    )


def legend() -> str:
    """Explain the marks on the drawings, with the same marks."""
    return (
        f'<details class="legend"><summary>图上的记号</summary>\n{line_key()}\n'
        f'<p class="key">{TANGLED_TAG}两块的代码还缠在一起，要拆开</p></details>\n'
    )


def module_panel(
    context: dict, domain: dict, handed: list, rules: dict[str, Rule], names: list[str]
) -> str:
    """One module: the drawing with its neighbours, then the facts about it."""
    by_id = domain["by_id"]
    rows = [f"<dt>管什么</dt><dd>{E(without_provenance(context['职责']))}。</dd>"]
    if context["status"]:
        rows.append(f"<dt>现在</dt><dd>{E(context['status'])}。</dd>")
    links = "".join(
        f'<a href="{rules[name].url}">{E(rules[name].title)}</a>' for name in context["rules"]
    )
    rows.append(f'<dt>规则</dt><dd class="chips">{links}</dd>')
    words = "".join(
        f'<a href="glossary.html#{quote(term_id(context["id"], t["term"]))}">{E(t["term"])}</a>'
        for t in context["terms"]
    )
    none = "不单独建词表" if context["通用语言"] == "不建" else "还没有"
    rows.append(f'<dt>词表</dt><dd class="chips">{words or none}</dd>')
    if context["code"]:
        code = "".join(f"<code>{E(path)}</code>" for path in context["code"])
        rows.append(f"<dt>代码</dt><dd>{code}</dd>")
    if names:
        shown = "、".join(
            f'<a href="{ARCHITECTURE_PAGE}#{quote("模块-" + slug(n))}">{E(n)}</a>' for n in names
        )
        rows.append(f"<dt>架构文档里</dt><dd>{shown}</dd>")
    drawing = (context, diagrams.columns(context["id"], handed, by_id), by_id)
    tags = diagrams.tangled(domain)
    planned = '<span class="tag">还没做</span>' if context["planned"] else ""
    return (
        f'<section class="block" id="{context["id"]}">\n'
        f'<h2 tabindex="-1">{E(context["名称"])}{planned}</h2>\n'
        f"{drawn(diagrams.across, *drawing, tags)}\n{drawn(diagrams.down, *drawing, tags)}\n"
        f'<div class="facts"><dl>{"".join(rows)}</dl>\n<dl><dt>和谁来往</dt>'
        f'<dd><ul class="links">{dealings(context, domain)}</ul></dd></dl></div>\n</section>\n'
    )


def flow_panel(flow: dict, domain: dict, handed: list) -> str:
    """One flow: the drawing, the buttons that step through it, and every step in words."""
    names = {key: context["short"] for key, context in domain["by_id"].items()}
    items = []
    for step in flow["steps"]:
        ends = " → ".join(dict.fromkeys((names[step["from"]], names[step["to"]])))
        tag = ""
        if step.get("undone"):
            tag = f'<span class="undone">还没做到：{E(step["undone"])}。</span>'
        elif diagrams.waiting(step, handed):
            tag = '<span class="undone">还没接上</span>'
        items.append(f"<li><b>{E(ends)}</b><p>{E(step['what'])}。{tag}</p></li>")
    return (
        f'<section class="play" id="flow-{flow["id"]}">\n'
        f'<h2 tabindex="-1">{E(flow["title"])}</h2>\n<p>{E(flow["says"])}</p>\n'
        f'<div class="stage"><div class="stay">'
        f"{diagrams.sequence(flow, domain['by_id'], handed)}\n"
        '<div class="keys" hidden><button type="button" data-go="-1">上一步</button>'
        '<span class="count"></span><button type="button" data-go="1">下一步</button></div>'
        '<p class="unseen" role="status"></p></div>\n'
        f"<ol>{''.join(items)}</ol></div>\n</section>\n"
    )


def modules_page(domain: dict, rules: dict[str, Rule], names: dict[str, list[str]]) -> Page:
    """The modules in three views; without JavaScript they follow one another on the page."""
    entries = []
    for context in domain["contexts"]:
        said = " ".join(
            f"{other['short']} {without_provenance(relation['what'])}"
            for other, relation in context["links"]
        )
        entries.append((context["id"], context["名称"], f"{context['职责']} {said}"))
    for flow in domain["flows"]:
        said = " ".join(step["what"] for step in flow["steps"])
        entries.append((f"flow-{flow['id']}", flow["title"], f"{flow['says']} {said}"))
    handed = diagrams.handovers(domain)
    panels = "".join(
        module_panel(c, domain, handed, rules, names.get(c["id"], [])) for c in domain["contexts"]
    )
    choices = "".join(f'<a href="#{c["id"]}">{E(c["short"])}</a>' for c in domain["contexts"])
    flows = "".join(flow_panel(flow, domain, handed) for flow in domain["flows"])
    events = "".join(f'<a href="#flow-{f["id"]}">{E(f["title"])}</a>' for f in domain["flows"])
    body = (
        f'<div class="atlas" data-show="{domain["contexts"][0]["id"]}">\n'
        '<nav class="views" aria-label="看法"><a href="#one">看一块</a>'
        '<a href="#flows">看一件事</a><a href="#all">看全部</a></nav>\n'
        f'{legend()}<section class="view" id="one">\n'
        "<p>左边是它要用的，中间是这一块，右边是它交出的。点旁边的块，它就移到中间。</p>\n"
        f'<nav class="chips" aria-label="选一块">{choices}</nav>\n{panels}</section>\n'
        '<section class="view" id="flows">\n'
        f'<nav class="chips" aria-label="选一件事">{events}</nav>\n{flows}</section>\n'
        '<section class="view" id="all">\n<div><h2 tabindex="-1">全部的块</h2>\n'
        '<p class="note hint">点一块，亮起的都和它有来往。</p></div>\n'
        '<div class="brief" aria-live="polite"></div>\n'
        f"{drawn(diagrams.whole, domain)}\n"
        f'<nav class="narrow every" aria-label="全部的块">{choices}</nav>\n</section>\n</div>\n'
    )
    return Page("modules.html", "模块", body, "modules", entries)


def glossary_page(domain: dict) -> Page:
    """Every word, grouped by the module that owns it."""
    parts, entries, side = [], [], []
    for context in domain["contexts"]:
        if not context["terms"]:
            continue
        name = context["short"]
        side.append(f'<li><a href="#{context["id"]}">{E(name)} {len(context["terms"])}</a></li>')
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
        borrowed = "、".join(context["borrowed"])
        owner = domain["by_id"].get(
            (context["glossary"].get("owner_elsewhere") or {}).get("context")
        )
        also = f"也用到{E(owner['short'])}的词：{E(borrowed)}。" if owner and borrowed else ""
        parts.append(
            f'<h2 id="{context["id"]}">{E(name)}</h2>\n'
            f'<p class="note"><a href="modules.html#{context["id"]}">看这一块</a>。{also}'
            f"来源：<code>{E(context['source'])}</code></p>\n"
            f'<table class="glossary"><tbody>\n{"".join(rows)}</tbody></table>\n'
        )
    empty = "、".join(
        c["short"] for c in domain["contexts"] if not c["terms"] and c["通用语言"] != "不建"
    )
    body = (
        "<h1>术语表</h1>\n<p>讨论、文档、界面和代码里，一个词只指一件事。"
        "每一块的词写在各自的词表里，这里按块汇在一起。</p>\n"
        f'<p class="note">还没有词表的：{E(empty)}。</p>\n{"".join(parts)}'
    )
    return Page(
        "glossary.html",
        "术语表",
        with_side(body, f"<ul>{''.join(side)}</ul>"),
        "glossary",
        entries,
    )


def contents(headings: Headings) -> str:
    """The headings of a page as nested links, the third level inside the second."""
    items: list[tuple[str, list[str]]] = []
    for level, anchor, title in headings:
        link = f'<a href="#{quote(anchor)}">{E(title)}</a>'
        if level == 3 and items:
            items[-1][1].append(f"<li>{link}</li>")
        else:
            items.append((link, []))
    listing = "".join(
        f"<li>{link}{f'<ul>{chr(10).join(inner)}</ul>' if inner else ''}</li>"
        for link, inner in items
    )
    return f"<ul>{listing}</ul>"


def with_side(body: str, listing: str, kind: str = "") -> str:
    """Put a list of links beside the text; on a phone it folds above it."""
    return (
        f'<div class="with-side{f" {kind}" if kind else ""}">\n'
        f'<nav class="side" aria-label="目录">{listing}</nav>\n'
        f'<details class="side-fold"><summary>目录</summary>{listing}</details>\n'
        f'<div class="text">\n{body}</div>\n</div>\n'
    )


def rule_pages(rules: list[Rule], index: str, domain: dict, markdown: Markdown) -> list[Page]:
    """The rule index and one page per rule file."""

    def beside(current: str, inner: str = "") -> str:
        """All the rules, with the headings of the one being read under its title."""
        items = []
        for url, label in [("rules/index.html", "全部规则"), *((r.url, r.title) for r in rules)]:
            mark, nested = (' aria-current="page"', inner) if url == current else ("", "")
            items.append(
                f'<li><a href="{relative(url, current)}"{mark}>{E(label)}</a>{nested}</li>'
            )
        return f"<ul>{''.join(items)}</ul>"

    # The table on the index becomes a list with the real titles.
    index = re.sub(r"^\| 文件 \| 管什么 \|\n\|[-|]+\|\n(?:\|.*\n)+", "", index, flags=re.M)
    home = "rules/index.html"
    listing = "".join(
        f'<li><a href="{relative(r.url, home)}">{E(r.title)}</a><span>{E(r.summary)}</span></li>'
        for r in rules
    )
    body, _ = markdown.render(index, f"{RULES}/README.md", home)
    first, cut, rest = body.partition("</p>\n")
    body = f'<h1>规则</h1>\n{first}{cut}<ul class="list">{listing}</ul>\n{rest}'
    pages = [Page(home, "规则", with_side(body, beside(home)), "rules")]
    for rule in rules:
        body, headings = markdown.render(rule.text, f"{RULES}/{rule.name}", rule.url)
        covered = [c for c in domain["contexts"] if rule.name in c["rules"]]
        modules = "".join(
            f'<a href="{relative("modules.html#" + c["id"], rule.url)}">{E(c["short"])}</a>'
            for c in covered
        )
        guides = dict.fromkeys(path for c in covered for path in c["code"])
        code = "".join(f"<code>{E(guide)}</code>" for guide in guides)
        covers = ""
        if covered:
            covers = f'<div><span>模块</span><div class="chips">{modules}</div></div>'
            covers += f"<div><span>代码</span><div>{code}</div></div>" if code else ""
            covers = f'<nav class="covers" aria-label="相关">{covers}</nav>\n'
        inner = contents([heading for heading in headings if heading[0] == 2])
        text = f"<h1>{E(rule.title)}</h1>\n{covers}{body}"
        pages.append(Page(rule.url, rule.title, with_side(text, beside(rule.url, inner)), "rules"))
    return pages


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


SEARCH_BODY = """<form class="search big" action="search.html" role="search">
<input name="q" type="search" aria-label="搜索" autocomplete="off" autofocus>
</form>
<p id="count" class="note" role="status"></p>
<ol id="results" class="results"></ol>
<noscript><p>搜索要打开 JavaScript。也可以从<a href="architecture.html">架构</a>、
<a href="rules/index.html">规则</a>和<a href="glossary.html">术语表</a>里找。</p></noscript>
"""


def shell(page: Page) -> str:
    """Wrap a page in the common header."""
    nav = "".join(
        f'<a href="{relative(url, page.path)}"'
        f"{' aria-current=true' if page.section == key else ''}>{label}</a>"
        for key, url, label in NAV
    )
    searching = page.path == "search.html"
    search = (
        ""
        if searching
        else f'<form class="search" action="{relative("search.html", page.path)}" role="search">'
        '<input name="q" type="search" placeholder="搜索" aria-label="搜索"></form>'
    )
    steps_nav = ""
    if page.section == "start":
        tabs = "".join(
            f'<a href="{url}"{" aria-current=page" if url == page.path else ""}>{label}</a>'
            for url, label in START
        )
        steps_nav = f'<nav class="steps-nav" aria-label="上手">{tabs}</nav>\n'
    title = page.title if page.path == "index.html" else f"{page.title} · Gradus 开发文档"
    heading = "" if "<h1>" in page.body else f"<h1>{E(page.title)}</h1>\n"
    index = '<script src="search-index.js" defer></script>\n' if searching else ""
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
{steps_nav}{heading}{page.body}</main>
</body>
</html>
"""


# ---------------------------------------------------------------- checks and search


class Reader(HTMLParser):
    """Collects links, anchors and text per heading from a finished page."""

    SKIPPED = ("svg", "nav", "details", "noscript")

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.ids: list[str] = []
        # [anchor, title, text]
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
        if tag in self.SKIPPED:
            self._skip += 1
        if self._main and not self._skip and tag in ("h1", "h2", "h3"):
            self.sections.append([values.get("id") or "", "", ""])
            self._heading = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIPPED:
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
    """Return the script that hands the search page one entry per section, word or module."""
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


def module_names(domain: dict) -> dict[str, str]:
    """Map every name the architecture page may give a module to the module's id."""
    names = {}
    for context in domain["contexts"]:
        for name in (context["short"], context["名称"], *(context.get("架构里叫") or [])):
            names[name] = context["id"]
    return names


def build(root: Path, workspace: Path, out: Path, allow_missing: bool = False) -> str:
    """Generate the whole site and return a one-line summary.

    With allow_missing, code repositories that are not in the workspace are
    skipped and nothing is written, because the pages would have holes.
    """
    sources = Sources(root)
    domain, places = load_map(sources, workspace, allow_missing)
    rules, index = load_rules(sources)
    by_name = {rule.name: rule for rule in rules}
    for context in domain["contexts"]:
        for name in context["rules"]:
            if name not in by_name:
                raise BuildError(f"contexts.yml：{context['名称']}依据的 {name} 不存在。")

    routes = {f"{RULES}/{rule.name}": rule.url for rule in rules}
    routes[f"{RULES}/README.md"] = "rules/index.html"
    routes[f"{RULES}/README.md#{slug(GLOSSARY_SECTION)}"] = "glossary.html"
    routes[ARCHITECTURE] = ARCHITECTURE_PAGE
    for context in reversed(domain["contexts"]):
        glossary = context.get("glossary") or {}
        if glossary.get("place") == "docs":
            routes[glossary["path"]] = f"glossary.html#{context['id']}"
    markdown = Markdown(root, domain["places"]["docs"]["shown"], routes)
    markdown.modules = module_names(domain)

    written = HandWritten(places, domain)
    pages = [architecture_page(sources, markdown, domain)]
    # The names each module has in the architecture page, for the link back from the modules page.
    shown: dict[str, list[str]] = {}
    for name in re.findall(r'<section id="模块-[^"]*"><h4><a [^>]*>([^<]+)</a>', pages[0].body):
        shown.setdefault(markdown.modules[html.unescape(name)], []).append(html.unescape(name))
    pages.append(modules_page(domain, by_name, shown))
    pages += [written.page(name, path) for name, path in HAND_WRITTEN.items()]
    pages += rule_pages(rules, index, domain, markdown)
    pages.append(glossary_page(domain))

    finished = {page.path: shell(page) for page in pages}
    script = search_index(pages, finished)
    finished["search.html"] = shell(Page("search.html", "搜索", SEARCH_BODY))
    assets = {"site.css", "site.js", "search-index.js"}
    errors = check(finished, assets)
    errors += written.problems()
    if errors:
        raise BuildError("\n".join(errors))

    words = sum(len(c["terms"]) for c in domain["contexts"])
    counts = f"{len(rules)} 份规则，{words} 个词"
    if allow_missing:
        absent = places.missing_repos()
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
