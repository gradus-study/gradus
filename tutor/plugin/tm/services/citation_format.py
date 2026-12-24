"""按学科与语言格式化文末参考条目（确定性，无模型、无网络）。

`citation_style(bib, discipline)`：中文来源（`language == "zh"` 或书名含 CJK）一律 GB/T 7714；
否则按学科：math→AMS；工程/计算机/通信/电子类→IEEE；医学类→Vancouver；physics→APS；其余→GB/T 7714。
`format_reference(bib, *, style, page=None, loc=None)`：条目正文（不含 `[N]` 前缀）。缺项及其标点整齐省略。
`bib` 为 DeepTutor `doc_meta.json` 的紧凑书目记录（见 BOOK-META 任务单阶段 D）。
手册与其他类（含竞赛题、笔记）从不列作者（pdf_meta 的作者是文件创建者）。
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping

STYLES = ("gbt7714", "ams", "ieee", "vancouver", "aps")
_CJK = re.compile(r"[一-鿿]")
_IEEE = {
    "engineering", "cs", "networking", "electronics", "computer_systems", "embedded", "fpga", "hardware",
    "signal", "software_tools", "ml_optimization", "communication", "通信", "电子",
}
_VANCOUVER = {"medical", "medicine", "medical_chemistry"}
_MAX_AUTHORS = 3

# A standard number only counts in an explicit ``number``/``standard_number`` field.
_STANDARD_NUMBER = re.compile(
    r"^(?!(?:ISBN|ISSN|ARXIV|DOI)\b)"
    r"(?:GB(?:/T|/Z)?|GBZ|GBJ|ISO(?:/IEC)?|IEC|IEEE\s*Std\.?"
    r"|(?:YY|WS|JB|HG|SJ|SY|CJ|JT|TB|AQ|MT|DL|SL|NY|LY|SH|SN|EJ|FZ|YS|CB|MH|GA|HJ|QX|HY|DZ|TY|JR|DA|WW|WH|MZ|DB\d{2})"
    r"(?:/[TZ])?|CECS|JGJ|CJJ|JTG|T/[A-Z]{2,6})"
    r"\s*[A-Z]?\s*\d",
    re.IGNORECASE,
)
_STANDARD_YEAR_DASH = re.compile(
    r"^((?:GB(?:/T|/Z)?|GBZ|GBJ|YY(?:/T)?|WS(?:/T)?)\s*\d+(?:\.\d+)*)\s*[-\u2013\u2014]\s*(\d{4})$",
    re.IGNORECASE,
)
_STANDARD_TAGS = frozenset(
    {"standard", "std", "spec", "specification", "norm", "标准", "国标", "gb", "gb/t", "iso", "iec"}
)

# Preprints are identified by an explicit type, an identifier/DOI prefix, or a container name.
_PREPRINT_TAGS = frozenset(
    {"preprint", "pre-print", "preprint_article", "posted-content", "posted_content", "arxiv", "biorxiv", "medrxiv"}
)
_PREPRINT_CONTAINER = re.compile(r"\b(?:arxiv|biorxiv|medrxiv)\b", re.IGNORECASE)
_ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(.+)$", re.IGNORECASE)
_BIORXIV_DOI = re.compile(r"^10\.1101/", re.IGNORECASE)
_ARXIV_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/([^/?#]+)", re.IGNORECASE)


_PAGE_RE = re.compile(r"^\s*(\d+)(?:\.0+)?\s*(?:[-\u2013\u2014~]\s*\d+(?:\.0+)?)?\s*$")
_DOC_EXTS = "pdf|epub|djvu|md|txt|docx|doc|pptx|html|htm|mobi|azw3|chm"
_EXT_RE = re.compile(r"\.(?:" + _DOC_EXTS + r")$", re.IGNORECASE)


def _int_page(value: Any) -> int | None:
    """Page number: ints, integral floats (49.0, "12.0") and ranges ("12-13" -> 12); else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    m = _PAGE_RE.match(str(value))
    return int(m.group(1)) if m else None


def book_display_name(title: str) -> str:
    """The displayed name of a real book title: only a trailing document extension is stripped
    ("textbook-7.pdf" -> "textbook-7"); "TCP/IP Illustrated", "3 Body Problem" stay unchanged."""
    return _EXT_RE.sub("", str(title or "").strip()).strip()


def src_segment_name(segment: str) -> str:
    """Name from the head segment of a bundle ``src`` (the fallback when there is no title):
    a path loses its directories, a document extension and a leading ordinal ("06. ")."""
    name = str(segment or "").strip()
    if "/" in name:
        name = os.path.basename(name.rstrip("/"))
    name = _EXT_RE.sub("", name)
    return re.sub(r"^\d+[.、\s]+", "", name).strip()


def _has_cjk(text: Any) -> bool:
    return bool(_CJK.search(str(text or "")))


def citation_style(bib: Mapping[str, Any] | None, discipline: str | None) -> str:
    """Citation style key; language first (Chinese sources are always GB/T 7714), then discipline."""
    bib = bib or {}
    if str(bib.get("language") or "").lower().startswith("zh") or _has_cjk(bib.get("title")):
        return "gbt7714"
    d = str(discipline or "").strip().lower()
    if d == "math":
        return "ams"
    if d in _IEEE:
        return "ieee"
    if d in _VANCOUVER or d.startswith("medical:"):
        return "vancouver"
    if d == "physics":
        return "aps"
    return "gbt7714"


# ---------------------------------------------------------------------------- authors

_PARTICLES = {"van", "von", "der", "den", "de", "da", "di", "del", "della", "du", "la", "le", "ter", "ten", "bin", "ibn", "al", "st", "dos", "das"}
_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"}
_INITIAL_WORD = re.compile(r"^(?:[A-Z]\.?){1,3}$|^(?:[A-Z]\.){1,3}[A-Z]?$")


def _initials(given: str) -> list[str]:
    """Initials of a given-name string; a hyphenated name gives one entry such as ``W-S``."""
    spaced = re.sub(r"\.(?=[A-Za-z])", ". ", given.strip())  # "W.Y." -> "W. Y."
    out: list[str] = []
    for tok in spaced.split():
        letters = [p[0].upper() for p in re.split(r"-", tok) if p and p[0].isalpha()]
        if tok.isupper() and "." not in tok and "-" not in tok and 1 < len(tok) <= 3:
            letters_each = [c for c in tok if c.isalpha()]  # "WY" -> W, Y
            out.extend(letters_each)
        elif letters:
            out.append("-".join(letters))
    return out


def _person(author: Any) -> dict[str, Any] | None:
    """``{"full"}`` (CJK or organisation) or ``{"family", "initials", "suffix"}`` from a bib author."""
    if isinstance(author, str):
        author = {"name": author}
    if not isinstance(author, Mapping):
        return None
    family, given, name = (str(author.get(k) or "").strip() for k in ("family", "given", "name"))
    if family or given:
        if _has_cjk(family + given):
            return {"full": (family + given).replace(" ", "")}
        return {"family": family, "initials": _initials(given), "suffix": ""}
    if not name:
        return None
    if author.get("org") or _has_cjk(name):
        return {"full": name}
    suffix = ""
    if "," in name:
        fam, giv = name.split(",", 1)
        giv_words = giv.split()
        if giv_words and giv_words[-1].lower() in _SUFFIXES:
            suffix = giv_words.pop()
        return {"family": fam.strip(), "initials": _initials(" ".join(giv_words)), "suffix": suffix}
    words = name.split()
    if len(words) > 1 and words[-1].lower() in _SUFFIXES:
        suffix = words.pop()
    if len(words) > 2 and all(_INITIAL_WORD.match(w) for w in words[1:]) and not _INITIAL_WORD.match(words[0]):
        return {"family": words[0], "initials": _initials(" ".join(words[1:])), "suffix": suffix}  # "Silverman R A"
    if len(words) == 2 and _INITIAL_WORD.match(words[1]) and not _INITIAL_WORD.match(words[0]):
        return {"family": words[0], "initials": _initials(words[1]), "suffix": suffix}  # "Silverman J."
    if len(words) > 1:
        start = len(words) - 1
        while start > 1 and words[start - 1].lower() in _PARTICLES:
            start -= 1
        return {"family": " ".join(words[start:]), "initials": _initials(" ".join(words[:start])), "suffix": suffix}
    return {"family": name, "initials": [], "suffix": suffix}


def _format_person(p: dict[str, Any], style: str) -> str:
    if "full" in p:
        return p["full"]
    fam, ini, suf = p["family"], p["initials"], p.get("suffix") or ""
    if style in ("ams", "ieee", "aps"):
        out = " ".join([*(("-".join(f"{c}." for c in i.split("-"))) for i in ini), fam])
    elif style == "vancouver":
        out = f"{fam} {''.join(i.replace('-', '') for i in ini)}".strip()
    else:  # gbt7714, Latin
        out = f"{fam} {' '.join(ini)}".strip()  # GB/T 7714-2025 7.1.1: hyphen kept (J-L)
    return f"{out} {suf}".strip() if suf else out


def _authors(bib: Mapping[str, Any], style: str, zh: bool) -> str:
    raw = bib.get("authors")
    if not isinstance(raw, (list, tuple)):  # never iterate a string per character
        return ""
    people = [p for p in (_person(a) for a in raw) if p]
    if not people:
        return ""
    more = len(people) > _MAX_AUTHORS or bool(bib.get("authors_et_al"))
    names = [_format_person(p, style) for p in people[:_MAX_AUTHORS]]
    etal = "等" if zh else "et al."
    if style in ("ams", "ieee", "aps") and not more and len(names) > 1:
        if len(names) == 2:
            return " and ".join(names)
        return ", ".join(names[:-1]) + ", and " + names[-1]
    out = ", ".join(names)
    return f"{out}, {etal}" if more else out


# ---------------------------------------------------------------------------- pieces


def _s(value: Any) -> str:
    return "" if value is None or isinstance(value, (dict, list, tuple, set)) else str(value).strip()


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


_EDITION_IN_TITLE = re.compile(
    r"\b\d+(?:st|nd|rd|th)[\s\-]*ed(?:ition|\.)?\b|\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
    r"[\s\-]+ed(?:ition|\.)?\b|第\s*[0-9一二三四五六七八九十]+\s*版|\bedition\s+\d+\b",
    re.IGNORECASE,
)


def _edition(bib: Mapping[str, Any], zh: bool, title: str = "") -> str:
    try:
        n = int(bib.get("edition_num"))
    except (TypeError, ValueError):
        return ""
    if n < 2 or _EDITION_IN_TITLE.search(title):
        return ""
    return f"{n}版" if zh else f"{_ordinal(n)} ed"


_VOLUME_IN_TITLE = re.compile(
    r"第\s*[0-9一二三四五六七八九十]+\s*卷|[上中下]册|\bvol(?:ume)?(?:\.\s*|\s+)(?:\d|(?-i:[IVXLC]+)\b)\w*|\bBand\s+\d+",
    re.IGNORECASE,
)


def _volume(bib: Mapping[str, Any], zh: bool, style: str, title: str) -> str:
    v = _s(bib.get("volume"))
    if not v or re.fullmatch(r"0+", v) or _VOLUME_IN_TITLE.search(title):
        return ""
    if zh:
        if v in ("上", "中", "下"):
            return f"{v}册"
        if re.fullmatch(r"第\s*[0-9一二三四五六七八九十]+\s*卷|[上中下]册", v):
            return v
        return f"第{v}卷"
    if re.match(r"vol(?:ume)?\b", v, re.IGNORECASE):
        return v
    return f"vol. {v}" if style in ("ieee", "ams") else f"Vol. {v}"


def _dash_range(pages: str) -> str:
    return re.sub(r"(?<=\d)\s*[-\u2010\u2011\u2012\u2013\u2014]\s*(?=\d)", "\u2013", pages)


def _ascii_range(pages: str) -> str:
    """GB/T 7714 page ranges use an ASCII hyphen (en/em dash between digits normalised)."""
    return re.sub(r"(?<=\d)\s*[–—]\s*(?=[A-Za-z]*\d)", "-", pages)


def _is_range(pages: str) -> bool:
    return bool(re.search(r"[-\u2010-\u2014\u2013]", pages)) and len(re.split(r"[-\u2010-\u2014]", pages)) == 2


def _join(parts: list[str], sep: str) -> str:
    return sep.join(p for p in parts if p)


def _finish(text: str, loc: str | None) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"([,;:])\s*\.", ".", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = text.strip(" ,;:")
    if text and not text.endswith((".", "。", '."')):
        text += "."
    loc = _s(loc)
    return f"{text} · {loc}" if loc else text


def _kind(bib: Mapping[str, Any]) -> str:
    kind = _s(bib.get("kind")).lower()
    typ = _s(bib.get("type")).lower()
    tags = {kind, typ} - {""}
    if tags & _STANDARD_TAGS or (typ and _STANDARD_NUMBER.match(typ)):
        return "standard"
    if tags & _PREPRINT_TAGS:
        return "preprint"
    number = _s(bib.get("standard_number")) or _s(bib.get("number"))
    if number and _STANDARD_NUMBER.match(number):
        return "standard"
    doi = _s(bib.get("doi"))
    identifier = _s(bib.get("arxiv_id")) or _s(bib.get("eprint"))
    containers = (_s(bib.get("container_title")), _s(bib.get("container_short")), _s(bib.get("container")))
    if (
        identifier
        or _ARXIV_DOI.match(doi)
        or _BIORXIV_DOI.match(doi)
        or _ARXIV_URL.search(_s(bib.get("url")))
        or any(_PREPRINT_CONTAINER.search(name) for name in containers if name)
    ):
        return "preprint"
    if kind == "paper":
        return "paper"
    if kind == "book":
        return "book"
    return "note" if kind == "note" else "other"  # manual and every other kind


def _short(title: str) -> bool:
    cjk = _has_cjk(title)
    return len(re.findall(r"[\u4e00-\u9fff]", title)) <= 4 if cjk else len(title) <= 12


def format_reference(
    bib: Mapping[str, Any], *, style: str, page: Any = None, loc: str | None = None
) -> str:
    """Reference text for one bib record (no ``[N]`` prefix); ``page`` applies to non-paper entries."""
    bib = bib if isinstance(bib, Mapping) else {}
    if style not in STYLES:
        style = "gbt7714"
    kind = _kind(bib)
    title = book_display_name(_s(bib.get("title")))
    subtitle = _s(bib.get("subtitle"))
    zh = _s(bib.get("language")).lower().startswith("zh") or _has_cjk(title)
    bare_title, joined_sub = title, ""
    if title and subtitle and (style == "gbt7714" or _short(title)):  # gbt7714 always joins (7.2.3)
        if style == "gbt7714":
            bare_title = title.rstrip(" :：") or title
            if subtitle.lower().strip() in title.lower():
                subtitle = ""  # already part of the title
        if subtitle:
            joined_sub = subtitle
            title = f"{bare_title}：{subtitle}" if _has_cjk(bare_title) else f"{bare_title}: {subtitle}"
    year = _s(bib.get("year"))
    page_s = _s(page) if kind not in ("paper", "preprint") and page not in (None, "", 0, "0") else ""
    if style == "gbt7714":
        page_s = _ascii_range(page_s)
    publisher, place = _s(bib.get("publisher")), _s(bib.get("publish_place"))
    authors = "" if kind in ("note", "other") else _authors(bib, style, zh)
    if not title:
        return ""
    if kind == "note":
        title = f"{title}（笔记）"
    ital = f"*{title}*" if style in ("ams", "ieee", "aps") else title

    if kind in ("note", "other"):
        if style == "gbt7714":
            first = f"{title}[Z]" + (f": {page_s}" if page_s and not (publisher or year) else "")
            tail = _join([publisher, year], ", ")
            if page_s and tail:
                tail += f": {page_s}"
            return _finish(_join([first, tail], ". "), loc)
        tail = _join([publisher, year], ", ")
        body = _join([ital, tail], ". ")
        return _finish(body + (f", p. {page_s}" if page_s else ""), loc)

    if kind == "standard":
        # GB/T 7714-2015 8.9 / table 8 / example B.8: 标准编号 标准名称[S]. 出版地: 出版者, 出版年.
        number = _s(bib.get("standard_number")) or _s(bib.get("number"))
        number = _STANDARD_YEAR_DASH.sub("\\1—\\2", number)  # GB/T 7714-2015 -> GB/T 7714—2015
        name = title if not number or title.lower().startswith(number.lower()) else f"{number} {title}"
        if style == "gbt7714":
            head = f"{name}[S]"
            pub_s = publisher or (("[出版者不详]" if zh else "[s.n.]") if place else "")
            imprint = _join([_join([place, pub_s], ": "), year], ", ")
            if page_s:
                imprint = _join([imprint, page_s], ": ")
            return _finish(_join([authors, head, imprint], ". "), loc)
        tail = _join([_join([place, publisher], ": "), year], ", ")
        return _finish(_join([authors, name, tail], ". "), loc)

    if kind == "book":
        ed = _edition(bib, zh, title)
        vol_t = _volume(bib, zh, style, title)
        if style == "gbt7714":
            pub_s = publisher or (("[出版者不详]" if zh else "[s.n.]") if place else "")
            imprint = _join([_join([place, pub_s], ": "), year], ", ")
            translators = bib.get("translators")
            tr = ""
            if zh and isinstance(translators, (list, tuple)):
                names = [_s(t) for t in translators if _s(t)]
                if len(names) > _MAX_AUTHORS:
                    tr = f"{', '.join(names[:_MAX_AUTHORS])}, 等, 译"
                else:
                    tr = f"{', '.join(names)}, 译" if names else ""
            if vol_t and joined_sub:  # 7.2.3 example 5: 题名: 第N卷 分卷名
                head_t = f"{bare_title}: {vol_t} {joined_sub}[M]"
            else:
                head_t = f"{title}: {vol_t}[M]" if vol_t else f"{title}[M]"
            parts = [authors, head_t, tr, ed, imprint]
            if page_s:
                if imprint:
                    parts[-1] = f"{imprint}: {page_s}"
                else:
                    last = max(i for i, p in enumerate(parts) if p)
                    parts[last] = f"{parts[last]}: {page_s}"
            return _finish(_join(parts, ". "), loc)
        if style == "ams":
            ed_s = (ed if zh else f"{ed}.") if ed else ""
            parts = [authors, ital, ed_s, vol_t, publisher, place, year, f"p. {page_s}" if page_s else ""]
            return _finish(_join(parts, ", "), loc)
        if style == "ieee":
            head = _join([authors, ital, vol_t, f"{ed}." if ed else ""], ", ")
            loc_pub = _join([place, publisher], ": ")
            if loc_pub:
                imprint = _join([loc_pub, year], ", ")
                if page_s:
                    imprint = _join([imprint, f"p. {page_s}"], ", ")
                return _finish(head + (" " if ed else ". " if head else "") + imprint, loc)
            tail = _join([year, f"p. {page_s}" if page_s else ""], ", ")
            if not tail:
                return _finish(head, loc)
            return _finish(_join([head, tail], ", "), loc)
        if style == "vancouver":
            imprint = _join([_join([place, publisher], ": "), year], "; ")
            return _finish(_join([authors, title, f"{ed}" if ed else "", vol_t, imprint, f"p. {page_s}" if page_s else ""], ". "), loc)
        head = _join([authors, ital, f"{ed}." if ed else "", vol_t], ", ")
        paren = _join([publisher, place, year], ", ")
        text = head + (f" ({paren})" if paren else "")
        return _finish(text + (f", p. {page_s}" if page_s else ""), loc)

    # ---- paper
    journal_full = _s(bib.get("container_title"))
    journal_short = _s(bib.get("container_short"))
    vol, issue = _s(bib.get("volume")), _s(bib.get("issue"))
    pages, art, doi = _s(bib.get("pages")), _s(bib.get("article_number")), _s(bib.get("doi"))
    if style == "gbt7714":
        doi = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", doi, flags=re.IGNORECASE).strip()
        if kind == "preprint":
            # [PP] with the preprint identifier where a journal would put its volume/pages.
            identifier = _s(bib.get("arxiv_id")) or _s(bib.get("eprint"))
            identifier = re.sub(r"^arxiv:\s*", "", identifier, flags=re.IGNORECASE)
            if not identifier:
                match = _ARXIV_DOI.match(doi)
                identifier = match.group(1) if match else ""
            if not identifier:
                match = _ARXIV_URL.search(_s(bib.get("url")))
                identifier = re.sub(r"\.pdf$", "", match.group(1), flags=re.IGNORECASE) if match else ""
            container = journal_full or journal_short or _s(bib.get("container"))
            if not container and (identifier or _ARXIV_DOI.match(doi)):
                container = "arXiv"
            core = _join([container, year], ", ")
            if identifier and identifier.lower() != doi.lower():
                core = f"{core}: {identifier}" if core else identifier
            tail = f"DOI:{doi}" if doi else _s(bib.get("url"))
            return _finish(_join([authors, f"{title}[PP]", core, tail], ". "), loc)
        if vol:
            vi = f"{vol}({issue})" if issue else vol
            core = _join([journal_full or journal_short, year, vi], ", ")
        else:  # issue without volume: "年(期)", no comma (8.5.1.1)
            core = _join([journal_full or journal_short, f"{year}({issue})" if issue and year else _join([year, f"({issue})" if issue else ""], ", ")], ", ")
        loc_p = _ascii_range(pages) or art
        head = f"{title}[J]"
        if loc_p:
            if core:
                core = f"{core}: {loc_p}"
            else:
                head = f"{head}: {loc_p}"
        return _finish(_join([authors, head, core, f"DOI:{doi}" if doi else ""], ". "), loc)
    journal = journal_short or journal_full
    if style == "ams":
        jc = _join([journal, f"**{vol}**" if vol else "", f"({year})" if year else ""], " ")
        pg = (_dash_range(pages) if _is_range(pages) else f"p. {pages}") if pages else (f"art. {art}" if art else "")
        if pages and _is_range(pages):
            pg = _dash_range(pages)
        parts = [authors, ital, jc, f"no. {issue}" if issue else "", pg]
        return _finish(_join(parts, ", "), loc)
    if style == "ieee":
        if pages:
            pg = f"pp. {_dash_range(pages)}" if _is_range(pages) else f"p. {pages}"
        else:
            pg = f"Art. no. {art}" if art else ""
        tail = [
            f"*{journal}*" if journal else "",
            f"vol. {vol}" if vol else "",
            f"no. {issue}" if issue else "",
            pg,
            year,
            f"doi: {doi}" if doi else "",
        ]
        tail_s = _join(tail, ", ")
        lead = f'{authors}, "{title},"' if authors else f'"{title},"'
        if not tail_s:
            return _finish(f'{authors}, "{title}."' if authors else f'"{title}."', loc)
        return _finish(f"{lead} {tail_s}", loc)
    if style == "vancouver":
        vi = f"{vol}({issue})" if vol and issue else vol or (f"({issue})" if issue else "")
        ref = f"{year};{vi}" if year and vi else (year or vi)
        if pages and ref:
            ref += f":{pages}"
        elif (pages or art) and not ref:
            ref = pages or art
        elif art and ref:
            ref += f":{art}"
        text = _finish(_join([authors, title, journal, ref], ". "), None)
        if doi:
            text = f"{text} doi:{doi}"
        return f"{text} · {_s(loc)}" if _s(loc) else text
    # aps
    jv = _join([journal, f"**{vol}**" if vol else ""], " ")
    pg = (_dash_range(pages) if pages else art)
    core = _join([authors, title, jv, pg], ", ")
    return _finish(core + (f" ({year})" if year else ""), loc)
