"""SVG drawings for the domain map: one block and its neighbours, a flow, the overview.

Every drawing is computed from contexts.yml. What is planned is dashed, and what
is still tangled carries a written tag, so nothing depends on colour alone.
"""

from __future__ import annotations

from dataclasses import dataclass
import html

E = html.escape

TIER_MARKS = {"核心": "core-mark", "支撑": "half-mark", "通用": "ring-mark"}
TIER_ORDER = ("核心", "支撑", "通用")
TANGLED = "还没分清"

Point = tuple[float, float]


@dataclass
class Handover:
    """What one block hands to another; `undone` when it is not connected yet."""

    giver: str
    taker: str
    gives: str
    undone: bool


def handovers(domain: dict) -> list[Handover]:
    """Return who hands what to whom, one entry per relation."""
    planned = {c["id"] for c in domain["contexts"] if c["planned"]}
    found = []
    for relation in domain["relations"]:
        ends = (relation["from"], relation["to"])
        giver = relation.get("giver", ends[0])
        taker = ends[1] if giver == ends[0] else ends[0]
        gives = "；".join(relation[key] for key in ("gives", "tells") if relation.get(key))
        undone = bool(relation.get("undone") or planned & set(ends))
        found.append(Handover(giver, taker, gives, undone))
    return found


def tangled(domain: dict) -> set[frozenset[str]]:
    """Return the pairs of blocks whose code still has to be separated."""
    return {frozenset(gap["between"]) for gap in domain["deviations"]}


# ---------------------------------------------------------------- parts


def text_width(text: str, size: float) -> float:
    """Estimate the width of a label: Chinese is one em, Latin a bit over half."""
    return sum(size if ord(c) > 255 else size * 0.6 for c in text)


def mark(tier: str, x: float, y: float) -> str:
    """The small circle that says which kind of subdomain a block belongs to."""
    half = f'<path d="M{x:g} {y - 4:g}a4 4 0 0 1 0 8z"/>' if tier == "支撑" else ""
    return f'<g class="mark {TIER_MARKS[tier]}"><circle cx="{x:g}" cy="{y:g}" r="4"/>{half}</g>'


def box(context: dict, x: float, y: float, w: float, h: float, size: float) -> str:
    """A block around its centre, with its name and kind."""
    left, top = x - w / 2, y - h / 2
    planned = " planned" if context["planned"] else ""
    return (
        f'<a href="#{context["id"]}" class="box{planned}">'
        f'<rect x="{left:g}" y="{top:g}" width="{w:g}" height="{h:g}" rx="8"/>'
        f"{mark(context['子域'], left + 11, top + 11)}"
        f'<text x="{x:g}" y="{y + size * 0.36:.1f}" style="font-size:{size:g}px">'
        f"{E(context['short'])}</text></a>"
    )


def arrow(x1: float, x2: float, y: float, dashed: bool = False) -> str:
    """Draw a level arrow from x1 to x2."""
    ahead = 1 if x2 > x1 else -1
    look = " todo" if dashed else ""
    return (
        f'<path class="w{look}" d="M{x1:g} {y:g}H{x2 - 6 * ahead:g}"/>'
        f'<path class="h" d="M{x2:g} {y:g}l{-8 * ahead} -4.5v9z"/>'
    )


def line_sample(look: str) -> str:
    """A short line for the legend and for the pages that explain it."""
    drawn = arrow(2, 70, 9, look == "undone")
    return f'<svg class="sample-line" viewBox="0 0 72 18" aria-hidden="true">{drawn}</svg>'


def tier_sample(tier: str) -> str:
    return (
        f'<svg class="sample-mark" viewBox="0 0 12 12" aria-hidden="true">{mark(tier, 6, 6)}</svg>'
    )


# ---------------------------------------------------------------- one block


@dataclass
class Column:
    """One side of a block: the neighbours in use, then the planned ones."""

    title: str
    ready: list[tuple[str, str]]
    planned: list[tuple[str, str]]


def columns(chosen: str, handed: list[Handover], by_id: dict[str, dict]) -> tuple[Column, Column]:
    """Return what the block uses and what it hands out, the most important blocks first."""

    def side(title: str, own: str, other: str) -> Column:
        mine = [h for h in handed if getattr(h, own) == chosen]
        mine.sort(key=lambda h: TIER_ORDER.index(by_id[getattr(h, other)]["子域"]))
        lists = (
            [(getattr(h, other), h.gives) for h in mine if h.undone is u] for u in (False, True)
        )
        return Column(title, *lists)

    return side("它要用的", "taker", "giver"), side("它交出的", "giver", "taker")


def describe(context: dict, sides: tuple[Column, Column], by_id: dict[str, dict]) -> str:
    """The same facts in words, for readers who cannot see the drawing."""
    parts = []
    for column in sides:
        items = [f"{by_id[key]['short']}：{gives}" for key, gives in column.ready]
        items += [f"{by_id[key]['short']}：{gives}（计划中）" for key, gives in column.planned]
        parts.append(f"{column.title}，{'；'.join(items) or '没有'}")
    return f"{context['short']}。" + "。".join(parts)


CARD_H, PITCH, TITLE_H = 48, 58, 26


def card(context: dict, gives: str, corner: Point, width: float, tag: bool, planned: bool) -> str:
    """A neighbour: its name, and under it the thing that changes hands."""
    left, top = corner
    note = ""
    if tag:
        right = left + width - 8
        note = (
            f'<rect class="tag-line" x="{right - 52:g}" y="{top + 7:g}" width="52" height="17" '
            f'rx="4"/><text class="tag-text" x="{right - 26:g}" y="{top + 19.5:g}">{TANGLED}</text>'
        )
    return (
        f'<a href="#{context["id"]}" class="box{" planned" if planned else ""}">'
        f'<rect x="{left:g}" y="{top:g}" width="{width:g}" height="{CARD_H}" rx="8"/>'
        f"{mark(context['子域'], left + 15, top + 16)}"
        f'<text class="l" x="{left + 26:g}" y="{top + 21:g}" style="font-size:15px">'
        f"{E(context['short'])}</text>"
        f'<text class="l sub" x="{left + 26:g}" y="{top + 39:g}">{E(gives)}</text>{note}</a>'
    )


def rows_of(column: Column, top: float) -> tuple[list[tuple[float, tuple[str, str], bool]], float]:
    """Return (top, neighbour, planned) for each card, and where the column ends."""
    rows = [(top + PITCH * i, item, False) for i, item in enumerate(column.ready)]
    y = top + PITCH * len(rows)
    if column.planned:
        y += TITLE_H
        rows += [(y + PITCH * i, item, True) for i, item in enumerate(column.planned)]
        y += PITCH * len(column.planned)
    return rows, y - (PITCH - CARD_H)


def core(context: dict, x: float, y: float, w: float, h: float) -> str:
    planned = " planned" if context["planned"] else ""
    return (
        f'<g class="core{planned}"><rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="8"/>'
        f"{mark(context['子域'], x + 14, y + 14)}"
        f'<text x="{x + w / 2:g}" y="{y + h / 2 + 7:g}" style="font-size:19px">'
        f"{E(context['short'])}</text></g>"
    )


def across(
    context: dict, sides: tuple[Column, Column], by_id: dict[str, dict], tags: set[frozenset[str]]
) -> str:
    """Draw what comes in on the left and what goes out on the right, for a wide screen."""
    side, gap, middle = 248, 64, 176
    lefts = (0, side + gap + middle + gap)
    inner = (side + gap, side + gap + middle)
    body, end = [], TITLE_H + CARD_H + 0.0
    for left, edge, column in zip(lefts, inner, sides, strict=True):
        body.append(f'<text class="l head" x="{left}" y="14">{column.title}</text>')
        rows, bottom = rows_of(column, TITLE_H)
        end = max(end, bottom)
        if not rows:
            body.append(f'<text class="l sub" x="{left}" y="{TITLE_H + 29}">没有</text>')
        if column.planned:
            at = rows[len(column.ready)][0] - 9
            body.append(f'<text class="l head" x="{left}" y="{at:g}">计划中</text>')
        for top, (key, gives), planned in rows:
            y = top + CARD_H / 2
            ends = (side + 5, edge - 5) if left == 0 else (edge + 5, left - 5)
            body.append(arrow(*ends, y, planned))
            tag = frozenset((key, context["id"])) in tags
            body.append(card(by_id[key], gives, (left, top), side, tag, planned))
    body.append(core(context, inner[0], TITLE_H, middle, end - TITLE_H))
    return (
        f'<svg class="around wide" viewBox="-2 -2 {lefts[1] + side + 4} {end + 4:g}" '
        f'role="group" aria-label="{E(describe(context, sides, by_id))}">{"".join(body)}</svg>'
    )


def down(
    context: dict, sides: tuple[Column, Column], by_id: dict[str, dict], tags: set[frozenset[str]]
) -> str:
    """Draw the same from top to bottom, for a narrow screen."""
    width, rail, left, core_h = 344, 9, 34, 52
    body, y = [], 0.0
    for column in sides:
        incoming = column is sides[0]
        if not incoming:
            body.append(core(context, 0, y, width, core_h))
            y += core_h + 18
        body.append(f'<text class="l head" x="{left}" y="{y + 14:g}">{column.title}</text>')
        rows, end = rows_of(column, y + TITLE_H)
        if not rows:
            body.append(f'<text class="l sub" x="{left}" y="{y + 38:g}">没有</text>')
            y += 58
            continue
        if column.planned:
            at = rows[len(column.ready)][0] - 9
            body.append(f'<text class="l head" x="{left}" y="{at:g}">计划中</text>')
        levels = [top + CARD_H / 2 for top, _, _ in rows]
        # The rail is solid as far as something in use needs it.
        solid = [level for level, row in zip(levels, rows, strict=True) if not row[2]]
        if incoming:
            block = end + 18
            start = solid[0] if solid else levels[0]
            look = "" if solid else " todo"
            body.append(f'<path class="w{look}" d="M{rail} {start:g}V{block - 8:g}"/>')
            body.append(f'<path class="h" d="M{rail} {block - 2:g}l-4.5 -8h9z"/>')
        else:
            turn = solid[-1] if solid else y - 16
            if solid:
                body.append(f'<path class="w" d="M{rail} {y - 16:g}V{turn:g}"/>')
            if column.planned:
                body.append(f'<path class="w todo" d="M{rail} {turn:g}V{levels[-1]:g}"/>')
        for level, (top, (key, gives), planned) in zip(levels, rows, strict=True):
            if incoming:
                look = " todo" if planned else ""
                body.append(f'<path class="w{look}" d="M{left - 3} {level:g}H{rail}"/>')
            else:
                body.append(arrow(rail, left - 3, level, planned))
            tag = frozenset((key, context["id"])) in tags
            body.append(card(by_id[key], gives, (left, top), width - left, tag, planned))
        y = end + 18
    return (
        f'<svg class="around narrow" viewBox="-2 -2 {width + 4} {y - 14:g}" '
        f'role="group" aria-label="{E(describe(context, sides, by_id))}">{"".join(body)}</svg>'
    )


# ---------------------------------------------------------------- every block


def overview(domain: dict, handed: list[Handover]) -> str:
    """Draw every block where contexts.yml puts it, with faint lines between them."""
    w, h = 118, 40
    place = {c["id"]: tuple(c["at"]) for c in domain["contexts"]}
    xs, ys = zip(*place.values(), strict=True)
    left, top = min(xs) - w / 2 - 4, min(ys) - h / 2 - 4
    pairs = dict.fromkeys(tuple(sorted((h.giver, h.taker))) for h in handed)
    drawn = "".join(
        f'<path class="w" data-ends="{a} {b}" d="M{place[a][0]:.0f} {place[a][1]:.0f}'
        f'L{place[b][0]:.0f} {place[b][1]:.0f}"/>'
        for a, b in pairs
    )
    boxes = "".join(
        box(c, *place[c["id"]], w, h, 13 if text_width(c["short"], 13) < 84 else 11.5)
        for c in domain["contexts"]
    )
    return (
        f'<svg class="overview wide" viewBox="{left:.0f} {top:.0f} '
        f'{max(xs) + w / 2 + 4 - left:.0f} {max(ys) + h / 2 + 4 - top:.0f}" '
        f'role="group" aria-label="全部的块，线连着有来往的两块">{drawn}{boxes}</svg>'
    )


# ---------------------------------------------------------------- one flow


def sequence(flow: dict, by_id: dict[str, dict]) -> str:
    """Draw a flow as one arrow per step, going down."""
    columns, steps = flow["columns"], flow["steps"]
    width, head, row = 440, 44, 40
    pitch = width / len(columns)
    x = {key: pitch * (i + 0.5) for i, key in enumerate(columns)}
    height = head + 16 + row * len(steps)
    box_w = min(pitch - 6, 78)
    heads = []
    for key in columns:
        used = " ".join(str(n) for n, s in enumerate(steps, 1) if key in (s["from"], s["to"]))
        name = by_id[key]["short"]
        # Longer names take two lines, so that seven blocks still fit on a phone.
        parts = [name] if len(name) < 4 else [name[:-2], name[-2:]]
        lines = "".join(
            f'<text x="{x[key]:g}" y="{27 + (i - (len(parts) - 1) / 2) * 16:g}">{E(part)}</text>'
            for i, part in enumerate(parts)
        )
        heads.append(
            f'<path class="life" d="M{x[key]:g} {head}V{height}"/>'
            f'<g class="who" data-steps="{used}"><rect x="{x[key] - box_w / 2:g}" y="0" '
            f'width="{box_w:g}" height="{head}" rx="7"/>{lines}</g>'
        )
    drawn = []
    for n, step in enumerate(steps, 1):
        y = head + 16 + row * (n - 1) + 18
        a, b = x[step["from"]], x[step["to"]]
        if a == b:
            line = f'<path class="w" d="M{a:g} {y - 5:g}h22v13h-14"/>'
            line += f'<path class="h" d="M{a + 2:g} {y + 8:g}l8 -4.5v9z"/>'
            label = f'<text class="lab l" x="{a + 28:g}" y="{y + 6:g}">{E(step["gives"])}</text>'
        else:
            inset = 3 if b > a else -3
            line = arrow(a + inset, b - inset, y, bool(step.get("undone")))
            half = text_width(step["gives"], 12) / 2
            middle = min(max((a + b) / 2, half + 18), width - half - 2)
            label = f'<text class="lab" x="{middle:g}" y="{y - 6:g}">{E(step["gives"])}</text>'
        dot = f'<circle class="dot" cx="{b:g}" cy="{y:g}" r="5" data-from="{a - b:g}"/>'
        drawn.append(f'<g class="step" data-n="{n}">{line}{label}{dot if a != b else ""}</g>')
    title = E(f"{flow['title']}，共 {len(steps)} 步，文字见步骤列表")
    return (
        f'<svg class="sequence" viewBox="0 -2 {width} {height + 2}" role="img" '
        f'aria-label="{title}">{"".join(heads)}{"".join(drawn)}</svg>'
    )
