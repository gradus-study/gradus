"""A ranked evidence budget for the course material sent to the planner and the writer."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .source_identity import model_label
from .sp_messages import SourceEntries, XmlText
from .conversation_context import TokenEstimate


def fit_text(text: str, limit: int) -> str:
    if TokenEstimate.of(text) <= limit:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if TokenEstimate.of(text[:mid]) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


@dataclass(frozen=True)
class EvidenceBlock:
    """One budgeted ``<sources>`` block.

    ``bodies`` holds the text that fitted, by position in the source list. ``omitted`` ids lost
    their whole body to the budget and ``clipped`` ids part of it.
    """

    xml: str
    before: int
    after: int
    bodies: tuple[str, ...]
    omitted: tuple[int, ...] = ()
    clipped: tuple[int, ...] = ()


def budget_sources(sources: list[str], items: list[Any], limit: int, *,
                   first: Sequence[int] = (), only: Collection[int] | None = None) -> EvidenceBlock:
    """Spend the evidence budget on ``first`` in its order, then on the rest in retrieval order.

    Source ids are 1-based positions and never change. ``only`` leaves the other sources out of the
    block altogether (they were shown elsewhere). Omitted bodies retain a placeholder and must be
    removed from writer refs. XML escaping and source metadata count against the budget; original
    retrieval objects stay intact.
    """
    # Apply identity before budgeting so labels survive clipping and count toward the cap.
    rows: dict[int, tuple[tuple, str]] = {}
    for index, source in enumerate(sources, 1):
        if only is not None and index not in only:
            continue
        item = items[index - 1] if index - 1 < len(items) else None
        label = model_label(getattr(item, "source_identity", None), getattr(item, "material_role", None))
        locator, body = SourceEntries.parse(source)
        attrs = (("id", index), ("locator", locator or None))
        # A label alone is not text: a source that arrived empty stays empty.
        rows[index] = (attrs, f"[{label}] {body}" if label and body.strip() else body)

    def render(shown: Mapping[int, str]) -> str:
        if not rows:
            return '<sources status="empty"/>'
        return "<sources>\n" + "\n".join(
            "  " + (XmlText.element("source", shown[index], attrs)
                    if shown.get(index) or not body else
                    f'<source id="{index}" status="omitted"/>')
            for index, (attrs, body) in rows.items()
        ) + "\n</sources>"

    full = {index: body for index, (_attrs, body) in rows.items()}
    src = render(full)
    before = TokenEstimate.of(src)
    if before <= limit:
        return EvidenceBlock(src, before, before,
                             tuple(full.get(i, "") for i in range(1, len(sources) + 1)))
    # Reserve all placeholders first, then fill higher-priority entries before the others.
    shown = {index: "" for index in rows}
    order = [index for index in dict.fromkeys([*first, *rows]) if index in rows]
    for index in order:
        body = full[index]
        if TokenEstimate.of(render({**shown, index: body})) <= limit:
            shown[index] = body
            continue
        lo, hi = 0, len(body)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if TokenEstimate.of(render({**shown, index: body[:mid]})) <= limit:
                lo = mid
            else:
                hi = mid - 1
        shown[index] = body[:lo]
    src = render(shown)
    if TokenEstimate.of(src) > limit:
        src, shown = '<sources status="empty"/>', {}
    return EvidenceBlock(
        src, before, TokenEstimate.of(src),
        tuple(shown.get(i, "") for i in range(1, len(sources) + 1)) if shown else (),
        omitted=tuple(i for i in rows if full[i] and not shown.get(i)),
        clipped=tuple(i for i in rows if shown.get(i) and shown[i] != full[i]))


def evidence(sources: list[str], items: list[Any], limit: int, *,
             retained_sources: list[str] | None = None) -> tuple[str, int, int]:
    """:func:`budget_sources` in retrieval order, as ``(xml, tokens before, tokens after)``."""
    block = budget_sources(sources, items, limit)
    if retained_sources is not None:
        retained_sources[:] = block.bodies
    return block.xml, block.before, block.after


def single_web_source_rows(sources: list[str], items: list[Any], retained: list[str]) -> int:
    """Count usable rows only when all are web evidence with the same exact URL."""
    urls = set()
    count = 0
    for index, body in enumerate(retained):
        if not body.strip():
            continue
        item = items[index] if index < len(items) else None
        if getattr(item, "source_identity", None) != "web":
            return 0
        locator, _body = SourceEntries.parse(sources[index])
        url = getattr(item, "url", None) or locator
        if not url:
            return 0
        urls.add(url)
        count += 1
    return count if len(urls) == 1 else 0
