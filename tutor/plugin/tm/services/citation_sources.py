# MIT-licensed project file (not derived from DeepTutor sources).
"""The answer's citations: number the sources, render the markers, list the cited rows.

``number_bundle`` gives the turn's sources their ``[S:N]`` numbers and keeps each one's book, page and chunk id in
``_bundle_meta`` on the pipe. ``render_citations`` turns the answer's ``[c:N]`` marks into output numbers ``[N]``
(merged per book page), writes the 参考与引用 list from the same numbers and leaves ``_cite_out_first`` (output
number -> the first source) on the pipe. ``rows`` turns those into one row per output number for the app's
citation reader, so a click on ``[N]`` opens the page the reference list names.

No passage text is copied into a row: it names the book (its library + ``document_key``), the 1-based page, the
chunk ids and a display title. The pipe hands the rows to the service through its event emitter as one internal
``sources`` event; the service forwards it only when the request declared that it accepts it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from .citation_format import (_int_page, book_display_name, citation_style, format_reference,
                              src_segment_name)
from .presentation import answer_english, directive, localize_locator
from .source_identity import reference_label

log = logging.getLogger("tm.citation_sources")

EVENT_TYPE = "sources"
MAX_ROWS = 64
MAX_CHUNK_IDS = 32
_TITLE_MAX = 300
_KEY_MAX = 512
_ID_MAX = 200
_URL_MAX = 2000


TAG_INSPIRE = "[来源: inspire|"


def is_inspire(src: str) -> bool:
    return bool(src) and src.lstrip().startswith(TAG_INSPIRE)


def split_sources(sources: list[str]) -> tuple[list[str], list[str]]:
    """→ (main, inspire)。main=答题来源（可引用 [c:N]）；inspire=迁移素材（**不可**引用）。"""
    main, insp = [], []
    for s in (sources or []):
        (insp if is_inspire(s) else main).append(s)
    return main, insp


def _fallback_source_note(item: Any) -> str:
    """Tell the writer when a kept source comes from another discipline."""
    if getattr(item, "discipline_fallback", None) is not True:
        return ""
    discipline = getattr(item, "source_discipline", None)
    if not isinstance(discipline, Mapping):
        return ""
    raw = str(discipline.get("main") or discipline.get("fine") or "").strip()
    if not raw:
        return ""
    return "来自%s教材，非本课程学科" % _discipline_label(raw)


def number_bundle(owner: Any, sources: List[str], items: Optional[List[Any]] = None) -> str:
    """SOURCE_BUNDLE 条目编号：[S:N] 前缀供写作器 [c:N] 对号；记录元数据供渲染器生成文末列表。

    `items` 与 `sources` 对齐（`BridgeSource` 或 None）。给出时 `_bundle_meta[i]` 另含
    `chunk_id`、`document_key`、`library_ref`、`page`、`window_of`（列表）、`title`、`source_identity`、`book_title` 与 `bib`；不给时保持 `{"src": ...}`。
    """
    owner._bundle_meta = {}
    out = []
    for i, s0 in enumerate(sources or [], 1):
        item = (
            items[i - 1]
            if items is not None and i - 1 < len(items)
            else None
        )
        fallback_note = _fallback_source_note(item)
        prefix = "（%s）" % fallback_note if fallback_note else ""
        mm = re.match(r"^\[来源: ([^\]]+)\]\s*", s0)
        if mm:
            owner._bundle_meta[i] = {"src": mm.group(1).strip()}
            out.append(
                "[S:%d|来源: %s] %s%s"
                % (i, mm.group(1).strip(), prefix, s0[mm.end():])
            )
        else:
            owner._bundle_meta[i] = {"src": ""}
            out.append("[S:%d] %s%s" % (i, prefix, s0))
        if item is not None:
            owner._bundle_meta[i].update({
                "chunk_id": str(getattr(item, "chunk_id", "") or ""),
                "document_key": getattr(item, "document_key", None),
                "library_ref": getattr(item, "library_ref", None),
                "page": getattr(item, "page", None),
                "window_of": [str(m) for m in (getattr(item, "window_of", ()) or ())],
                "title": str(getattr(item, "title", "") or ""),
                "source_identity": getattr(item, "source_identity", None),
                "material_role": getattr(item, "material_role", None),
                # BOOK-META 阶段 D：书名与紧凑书目记录（渲染文末条目用）
                "book_title": str(getattr(item, "book_title", "") or ""),
                "bib": getattr(item, "bib", None),
                # The app kept a best-available book from another discipline.
                "discipline_fallback": getattr(item, "discipline_fallback", None) is True,
                "source_discipline": getattr(item, "source_discipline", None),
            })
    return "\n".join(out)


def render_citations(owner: Any, text: str, discipline: str) -> str:
    """Resolve internal citations to directives and append one references container.

    Numbers follow first appearance, merging each book page or web URL.
    Medical locators belong in reference entries; other locators use ``loc``.
    """
    if "[c:" not in text:
        if ":cite[" in text or "::ref[" in text:
            return text
        owner._cite_groups, owner._cite_marker_map = {}, []
        owner._cite_out_first = {}
        return text
    # 归一化：[c:1, c:3] / [c:1,c: 3] 等模型变体 → 规范形 [c:1,3]
    text = re.sub(r"\[c:\s*(\d+(?:\s*,\s*c:?\s*\d+)+)\]",
                  lambda m: "[c:" + re.sub(r"c:\s*", "", m.group(1)) + "]", text)
    # BOOK-META 阶段 D：medical、medicine、medical:* 都走医学分支（修正原先仅 "medicine" 的不一致）
    _d = str(discipline or "")
    med = _d in ("medical", "medicine") or _d.startswith("medical:")
    bundle = getattr(owner, "_bundle_meta", {}) or {}
    english = answer_english(getattr(owner, "_turn_language", ""), text)
    # 同书同页（library_ref + document_key + _int_page）与同 URL 的来源合并为一个输出编号；
    # 无 document_key 的知识库条目从不合并。编号按组内任一成员首次出现的顺序。
    key_out: Dict[Any, int] = {}
    out_of: Dict[int, int] = {}
    firsts: List[tuple] = []          # [(输出编号, 首个成员 n)]
    members: Dict[int, List[int]] = {}   # 输出编号 -> 成员 n（首现序）
    loc_n: Dict[int, str] = {}        # n -> 首个医学定位符（与旧行为一致）
    loc_extra: Dict[int, str] = {}    # 输出编号 -> 去重后以 "; " 连接
    marker_map: List[Dict[str, Any]] = []

    def _key(n: int):
        meta = bundle.get(n) or {}
        src = str(meta.get("src") or "").strip()
        if src.startswith("web|"):
            return ("web", src[4:].strip())
        dk = meta.get("document_key")
        if dk:
            return ("kb", meta.get("library_ref"), dk, _int_page(meta.get("page")))
        return ("solo", n)

    def _cid(n: int) -> str:
        return str((bundle.get(n) or {}).get("chunk_id") or "")

    pieces: List[str] = []
    cursor = 0
    out_len = 0
    dropped = 0
    for m in owner.CIT_MARK_RE.finditer(text):
        nums = [int(x) for x in m.group(1).replace(" ", "").split(",")]
        loc = owner._loc_cleanup(m.group(2) or "")
        loc = localize_locator(loc, english)
        outs: List[int] = []
        ids_by_out: Dict[int, List[str]] = {}
        for n in nums:
            if n not in bundle:
                dropped += 1
                continue
            if n not in out_of:
                meta = bundle.get(n) or {}
                k = _key(n)
                if k in key_out:
                    out_of[n] = key_out[k]
                else:
                    key_out[k] = len(firsts) + 1
                    firsts.append((key_out[k], n))
                    out_of[n] = key_out[k]
                members.setdefault(out_of[n], []).append(n)
            o = out_of[n]
            if o not in outs:
                outs.append(o)
            cid = _cid(n)
            lst = ids_by_out.setdefault(o, [])
            if cid and cid not in lst:
                lst.append(cid)
            if loc and med and n not in loc_n:
                loc_n[n] = loc
        if not outs:
            rep = ""
        else:
            rep = directive("cite", ",".join(str(o) for o in outs),
                            **({"loc": loc} if loc and not med else {}))
        pre = text[cursor:m.start()]
        if not outs:
            # A dropped mark must not leave an orphan space before the next
            # punctuation or kept mark. Preserve line breaks and other text.
            pre = pre.rstrip(" ")
        pieces.append(pre)
        pos = out_len + len(pre)
        for o in outs:
            marker_map.append({"pos": pos, "out": o, "chunk_ids": ids_by_out.get(o, [])})
        pieces.append(rep)
        out_len = pos + len(rep)
        cursor = m.end()
    pieces.append(text[cursor:])
    body = "".join(pieces)
    if dropped:
        owner._log("info", "citation_render", citations_dropped=dropped)
    for o, ns in members.items():
        vals: List[str] = []
        for n in ns:
            if n in loc_n and loc_n[n] not in vals:
                vals.append(loc_n[n])
        if vals:
            loc_extra[o] = "; ".join(vals)
    groups: Dict[int, Dict[str, Any]] = {}
    for o, ns in members.items():
        mem, seen_ids = [], set()
        for n in ns:
            c = _cid(n)
            if c and c not in seen_ids:     # 同一 chunk_id 挂在两个编号下只记一次
                seen_ids.add(c)
                mem.append(n)
        first_meta = bundle.get(ns[0]) or {}
        web = str(first_meta.get("src") or "").strip().startswith("web|")
        groups[o] = {"members": [_cid(n) for n in mem],
                     "pages": [_int_page((bundle.get(n) or {}).get("page")) for n in mem],
                     "document_key": first_meta.get("document_key"),
                     "kind": "web" if web else "kb"}
    owner._cite_groups = groups
    owner._cite_marker_map = marker_map
    # Output number -> first SOURCE_BUNDLE member, read by `citation_sources` for the
    # app's `sources` event (same numbers as the answer's [N] and its 参考与引用 list).
    owner._cite_out_first = dict(firsts)
    if (":::references" not in body) and firsts:
        lines = []
        for out_no, n in firsts:
            meta = bundle.get(n) or {}
            fallback_note = _fallback_discipline_note(
                [bundle.get(member) or {} for member in members.get(out_no, [])], english=english
            )
            src = (meta.get("src") or "").strip()
            name = src
            tag = reference_label("web" if src.startswith("web|") else meta.get("source_identity"),
                                  english=english)
            bib = meta.get("bib")
            book_title = str(meta.get("book_title") or "").strip()
            if isinstance(bib, dict) and bib and not src.startswith("web|"):
                # BOOK-META 阶段 D：有书目记录 → 按学科与语言格式化，只有学生自己的资料加来源说明；出错则回退
                try:
                    page_no = _int_page(meta.get("page"))
                    ref = format_reference(
                        bib, style=citation_style(bib, discipline),
                        page=page_no if (page_no is not None and page_no > 0) else None,
                        loc=loc_extra.get(out_no),
                    )
                except Exception:  # noqa: BLE001 - a bad record must not break the answer
                    ref = ""
                if ref:
                    # A formatted entry reads like a textbook; the student's own material says it is not one.
                    own = tag if meta.get("source_identity") == "own_material" else ""
                    lines.append(directive("ref", ref + own + fallback_note, level=2, n=out_no))
                    continue
            if book_title and not src.startswith(("web|", "http")):
                page_no = _int_page(meta.get("page"))
                name = book_title
                if page_no is not None and page_no > 0:
                    name = "%s, p.%s" % (name, page_no)
                extra = loc_extra.get(out_no)
                lines.append(directive("ref", "%s%s%s%s" % (
                    name, (" · " + extra) if extra else "", tag, fallback_note), level=2, n=out_no))
                continue
            if src.startswith("web|"):
                url = src[4:].strip()
                try:
                    name = urlsplit(url).hostname or url
                except ValueError:
                    name = url
            elif src:
                # "书名, p.N" from the bundle meta; never basename the whole src
                # (its chunk_type may contain "/"), and no chunk_type / score / chunk_id.
                title = str(meta.get("title") or "").strip()
                page = meta.get("page")
                if title:
                    name = book_display_name(title)
                    page_no = _int_page(page)
                    if page_no is not None and page_no > 0:   # 0 / negative / non-int: no ", p.N"
                        name = "%s, p.%s" % (name, page_no)
                else:
                    name = src_segment_name(src.split(";", 1)[0])
            extra = loc_extra.get(out_no)
            lines.append(directive("ref", "%s%s%s%s" % (
                name, (" · " + extra) if extra else "", tag, fallback_note), level=2, n=out_no))
        tail = "\n\n" + directive("references", "References" if english else "参考与引用", level=3) + "\n" + "\n".join(lines) + "\n:::"
        body = body + tail   # 引用表一律追加在正文末尾
    return body


def _fallback_discipline_note(metas: list[dict[str, Any]], *, english: bool = False) -> str:
    """The citation suffix for a source the app kept from another discipline."""
    for meta in metas:
        if meta.get("discipline_fallback") is not True:
            continue
        discipline = meta.get("source_discipline")
        if not isinstance(discipline, Mapping):
            continue
        raw = str(discipline.get("main") or discipline.get("fine") or "").strip()
        if english and raw:
            return " (from a %s textbook)" % raw.replace("_", " ")
        label = _discipline_label(raw)
        if label:
            return "（来自%s教材）" % label
    return ""


def _discipline_label(value: str) -> str:
    """User-facing discipline name; a free-text label is kept as the app wrote it."""
    text = str(value or "").strip()
    head = text.split(":", 1)[0].strip().lower()
    return {
        "math": "数学",
        "physics": "物理",
        "chemistry": "化学",
        "medical": "医学",
        "medicine": "医学",
        "engineering": "工程",
        "cs": "计算机",
        "other": "其他",
    }.get(head, text)


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def rows(owner: Any) -> List[Dict[str, Any]]:
    """One row per answer citation number, ascending; ``[]`` when the answer cites nothing.

    ``kb_name`` is the source's own ``library_ref``; a source without one gets none, never a guess."""
    firsts = getattr(owner, "_cite_out_first", None) or {}
    bundle = getattr(owner, "_bundle_meta", None) or {}
    groups = getattr(owner, "_cite_groups", None) or {}
    if not isinstance(firsts, Mapping) or not isinstance(bundle, Mapping):
        return []
    out: List[Dict[str, Any]] = []
    for number in sorted(n for n in firsts if isinstance(n, int) and n >= 1)[:MAX_ROWS]:
        meta = bundle.get(firsts[number]) or {}
        if not isinstance(meta, Mapping):
            meta = {}
        src = str(meta.get("src") or "").strip()
        title = _text(meta.get("book_title") or meta.get("title"), _TITLE_MAX)
        if src.startswith("web|"):
            url = src[4:].strip()
            row: Dict[str, Any] = {"n": number, "type": "web", "title": title}
            if url.lower().startswith(("http://", "https://")) and len(url) <= _URL_MAX:
                row["url"] = url
            out.append(row)
            continue
        row = {"n": number, "type": "rag", "title": title}
        library_ref = _text(meta.get("library_ref"), _ID_MAX)
        if library_ref:
            row["kb_name"] = library_ref
        document_key = _text(meta.get("document_key"), _KEY_MAX)
        if document_key:
            row["document_key"] = document_key
        page = _int_page(meta.get("page"))
        if page is not None and page >= 1:
            row["page"] = page
        chunk_id = _text(meta.get("chunk_id"), _ID_MAX)
        if chunk_id:
            row["chunk_id"] = chunk_id
        group = groups.get(number) if isinstance(groups, Mapping) else None
        members = group.get("members") if isinstance(group, Mapping) else None
        ids = [_text(m, _ID_MAX) for m in (members or []) if _text(m, _ID_MAX)]
        if ids:
            row["chunk_ids"] = list(dict.fromkeys(ids))[:MAX_CHUNK_IDS]
        out.append(row)
    return out


async def emit(emitter: Any, owner: Any) -> bool:
    """Hand this turn's rows to the service (one event); never fails the turn."""
    if emitter is None:
        return False
    try:
        found = rows(owner)
        if not found:
            return False
        await emitter({"type": EVENT_TYPE, "data": {"sources": found}})
        return True
    except Exception:  # noqa: BLE001 - citations are a convenience; the answer is already out
        log.warning("citation sources not emitted", exc_info=True)
        return False
