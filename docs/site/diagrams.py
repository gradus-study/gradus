"""Drawings of the modules, computed from contexts.yml.

The overview puts explanation in the middle, the user interface above it, the
academic and evidence modules below, and the shared modules along the bottom.
The view of one module shows what it uses on the left and what it hands out on
the right, a flow has one arrow per step going down, and the view of every
module joins the ones that deal with each other. What is not connected yet is dashed, and what is still tangled
carries a written tag, so nothing depends on colour alone.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import html
import re

E = html.escape

TANGLED = "还没分清"
# Where the overview puts the modules other than the shared ones.
MIDDLE = "explanation"
ABOVE = "ui"
BELOW = ("academic", "evidence")
SHARED, SHARED_NAME = "shared", "通用的几块"


class DrawingError(Exception):
    """contexts.yml asks for something the overview has no room for."""


@dataclass
class Handover:
    """What one module hands to another; `undone` when it is not connected yet."""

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
    """Return the pairs of modules whose code still has to be separated."""
    return {frozenset(gap["between"]) for gap in domain["deviations"]}


def text_width(text: str, size: float) -> float:
    """Estimate the width of a label: Chinese is one em, Latin a bit over half."""
    return sum(size if ord(c) > 255 else size * 0.6 for c in text)


def arrow(x1: float, y1: float, x2: float, y2: float, dashed: bool = False) -> str:
    """A straight arrow, level or upright, with its head at (x2, y2)."""
    look = " todo" if dashed else ""
    if y1 == y2:
        ahead = 1 if x2 > x1 else -1
        line = f"M{x1:g} {y1:g}H{x2 - 6 * ahead:g}"
        head = f"M{x2:g} {y2:g}l{-8 * ahead} -4.5v9z"
    else:
        ahead = 1 if y2 > y1 else -1
        line = f"M{x1:g} {y1:g}V{y2 - 6 * ahead:g}"
        head = f"M{x2:g} {y2:g}l-4.5 {-8 * ahead}h9z"
    return f'<path class="w{look}" d="{line}"/><path class="h" d="{head}"/>'


def line_sample(dashed: bool = False) -> str:
    """A short line that explains the lines on the drawings."""
    return (
        '<svg class="sample-line" viewBox="0 0 48 18" aria-hidden="true">'
        f"{arrow(2, 9, 46, 9, dashed)}</svg>"
    )


# ---------------------------------------------------------------- the overview

SMALL = 12  # the size of every line under a name and beside an arrow


@dataclass
class Box:
    x: float
    y: float
    w: float
    h: float


@dataclass
class Slot:
    """Where the arrow from one module to another goes, and where its words sit."""

    x1: float
    y1: float
    x2: float
    y2: float
    # The point the words are anchored at, and which way they run from it: l, r or m.
    at: tuple[float, float]
    side: str
    room: float


BOXES = {
    ABOVE: Box(10, 10, 340, 58),
    MIDDLE: Box(84, 128, 192, 72),
    BELOW[0]: Box(10, 266, 140, 78),
    BELOW[1]: Box(210, 266, 140, 78),
    SHARED: Box(10, 390, 340, 58),
}
# Every pair that may have an arrow has its own place, chosen so that no two
# arrows cross and no words sit on a line, even when all are used.
SLOTS = {
    (ABOVE, MIDDLE): Slot(150, 71, 150, 125, (143, 102), "r", 60),
    (MIDDLE, ABOVE): Slot(210, 125, 210, 71, (217, 102), "l", 60),
    (BELOW[0], ABOVE): Slot(26, 263, 26, 71, (33, 102), "l", 48),
    (BELOW[1], ABOVE): Slot(334, 263, 334, 71, (327, 102), "r", 48),
    (MIDDLE, BELOW[0]): Slot(118, 203, 118, 263, (111, 237), "r", 72),
    (BELOW[0], MIDDLE): Slot(138, 263, 138, 203, (145, 237), "l", 84),
    (BELOW[1], MIDDLE): Slot(240, 263, 240, 203, (247, 237), "l", 72),
    (BELOW[1], BELOW[0]): Slot(207, 305, 153, 305, (180, 296), "m", 54),
    # Outside the evidence-to-interface line; its words sit between that line and explanation.
    (ABOVE, BELOW[1]): Slot(344, 71, 344, 263, (328, 168), "r", 48),
}


def one_line(context: dict) -> str:
    return context.get("一句话") or ""


def wrapped(text: str, room: float) -> list[str]:
    """Break a sentence after its punctuation into lines that fit."""
    lines = [""]
    for part in re.findall(r"[^，、：]+[，、：]?", text):
        if lines[-1] and text_width((lines[-1] + part).rstrip("，、："), SMALL) > room:
            lines.append("")
        lines[-1] += part
    return lines


def _module(key: str, name: str, says: list[str], href: str) -> str:
    box = BOXES[key]
    centre = box.x + box.w / 2
    # The name and its lines sit as one block in the middle of the box.
    top = box.y + (box.h - 20 - 18 * len(says)) / 2 + 16
    words = "".join(
        f'<text class="sub" x="{centre:g}" y="{top + 20 + 18 * i:g}">{E(line)}</text>'
        for i, line in enumerate(says)
    )
    on = ' class="on"' if key == MIDDLE else ""
    return (
        f'<a href="{E(href)}"{on}>'
        f'<rect x="{box.x:g}" y="{box.y:g}" width="{box.w:g}" height="{box.h:g}" rx="8"/>'
        f'<text x="{centre:g}" y="{top:g}">{E(name)}</text>{words}</a>'
    )


def overview_parts(domain: dict) -> tuple[list[dict], list[dict]]:
    """Return the modules drawn on their own and those in the shared box.

    Planned modules are left out, and so are the parts of one module that only
    deal with it, such as the kinds of drawing behind the visualization entry.

    Raises:
        DrawingError: a module that is neither shared nor planned has no place.
    """
    by_id = domain["by_id"]
    own = [by_id[key] for key in (ABOVE, MIDDLE, *BELOW)]
    neighbours: dict[str, set[str]] = {c["id"]: set() for c in domain["contexts"]}
    for relation in domain["relations"]:
        neighbours[relation["from"]].add(relation["to"])
        neighbours[relation["to"]].add(relation["from"])
    shared = []
    for context in domain["contexts"]:
        if context in own or context["planned"]:
            continue
        if context["子域"] != "通用":
            raise DrawingError(
                f"contexts.yml：{context['名称']}在总图上没有位置；总图只单独画"
                "讲解、用户界面、学务和证据，其余的放在最下面一块。改 diagrams.py 的 BOXES。"
            )
        only = neighbours[context["id"]]
        if len(only) == 1 and not only & {c["id"] for c in own}:
            continue
        shared.append(context)
    for context in own + shared:
        if not one_line(context):
            raise DrawingError(f"contexts.yml：{context['名称']}要有“一句话”，总图上要用。")
    return own, shared


def asked(domain: dict) -> list[Handover]:
    """What the interface gives to explanation through a shared module.

    The question is stored first, by a shared module, and passed on from there.
    The overview draws it as one arrow, or the way in would be missing.
    """
    handed = handovers(domain)
    passes_on = {h.giver: h.undone for h in handed if h.taker == MIDDLE}
    return [
        Handover(ABOVE, MIDDLE, h.gives, h.undone or passes_on[h.taker])
        for h in handed
        # A module drawn in its own box already has its own arrow from the interface.
        if h.giver == ABOVE and h.taker in passes_on and h.taker not in BELOW
    ]


def shared_names(shared: list[dict], handed: list[Handover], own: set[str]) -> str:
    """Name as many shared modules as fit in a line, the most used first."""

    def used(context: dict) -> int:
        ends = [{h.giver, h.taker} for h in handed if not h.undone]
        return sum(context["id"] in pair and bool(pair & own) for pair in ends)

    names = [c["short"] for c in sorted(shared, key=used, reverse=True)]
    room = BOXES[SHARED].w - 24
    while text_width("、".join(names) + "……", SMALL) > room:
        names.pop()
    return "、".join(names) + ("……" if len(names) < len(shared) else "")


def overview(domain: dict, href: Callable[[str], str]) -> str:
    """Draw the overview; every box links to href(id)."""
    own, shared = overview_parts(domain)
    ids = {c["id"] for c in own}
    handed = handovers(domain)
    names = {key: context["short"] for key, context in domain["by_id"].items()}
    shown = [h for h in handed if {h.giver, h.taker} <= ids] + asked(domain)
    lines, labels = [], []
    for item in shown:
        slot = SLOTS.get((item.giver, item.taker))
        pair = f"{names[item.giver]}→{names[item.taker]}"
        if slot is None:
            raise DrawingError(
                f"contexts.yml：总图上没有给 {pair} 留箭头的位置，改 diagrams.py 的 SLOTS。"
            )
        if text_width(item.gives, SMALL) > slot.room:
            raise DrawingError(f"contexts.yml：{pair} 的 gives 太长，总图上放不下，改短一些。")
        lines.append(arrow(slot.x1, slot.y1, slot.x2, slot.y2, item.undone))
        x, y = slot.at
        labels.append(f'<text class="lab {slot.side}" x="{x:g}" y="{y:g}">{E(item.gives)}</text>')

    boxes = []
    for context in own:
        key = context["id"]
        says = wrapped(one_line(context), BOXES[key].w - 16)
        if len(says) > 2 or any(text_width(s, SMALL) > BOXES[key].w - 8 for s in says):
            raise DrawingError(
                f"contexts.yml：{context['名称']}的“一句话”太长，总图的框里放不下，改短一些。"
            )
        boxes.append(_module(key, context["short"], says, href(key)))
    commonly = shared_names(shared, handed, ids)
    boxes.append(_module(SHARED, SHARED_NAME, [commonly], href(SHARED)))
    said = "；".join(f"{names[h.giver]}给{names[h.taker]}{h.gives}" for h in shown)
    label = f"模块总图：讲解在中间，用户界面在上，学务和证据在下，通用的几块在最下面。{said}。"
    return (
        f'<svg class="overview" viewBox="8 8 344 442" role="group" aria-label="{E(label)}">'
        f"{''.join(lines)}{''.join(labels)}{''.join(boxes)}</svg>"
    )


# ---------------------------------------------------------------- one module


@dataclass
class Column:
    """One side of a module: the neighbours in use, then the planned ones."""

    title: str
    ready: list[tuple[str, str]]
    planned: list[tuple[str, str]]


def columns(chosen: str, handed: list[Handover], by_id: dict[str, dict]) -> tuple[Column, Column]:
    """Return what the module uses and what it hands out; explanation first, shared last."""
    order = {"核心": 0, "支撑": 1, "通用": 2}

    def side(title: str, own: str, other: str) -> Column:
        mine = [h for h in handed if getattr(h, own) == chosen]
        mine.sort(key=lambda h: order[by_id[getattr(h, other)]["子域"]])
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
        items += [f"{by_id[key]['short']}：{gives}（还没接上）" for key, gives in column.planned]
        parts.append(f"{column.title}，{'；'.join(items) or '没有'}")
    return f"{context['short']}。" + "。".join(parts)


CARD_H, PITCH, TITLE_H = 48, 58, 26


def card(
    context: dict, gives: str, corner: tuple[float, float], width: float, tag: bool, planned: bool
) -> str:
    """A neighbour: its name, and under it the thing that changes hands."""
    left, top = corner
    room = width - 28 - (60 if tag else 0)
    if text_width(gives, SMALL) > room:
        raise DrawingError(
            f"contexts.yml：{context['名称']}那条关系的“{gives}”太长，模块页的图上放不下，改短 gives。"
        )
    note = ""
    if tag:
        right = left + width - 8
        note = (
            f'<rect class="tag-line" x="{right - 56:g}" y="{top + 7:g}" width="56" height="19" '
            f'rx="4"/><text class="tag-text" x="{right - 28:g}" y="{top + 21:g}">{TANGLED}</text>'
        )
    return (
        f'<a href="#{context["id"]}" class="box{" planned" if planned else ""}">'
        f'<rect x="{left:g}" y="{top:g}" width="{width:g}" height="{CARD_H}" rx="8"/>'
        f'<text class="l" x="{left + 14:g}" y="{top + 21:g}" style="font-size:15px">'
        f"{E(context['short'])}</text>"
        f'<text class="l sub" x="{left + 14:g}" y="{top + 39:g}">{E(gives)}</text>{note}</a>'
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
            body.append(f'<text class="l head" x="{left}" y="{at:g}">还没接上</text>')
        for top, (key, gives), planned in rows:
            y = top + CARD_H / 2
            ends = (side + 5, edge - 5) if left == 0 else (edge + 5, left - 5)
            body.append(arrow(ends[0], y, ends[1], y, planned))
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
            body.append(f'<text class="l head" x="{left}" y="{at:g}">还没接上</text>')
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
                body.append(arrow(rail, level, left - 3, level, planned))
            tag = frozenset((key, context["id"])) in tags
            body.append(card(by_id[key], gives, (left, top), width - left, tag, planned))
        y = end + 18
    return (
        f'<svg class="around narrow" viewBox="-2 -2 {width + 4} {y - 14:g}" '
        f'role="group" aria-label="{E(describe(context, sides, by_id))}">{"".join(body)}</svg>'
    )


# ---------------------------------------------------------------- one flow


def waiting(step: dict, handed: list[Handover]) -> bool:
    """Whether a step cannot happen yet: it says so, or nothing between its two modules works."""
    ends = {step["from"], step["to"]}
    between = [h.undone for h in handed if {h.giver, h.taker} == ends]
    return bool(step.get("undone")) or (len(ends) == 2 and all(between))


def sequence(flow: dict, by_id: dict[str, dict], handed: list[Handover]) -> str:
    """Draw a flow as one arrow per step, going down; modules stand in order of appearance."""
    steps = flow["steps"]
    keys = list(dict.fromkeys(key for step in steps for key in (step["from"], step["to"])))
    width, head, row = 440, 44, 40
    pitch = width / len(keys)
    x = {key: pitch * (i + 0.5) for i, key in enumerate(keys)}
    height = head + 16 + row * len(steps)
    box_w = min(pitch - 6, 78)
    heads = []
    for key in keys:
        used = " ".join(str(n) for n, s in enumerate(steps, 1) if key in (s["from"], s["to"]))
        name = by_id[key]["short"]
        # Longer names take two lines, so that seven modules still fit on a phone.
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
        wide = text_width(step["gives"], SMALL)
        undone = waiting(step, handed)
        if a == b:
            # The loop turns to the left where its words would leave the drawing.
            out = 1 if a + 28 + wide < width else -1
            look = " todo" if undone else ""
            line = (
                f'<path class="w{look}" d="M{a:g} {y - 5:g}h{22 * out}v13h{-14 * out}"/>'
                f'<path class="h" d="M{a + 2 * out:g} {y + 8:g}l{8 * out} -4.5v9z"/>'
            )
            side = "l" if out > 0 else "r"
            words = f'<text class="lab {side}" x="{a + 28 * out:g}" y="{y + 6:g}">'
        else:
            inset = 3 if b > a else -3
            line = arrow(a + inset, y, b - inset, y, undone)
            line += f'<circle class="dot" cx="{b:g}" cy="{y:g}" r="5" data-from="{a - b:g}"/>'
            middle = min(max((a + b) / 2, wide / 2 + 2), width - wide / 2 - 2)
            words = f'<text class="lab" x="{middle:g}" y="{y - 6:g}">'
        drawn.append(f'<g class="step" data-n="{n}">{line}{words}{E(step["gives"])}</text></g>')
    title = E(f"{flow['title']}，共 {len(steps)} 步，文字见步骤列表")
    return (
        f'<svg class="sequence" viewBox="0 -2 {width} {height + 2}" role="img" '
        f'aria-label="{title}">{"".join(heads)}{"".join(drawn)}</svg>'
    )


# ---------------------------------------------------------------- every module

WHOLE_W, WHOLE_H = 118, 40


def crosses(a: tuple[float, float], b: tuple[float, float], middle: tuple[float, float]) -> bool:
    """Whether the line from a to b touches the box around `middle`."""
    enter, leave = 0.0, 1.0
    for axis, half in ((0, WHOLE_W / 2), (1, WHOLE_H / 2)):
        start, run = a[axis] - middle[axis], b[axis] - a[axis]
        if run == 0:
            if abs(start) > half:
                return False
            continue
        ends = sorted(((-half - start) / run, (half - start) / run))
        enter, leave = max(enter, ends[0]), min(leave, ends[1])
    return enter <= leave


def whole(domain: dict) -> str:
    """Draw every module where contexts.yml puts it, with a line between those that deal.

    Raises:
        DrawingError: a module has no position, or a line runs through a third module.
    """
    by_id = domain["by_id"]
    if missing := [c["名称"] for c in domain["contexts"] if not c.get("at")]:
        raise DrawingError(f"contexts.yml：{'、'.join(missing)}要有 at，“看全部”里按它排位置。")
    place = {c["id"]: tuple(c["at"]) for c in domain["contexts"]}
    pairs: dict[tuple[str, str], bool] = {}
    for item in handovers(domain):
        pair = tuple(sorted((item.giver, item.taker)))
        pairs[pair] = pairs.get(pair, True) and item.undone
    lines = []
    for (a, b), undone in pairs.items():
        for key, middle in place.items():
            if key not in (a, b) and crosses(place[a], place[b], middle):
                raise DrawingError(
                    f"contexts.yml：“看全部”里{by_id[a]['short']}和{by_id[b]['short']}的连线"
                    f"穿过了{by_id[key]['short']}，挪一下它们的 at。"
                )
        (x1, y1), (x2, y2) = place[a], place[b]
        look = " todo" if undone else ""
        lines.append(
            f'<path class="w{look}" data-ends="{a} {b}" d="M{x1:g} {y1:g}L{x2:g} {y2:g}"/>'
        )
    boxes = []
    for context in domain["contexts"]:
        x, y = place[context["id"]]
        size = 14 if text_width(context["short"], 14) < WHOLE_W - 16 else 12.5
        boxes.append(
            f'<a href="#{context["id"]}" class="box{" planned" if context["planned"] else ""}">'
            f'<rect x="{x - WHOLE_W / 2:g}" y="{y - WHOLE_H / 2:g}" width="{WHOLE_W}" '
            f'height="{WHOLE_H}" rx="8"/><text x="{x:g}" y="{y + 5:g}" '
            f'style="font-size:{size}px">{E(context["short"])}</text></a>'
        )
    xs, ys = zip(*place.values(), strict=True)
    left, top = min(xs) - WHOLE_W / 2 - 4, min(ys) - WHOLE_H / 2 - 4
    return (
        f'<svg class="whole wide" viewBox="{left:g} {top:g} '
        f'{max(xs) + WHOLE_W / 2 + 4 - left:g} {max(ys) + WHOLE_H / 2 + 4 - top:g}" '
        f'role="group" aria-label="全部的块，线连着有来往的两块">{"".join(lines)}{"".join(boxes)}</svg>'
    )
