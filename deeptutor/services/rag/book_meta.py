# MIT-licensed project file (not derived from DeepTutor sources).
"""Offline bibliographic candidate helpers.

Pure, deterministic helpers: ISBN validation, extraction and primary selection, Chinese CIP
block parsing, DOI extraction, file-name cleaning, PDF-metadata title filtering, kb_plan
document classification, vendor-manual fields and the reusable ``extract_candidates`` core
(the CLI script is only an I/O adapter). No network, no LLM, no book text is returned: only
short bibliographic strings (each capped at 200 characters).

Selection rule (``select_isbn``)
--------------------------------
1. A CIP ISBN is primary. Everything else goes to alternates (same page) or related.
2. Set/series ISBNs (qualifier "set", "for the set", "series", 套装, 全集) are never primary;
   they go to ``isbn_related`` with reason ``set_isbn``.
3. Candidates in ad, reference or url context are related, never anchors. A back page without
   hard copyright text (copyright, (c), all rights reserved, 版权所有, CIP, Library of Congress,
   printed in) is a reference context. A URL only counts as context on pages with fewer than
   3 copyright markers.
4. The anchor is the front page with the most copyright markers (back pages are used only when no
   front candidate exists; reason suffix ``:back_only`` and review ``isbn_back_only``). A page
   offering only e-book ISBNs is skipped as anchor while a print page exists. No marker on any
   candidate page: primary None, reason ``no_anchor``.
5. On the anchor, e-book ISBNs become alternates when a non-e-book number exists. With a detected
   volume, the candidate whose ``v. N`` qualifier matches wins; if the anchor cannot decide but
   exactly one ISBN on any eligible page carries the matching volume qualifier, it wins
   (``volume_match_pN``); otherwise primary None, ``ambiguous_volume``. Several distinct volumes
   without a detected volume are also ambiguous.
6. Format order hc > pbk/print > unqualified > ISE > e-book. Several top-ranked distinct ISBNs:
   the first keyword one wins, reason ``first_of_ties`` and review ``isbn_tie``.
7. Filename ISBNs not found in the text are used only when the text yields no candidate.
"""

from __future__ import annotations

import html
import os
import re
from typing import Any
import unicodedata

CAP = 200

# ---------------------------------------------------------------------------- text prep

_DASHES = "‐‑‒–—―−"
_DASH_RE = re.compile(f"[{_DASHES}]")
_INVISIBLE_RE = re.compile("[​‌‍⁠﻿­\x00-\x08\x0b\x0c\x0e-\x1f]")


def _prep(text: str) -> str:
    """NFKC, drop zero-width and soft hyphens, map all dash variants to ASCII hyphen."""
    t = unicodedata.normalize("NFKC", text or "")
    t = _INVISIBLE_RE.sub("", t)
    return _DASH_RE.sub("-", t)


def _cap(v: Any) -> Any:
    if isinstance(v, str):
        return v[:CAP]
    if isinstance(v, list):
        return [_cap(x) for x in v]
    if isinstance(v, dict):
        return {k: _cap(x) for k, x in v.items()}
    return v


# ---------------------------------------------------------------------------- ISBN


def _isbn13_check(d12: str) -> str:
    total = sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(d12))
    return str((10 - total % 10) % 10)


def normalize_isbn(s: Any) -> str | None:
    """Validate an ISBN-10 or ISBN-13 (check digit) and return it as ISBN-13, else None."""
    if not isinstance(s, str):
        return None
    t = _prep(s)
    t = re.sub(r"[\s\-]", "", t).upper()
    if re.fullmatch(r"97[89]\d{10}", t):
        return t if _isbn13_check(t[:12]) == t[12] else None
    if re.fullmatch(r"\d{9}[\dX]", t):
        total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(t))
        if total % 11 != 0:
            return None
        core = "978" + t[:9]
        return core + _isbn13_check(core)
    return None


_KEYWORD_RE = re.compile(r"ISBN|书号", re.IGNORECASE)
_KEYWORD_WINDOW = 25
_NUM_RE = re.compile(r"\d(?:[\-\s]{0,3}[\dXx])*")

_QUAL_AFTER_RE = re.compile(
    r"^\s*[(\[]?\s*(?P<q>hc|hbk|hardback|hardcover|hard\s*cover|cloth|pbk|pb|paperback|softcover|print|"
    r"e-?book|e-?pdf|epub|obook|pdf|ise|set|for the set|series|套装|全集|v\.\s?\d+|vol\.?\s?\d+|volume\s?\d+)"
    r"(?![A-Za-z])\.?\s*[)\]]?",
    re.IGNORECASE,
)
_QUAL_LETTER_RE = re.compile(r"^(?:-(?P<a>[HPB])\b|\s*[(\[]\s*(?P<b>[HPB])\s*[)\]])")
_QUAL_BEFORE_RE = re.compile(
    r"(?<![A-Za-z])(print|e-?book|e-?pdf|epub|obook|pdf|paperback|hardback|hardcover|e-|ise|(?:boxed )?set|套装|全集)\s*$", re.IGNORECASE
)


def _parse_at(text: str, pos: int, *, only13: bool) -> tuple[str | None, int]:
    """Try an ISBN starting at ``pos``. Returns (isbn13 or None, end position or skip end)."""
    m = _NUM_RE.match(text, pos)
    if not m:
        return None, pos + 1
    span = m.group(0)
    digits: list[tuple[str, int]] = []
    for i, ch in enumerate(span):
        if ch.isdigit() or ch in "Xx":
            digits.append((ch, pos + i))
    raw = "".join(c for c, _ in digits)

    def _ends_cleanly(end: int) -> bool:
        return not (end < len(text) and text[end].isdigit())

    if re.match(r"97[89]", raw):
        if len(raw) >= 13 and re.fullmatch(r"\d{13}", raw[:13]):
            end = digits[12][1] + 1
            if not _ends_cleanly(end):
                return None, end
            got = normalize_isbn(raw[:13])
            return (got, end) if got else (None, end)
        return None, pos + len(span)
    if only13:
        return None, pos + 1
    if len(raw) >= 10:
        end = digits[9][1] + 1
        if _ends_cleanly(end):
            got = normalize_isbn(raw[:10])
            if got:
                return got, end
    return None, pos + 1


def _qualifier(t: str, kw_start: int | None, num_start: int, num_end: int) -> str | None:
    after = t[num_end : num_end + 28]
    m = _QUAL_AFTER_RE.match(after)
    if m:
        q = re.sub(r"\s+", " ", m.group("q")).strip()
        return q[:20]
    ml = _QUAL_LETTER_RE.match(after)
    if ml:
        return ("-" + ml.group("a") if ml.group("a") else ml.group("b"))[:20]
    if kw_start is not None:
        pre = t[max(0, kw_start - 14) : kw_start]
        m2 = _QUAL_BEFORE_RE.search(pre)
        if m2:
            g = m2.group(1).strip()
            return "e-ISBN" if g.lower() == "e-" else (g + " ISBN")[:20]
    return None


def find_isbns_detail(text: str) -> list[dict[str, Any]]:
    """All valid ISBNs in order of first appearance.

    Each item: ``isbn`` (ISBN-13), ``keyword`` (bool), ``pos``, ``qualifier`` (<=20 chars or None)
    and ``before``/``after`` (short neighbouring strings used only for context classification).
    """
    if not text:
        return []
    t = _prep(text)
    found: dict[str, dict[str, Any]] = {}

    def _add(isbn: str, keyword: bool, pos: int, end: int, kw_start: int | None) -> None:
        item = {
            "isbn": isbn,
            "keyword": keyword,
            "pos": pos,
            "qualifier": _qualifier(t, kw_start, pos, end),
            "before": t[max(0, pos - 120) : pos],
            "after": t[end : end + 120],
        }
        cur = found.get(isbn)
        if cur is None:
            found[isbn] = item
        elif keyword and not cur["keyword"]:
            item["pos"] = min(item["pos"], cur["pos"])
            found[isbn] = item

    for km in _KEYWORD_RE.finditer(t):
        start = km.end()
        limit = min(len(t), start + _KEYWORD_WINDOW)
        pos = start
        while pos < limit:
            ch = t[pos]
            prev = t[pos - 1] if pos > 0 else " "
            if ch.isdigit() and (pos == start or not (prev.isdigit() or prev == "-")):
                got, end = _parse_at(t, pos, only13=False)
                if got:
                    _add(got, True, pos, end, km.start())
                    pos = max(end, pos + 1)
                    continue
                pos = max(end, pos + 1)
            else:
                pos += 1
    pos = 0
    n = len(t)
    while pos < n:
        if t[pos].isdigit() and not (pos > 0 and (t[pos - 1].isdigit() or t[pos - 1] == "-")):
            got, end = _parse_at(t, pos, only13=True)
            if got:
                _add(got, False, pos, end, None)
                pos = max(end, pos + 1)
                continue
        pos += 1
    return sorted(found.values(), key=lambda d: d["pos"])


def find_isbns(text: str, *, require_keyword: bool = False) -> list[str]:
    """Unique ISBN-13 strings in order of first appearance.

    With ``require_keyword`` only numbers starting within 25 characters after "ISBN" or "书号".
    """
    return [d["isbn"] for d in find_isbns_detail(text) if d["keyword"] or not require_keyword]


# --- context, qualifier class, volume

_MARKER_RE = re.compile(
    r"copyright|©|\(c\)|all rights reserved|版权所有|版权|图书在版编目|出版发行|出版社|印刷|printed in|"
    r"published by|publisher|first (?:published|edition|printing)|library of congress|british library|"
    r"责任编辑|版次|印次|开本|定价|cataloguing|cataloging|reprinted|\bpress\b|ISBN",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://|www\.|\.com\b|\.org\b|doi\.org|\.edu\b", re.IGNORECASE)
_REF_RE = re.compile(r"\[\d{1,3}\]|et al\.|pp\.\s*\d|references|bibliography|参考文献", re.IGNORECASE)
_AD_RE = re.compile(
    r"also available|other titles|other books|related titles|more titles|in this series|from the same author|"
    r"相关图书|同类图书|丛书目录|配套教材|配套|推荐阅读|新书|already published|books by",
    re.IGNORECASE,
)


def count_markers(page_text: str) -> int:
    """Number of distinct copyright-page markers on a page (ISBN itself counts once)."""
    t = _prep(page_text or "")
    return len({m.group(0).lower() for m in _MARKER_RE.finditer(t)})


_HARD_RE = re.compile(
    r"copyright|©|\(c\)|all rights reserved|版权所有|图书在版编目|library of congress|printed in", re.IGNORECASE
)


def isbn_context(
    before: str, after: str, *, keyword: bool, markers: int, edge_page: bool, back_no_hard: bool = False
) -> str | None:
    """copyright | ad | reference | url | barcode | None."""
    if back_no_hard:
        return "reference"
    near = before[-40:] + "|" + after[:15]
    if markers < 3 and _URL_RE.search(near):
        return "url"
    if markers < 2 and _REF_RE.search(before[-100:] + after[:60]):
        return "reference"
    if markers >= 2:
        return "copyright"
    if _AD_RE.search(before[-150:] + after[:150]):
        return "ad"
    if markers >= 1:
        return "copyright"
    if not keyword and edge_page:
        return "barcode"
    return None


def qualifier_class(q: str | None) -> str:
    """hc | pbk | print | ise | ebook | volume | other | none."""
    if not q:
        return "none"
    s = re.sub(r"[()\[\]（）]", "", q.lower()).replace(" isbn", "").strip()
    if s == "e-isbn":
        return "ebook"
    if re.fullmatch(r"hc|hbk|hardback|hardcover|hard cover|cloth|-?h", s):
        return "hc"
    if re.fullmatch(r"pbk|pb|paperback|softcover|-?p", s):
        return "pbk"
    if s == "print":
        return "print"
    if s == "ise":
        return "ise"
    if re.fullmatch(r"(?:boxed )?set|for the set|series|套装|全集", s):
        return "set"
    if re.fullmatch(r"e-?|e-?book|e-?pdf|epub|obook|pdf|e", s):
        return "ebook"
    if re.match(r"v\.|vol|volume", s):
        return "volume"
    return "other"


_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_int(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s.startswith("十") and len(s) == 2 and s[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[s[1]]
    if len(s) == 2 and s[1] == "十" and s[0] in _CN_DIGITS:
        return 10 * _CN_DIGITS[s[0]]
    if len(s) == 3 and s[1] == "十" and s[0] in _CN_DIGITS and s[2] in _CN_DIGITS:
        return 10 * _CN_DIGITS[s[0]] + _CN_DIGITS[s[2]]
    if len(s) == 1 and s in _CN_DIGITS:
        return _CN_DIGITS[s]
    return None


def _vol_norm(raw: str) -> str | None:
    r = raw.strip().lower()
    if re.fullmatch(r"\d+[a-z]", r):
        return r.upper()
    if r.isdigit():
        return str(int(r))
    if r in _ROMAN:
        return str(_ROMAN[r])
    n = _cn_int(raw)
    return str(n) if n is not None else None


_VOL_PATTERNS = [
    re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*(?:卷|册|分册)"),
    re.compile(r"\b(?:volume|vol)\.?\s*([0-9]+[A-Za-z]?|[ivx]{1,4})\b", re.IGNORECASE),
    re.compile(r"\bvol([0-9]+)\b", re.IGNORECASE),
    re.compile(r"[(（]\s*(?:v|vol)\.?\s*([0-9]+)\s*[)）]", re.IGNORECASE),
]


def detect_volume(raw_name: str, titles: list[str] | None = None) -> str | None:
    """Volume number (normalised digit string) named by the file name or titles, else None."""
    for s in [raw_name or "", *(titles or [])]:
        s = unicodedata.normalize("NFKC", s or "")
        for rx in _VOL_PATTERNS:
            m = rx.search(s)
            if m:
                v = _vol_norm(m.group(1))
                if v:
                    return v
    return None


def _cand_volume(q: str | None) -> str | None:
    if not q:
        return None
    m = re.search(r"(\d+)", q)
    return str(int(m.group(1))) if m and qualifier_class(q) == "volume" else None


_FORMAT_RANK = {"hc": 0, "pbk": 1, "print": 1, "none": 2, "volume": 2, "other": 2, "ise": 3, "ebook": 4}
_BAD_CONTEXT = {"ad", "reference", "url"}


def select_isbn(
    cands: list[dict[str, Any]], *, volume: str | None = None
) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]], str]:
    """Pick the primary ISBN from occurrence candidates.

    Returns ``(primary or None, alternates, related, reason)``. Rules: (1) a CIP ISBN wins;
    (2) otherwise the anchor is the front page with the most copyright markers (back pages are
    never primary when a front candidate exists; none with markers -> no_anchor, primary None);
    (3) a detected volume must match a volume qualifier, else primary None (ambiguous_volume);
    (4) format order hc > pbk/print > unqualified > ISE > e-book; (5) filename ISBNs not found in
    the text are only used when the text yields nothing.
    """
    alternates: list[dict[str, Any]] = []
    related: list[dict[str, Any]] = []
    seen_rel: set[tuple[str, str]] = set()

    def rel(c: dict[str, Any], reason: str) -> None:
        k = (c["value"], reason)
        if k not in seen_rel:
            seen_rel.add(k)
            related.append({"isbn": c["value"], "reason": reason})

    if not cands:
        return None, alternates, related, "no_isbn"
    sets = [c for c in cands if qualifier_class(c.get("qualifier")) == "set" and not c.get("cip")]
    for c in sets:
        rel(c, "set_isbn")
    cands = [c for c in cands if c not in sets]
    if not cands:
        return None, alternates, related, "no_isbn"
    cip = [c for c in cands if c.get("cip")]
    text_c = [c for c in cands if c.get("page") is not None]
    name_c = [c for c in cands if c.get("page") is None]

    if cip:
        primary = cip[0]["value"]
        done = {primary}
        for c in cands:
            if c["value"] in done:
                continue
            done.add(c["value"])
            if c.get("context") in _BAD_CONTEXT:
                rel(c, c["context"])
            elif c.get("page") is None:
                rel(c, "filename_not_cip")
            elif cip[0].get("page") is not None and c.get("page") == cip[0].get("page"):
                alternates.append({"isbn": c["value"], "qualifier": c.get("qualifier"), "reason": "same_page_as_cip"})
            else:
                rel(c, "other_page")
        return primary, alternates, related, "cip"

    eligible = []
    for c in text_c:
        if c.get("context") in _BAD_CONTEXT:
            rel(c, c["context"])
        else:
            eligible.append(c)
    if not eligible:
        names = list(dict.fromkeys(c["value"] for c in name_c))
        if names:
            for v in names[1:]:
                alternates.append({"isbn": v, "qualifier": None, "reason": "filename_other"})
            return names[0], alternates, related, "filename_only"
        return None, alternates, related, "no_anchor"
    for c in name_c:
        rel(c, "filename_not_in_text")

    front = [c for c in eligible if c.get("where") == "front"]
    pool = front or eligible
    back_only = not front
    for c in eligible:
        if c not in pool:
            rel(c, "back_page")
    # pages offering only e-book numbers do not become the anchor while a print page exists
    anchor_pool = [c for c in pool if qualifier_class(c.get("qualifier")) != "ebook"] or pool
    best_markers = max(c.get("markers", 0) for c in anchor_pool)
    if best_markers <= 0:
        for c in pool:
            rel(c, "no_anchor_page")
        return None, alternates, related, "no_anchor"
    anchor_page = min(c["page"] for c in anchor_pool if c.get("markers", 0) == best_markers)
    on_anchor = [c for c in pool if c["page"] == anchor_page]
    for c in pool:
        if c["page"] != anchor_page:
            rel(c, "other_page")
    suffix = ":back_only" if back_only else ""
    distinct: dict[str, dict[str, Any]] = {}
    for c in on_anchor:
        cur = distinct.get(c["value"])
        if cur is None or (c.get("keyword") and not cur.get("keyword")):
            distinct[c["value"]] = c
    group = list(distinct.values())
    if any(qualifier_class(c.get("qualifier")) != "ebook" for c in group):
        for c in list(group):
            if qualifier_class(c.get("qualifier")) == "ebook":
                alternates.append({"isbn": c["value"], "qualifier": c.get("qualifier"), "reason": "ebook_alternate"})
                group.remove(c)
    vols = {_cand_volume(c.get("qualifier")) for c in group} - {None}
    if len(group) > 1 and (volume or len(vols) >= 2):
        matches = [c for c in group if volume and _cand_volume(c.get("qualifier")) == volume]
        if len(matches) == 1:
            for c in group:
                if c is not matches[0]:
                    rel(c, "other_volume")
            return matches[0]["value"], alternates, related, f"anchor_p{anchor_page}:volume_match{suffix}"
        if volume:  # fall back to a unique volume-qualified number on any other eligible page
            pooled = {c["value"]: c for c in pool if _cand_volume(c.get("qualifier")) == volume}
            if len(pooled) == 1:
                only = next(iter(pooled.values()))
                for c in group:
                    if c["value"] != only["value"]:
                        rel(c, "other_volume")
                return only["value"], alternates, related, f"volume_match_p{only['page']}{suffix}"
        for c in group:
            rel(c, "ambiguous_volume")
        return None, alternates, related, "ambiguous_volume"

    def _rank(c: dict[str, Any]) -> tuple[int, int]:
        return (_FORMAT_RANK.get(qualifier_class(c.get("qualifier")), 2), 0 if c.get("keyword") else 1)

    group.sort(key=_rank)
    top = group[0]
    ties = [c for c in group if _rank(c) == _rank(top)]
    for c in group[1:]:
        alternates.append({"isbn": c["value"], "qualifier": c.get("qualifier"), "reason": "format_alternate"})
    reason = f"anchor_p{anchor_page}:{qualifier_class(top.get('qualifier'))}"
    if len(ties) > 1:
        reason += ":first_of_ties"
    reason += suffix
    return top["value"], alternates, related, reason


# ---------------------------------------------------------------------------- CIP

_CIP_MARK_RE = re.compile(
    r"图\s*书\s*在\s*版\s*编\s*目(?:\s*[(（]\s*C\s*I\s*P\s*[)）])?(?:\s*数\s*据)?"
    r"|C\s*I\s*P\s*[)）]?\s*数\s*据(?!\s*核\s*字)"
)
_CJK_GAP_RE = re.compile(r"(?<=[一-鿿])\s+(?=[一-鿿])")
_PUB_RE = re.compile(
    r"(?P<place>[一-鿿]{1,6}|[A-Za-z][A-Za-z ]{1,19})\s*[:：]\s*"
    r"(?P<pub>[^,，\n:：]{2,40}?)\s*[,，]\s*(?P<year>(?:19|20)\d{2})"
)
_EDITION_TOKEN_RE = re.compile(r"(?:第\s*)?([0-9]+|[一二三四五六七八九十]+)\s*版")
_ROLE_TOK_RE = re.compile(
    r"^(?P<name>.*?)(?P<etal>等)?(?P<role>总主编|副主编|主编|编著|编写|主审|合著|主译|编译|校译|修订|改编|校订|译|著|编)?(?P<etal2>等)?$"
)
_TRANS_ROLES = {"主译", "编译", "校译", "译"}
_REVISER_ROLES = {"修订", "改编", "校订"}


def _split_roles(resp: str) -> dict[str, Any]:
    resp = re.sub(r"[（(][^）)]*[）)]", "", resp)
    authors: list[str] = []
    translators: list[str] = []
    revisers: list[str] = []
    latin: list[str] = []
    et_a = et_t = False
    pending: list[str] = []
    toks: list[str] = []
    for grp in re.split(r"[；;]", resp):
        toks.extend(re.split(r"[、,，]|\s{2,}", grp))
    for tok in toks:
        tok = tok.strip(" .．。")
        if not tok:
            continue
        m = _ROLE_TOK_RE.match(tok)
        name = (m.group("name") or "").strip(" .．。") if m else tok
        role = m.group("role") if m else None
        etal = bool(m and (m.group("etal") or m.group("etal2")))
        if name:
            pending.append(name[:80])
        if role is None and not etal:
            continue
        target_t = role in _TRANS_ROLES
        for nm in pending:
            if re.fullmatch(r"[A-Za-z.\- ']+", nm):
                if nm not in latin:
                    latin.append(nm)
                continue
            lst = translators if target_t else revisers if role in _REVISER_ROLES else authors
            if nm not in lst:
                lst.append(nm)
        pending = []
        if etal:
            if target_t:
                et_t = True
            else:
                et_a = True
    for nm in pending:  # trailing names without a role word are authors
        if re.fullmatch(r"[A-Za-z.\- ']+", nm):
            if nm not in latin:
                latin.append(nm)
        elif nm not in authors:
            authors.append(nm)
    return {
        "authors": authors,
        "translators": translators,
        "revisers": revisers,
        "authors_et_al": et_a,
        "translators_et_al": et_t,
        "authors_latin": latin,
    }


def _edition_num(s: str) -> str | None:
    m = _EDITION_TOKEN_RE.search(s or "")
    if not m:
        return None
    n = _cn_int(m.group(1))
    return str(n) if n is not None else None


_URL_FIELD_RE = re.compile(r"https?://|www\.|\.com\b|\.cn\b", re.IGNORECASE)


def _cip_implausible(d: dict[str, Any]) -> bool:
    """Sanity guard: a field that looks like swallowed body text means the parse is not trusted."""
    fields = [d.get("title"), d.get("publisher"), d.get("edition"), d.get("title_edition")]
    names = list(d.get("authors") or []) + list(d.get("translators") or []) + list(d.get("revisers") or [])
    names += list(d.get("authors_latin") or [])
    if any(isinstance(f, str) and "\n" in f for f in fields + names):
        return True
    if any(isinstance(f, str) and _URL_FIELD_RE.search(f) for f in fields + names):
        return True
    if d.get("title") and len(d["title"]) > 60:
        return True
    if any(len(n) > 20 for n in names):
        return True
    if any(len(n.strip()) <= 1 for n in names):  # English CIP blocks split into single characters
        return True
    return bool(d.get("edition") and len(str(d["edition"])) > 30)


def parse_cip(text: str) -> dict[str, Any] | None:
    """Parse a Chinese CIP block. None when no CIP marker is present.

    Extra keys beyond title/authors/publisher/edition/year/isbn: place (CIP publish place), title_edition, translators,
    authors_et_al, translators_et_al, authors_latin, unparsed (no title could be read).
    """
    if not text:
        return None
    t = _prep(text)
    km = _CIP_MARK_RE.search(t)
    if not km:
        return None
    block = t[km.end() : km.end() + 2500]
    isbns = find_isbns_detail(block)
    isbns.sort(key=lambda d: (not d["keyword"], d["pos"]))
    out: dict[str, Any] = {
        "title": None,
        "authors": [],
        "publisher": None,
        "place": None,
        "edition": None,
        "year": None,
        "isbn": isbns[0]["isbn"] if isbns else None,
        "title_edition": None,
        "translators": [],
        "revisers": [],
        "authors_et_al": False,
        "translators_et_al": False,
        "authors_latin": [],
        "unparsed": False,
        "edition_conflict": False,
    }
    flat = re.sub(r"[ \t]*\n[ \t]*", "\n", block).strip("\n ")
    pm = _PUB_RE.search(flat)
    if pm:
        out["publisher"] = _CJK_GAP_RE.sub("", pm.group("pub").strip())[:80] or None
        out["year"] = pm.group("year")
        place = _CJK_GAP_RE.sub("", pm.group("place").strip())
        ps = pm.start("place")
        if len(place) == 1 and "一" <= place <= "鿿" and ps >= 2 and flat[ps - 1] == "\n" and "一" <= flat[ps - 2] <= "鿿":
            place = flat[ps - 2] + place  # a two-character city broken over a line end ("北\n京：")
        out["place"] = place[:40] or None
    slash = flat.find("/")
    title_raw: str | None = None
    resp_part = ""
    if slash > 0 and (pm is None or slash < pm.start()):
        title_raw = flat[:slash]
        end = pm.start("place") if pm else min(len(flat), slash + 200)
        resp_part = flat[slash + 1 : end]
    elif pm:  # multi-line layout without "/": title line, then responsibility line(s)
        lines = [ln.strip() for ln in flat[: pm.start("place")].split("\n") if ln.strip()]
        lines = [ln for ln in lines if not re.search(r"ISBN|数据|核字", ln)]
        if lines:
            title_raw = lines[0]
            resp_part = " ".join(lines[1:])
    if title_raw:
        title = _CJK_GAP_RE.sub("", re.sub(r"\s+", " ", title_raw)).strip(" .．。\n")
        title = re.sub(r"^\W*数据\s*", "", title)
        tm = re.match(r"^(.*?)\s*[:：]\s*(第\s*(?:[0-9]+|[一二三四五六七八九十]+)\s*版)$", title)
        if tm:
            title = tm.group(1).strip()
            out["title_edition"] = _edition_num(tm.group(2))
        out["title"] = title[:200] or None
    guarded = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", "\x01", resp_part)
    pieces = [p.strip().replace("\x01", "-") for p in re.split(r"-+", guarded)]
    pieces = [p for p in pieces if p.strip(" .．。")]
    if pieces:
        resp = pieces[0]
        for extra in pieces[1:]:
            ed = _edition_num(extra)
            if ed and out["edition"] is None and re.search(r"版", extra):
                out["edition"] = ed
        em = re.search(r"[.．。]?\s*(?:第\s*)?(?:[0-9]+|[一二三四五六七八九十]+)\s*版\s*[.．。]?\s*$", resp)
        if em:  # edition glued to the responsibility statement when there is no dash
            if out["edition"] is None:
                out["edition"] = _edition_num(em.group(0))
            resp = resp[: em.start()]
        out.update(_split_roles(_CJK_GAP_RE.sub("", resp)))
    if out["edition"] is None:
        out["edition"] = out["title_edition"]
    elif out["title_edition"] is not None and out["title_edition"] != out["edition"]:
        out["edition_conflict"] = True
    if not (out["title"] or out["authors"] or out["publisher"] or out["year"]):
        out["unparsed"] = True
    if _cip_implausible(out):
        out["unparsed"] = True
    return out


# ---------------------------------------------------------------------------- DOI

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+", re.IGNORECASE)
_DOI_JOIN_RE = re.compile(r"(10\.\d{4,9}/\S*?)([.\-/])[ \t]*\n[ \t]*(\S+)", re.IGNORECASE)
_DOI_SUPP_RE = re.compile(r"/-/dcsupplemental.*$", re.IGNORECASE)
_DOI_LABEL_RE = re.compile(r"(?:doi\s*[:：]?\s*|doi\.org/|dx\.doi\.org/)$", re.IGNORECASE)
_PREPRINT_PREFIXES = ("10.1101/", "10.48550/", "10.21203/", "10.20944/", "10.2139/", "10.31219/", "10.31234/")


def _doi_join(m: re.Match[str]) -> str:
    """Rejoin a DOI broken at a line end, never gluing a following word."""
    head, end, tok = m.group(1), m.group(2), m.group(3)
    ok = False
    if end == "." and re.fullmatch(r"\d+(?:[.\-]\d+)*[.,;]?", tok):
        ok = True
    elif end in "-/" and re.match(r"[A-Za-z0-9]", tok) and re.search(r"\d", tok):
        ok = True
    return head + end + tok if ok else m.group(0)


def _doi_text(text: str) -> str:
    t = _prep(text or "")
    for _ in range(4):  # chained breaks
        n = _DOI_JOIN_RE.sub(_doi_join, t)
        if n == t:
            break
        t = n
    return t


def _doi_matches(text: str) -> list[tuple[str, bool]]:
    t = _doi_text(text)
    out: list[tuple[str, bool]] = []
    for m in _DOI_RE.finditer(t):
        d = _DOI_SUPP_RE.sub("", m.group(0).rstrip(".,;:)]}>'\"").lower()).rstrip(".,;:-/")
        if len(d) <= 9:
            continue
        labeled = bool(_DOI_LABEL_RE.search(t[max(0, m.start() - 14) : m.start()]))
        out.append((d, labeled))
    return out


def find_dois(text: str) -> list[str]:
    """DOIs in order of appearance, lowercase, trailing punctuation stripped, unique."""
    out: list[str] = []
    for d, _ in _doi_matches(text):
        if d not in out:
            out.append(d)
    return out


def select_dois(
    meta_text: str, pages_text: list[str], source: str = "text_layer"
) -> tuple[str | None, list[dict[str, Any]]]:
    """Rank DOIs: pdf metadata > labeled page-1 > first page-1 > later pages. Returns (primary, cands)."""
    raw: list[dict[str, Any]] = []
    for d, _ in _doi_matches(meta_text or ""):
        raw.append({"value": d, "source": "pdf_metadata", "page": None, "labeled": True, "rank": 0})
    for pi, ptxt in enumerate(pages_text[:3]):
        for d, lab in _doi_matches(ptxt):
            rank = (1 if lab else 2) if pi == 0 else (3 if lab else 4)
            raw.append({"value": d, "source": source, "page": pi, "labeled": lab, "rank": rank})
    vals = {c["value"] for c in raw}
    for c in raw:  # drop a trailing supplement suffix (ds1, ds2 ...)
        m = re.search(r"(?<=[a-z0-9])ds\d+$", c["value"])
        if m:
            base = c["value"][: m.start()]
            if base and (base in vals or base.startswith("10.1172/jci")):
                c["value"] = base
    vals = {c["value"] for c in raw}
    keep = [c for c in raw if not any(v != c["value"] and v.startswith(c["value"]) for v in vals)]
    nonpre = [c for c in keep if not c["value"].startswith(_PREPRINT_PREFIXES)]
    if nonpre:
        keep = nonpre
    best: dict[str, dict[str, Any]] = {}
    for c in keep:
        cur = best.get(c["value"])
        if cur is None or c["rank"] < cur["rank"]:
            best[c["value"]] = c
    ordered = sorted(best.values(), key=lambda c: c["rank"])
    for c in ordered:
        c["confidence"] = "high" if c["rank"] <= 1 else "medium" if c["rank"] == 2 else "low"
        del c["rank"]
    primary = ordered[0]["value"] if ordered else None
    if ordered and len(ordered) > 1 and ordered[0]["confidence"] == "low" and (ordered[0]["page"] or 0) >= 1:
        primary = None  # a lone low-confidence later-page DOI among others is likely a cited reference
    return primary, ordered[:5]


# ---------------------------------------------------------------------------- file names

_EXT_RE = re.compile(r"\.(pdf|md|txt|docx?|pptx?|epub|djvu|tex)$", re.IGNORECASE)
# The top-level domain must be lower case, so "J.Smith" and "ASP.NET" are not host names.
_HOST = r"(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]{2,}\.[a-z]{2,6}"
_COPY_SOURCE = rf"{_HOST}(?:\s*[,，、;；]\s*{_HOST})*|(?i:[a-z0-9-]+library|[a-z0-9]-lib)"
_COPY_SOURCE_RE = re.compile(_COPY_SOURCE)
_COPY_SOURCE_TAIL_RE = re.compile(rf"\s*[（(]\s*(?:{_COPY_SOURCE})\s*[)）]$")
_ORD_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
    "eighth": 8, "ninth": 9, "tenth": 10,
}
_EDITION_RES = [
    re.compile(r"[（(]\s*第\s*([0-9]+|[一二三四五六七八九十]+)\s*版\s*[）)]"),
    re.compile(r"第\s*([0-9]+|[一二三四五六七八九十]+)\s*版"),
    re.compile(
        r"[\s,，_\-]*[(\[]?\s*\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th))"
        r"\s+ed(?:ition|\.)?\b\.?\s*[)\]]?",
        re.IGNORECASE,
    ),
]
_PAREN_TAIL_RE = re.compile(r"\s*[（(]([^()（）]{2,80})[)）]\s*$")
_ZOTERO_RE = re.compile(
    r"^(?P<a>.+?)\s*(?:等|et al\.?)\s*-\s*(?P<y>(?:19|20)\d{2})\s*-\s*(?P<t>.+)$", re.IGNORECASE
)
_AUTHOR_SPLIT_STOP = re.compile(
    r"^(part|vol|volume|chapter|ch|lecture|notes?|solutions?|manual|draft|edition|appendix|selected|vs?)\b", re.IGNORECASE
)
_RESP_SUFFIX_RE = re.compile(r"(?:主编|总主编|副主编|编写|主审|主译|合著|著|编|译|等)+$")


def _edition_of(m: re.Match[str]) -> str:
    raw = next(g for g in m.groups() if g)
    low = raw.lower()
    if low in _ORD_WORDS:
        return str(_ORD_WORDS[low])
    dm = re.match(r"(\d+)", low)
    if dm and not low.isdigit():
        return dm.group(1)
    n = _cn_int(raw)
    return str(n) if n is not None else raw


def names_copy_source(text: str) -> bool:
    """True when ``text`` only says where a copy was downloaded: host names, or one word such as
    ``x-library``. ``British Library`` and ``J.Smith`` are not sources."""
    return bool(_COPY_SOURCE_RE.fullmatch(text.strip()))


def _strip_suffixes(s: str) -> str:
    # A reference manager builds the name from the paper's own title, so a host name at its end
    # ("... (Booking.com)") belongs to the title.
    from_reference_manager = bool(_ZOTERO_RE.match(s))
    while True:
        prev = s
        if not from_reference_manager:
            s = _COPY_SOURCE_TAIL_RE.sub("", s).strip()
        s = re.sub(r"\s*\(\d{1,2}\)$", "", s)
        s = re.sub(r"_origin$", "", s)
        s = re.sub(r"_\d{6}_\d{6}$", "", s)
        s = re.sub(r"_(?=[0-9a-f]*\d)[0-9a-f]{8}$", "", s)
        s = s.rstrip(" _")
        if s == prev:
            return s


def _clean_filename_full(name: str) -> dict[str, Any]:
    s = os.path.basename(unicodedata.normalize("NFC", name or "")).strip()
    s = _EXT_RE.sub("", s)
    s = _strip_suffixes(s)
    author: str | None = None
    edition: str | None = None
    ordinal: int | None = None
    year: str | None = None
    publisher: str | None = None
    zm = _ZOTERO_RE.match(s)
    if zm:
        author = zm.group("a").strip() or None
        year = zm.group("y")
        s = zm.group("t").strip()
    elif " -- " in s:
        parts = [p.strip() for p in s.split(" -- ")]
        s = parts[0]
        if len(parts) > 1 and parts[1]:
            first = re.split(r"[;；]", parts[1])[0].strip()
            author = _RESP_SUFFIX_RE.sub("", first).strip() or None
    else:
        up = s.split("_")
        if len(up) == 3 and _CJK_RE.search(up[0]) and len(up[0]) <= 8 and "出版" in up[2] and " " not in up[0]:
            author, s, publisher = up[0], up[1], up[2]
    om = re.match(r"^\s*(\d{1,3})[.．、](?=\s|[一-鿿])\s*", s)
    if om:
        ordinal = int(om.group(1))
        s = s[om.end() :]
    for rx in _EDITION_RES:
        em = rx.search(s)
        if em:
            edition = _edition_of(em)
            s = (s[: em.start()] + " " + s[em.end() :]).strip()
            break
    if zm is None:  # the source mark can stand before the edition
        s = _COPY_SOURCE_TAIL_RE.sub("", s)
    s = re.sub(r"\s*[（(]\d{6,8}[)）]", "", s)
    if author is None and s.count(" - ") == 1:
        left, right = (p.strip() for p in s.split(" - "))
        if (
            left
            and 3 <= len(right) <= 80
            and not re.search(r"\d", right)
            and re.match(r"[A-ZЀ-Я]", right)
            and not _AUTHOR_SPLIT_STOP.match(right)
        ):
            s, author = left, right
    pm = _PAREN_TAIL_RE.search(s)
    if pm and not re.search(r"\d", pm.group(1)) and author is None:
        author = pm.group(1).strip()
        s = s[: pm.start()].strip()
    if " " not in s and "_" in s:
        s = s.replace("_", " ")
    s = re.sub(r"\s+", " ", s).strip(" -_.,")
    return {
        "title": s,
        "author": author or None,
        "edition": edition,
        "ordinal": ordinal,
        "year": year,
        "publisher": publisher,
    }


def clean_filename(name: str) -> dict[str, Any]:
    """Clean a source file name to ``{title, author, edition, ordinal}``."""
    d = _clean_filename_full(name)
    return {k: d[k] for k in ("title", "author", "edition", "ordinal")}


def clean_filename_extra(name: str) -> dict[str, Any]:
    """Like :func:`clean_filename` plus ``year`` and ``publisher`` when the name carries them."""
    return _clean_filename_full(name)


# ---------------------------------------------------------------------------- PDF metadata

_PLACEHOLDERS = {
    "untitled", "title", "无标题", "未命名", "document", "unknown", "none", "null", "new document",
    "doc", "presentation", "slide", "slides", "book", "pdf", "scan", "scanned", "scanned document",
}
_PLACEHOLDER_SUBSTR = ("front material", "new output", "djvu document", "datasheet search site", "alldatasheet")
_JUNK_PREFIXES = (
    "microsoft word", "microsoft excel", "microsoft powerpoint", "powerpoint presentation",
    "tex output", "latex", "dvips", "adobe", "pdfcreator", "untitled", "acrobat", "印刷",
)
_FILE_EXT_RE = re.compile(r"\.(pdf|docx?|pptx?|xlsx?|tex|dvi|ps|indd|md|txt|qxd|rtf|odt)$", re.IGNORECASE)
_CJK_RE = re.compile(r"[一-鿿]")
_URLISH_RE = re.compile(
    r"https?://|www\.|^[\w\-]+(?:\.[\w\-]+)*\.(?:com|org|net|edu|cn|io|gov|info)(?:/\S*)?$", re.IGNORECASE
)


def _pathlike(s: str) -> bool:
    if re.match(r"^(?:[A-Za-z]:[\\/]|/|\\\\|~|\.{1,2}/)", s):
        return True
    if "\\" in s and " " not in s:
        return True
    if "\\" in s and re.search(r"\.\w{2,4}$", s):
        return True
    if re.search(r"[\w\-]+/[\w\-]+\.\w{2,4}$", s):
        return True
    return " " not in s and s.count("/") >= 2


def usable_pdf_title(t: Any) -> str | None:
    """Return the stripped PDF metadata title if it looks like a real title, else None."""
    if not isinstance(t, str):
        return None
    s = re.sub(r"\s+", " ", html.unescape(t)).strip()
    if not s:
        return None
    low = s.lower()
    if low in _PLACEHOLDERS or low.startswith(_JUNK_PREFIXES) or any(x in low for x in _PLACEHOLDER_SUBSTR):
        return None
    if _FILE_EXT_RE.search(s) or _pathlike(s) or low.endswith("_origin") or low.endswith(".book"):
        return None
    if re.search(r"ebook-lib$", low) or s.startswith("<") or re.search(r"\d+\.\.\d+", s):
        return None
    if _URLISH_RE.search(s):
        return None
    if not re.search(r"[A-Za-z一-鿿]", s):
        return None
    cjk = bool(_CJK_RE.search(s))
    if len(s) < (2 if cjk else 3):
        return None
    if " " not in s and re.fullmatch(r"[A-Za-z0-9_\-.]+", s) and re.search(r"\d", s) and re.search("[A-Za-z]", s):
        return None  # single ASCII token mixing letters and digits: an internal id
    if re.fullmatch(r"[0-9a-f\s\-_]{12,}", low) and re.search(r"\d", low):
        return None
    return s


# ---------------------------------------------------------------------------- classification

_KIND_MAP = {
    "textbook": "book",
    "exam_prep": "book",
    "paper": "paper",
    "literature": "paper",
    "manual": "manual",
}
_VENDOR_NAME_RE = re.compile(r"^(?:ds|ug|pg|xapp|wp)\d{2,4}\b", re.IGNORECASE)


def classify_document_detail(doc: dict[str, Any]) -> tuple[str, str | None]:
    """``(kind, subkind)``; subkind is ``contest`` or ``syllabus`` for the other kind."""
    doc = doc or {}
    tags = doc.get("tags") or []
    sk = str(doc.get("source_kind") or "")
    if sk == "note" or "笔记" in tags:
        return "note", None
    name = os.path.basename(str(doc.get("raw_name") or doc.get("source_path") or ""))
    name = re.sub(r"^[0-9a-f\-]{36}[_\-]*", "", name)
    kind: str
    sub: str | None = None
    if sk in _KIND_MAP:
        kind = _KIND_MAP[sk]
    elif sk == "contest":
        kind, sub = "other", "contest"
    elif sk in ("curriculum", "syllabus"):
        kind, sub = "other", "syllabus"
    else:
        kind = "other"
    if kind in ("book", "other") and sub is None and _VENDOR_NAME_RE.match(name):
        kind = "manual"
    return kind, sub


def classify_document(doc: dict[str, Any]) -> str:
    """kb_plan document -> ``note`` | ``book`` | ``paper`` | ``manual`` | ``other``."""
    return classify_document_detail(doc)[0]


# ---------------------------------------------------------------------------- manuals

_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
_DOCNUMS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<![A-Za-z0-9])(DS|UG|PG|XAPP|WP)[\s_\-]?(\d{2,4})(?!\d)", re.IGNORECASE), "Xilinx/AMD"),
    (re.compile(r"\b(SL[A-Z]{2}\d{3}[A-Z]?)\b"), "Texas Instruments"),
    (re.compile(r"\b(IHI|DDI|DEN)\s?(\d{4}[A-Z]?)\b"), "Arm"),
    (re.compile(r"\bIEEE\s+Std\s+([\d.]+-\d{4})", re.IGNORECASE), "IEEE"),
    (re.compile(r"(?<![\d.])(802\.\d+[a-z]*-\d{4})\b"), "IEEE"),
]
_REV_RES = [
    re.compile(r"\((v\d+(?:\.\d+)*)\)"),
    re.compile(r"(?<![\w.])(v\d+(?:\.\d+)+)(?![\w.])"),
    re.compile(r"\b(?:Rev|REV)(?:ision|ISION)?\.?\s+([A-M]|\d+(?:\.\d+)*)(?![\w.])"),
    re.compile(r"\b(R20\d\d[ab])\b"),
    re.compile(r"\b[Vv]ersion\s+(\d+(?:\.\d+)+)(?![\w.])"),
]
_DATE_RES = [
    re.compile(rf"\b((?:{_MONTHS})[a-z]*\.?\s+(?:\d{{1,2}},\s*)?(?:19|20)\d{{2}})\b"),
    re.compile(r"\b((?:19|20)\d{2}-\d{2}-\d{2})\b"),
]
_VENDORS = [
    "Xilinx", "AMD", "Texas Instruments", "STMicroelectronics", "Microchip", "Analog Devices", "NXP",
    "Infineon", "Maxim Integrated", "Renesas", "Intel", "Altera", "Lattice", "ON Semiconductor", "Nexperia", "Arm", "Espressif",
]
_VENDOR_BY_PREFIX = [
    (re.compile(r"^(?:ds|ug|pg|xapp|wp)\d{2,4}", re.IGNORECASE), "Xilinx"),
    (re.compile(r"^(?:sl[a-z]{2}\d{3}|mspm0|tms|lm\d|ads\d|tps\d)", re.IGNORECASE), "Texas Instruments"),
    (re.compile(r"^(?:ihi|ddi|den)\d{4}", re.IGNORECASE), "Arm"),
    (re.compile(r"^(?:stm32|rm0|um\d{4}|an\d{4}|ds\d{5})", re.IGNORECASE), "STMicroelectronics"),
    (re.compile(r"^(?:802\.|ieee)", re.IGNORECASE), "IEEE"),
    (re.compile(r"^max\d{3,5}", re.IGNORECASE), "Maxim Integrated"),
]
_COPY_RE = re.compile(r"(?:©|\(c\)|copyright)[^\n]{0,60}", re.IGNORECASE)


def _manual_subkind(doc_number: str | None, raw_name: str) -> str:
    n = (doc_number or "").lower()
    m = re.match(r"(ds|ug|pg|xapp|wp)\d", n)
    if m:
        return m.group(1)
    if n.startswith("ieee"):
        return "std"
    if re.search(r"data[\s_\-]?sheet", raw_name or "", re.IGNORECASE):
        return "datasheet"
    return "manual"


def extract_manual_fields(raw_name: str, text: str) -> dict[str, Any]:
    """Vendor document fields ``doc_number``, ``revision``, ``vendor``, ``doc_date`` (candidates).

    The file name is preferred (medium confidence); the first-page text is the fallback (low).
    """
    out: dict[str, Any] = {}
    name = _prep(os.path.basename(raw_name or ""))
    body = _prep(text or "")
    for src, hay, conf in (("filename", name, "medium"), ("text_layer", body, "low")):
        if "doc_number" in out:
            break
        for rx, vend in _DOCNUMS:
            m = rx.search(hay)
            if m:
                g = [x for x in m.groups() if x]
                val = (g[0].upper() + g[1]) if len(g) > 1 and vend in ("Xilinx/AMD", "Arm") else (g[0] if g else m.group(0))
                if vend == "IEEE":
                    val = "IEEE Std " + g[0]
                out["doc_number"] = {"value": val[:60], "source": src, "confidence": conf}
                break
    for src, hay, conf in (("filename", name, "medium"), ("text_layer", body, "low")):
        for rx in _REV_RES:
            m = rx.search(hay)
            if m:
                out["revision"] = {"value": m.group(1)[:30], "source": src, "confidence": conf}
                break
        if "revision" in out:
            break
    for src, hay, conf in (("filename", name, "medium"), ("text_layer", body, "low")):
        for rx in _DATE_RES:
            m = rx.search(hay)
            if m:
                out["doc_date"] = {"value": m.group(1)[:30], "source": src, "confidence": conf}
                break
        if "doc_date" in out:
            break
    stem = name.lower()
    for rx, vend in _VENDOR_BY_PREFIX:
        if rx.match(stem):
            out["vendor"] = {"value": vend, "source": "filename_prefix", "confidence": "medium"}
            break
    if "vendor" not in out:
        for line in body.split("\n")[:80]:  # explicit copyright line or a bare brand line
            ls = line.strip()
            cand = _COPY_RE.findall(ls)
            for v in _VENDORS:
                if (cand and any(re.search(rf"\b{re.escape(v)}\b", c0, re.IGNORECASE) for c0 in cand)) or ls.lower() == v.lower():
                    out["vendor"] = {"value": v, "source": "text_layer", "confidence": "low"}
                    break
            if "vendor" in out:
                break
    out["subkind"] = _manual_subkind(out.get("doc_number", {}).get("value"), raw_name)
    return out


# ---------------------------------------------------------------------------- Chinese paper first page


def parse_cn_first_page(text: str) -> dict[str, Any]:
    """Best-effort journal, year, volume, issue, pages of a Chinese paper's first page."""
    t = _prep(text or "")
    out: dict[str, Any] = {}
    m = re.search(r"((?:19|20)\d{2})\s*年\s*(?:第\s*)?(\d+)\s*卷\s*(?:第\s*)?(\d+)\s*期", t)
    if m:
        out.update(year=m.group(1), volume=m.group(2), issue=m.group(3))
    else:
        m = re.search(r"((?:19|20)\d{2})\s*[,，]\s*(\d+)\s*\(\s*(\d+)\s*\)\s*[:：]\s*(\d+(?:-\d+)?)", t)
        if m:
            out.update(year=m.group(1), volume=m.group(2), issue=m.group(3), pages=m.group(4))
    if "pages" not in out:
        pm = re.search(r"(?:页码|第\s*)?\b(\d{1,5})\s*-\s*(\d{1,5})\s*页", t)
        if pm:
            out["pages"] = f"{pm.group(1)}-{pm.group(2)}"
    jm = re.search(r"([一-鿿]{2,20}(?:学报|杂志|期刊|研究|医学|科学)[一-鿿]{0,6})", t[:1500])
    if jm:
        out["journal"] = jm.group(1)[:40]
    return _cap(out)


# ---------------------------------------------------------------------------- reusable core


def _page_ranges(n: int, front: int, back: int) -> tuple[list[int], list[int]]:
    f = list(range(min(front, n)))
    b = [i for i in range(max(n - back, 0), n) if i >= len(f)]
    return f, b


def _ocr_page_texts(ocr_pages: list[list[dict[str, Any]]] | None) -> list[str] | None:
    if not ocr_pages:
        return None
    return ["\n".join(str(e.get("content") or "") for e in (els or []) if isinstance(e, dict)) for els in ocr_pages]


def _title_consistent(title: str, raw_title: str) -> bool:
    ty = set(re.findall(r"(?:19|20)\d{2}", title))
    fy = set(re.findall(r"(?:19|20)\d{2}", raw_title))
    if ty and fy:
        return bool(ty & fy)
    a = re.sub(r"\W+", "", title.lower())
    b = re.sub(r"\W+", "", raw_title.lower())
    return bool(a and b and (a in b or b in a))


def _scan_isbns(
    pages: list[str], idxs: list[tuple[int, str]], n: int, source: str, occ: dict[tuple[str, int], dict[str, Any]]
) -> None:
    for idx, where in idxs:
        text = pages[idx] if idx < len(pages) else ""
        if not text.strip():
            continue
        markers = count_markers(text)
        edge = idx < 2 or idx >= n - 2
        for d in find_isbns_detail(text):
            back_no_hard = where == "back" and not _HARD_RE.search(_prep(text))
            ctx = isbn_context(
                d["before"], d["after"], keyword=d["keyword"], markers=markers, edge_page=edge, back_no_hard=back_no_hard
            )
            key = (d["isbn"], idx)
            cur = occ.get(key)
            if cur is not None:
                if source not in cur["sources"]:
                    cur["sources"].append(source)
                continue
            occ[key] = {
                "value": d["isbn"],
                "source": source,
                "sources": [source],
                "page": idx,
                "where": where,
                "keyword": d["keyword"],
                "qualifier": d["qualifier"],
                "context": ctx,
                "markers": markers,
                "volume": _cand_volume(d["qualifier"]),
                "cip": False,
            }


def _confidence(o: dict[str, Any]) -> str:
    ctx = o.get("context")
    if ctx in _BAD_CONTEXT or ctx == "barcode":
        return "low"
    if "filename" in o["sources"] and len(o["sources"]) > 1:
        return "high"
    if o.get("cip"):
        return "high"
    if o["page"] is None:
        return "medium"
    if o["keyword"]:
        return "high" if o["markers"] >= 1 else "medium"
    return "medium" if o["markers"] >= 2 else "low"


def extract_candidates(
    *,
    kind: str,
    raw_name: str,
    text_pages: list[str] | None = None,
    ocr_pages: list[list[dict[str, Any]]] | None = None,
    pdf_meta: dict[str, Any] | None = None,
    front: int = 25,
    back: int = 8,
) -> dict[str, Any]:
    """Offline candidates for one document.

    ``text_pages`` and ``ocr_pages`` are index-aligned full page lists (pages not needed may be
    empty strings / empty lists); this function slices the first ``front`` and last ``back`` pages
    itself so every candidate ``page`` is the real 0-based page index. ``ocr_pages`` use the
    structured-OCR element format ``{category, content, bbox}``.
    Returns a dict with ``candidates``, ``isbn_primary``, ``isbn_alternates``, ``isbn_related``,
    ``isbn_selection_reason``, ``doi_primary``, ``volume``, ``language``, ``review``, ...
    Papers and notes get no ISBN or CIP work on any path.
    """
    fn = _clean_filename_full(raw_name)
    c: dict[str, Any] = {}
    out: dict[str, Any] = {"candidates": c, "review": []}
    if fn["title"]:
        c["filename_title"] = [{"value": fn["title"], "source": "filename", "confidence": "low"}]
    for key, label in (("author", "filename_author"), ("edition", "filename_edition"),
                       ("year", "filename_year"), ("publisher", "filename_publisher")):
        if fn[key]:
            c[label] = [{"value": fn[key], "source": "filename", "confidence": "low"}]
    if fn["ordinal"] is not None:
        out["ordinal"] = fn["ordinal"]
    if kind == "note":
        out["citation_label"] = f"{fn['title']}（笔记）"[:CAP]
        out["language"] = "zh" if _CJK_RE.search(fn["title"]) else "en"
        return _finish(out)

    tp = list(text_pages or [])
    op = _ocr_page_texts(ocr_pages)
    n = max(len(tp), len(op or []))
    out["page_count"] = n
    f_idx, b_idx = _page_ranges(n, front, back)
    idxs = [(i, "front") for i in f_idx] + [(i, "back") for i in b_idx]
    front_text = "\n".join(tp[i] for i in f_idx if i < len(tp))
    out["text_layer_empty"] = len(front_text.strip()) < 200
    meta = pdf_meta or {}

    # --- PDF metadata
    t = usable_pdf_title(meta.get("title"))
    if t:
        conf = "medium"
        if kind == "other" and not _title_consistent(t, fn["title"]):
            conf = "low"
        c["pdf_title"] = [{"value": t, "source": "pdf_metadata", "confidence": conf}]
    a = str(meta.get("author") or "").strip()
    if a and len(a) >= 2 and a.lower() not in {"unknown", "admin", "administrator", "user", "author"}:
        c["pdf_author"] = [{"value": html.unescape(a), "source": "pdf_metadata", "confidence": "low"}]

    use_isbn = kind != "paper"
    occ: dict[tuple[str, int], dict[str, Any]] = {}
    cip: dict[str, Any] | None = None
    cip_page: int | None = None
    cip_source: str | None = None
    cip_seen = False
    ocr_hits: list[str] = []
    if use_isbn:
        _scan_isbns(tp, idxs, n, "text_layer", occ)

        unparsed_first: dict[str, Any] = {}

        def _find_cip(pages: list[str]) -> tuple[dict[str, Any] | None, int | None, bool]:
            seen = False
            for i, _w in idxs:
                if i >= len(pages) or not pages[i].strip():
                    continue
                d = parse_cip(pages[i])
                if d is None:
                    continue
                seen = True
                if d.get("unparsed") or not d.get("title"):
                    unparsed_first.setdefault("d", {**d, "page": i})
                    continue
                return d, i, True
            return None, None, seen

        cip, cip_page, cip_seen = _find_cip(tp)
        if cip:
            cip_source = "text_layer"
        need_ocr = out["text_layer_empty"] or (not occ and cip is None)
        if op is not None and need_ocr:
            before = {k[0] for k in occ}
            _scan_isbns(op, idxs, n, "ocr", occ)
            if {k[0] for k in occ} - before:
                ocr_hits.append("isbn")
            if cip is None:
                cip, cip_page, seen2 = _find_cip(op)
                cip_seen = cip_seen or seen2
                if cip:
                    cip_source = "ocr"
                    ocr_hits.append("cip")
        if cip:
            c["cip"] = [{**cip, "page": cip_page, "source": cip_source, "confidence": "high"}]
            if cip.get("edition_conflict"):
                out["review"].append("cip_edition_conflict")
            if cip.get("isbn"):
                hit = occ.get((cip["isbn"], cip_page if cip_page is not None else -1))
                if hit:
                    hit["cip"] = True
                    hit["markers"] = max(hit["markers"], 3)
                    hit["context"] = "copyright"
                else:
                    occ[(cip["isbn"], -1)] = {
                        "value": cip["isbn"], "source": cip_source, "sources": [cip_source],
                        "page": cip_page, "where": "front", "keyword": True, "qualifier": None,
                        "context": "copyright", "markers": 3, "volume": None, "cip": True,
                    }
        elif cip_seen:
            out["cip_unparsed"] = True
            out["review"].append("cip_unparsed")
            if unparsed_first:
                c["cip_unparsed"] = [{**unparsed_first["d"], "source": "text_layer", "confidence": "low"}]
        # filename ISBNs: merge with text hits, record both sources
        text_vals = {k[0] for k in occ}
        for d in find_isbns_detail(raw_name):
            if d["isbn"] in text_vals:
                for o in occ.values():
                    if o["value"] == d["isbn"] and "filename" not in o["sources"]:
                        o["sources"].append("filename")
            else:
                occ[(d["isbn"], -2)] = {
                    "value": d["isbn"], "source": "filename", "sources": ["filename"], "page": None,
                    "where": "name", "keyword": d["keyword"], "qualifier": None, "context": None,
                    "markers": 0, "volume": None, "cip": False,
                }
    out["ocr_assisted"] = ocr_hits

    # --- OCR doc_title blocks
    titles: list[str] = []
    if ocr_pages:
        for els in ocr_pages[:5]:
            for e in els or []:
                if isinstance(e, dict) and e.get("category") == "doc_title":
                    tt = str(e.get("content") or "").lstrip("# ").strip().split("\n")[0]
                    if tt and any(ch.isalpha() for ch in tt) and len(tt) >= 2:
                        titles.append(tt)
        if titles:
            c["ocr_title"] = [{"value": x, "source": "ocr_doc_title", "confidence": "low"} for x in dict.fromkeys(titles)][:3]

    # --- ISBN selection
    occs = list(occ.values())
    for o in occs:
        o["confidence"] = _confidence(o)
    if use_isbn:
        vol_titles = [cip["title"]] if cip and cip.get("title") else []
        vol_titles += [x["value"] for x in c.get("pdf_title", [])] + titles[:1]
        volume = detect_volume(raw_name, vol_titles)
        out["volume"] = volume
        primary, alts, related, reason = select_isbn(occs, volume=volume)
        related = [r for r in related if r["isbn"] != primary]
        out["isbn_primary"] = primary
        out["isbn_alternates"] = alts
        out["isbn_related"] = related
        out["isbn_selection_reason"] = reason
        if reason == "ambiguous_volume":
            out["review"].append("isbn_ambiguous_volume")
        elif reason == "no_anchor":
            out["review"].append("isbn_no_anchor")
        if reason.endswith(":back_only"):
            out["review"].append("isbn_back_only")
        if "first_of_ties" in reason:
            out["review"].append("isbn_tie")
        slim = []
        for o in sorted(occs, key=lambda o: (o["value"] != primary, o["page"] is None, o["page"] or 0))[:40]:
            slim.append(dict(o))
        c["isbn"] = slim

    # --- DOI
    meta_text = " ".join(str(v) for v in meta.values() if isinstance(v, str))
    pages_for_doi = [tp[i] if i < len(tp) else "" for i in range(min(3, len(tp)))]
    doi_primary, dois = select_dois(meta_text, pages_for_doi, "text_layer")
    if not dois and op is not None:
        doi_primary, dois = select_dois("", op[:3], "ocr")
        if dois:
            ocr_hits.append("doi")
    out["doi_primary"] = doi_primary
    if doi_primary is None and dois:
        out["review"].append("doi_uncertain")
    if dois:
        c["doi"] = dois

    # --- language
    sample = " ".join(
        [cip["title"] if cip and cip.get("title") else "", fn["title"]]
        + [x["value"] for x in c.get("pdf_title", [])]
        + titles[:1]
    )
    first_page = (tp[0] if tp else "") or (op[0] if op else "")
    if _CJK_RE.search(sample):
        out["language"] = "zh"
    elif re.search(r"[A-Za-z]{3}", sample):
        out["language"] = "en"
    else:
        out["language"] = "other"
    if kind == "paper" and len(_CJK_RE.findall(first_page)) > 50:
        out["language"] = "zh"
        cn = parse_cn_first_page(first_page)
        if cn:
            c["journal_cn"] = [{**cn, "source": "first_page", "confidence": "medium"}]
    if kind == "manual":
        mtxt = "\n".join((tp[i] if i < len(tp) else "") for i in range(min(2, n)))
        if not mtxt.strip() and op:
            mtxt = "\n".join(op[:2])
        for k, v in extract_manual_fields(raw_name, mtxt).items():
            if k == "subkind":
                out["subkind"] = v
            else:
                c[k] = [v]
    return _finish(out)


def _finish(out: dict[str, Any]) -> dict[str, Any]:
    out["candidates"] = _cap(out["candidates"])
    return out
