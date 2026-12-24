# MIT-licensed project file (not derived from DeepTutor sources).
"""Offline merge of bibliographic candidates with lookup records.

Pure and offline: no network, no httpx. Inputs are the candidate document, the cached
Open Library record (book) or Crossref record (paper), and optional user overrides.

Field priority
--------------
Books (also ``manual`` and ``other``): CIP > accepted Open Library > PDF title > OCR title >
cleaned file name. PDF and OCR titles pass a junk filter (generic headings, escaped strings, DOI,
contact lines, boxed-set text ...); a surviving title that disagrees with the file-name title
(similarity < 0.4) is replaced by the file-name title (review ``title_disagreement`` for books).
An Open Library record in the review band is scored but its fields are skipped
(reason ``ol_low_score``); a rejected one is ignored. A candidate volume that the record cannot
confirm (no volume marker, or a page count off by more than 25 percent) forces review
(``volume_unverified``) and only the record's title is offered. Publisher, year and edition come
from CIP, then an accepted Open Library record, then the file name; nothing is invented.
Papers: accepted Crossref > Chinese first-page parse > PDF metadata > OCR title > file name.
Notes: title from the file name, label ``<title>（笔记）``, no lookup, no review.

Scores (deterministic): book 0.6 title + 0.25 author + 0.15 edition; paper 0.7 title + 0.15 year +
0.15 container. accept >= 0.6, review 0.35 to 0.6, reject below; an ISBN mismatch, a volume
conflict or an unverified volume forces review (before reject).
"""

from __future__ import annotations

import copy
import html
import re
from typing import Any
import unicodedata

from deeptutor.services.rag.book_meta import _cn_int, _vol_norm, names_copy_source, normalize_isbn

FIELD_KEYS = (
    "title", "subtitle", "authors", "edition", "publisher", "year", "isbn", "doi",
    "container_title", "volume", "issue", "pages",
)
EXTRA_KEYS = (
    "edition_num", "series_note", "publish_place", "publish_place_display", "translators", "authors_et_al", "article_number",
    "container_short", "type", "preprint_server", "language",
)
ALL_KEYS = FIELD_KEYS + EXTRA_KEYS
ACCEPT_AT = 0.6
REVIEW_AT = 0.35
_EPS = 1e-9
CAP = 200
TITLE_AGREE_AT = 0.4

_CJK_RE = re.compile(r"[一-鿿]")
_BRACKET_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|（[^（）]*）|【[^【】]*】")
_PUNCT_RE = re.compile(r"[^\w一-鿿+#]+", re.UNICODE)

# ---------------------------------------------------------------------------- text hygiene

_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>")


def clean_text(s: Any) -> str:
    """Strip JATS/HTML tags, unescape entities, collapse whitespace, cap at 200 characters."""
    t = html.unescape(_TAG_RE.sub(" ", str(s or "")))
    return re.sub(r"\s+", " ", t).strip()[:CAP]


_SERIES_RE = re.compile(
    r"\s*\(([^()]*(?:\bseries\b|\bintl\.?\s+edition\b|\binternational\s+edition\b)[^()]*)\)\s*$", re.IGNORECASE
)
_FOREIGN_ED_RE = re.compile(
    r"\s*[-–,]\s*\d+\s*[.ªa°º]?\s*(?:edici[oó]n|auflage|édition|edizione|edição)\s*$", re.IGNORECASE
)


def split_series(title: str) -> tuple[str, str | None]:
    """Move trailing series / international-edition / foreign-edition text out of a title."""
    t = title
    notes: list[str] = []
    for _ in range(3):
        m = _SERIES_RE.search(t) or _FOREIGN_ED_RE.search(t)
        if not m:
            break
        notes.append(m.group(0).strip(" -–,()"))
        t = t[: m.start()].rstrip()
    return t, ("; ".join(reversed(notes)) if notes else None)


def _tok_stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def _name_tokens(name: str) -> set[str]:
    t = unicodedata.normalize("NFKC", name).casefold()
    return {_tok_stem(w) for w in re.sub(r"[^\w一-鿿]+", " ", t).split() if w != "the"}


def dedupe_publishers(names: list[str]) -> list[str]:
    """Drop publishers equal to, or contained in, another one (case-insensitive, token based)."""
    names = [n for n in dict.fromkeys(clean_text(n) for n in names) if n]
    toks = [_name_tokens(n) for n in names]
    keep: list[str] = []
    for i, n in enumerate(names):
        contained = any(
            j != i and toks[i] and toks[i] <= toks[j] and (toks[i] < toks[j] or j < i) for j in range(len(names))
        )
        if not contained:
            keep.append(n)
    return keep


# ---------------------------------------------------------------------------- junk titles

_GENERIC_WORDS = {
    "chapter", "contents", "content", "table of contents", "preface", "foreword", "index", "introduction", "overview",
    "abstract", "summary", "appendix", "references", "bibliography", "acknowledgments", "acknowledgements",
    "dedication", "glossary", "notes", "exercises", "problems", "solutions", "answers", "figures", "tables",
    "standards", "basic concepts", "title", "interactive e-text", "front matter", "back matter", "cover", "title page",
}
_JUNK_RES = [
    re.compile(r"^(?:chapter|part|section|appendix)\s+[0-9ivxlc]+[\s.:]*$", re.IGNORECASE),
    re.compile(r"^第\s*[0-9一二三四五六七八九十百]+\s*[章节篇部课讲]"),
    re.compile(r"^(?:前言|目录|序|序言|绪论|附录|索引|参考文献|摘要)$"),
    re.compile(r"^\d+(?:\.\d+)+\s*\S|^\d{1,2}\.\s+[A-Z]"),
    re.compile(r"^[A-Za-z0-9]?\s*题$"),
    re.compile(r"(?:the art of|the elements of)\s*$", re.IGNORECASE),
    re.compile(r"\\[0-7]{3}|\\x[0-9a-f]{2}|\\u[0-9a-f]{4}|�|^þÿ|^ÿþ", re.IGNORECASE),
    re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]"),
    re.compile(r"10\.\d{4,9}/|\bdoi\s*:", re.IGNORECASE),
    re.compile(r"how to contact|contact (?:us|information)|customer (?:support|service)|"
               r"https?://\S+|www\.[\w-]+\.[A-Za-z]{2,}|[\w.+-]+@[\w-]+\.[A-Za-z]{2,}|"
               r"copyright\s*©|©|all rights reserved|mathworks|microsoft (?:word|excel|powerpoint)", re.IGNORECASE),
    re.compile(r"slipcase|boxed set|box set", re.IGNORECASE),
    re.compile(r"^\s*(?:套装|全集)\s*$"),
    re.compile(r"大学生电子设计竞赛|^[\u4e00-\u9fff0-9年第届\s]{0,24}竞赛试题\s*$"),
]
_STOP_END = {"the", "of", "and", "to", "in", "for", "a", "an", "on", "from"}


def is_junk_title(t: Any) -> bool:
    """True for titles that are headings, fragments, escapes or vendor text rather than a book title."""
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(t or ""))).strip()
    if len(s) < 3 and not _CJK_RE.search(s):
        return True
    low = s.casefold().rstrip(".: ")
    if low in _GENERIC_WORDS:
        return True
    if any(rx.search(s) for rx in _JUNK_RES):
        return True
    words = s.split()
    if s.upper() == s and re.search(r"[A-Z]", s) and len(words) <= 2:
        last = words[-1].casefold().rstrip(":") if words else ""
        if s.endswith(":") or last in _STOP_END:
            return True
    return False


def _is_hash_name(t: str) -> bool:
    low = (t or "").strip().lower()
    return bool(re.fullmatch(r"[0-9a-f]{12,}|[0-9a-f\-]{30,}|\d{8,}", low))


# ---------------------------------------------------------------------------- text similarity


def normalize_title(s: Any) -> str:
    """NFKC + casefold, drop bracketed parts, cut a subtitle, remove punctuation, squeeze spaces."""
    t = unicodedata.normalize("NFKC", str(s or "")).casefold()
    prev = None
    while prev != t:
        prev = t
        t = _BRACKET_RE.sub(" ", t)
    t = re.split(r":|——| - ", t, maxsplit=1)[0]
    t = _PUNCT_RE.sub(" ", t.replace("_", " "))
    return re.sub(r"\s+", " ", t).strip()


def _grams(s: str) -> set[str]:
    s = s.replace(" ", "")
    if len(s) == 1:
        return {s}
    return {s[i : i + 2] for i in range(len(s) - 1)}


def title_similarity(a: Any, b: Any) -> float:
    """CJK character-bigram Dice, otherwise word-token Jaccard; 0 when a side is empty."""
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    if _CJK_RE.search(na) or _CJK_RE.search(nb):
        ga, gb = _grams(na), _grams(nb)
        if not ga or not gb:
            return 0.0
        return 2 * len(ga & gb) / (len(ga) + len(gb))
    ta, tb = set(na.split()), set(nb.split())
    return len(ta & tb) / len(ta | tb) if ta | tb else 0.0


# ---------------------------------------------------------------------------- authors

_ROLE_RE = re.compile(r"(?:总主编|副主编|主编|主译|校译|著|编|译|等)+$")
_COUNTRY_RE = re.compile(r"[\[〔（(]\s*[一-鿿]{1,3}\s*[\]〕）)]")
_AUTHOR_SPLIT_RE = re.compile(r"\s*(?:[;；&]|\s+and\s+|\s+和\s+)\s*", re.IGNORECASE)
_ETAL_RE = re.compile(r"(?:^|\s)(?:etc\.?|et\.?\s*al\.?)$|^等$", re.IGNORECASE)
_JUNK_AUTHOR_RE = re.compile(
    r"www\.|https?://|\.(?:com|org|net|cn|ru)\b|\bpdf\b|['’]s\s+archiv|ebook|unknown|^admin|\bstaff\b|^[A-Z]{2,7}\d+[A-Z]?\b|^[A-Za-z]$",
    re.IGNORECASE,
)


def _junk_author(name: str) -> bool:
    return names_copy_source(name) or bool(_JUNK_AUTHOR_RE.search(name))


_ORG_COMMA_RE = re.compile(r",\s*(Inc\.?|Incorporated|Ltd\.?|Limited|Corporation|Corp\.?|LLC|GmbH)(?=\W|$)", re.IGNORECASE)
_ROLE_WORDS = {"ed", "eds", "editor", "editors", "trans", "translator", "rev", "revised", "author", "authors", "contributor"}
_PARTICLES = {"de", "van", "von", "der", "la", "le", "da", "di", "den", "du", "del", "and"}
_GIVEN_TOKEN_RE = re.compile(r"^(?:[A-Z][\w'’\-]*\.?|[A-Z]\.?)$")


def _given_like(part: str) -> bool:
    toks = part.split()
    return 1 <= len(toks) <= 3 and all(_GIVEN_TOKEN_RE.match(t) for t in toks)


def _name_like_group(g: str) -> bool:
    words = [w for w in re.findall(r"[A-Za-z][\w'’.\-]*", g) if w.strip(".").lower() not in _ROLE_WORDS]
    toks = [t for t in re.split(r"[\s,]+", g.strip()) if t]
    return bool(words) and all(t[0].isupper() or t.lower() in _PARTICLES or not t[0].isalpha() for t in toks)


def _unbracket(text: str) -> str:
    """Resolve parenthesised author text: 'Simplified (Bogatin, Eric)' -> 'Bogatin, Eric'."""
    pat = re.compile(r"[(\[（]([^()\[\]（）]*)[)\]）]")
    groups = [g for g in pat.findall(text)]
    if not groups:
        return text
    outside = re.sub(r"\s+", " ", pat.sub(" ", text)).strip()
    names = [g for g in groups if _name_like_group(g)]
    if not names:
        return outside
    if not outside:
        return "; ".join(names)
    if len(outside.split()) == 1 and not re.search(r"[,;&]", outside):
        return "; ".join(names)  # the outside word is a title fragment
    return outside + "; " + "; ".join(names)


def _segment_names(seg: str) -> list[str]:
    """Names in one segment: 'Last, First' pairs are kept together, otherwise split on commas."""
    parts = [p.strip() for p in seg.split(",") if p.strip()]
    if len(parts) <= 1 or any(_CJK_RE.search(p) for p in parts):
        return parts
    if len(parts) == 2 and len(parts[0].split()) == 1 and _given_like(parts[1]):
        return [f"{parts[0]}, {parts[1]}"]
    if (len(parts) >= 4 and len(parts) % 2 == 0 and all(len(parts[i].split()) == 1 for i in range(0, len(parts), 2))
            and all(_given_like(parts[i]) for i in range(1, len(parts), 2))):
        return [f"{parts[i]}, {parts[i + 1]}" for i in range(0, len(parts), 2)]
    return parts


def _strip_name(part: str) -> str:
    """Trim a name; a trailing period survives only on an initial ('Smith, J.') or Jr./Sr."""
    p = re.sub(r"\s+", " ", part).strip(" ．。").lstrip(". ")
    if p.endswith("."):
        toks = p.split()
        if not (toks and re.fullmatch(r"(?:[A-Z]\.)+|Jr\.|Sr\.", toks[-1])):
            p = p.rstrip(". ")
    return p


def split_authors(value: Any) -> tuple[list[str], bool]:
    """Split an author string (or list of strings) into clean names; second item: et-al marker seen.

    ``;``, ``&``, ``、``, ``，`` and `` and `` separate people first; inside a segment commas either
    pair up as 'Surname, Given' (kept as one name) or separate people. Organisation suffixes
    (Inc., Ltd, Corporation ...) stay with their name.
    """
    raws = value if isinstance(value, (list, tuple)) else [value]
    names: list[str] = []
    et_al = False
    for raw in raws:
        text = str(raw or "").replace("，", ";").replace("、", ";")
        text = _COUNTRY_RE.sub(" ", unicodedata.normalize("NFKC", text))
        text = re.sub(r"^\s*by\s+", "", text, flags=re.IGNORECASE).rstrip("? ")
        if re.search(r"等\s*$|\bet\.?\s*al\.?\s*$|\betc\.?\s*$", text, re.IGNORECASE):
            et_al = True
        text = _ORG_COMMA_RE.sub(r" \1", _unbracket(text))
        for seg in _AUTHOR_SPLIT_RE.split(text):
            for part in _segment_names(seg):
                p = _strip_name(part)
                p = re.sub(r"\s*\((?:eds?|ed)\.?\)$", "", p, flags=re.IGNORECASE)
                if _ETAL_RE.search(p) and not re.sub(_ETAL_RE, "", p).strip():
                    et_al = True
                    continue
                p = re.sub(r"\s*(?:etc\.?|et\.?\s*al\.?)$", "", p, flags=re.IGNORECASE).strip()
                p = _ROLE_RE.sub("", p).strip() if _CJK_RE.search(p) else p
                if p and not _junk_author(p) and p.casefold() not in {n.casefold() for n in names}:
                    names.append(p[:80])
    return names, et_al


def _author_key(name: Any) -> str:
    n = unicodedata.normalize("NFKC", str(name or "")).casefold().strip()
    if not n:
        return ""
    if _CJK_RE.search(n):
        n = re.sub(r"\s+", "", n)
        return _ROLE_RE.sub("", n)
    if "," in n:  # "Surname, Given"
        n = n.split(",")[0]
    words = re.sub(r"[^\w\s\-']", " ", n).split()
    return words[-1] if words else ""


def author_match(a_list: Any, b_list: Any) -> float:
    """1.0 on any shared author, 0.5 when either list is empty, else 0."""
    def keys(lst: Any) -> set[str]:
        out: set[str] = set()
        for x in lst or []:
            names, _ = split_authors(x) if isinstance(x, str) else ([str(x)], False)
            out |= {k for k in (_author_key(n) for n in (names or [x])) if k}
        return out

    ka, kb = keys(a_list), keys(b_list)
    if not ka or not kb:
        return 0.5
    return 1.0 if ka & kb else 0.0


_ROLE_ONLY_RE = re.compile(
    r"^(translated|edited|translation)(?:\s+and\s+(?:translated|edited))?\s*(?:by\s+)?(.*)$", re.IGNORECASE
)
_ROLE_SUFFIX_RE = re.compile(
    r"\s*[.,]?\s*\b(translated|edited)\b(?:\s+and\s+(?:translated|edited))?(?:\s+by\s+(.*))?\s*\.?$", re.IGNORECASE
)


def _name_key(n: str) -> tuple[str, str, int]:
    if "," in n:
        surname_part, given = n.split(",", 1)
        toks = surname_part.split()
        return (toks[-1].casefold() if toks else "", given.strip()[:1].casefold(), len(n.split()))
    toks = n.split()
    return (toks[-1].casefold() if toks else "", toks[0][:1].casefold() if len(toks) > 1 else "", len(toks))


def dedupe_names(names: list[str]) -> list[str]:
    """Drop fused entries, surname-only entries with a fuller form, and surname+initial duplicates."""
    cf = [n.casefold() for n in names]
    names = [
        n for i, n in enumerate(names)
        if not (len(n.split()) >= 4 and sum(1 for j, m in enumerate(names) if j != i and len(m.split()) >= 2 and cf[j] in cf[i]) >= 2)
    ]
    keys = [_name_key(n) for n in names]
    keep: dict[tuple[str, str], int] = {}
    for i, (sur, ini, ntok) in enumerate(keys):
        if ntok <= 1 and any(k[0] == sur and k[2] > 1 for k in keys):
            continue
        g = (sur, ini if ntok > 1 else "")
        if ini and g in keep:
            j = keep[g]
            if len(names[i]) > len(names[j]):
                keep[g] = i
        elif g not in keep:
            keep[g] = i
    idx = sorted(keep.values())
    return [names[i] for i in idx]


def clean_ol_authors(names: list[str]) -> tuple[list[str], list[str]]:
    """Open Library author names without role phrases, staff entries and near-duplicates.

    Returns ``(authors, translators)``: "Translated by X" yields a translator, "edited by X" and
    "with ..." fragments are dropped or split.
    """
    out: list[str] = []
    translators: list[str] = []
    for raw in names:
        for part in re.split(r"[;；]|\s+with\s+", re.sub(r"\s+", " ", str(raw or "")).strip()):
            part = part.strip()
            if not part:
                continue
            m = _ROLE_ONLY_RE.match(part)
            if m:
                if m.group(1).lower().startswith("translat"):
                    translators += split_authors(m.group(2))[0]
                continue
            m = _ROLE_SUFFIX_RE.search(part)
            if m and m.start() > 0:
                if m.group(1).lower() == "translated" and m.group(2):
                    translators += split_authors(m.group(2))[0]
                part = part[: m.start()]
            part = re.sub(r"[\s,]*\(?\b(?:eds?)\b\.?\)?$", "", part, flags=re.IGNORECASE)
            part = _strip_name(part)
            if not part or _junk_author(part) or re.search(r"\b(?:staff|editors?)\b$", part, re.IGNORECASE):
                continue
            out.append(part)
    return dedupe_names(list(dict.fromkeys(out))), list(dict.fromkeys(translators))


def _clean_ol_authors(names: list[str]) -> list[str]:
    return clean_ol_authors(names)[0]


# ---------------------------------------------------------------------------- editions

_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
             "eighth": 8, "ninth": 9, "tenth": 10}
_ED_RES = [
    re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*版"),
    re.compile(r"\b(\d{1,2})\s*(?:st|nd|rd|th)[\s\-_]*ed(?:ition|\.)?(?![a-z])"),
    re.compile(r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)[\s\-_]*ed(?:ition|\.)?(?![a-z])"),
    re.compile(r"\b(\d{1,2})\s*/\s*e\b"),
    re.compile(r"(?<![\w.])(\d{1,2})e\b"),
    re.compile(r"\b(\d{1,2})\s*ed\b\.?"),
    re.compile(r"\bedition\s*(\d{1,2})\b"),
]


def parse_edition(text: Any) -> int | None:
    """Edition number from free text: 第N版, 2nd Ed, Second Edition, third-edition, 5/E, 2e, ..."""
    s = unicodedata.normalize("NFKC", str(text or "")).strip().casefold()
    if not s:
        return None
    for rx in _ED_RES:
        m = rx.search(s)
        if m:
            g = m.group(1)
            if g in _ORDINALS:
                return _ORDINALS[g]
            n = _cn_int(g)
            if n is not None:
                return n
    return int(s) if s.isdigit() else None


class SubtitleEdition:
    """Move a subtitle that is only an edition statement into ``edition`` (GB/T 7714—2015 §7.4).

    Version statements belong to the edition item, not to other title information. The rule is
    deliberately conservative: the whole subtitle (or every comma/semicolon-separated part of it)
    must match a closed vocabulary of edition words, an edition number, or a Chinese 第N版 / 修订版.
    A mixed subtitle such as ``A Modern Approach, Third Edition`` stays untouched.

    Both the merge stage (this module) and the catalogue reader (``kb_catalog.books``) use the
    same class, so already-published records render correctly without a merge rerun. When an
    existing ``edition`` already covers the subtitle's version name the subtitle is only cleared;
    otherwise the missing name is kept on ``edition`` after a semicolon (the field's multi-part
    convention, e.g. ``3rd ed.; New Millennium Edition``).
    """

    _EN_PUBLISHER = (
        r"(?:pearson|pearson-longman|wiley|mcgraw(?:-hill)?|springer|elsevier|cengage|oxford|"
        r"cambridge|prentice(?:-hall)?|addison-wesley|addison|wesley|routledge|sage|longman|crc)"
    )
    _EN_MODIFIER = (
        r"(?:new|millennium|international|global|student|revised|updated|expanded|enlarged|"
        r"annotated|illustrated|abridged|unabridged|special|deluxe|anniversary|commemorative|"
        r"centenary|teacher['’]?s|instructor['’]?s|library|collector['’]?s|silver|gold)"
    )
    _EN_EDITION = r"(?:edition|ed\.?|ed)"
    _EN_NUMBER = (
        r"(?:\d{1,2}(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|"
        r"ninth|tenth)"
    )
    _EN_NUMBERED_RE = re.compile(
        rf"^(?:{_EN_PUBLISHER}\s+)?(?:{_EN_MODIFIER}\s+)*(?:{_EN_NUMBER})\s*{_EN_EDITION}$"
    )
    _EN_NAMED_RE = re.compile(
        rf"^(?:{_EN_PUBLISHER}\s+)?(?:{_EN_MODIFIER})"
        rf"(?:\s+(?:(?:and|&)\s+)?{_EN_MODIFIER})*\s*{_EN_EDITION}$"
    )
    _CN_NUMBERED_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十百零〇两]+\s*版$")
    _CN_NAMED_RE = re.compile(r"^(?:修订|修訂|增订|增訂|改订|改訂|再|新)版$")
    _PARTS_RE = re.compile(r"\s*[;,，；]\s*")
    _BRACKETS = "()[]（）【】"
    _EDITION_WORD_RE = re.compile(r"\b(?:edition|ed)\b", re.IGNORECASE)
    _CN_EDITION_RE = re.compile(r"第\s*[0-9一二三四五六七八九十百零〇两]+\s*版|版")

    @classmethod
    def is_edition_only(cls, text: Any) -> bool:
        """True when the entire text is a version statement and nothing else."""
        normalized = cls._normalize(text)
        if not normalized:
            return False
        parts = [part for part in cls._PARTS_RE.split(normalized) if part]
        return bool(parts) and all(cls._one_part(part) for part in parts)

    @classmethod
    def resolve(cls, subtitle: Any, edition: Any) -> tuple[str | None, str | None]:
        """``(subtitle, edition)`` after moving an edition-only subtitle.

        Empty ``edition``: the subtitle text becomes the edition. Existing ``edition``: the
        subtitle is cleared and the edition keeps its value; a version name the edition does not
        already carry is appended after ``"; "`` so no information is lost.
        """
        sub = clean_text(subtitle)
        ed = clean_text(edition)
        if not sub or not cls.is_edition_only(sub):
            return sub or None, ed or None
        statement = cls._normalize(sub)
        if not ed:
            return None, statement
        if cls._edition_covers(statement, ed):
            return None, ed
        return None, f"{ed}; {statement}"

    @classmethod
    def display_label_without(cls, label: Any, subtitle: Any) -> str | None:
        """Drop a trailing ``": <subtitle>"`` an older merge baked into ``display_label``."""
        text = clean_text(label)
        sub = clean_text(subtitle)
        if not text or not sub:
            return text or None
        for separator in (": ", "："):
            marker = f"{separator}{sub}"
            if text.casefold().endswith(marker.casefold()):
                return text[: -len(marker)].rstrip() or None
        # ``disambiguate_labels`` may have appended a suffix such as `` (3 ed.)`` afterwards.
        match = re.search(
            rf"[:：]\s*{re.escape(sub)}(?=\s*(?:\([^()]*\))?\s*$)", text, re.IGNORECASE
        )
        if match:
            return f"{text[: match.start()]}{text[match.end():]}".strip() or None
        return text

    @classmethod
    def search_text(cls, subtitle: Any, edition: Any) -> str | None:
        """Edition phrase to keep in a title-search projection.

        Old records still carry the phrase as a subtitle; new records carry it on ``edition``.
        Generic or bare numeric editions stay out so ``3`` / ``3rd ed.`` does not match every
        third edition; a named version such as ``New Millennium Edition`` stays searchable.
        """
        sub = clean_text(subtitle)
        if sub and cls.is_edition_only(sub) and cls._version_names(sub):
            return sub
        ed = clean_text(edition)
        return ed if ed and cls._version_names(ed) else None

    @classmethod
    def _normalize(cls, text: Any) -> str:
        value = unicodedata.normalize("NFKC", clean_text(text)).strip()
        while value and value[0] in cls._BRACKETS and value[-1] in cls._BRACKETS:
            value = value[1:-1].strip()
        return value

    @classmethod
    def _one_part(cls, part: str) -> bool:
        value = unicodedata.normalize("NFKC", part).strip().casefold()
        return bool(
            cls._EN_NUMBERED_RE.match(value)
            or cls._EN_NAMED_RE.match(value)
            or cls._CN_NUMBERED_RE.match(value)
            or cls._CN_NAMED_RE.match(value)
        )

    @classmethod
    def _edition_covers(cls, subtitle: str, edition: str) -> bool:
        sub_number, ed_number = parse_edition(subtitle), parse_edition(edition)
        if sub_number and ed_number and sub_number != ed_number:
            return False
        names = cls._version_names(subtitle)
        return not names or names <= cls._version_names(edition)

    @classmethod
    def _version_names(cls, text: str) -> set[str]:
        value = unicodedata.normalize("NFKC", text).casefold()
        value = cls._CN_EDITION_RE.sub(" ", value)
        value = cls._EDITION_WORD_RE.sub(" ", value)
        value = re.sub(r"\b\d{1,2}(?:st|nd|rd|th)?\b", " ", value)
        value = re.sub(r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\b", " ", value)
        return {token for token in re.findall(r"[a-z]+|[一-鿿]+", value) if token not in {"the", "and", "of"}}


def edition_match(a: Any, b: Any) -> float:
    """1.0 when the edition numbers are equal or either is missing, 0 when both differ."""
    ea, eb = parse_edition(a), parse_edition(b)
    if ea is None or eb is None:
        return 1.0
    return 1.0 if ea == eb else 0.0


# ---------------------------------------------------------------------------- candidate access


def _cl(doc: dict[str, Any], key: str) -> list[dict[str, Any]]:
    v = (doc.get("candidates") or {}).get(key) or []
    return [x for x in v if isinstance(x, dict)]


def _cip(doc: dict[str, Any]) -> dict[str, Any] | None:
    for c in _cl(doc, "cip"):
        if c.get("title") and not c.get("unparsed"):
            return c
    return None


def _first_value(doc: dict[str, Any], key: str) -> Any:
    for c in _cl(doc, key):
        if c.get("value"):
            return c["value"]
    return None


_COMPANY_STEMS = {
    "riguke", "rigol", "texas", "xilinx", "amd", "microchip", "winbond", "smsc", "microsemi", "nxp", "infineon",
    "intel", "altera", "lattice", "maxim", "silabs", "espressif", "alldatasheet", "datasheet", "mathworks",
}


_JUNK_PDF_AUTHOR_RE = re.compile(r"download site|alldatasheet|windows user|\\[0-7]{3}|\\x[0-9a-f]{2}|\x00", re.IGNORECASE)


def _clean_pdf_authors(doc: dict[str, Any], kind: str) -> tuple[list[str], bool]:
    """PDF-metadata authors; for manual/other, producer handles and escaped strings are dropped."""
    raw = _first_value(doc, "pdf_author")
    if not raw:
        return [], False
    if kind in ("manual", "other") and _JUNK_PDF_AUTHOR_RE.search(str(raw)):
        return [], False
    names, et_al = split_authors(raw)
    if kind in ("manual", "other"):
        vendor = str(_first_value(doc, "vendor") or "").casefold()
        names = [n for n in names
                 if not (re.fullmatch(r"[a-z]{2,8}", n) or (re.fullmatch(r"[A-Z]{2,8}", n) and n.casefold() != vendor))]
    return names, et_al


def _vendor_junk(doc: dict[str, Any], value: Any) -> bool:
    """A single all-caps token that merely names the vendor, producer or author."""
    v = str(value or "").strip()
    if not re.fullmatch(r"[A-Z]{3,12}", v):
        return False
    cf = v.casefold()
    known = set(_COMPANY_STEMS)
    for key in ("pdf_author", "vendor"):
        for c in _cl(doc, key):
            known |= {w.casefold() for w in re.findall(r"[A-Za-z]{3,}", str(c.get("value") or ""))}
    return cf in known


def _usable(doc: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """pdf/ocr/filename candidates that pass the junk filter (filename titles always pass)."""
    return [
        c for c in _cl(doc, key)
        if c.get("value") and (key == "filename_title" or not (is_junk_title(c["value"]) or _vendor_junk(doc, c["value"])))
    ]


def _titles(doc: dict[str, Any], *, include_cip: bool) -> list[str]:
    out: list[str] = []
    cip = _cip(doc) if include_cip else None
    if cip:
        out.append(str(cip["title"]))
    for key in ("pdf_title", "ocr_title", "filename_title"):
        out += [str(c["value"]) for c in _usable(doc, key)]
    return out


def _cand_authors(doc: dict[str, Any]) -> list[str]:
    out: list[str] = []
    cip = _cip(doc)
    if cip:
        out += [str(a) for a in (cip.get("authors") or [])]
    for key in ("filename_author", "pdf_author"):
        v = _first_value(doc, key)
        if v:
            out += split_authors(v)[0]
    return out


def _cand_edition(doc: dict[str, Any]) -> Any:
    cip = _cip(doc)
    if cip and cip.get("edition"):
        return cip["edition"]
    return _first_value(doc, "filename_edition")


# ---------------------------------------------------------------------------- names in " -- " segments


def parse_segmented_filename(raw_name: Any) -> dict[str, Any]:
    """Parse ``title -- authors -- edition, place, year -- publisher -- isbn13 ... -- hash -- source``.

    The segments after the publisher are ignored; fewer than three segments give ``{}``.
    """
    name = re.sub(r"\.(pdf|md|txt)$", "", str(raw_name or ""), flags=re.IGNORECASE)
    parts = [p.strip() for p in name.split(" -- ")]
    if len(parts) < 3:
        return {}
    out: dict[str, Any] = {"title": parts[0]}
    names, et_al = split_authors(parts[1])
    if names:
        out["authors"], out["authors_et_al"] = names, et_al
    third = parts[2]
    ed = parse_edition(re.sub(r"\bDi\s*(\d+)\s*ban\b", r"第\1版", third, flags=re.IGNORECASE))
    if ed:
        out["edition"] = ed
    ym = re.search(r"\b((?:19|20)\d{2})\b", third)
    if ym:
        out["year"] = int(ym.group(1))
    segs = [x.strip() for x in third.split(",") if x.strip()]
    if len(segs) >= 3 and not re.search(r"\d", segs[-2]):
        out["place"] = segs[-2]
    if len(parts) >= 4 and parts[3] and not re.match(r"isbn", parts[3], re.IGNORECASE):
        pub = parts[3].split("_")[-1].strip()
        if pub and not re.fullmatch(r"[0-9a-f]{16,}", pub):
            out["publisher"] = pub
    return out


# ---------------------------------------------------------------------------- volumes

_VOL_RES = [
    re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*(?:册|卷)"),
    re.compile(r"\bvol(?:ume)?\.?\s*([0-9]+[A-DF-Za-df-z]?|[ivx]{1,4})\b", re.IGNORECASE),
    re.compile(r"\bpart\.?\s*([0-9]+|[ivx]{1,4})\b", re.IGNORECASE),
]
_HALF = {"上": "1", "中": "2", "下": "3"}


def _record_volumes(text: str) -> set[str]:
    t = unicodedata.normalize("NFKC", text or "")
    out: set[str] = set()
    for rx in _VOL_RES:
        for m in rx.finditer(t):
            v = _vol_norm(m.group(1))
            if v:
                out.add(v)
    for m in re.finditer(r"([上中下])\s*(?:册|卷|篇)", t):
        out.add(_HALF[m.group(1)])
    return out


def _cand_volume(raw: Any) -> str | None:
    if raw in (None, ""):
        return None
    s = str(raw).strip()
    return _HALF.get(s) or _vol_norm(s) or s.lower()


# ---------------------------------------------------------------------------- scoring


def _decide(score: float, forced: bool) -> str:
    if forced:
        return "review"
    if score >= ACCEPT_AT - _EPS:
        return "accept"
    if score >= REVIEW_AT - _EPS:
        return "review"
    return "reject"


def _best_title_sim(cands: list[str], title: Any, subtitle: Any) -> float:
    variants = [str(title or "")]
    if title and subtitle:
        variants.append(f"{title} {subtitle}")
    return max((title_similarity(v, c) for v in variants for c in cands), default=0.0)


def score_book(cand_doc: dict[str, Any], ol_record: dict[str, Any]) -> dict[str, Any]:
    """Match score of a candidate book against an Open Library record."""
    ol = ol_record or {}
    title_sim = _best_title_sim(_titles(cand_doc, include_cip=True), clean_text(ol.get("title")), clean_text(ol.get("subtitle")))
    author = author_match(_cand_authors(cand_doc), ol.get("authors") or [])
    edition = edition_match(_cand_edition(cand_doc), ol.get("edition_name"))
    score = 0.6 * title_sim + 0.25 * author + 0.15 * edition
    isbn_in_record = not ol.get("isbn_mismatch")
    cv = _cand_volume(cand_doc.get("volume"))
    rec_vols = _record_volumes(f"{ol.get('title') or ''} {ol.get('subtitle') or ''} {ol.get('edition_name') or ''}")
    volume_conflict = bool(cv and rec_vols and cv not in rec_vols)
    volume_unverified = bool(cv and not rec_vols)
    rp, cp = ol.get("number_of_pages"), cand_doc.get("page_count")
    if cv and isinstance(rp, int) and isinstance(cp, int) and rp > 0 and cp > 0 and abs(rp - cp) / max(rp, cp) > 0.25:
        volume_unverified = True
    return {
        "score": score,
        "title_sim": title_sim,
        "author": author,
        "edition": edition,
        "isbn_in_record": isbn_in_record,
        "volume_conflict": volume_conflict,
        "volume_unverified": volume_unverified,
        "decision": _decide(score, (not isbn_in_record) or volume_conflict or volume_unverified),
    }


def _year_int(v: Any) -> int | None:
    m = re.fullmatch(r"\s*((?:1[5-9]|20)\d{2})\s*", str(v)) if v is not None and not isinstance(v, bool) else None
    return int(m.group(1)) if m else None


def _paper_year(doc: dict[str, Any]) -> int | None:
    jc = next(iter(_cl(doc, "journal_cn")), {})
    for v in (jc.get("year"), _first_value(doc, "pdf_year"), _first_value(doc, "filename_year")):
        y = _year_int(v)
        if y:
            return y
    return None


def score_paper(cand_doc: dict[str, Any], cr_record: dict[str, Any]) -> dict[str, Any]:
    """Match score of a candidate paper against a Crossref record."""
    cr = cr_record or {}
    title_sim = _best_title_sim(_titles(cand_doc, include_cip=False), clean_text(cr.get("title")), clean_text(cr.get("subtitle")))
    cy, ry = _paper_year(cand_doc), cr.get("issued_year")
    year = 0.5 if cy is None or not isinstance(ry, int) else (1.0 if abs(cy - ry) <= 1 else 0.0)
    jc = next(iter(_cl(cand_doc, "journal_cn")), {})
    if jc.get("journal") and cr.get("container_title"):
        container = title_similarity(cr["container_title"], jc["journal"])
    else:
        container = 0.5
    score = 0.7 * title_sim + 0.15 * year + 0.15 * container
    return {"score": score, "title_sim": title_sim, "year": year, "container": container,
            "decision": _decide(score, False)}


# ---------------------------------------------------------------------------- merge helpers


def _cell(value: Any = None, source: str | None = None, confidence: str | None = None, **extra: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = clean_text(value)
        if value == "":
            value = None
    if value is None:
        source = confidence = None
    c = {"value": value, "source": source, "confidence": confidence}
    c.update(extra)
    return c


def _year_of(text: Any) -> int | None:
    m = re.search(r"(?:1[5-9]|20)\d{2}", str(text or ""))
    return int(m.group(0)) if m else None


def _isbn_cell(doc: dict[str, Any]) -> dict[str, Any]:
    primary = doc.get("isbn_primary")
    if not primary:
        return _cell()
    cip = _cip(doc)
    occ = [o for o in _cl(doc, "isbn") if o.get("value") == primary]
    if (cip and cip.get("isbn") == primary) or any(o.get("cip") for o in occ):
        return _cell(primary, "cip", "high")
    srcs: list[str] = []
    for o in occ:
        srcs += list(o.get("sources") or [o.get("source")])
    conf = next((o.get("confidence") for o in occ if o.get("confidence") in ("high", "medium", "low")), "medium")
    if "text_layer" in srcs:
        return _cell(primary, "text_layer", conf)
    if "ocr" in srcs:
        return _cell(primary, "ocr", conf)
    return _cell(primary, "filename", "medium" if conf == "high" else conf)


def _cap(v: Any) -> Any:
    if isinstance(v, str):
        return v[:CAP]
    if isinstance(v, list):
        return [_cap(x) for x in v]
    if isinstance(v, dict):
        return {k: _cap(x) for k, x in v.items()}
    return v


def _summarise(doc: dict[str, Any]) -> dict[str, Any]:
    """Short candidate summary for the review page (no raw text, strings capped)."""
    out: dict[str, Any] = {}
    cip = _cip(doc)
    if cip:
        out["cip"] = {k: cip.get(k) for k in ("title", "authors", "translators", "publisher", "edition", "year", "isbn")}
    for key in ("pdf_title", "ocr_title", "filename_title", "filename_author", "pdf_author", "filename_edition",
                "filename_year", "journal_cn"):
        vals = [c.get("value") if key != "journal_cn" else {k: c.get(k) for k in ("journal", "year", "volume", "issue", "pages")}
                for c in _cl(doc, key)]
        if vals:
            out[key] = vals[:3]
    isb = [{"isbn": o.get("value"), "page": o.get("page"), "qualifier": o.get("qualifier"),
            "context": o.get("context"), "confidence": o.get("confidence")} for o in _cl(doc, "isbn")[:6]]
    if isb:
        out["isbn"] = isb
    dois = [c.get("value") for c in _cl(doc, "doi")[:3]]
    if dois:
        out["doi"] = dois
    for k in ("isbn_primary", "isbn_selection_reason", "isbn_alternates", "isbn_related", "doi_primary", "volume",
              "page_count", "language"):
        if doc.get(k):
            out[k] = doc[k] if not isinstance(doc[k], list) else doc[k][:6]
    return _cap(out)


def _ol_summary(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if not r:
        return None
    return _cap({k: r.get(k) for k in ("title", "subtitle", "authors", "publishers", "publish_places", "publish_date",
                                        "edition_name", "by_statement", "number_of_pages", "isbn_13", "isbn_mismatch",
                                        "key")})


def _cr_summary(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if not r:
        return None
    return _cap({k: r.get(k) for k in ("title", "container_title", "authors", "issued_year", "volume", "issue",
                                        "page", "doi", "publisher", "type", "language")})


def _uniq(seq: list[str]) -> list[str]:
    return list(dict.fromkeys(seq))


def _lang_of(title: Any, record_lang: Any = None) -> str | None:
    if isinstance(record_lang, str) and re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z]+)?", record_lang.strip()):
        return record_lang.strip()[:2].lower()
    t = str(title or "")
    if _CJK_RE.search(t):
        return "zh"
    return "en" if re.search(r"[A-Za-z]{2}", t) else ("other" if t else None)


def _set_title(fields: dict[str, Any], value: Any, source: str, conf: str) -> None:
    raw = clean_text(value)
    t, note = split_series(raw)
    fields["title"] = _cell(t or raw, source, conf, **({"raw": raw} if note else {}))
    if note:
        fields["series_note"] = _cell(note, source, conf)


_FN_BY_RE = re.compile(r"\s+by\s+(.+)$", re.IGNORECASE)
_FN_ED_RE = re.compile(r"(?<!\S)(\d{1,2})\s*ed\b\.?", re.IGNORECASE)
_FN_YEAR_RE = re.compile(r"(?<![\w])((?:19|20)\d{2})(?![\w])")
_FN_MARK_RE = re.compile(r"(?<![\w])(ISM|SSM)(?![\w])|solutions?\s+manual", re.IGNORECASE)


def clean_fn_title(title: Any) -> dict[str, Any]:
    """Strip filename leftovers from a cleaned file-name title: ``by <authors>``, ``4ed``, a year, ISM/SSM."""
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    out: dict[str, Any] = {"authors": [], "edition": None, "year": None, "note": None}
    m = _FN_BY_RE.search(t)
    if m and m.start() > 0:
        out["authors"] = split_authors(m.group(1))[0]
        t = t[: m.start()]
    for rx in [_FN_ED_RE, *_ED_RES]:  # 4ed, 2nd Edition, Second Edition, 2e, 5/E, 第N版 ...
        low = t.lower()
        m = rx.search(low)
        if m and (m.start() > 0 or rx is _ED_RES[0]) and (t[: m.start()] + t[m.end() :]).strip(" -_,.()[]（）"):
            n = parse_edition(m.group(0))
            if n:
                out["edition"] = n
                t = re.sub(r"[(\[（]\s*[)\]）]", " ", t[: m.start()] + " " + t[m.end() :])
                break
    notes = []
    for m in list(_FN_MARK_RE.finditer(t)):
        notes.append(m.group(0).strip())
    if notes:
        t = _FN_MARK_RE.sub(" ", t)
        out["note"] = "; ".join(dict.fromkeys(n for n in notes))
    t = re.sub(r"\s+", " ", t).strip()
    ym = _FN_YEAR_RE.search(t)
    if ym and ym.start() > 0 and len(t) > 4:
        out["year"] = int(ym.group(1))
        t = re.sub(r"\s+", " ", t[: ym.start()] + " " + t[ym.end() :]).strip()
    out["title"] = t.strip(" -_,.") or str(title or "").strip()
    return out


def _filename_flags(doc: dict[str, Any], fn_title: str) -> tuple[bool, bool]:
    """(code_like, url_derived) for the cleaned file-name title."""
    low = (fn_title or "").lower().strip()
    stem = re.sub(r"\.\w{2,4}$", "", str(doc.get("raw_name") or "")).lower()
    url = low.startswith(("http", "www")) or bool(re.match(r"^(?:https?|www)\b", low))
    mixed = any(
        len(tok) >= 4 and re.fullmatch(r"[A-Za-z]+\d[A-Za-z0-9]*", tok)
        for tok in re.split(r"[\s\-_]+", fn_title or "")
    )
    suffix = bool(re.search(r"(?:-datasheet|[ _\-]zh[ _\-]?cn)$", stem) or re.search(r"(?:datasheet|zh[ _\-]?cn)$", low))
    return (mixed or suffix), url


def titles_agree(a: Any, b: Any) -> bool:
    """Similarity >= 0.4, or one normalised title contains the other, or token subset >= 0.8."""
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if na in nb or nb in na or title_similarity(a, b) >= TITLE_AGREE_AT - _EPS:
        return True
    ta, tb = set(na.split()), set(nb.split())
    return bool(ta and tb and len(ta & tb) / min(len(ta), len(tb)) >= 0.8)


_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_TLD_TOKENS = {"com", "org", "net", "cn", "edu", "io", "gov", "info"}
_PATH_WORDS = {"esd", "dl", "lit", "download", "downloads", "files", "pub", "docs", "https", "http", "www"}


def url_title(fn_title: str) -> str:
    """Title from the last meaningful path segment of a URL-derived name (``https software dl ti com ...``)."""
    toks = fn_title.split()
    tld = next((i for i, t in enumerate(toks) if t.lower() in _TLD_TOKENS), None)
    rest = toks[tld + 1 :] if tld is not None else [t for t in toks if t.lower() not in ("https", "http", "www")]
    segs: list[list[str]] = [[]]
    for t in rest:
        if t.lower() in _PATH_WORDS:
            segs.append([])
        else:
            segs[-1].append(t)
    segs = [sg for sg in segs if sg]
    return " ".join(segs[-1]) if segs else fn_title


def _fix_caps(value: str, fn_title: Any) -> str:
    """Repair an all-caps PDF/OCR title: the file name's mixed-case form if it agrees, else title case.

    Only titles that are mostly all-caps (>= half of the Latin words, at least one longer than three
    letters) are touched; short tokens such as C, OS or DSP stay as they are.
    """
    def core(w: str) -> str:
        return re.sub(r"[^A-Za-z]", "", w)

    alpha = [w for w in value.split() if core(w)]
    caps = [w for w in alpha if len(core(w)) >= 2 and core(w).isupper()]
    if not alpha or _CJK_RE.search(value) or len(caps) / len(alpha) < 0.5 or not any(len(core(w)) > 3 for w in caps):
        return value
    fn = str(fn_title or "")
    if fn and titles_agree(value, fn) and re.search(r"[a-z]", fn) and re.search(r"[A-Z]", fn):
        return fn

    def fix(w: str) -> str:
        c = core(w)
        if len(c) <= 3 or not c.isupper():
            return w
        i = next(k for k, ch in enumerate(w) if ch.isalpha())
        return w[: i + 1] + w[i + 1 :].lower()

    return " ".join(fix(w) for w in value.split())


_FRAG_STOP = {"the", "a", "an", "of", "and", "to", "in", "for", "on", "with", "by", "edition", "ed"}


def _is_fragment(cand: Any, fn_title: Any) -> bool:
    """The candidate is contained in the (edition/year/series-stripped) file-name title, which is
    longer by at least one meaningful word."""
    nc, nf = normalize_title(cand), normalize_title(clean_fn_title(fn_title)["title"])
    if not (nc and nf and nc != nf and len(nc) < len(nf)):
        return False
    if _CJK_RE.search(nf):
        return nc in nf
    if f" {nc} " not in f" {nf} ":
        return False
    have = set(nc.split())
    return any(w not in have and w not in _FRAG_STOP and not w.isdigit() and len(w) >= 2 for w in nf.split())


def _pick_title(doc: dict[str, Any], *, check_agreement: bool, kind: str = "book") -> dict[str, Any]:
    """Best pdf/ocr/filename title after junk filtering.

    Returns ``value, source, conf, disagree, extra`` (extra: cleaned file-name leftovers when the
    file name is used). A code-like or URL-derived file name never anchors a disagreement test.
    Against an anchoring file name a PDF/OCR title must agree (similarity, containment, same year);
    only for manual documents does a non-junk PDF title always win. An OCR title that is a strict
    fragment of the file-name title loses to it. All-caps titles are repaired (``_fix_caps``).
    """
    fn_raw = _first_value(doc, "filename_title")
    fnc = clean_fn_title(fn_raw) if (fn_raw and kind != "paper") else {"title": fn_raw, "authors": [], "edition": None, "year": None, "note": None}
    fn_title = fnc["title"]
    code_like, url_fn = _filename_flags(doc, str(fn_title or ""))
    anchor = bool(fn_title) and not _is_hash_name(str(fn_title)) and not code_like and not url_fn
    fn_years = set(_YEAR_RE.findall(f"{fn_raw or ''} {doc.get('raw_name') or ''}"))
    skipped = False
    for key, src, conf in (("pdf_title", "pdf_meta", None), ("ocr_title", "ocr", "low")):
        for c in _usable(doc, key):
            if check_agreement and anchor and not (key == "pdf_title" and kind == "manual"):
                cy = set(_YEAR_RE.findall(str(c["value"])))
                if key == "ocr_title" and _is_fragment(c["value"], fn_title) and not (cy and fn_years and not (cy & fn_years)):
                    continue  # a mere fragment of the file-name title: not a disagreement
                if (cy and fn_years and not (cy & fn_years)) or not titles_agree(c["value"], fn_title):
                    skipped = True
                    continue
            val = _fix_caps(str(c["value"]), fn_title)
            return {"value": val, "source": src, "conf": conf or c.get("confidence") or "low",
                    "disagree": False, "extra": {}}
    if fn_title:
        cs = _cl(doc, "filename_title")
        title = url_title(str(fn_title)) if url_fn else fn_title
        return {"value": title, "source": "filename", "conf": (cs[0].get("confidence") if cs else None) or "medium",
                "disagree": bool(check_agreement and anchor and skipped), "extra": fnc}
    return {"value": None, "source": "filename", "conf": "low", "disagree": False, "extra": {}}


def _edition_from_text(doc: dict[str, Any]) -> tuple[int | None, str]:
    for key, src in (("pdf_title", "pdf_meta"), ("ocr_title", "ocr")):
        for c in _usable(doc, key):
            n = parse_edition(c["value"])
            if n:
                return n, src
    n = parse_edition(doc.get("raw_name"))
    return (n, "filename") if n else (None, "filename")


_PLACE_SEP_RE = re.compile(r"[;；/／]")
_PLACE_ABBR_END_RE = re.compile(r"(?<![\w.])((?:[A-Za-z]\.){1,2}[A-Za-z])$")
_LATIN_RE = re.compile(r"[A-Za-z\u0400-\u04ff]")


_NO_PLACE_RE = re.compile(
    r"^[\[(（【]?\s*(?:s\.\s*l\.?|place of publication not identified|出版地不详)\s*[\])）】]?$", re.IGNORECASE)
_BRACKET_PAIRS = {"(": ")", "[": "]", "（": "）", "【": "】"}


def _strip_place_brackets(text: str) -> str:
    """One pair enclosing the whole string, else a single unbalanced leading ``[`` or trailing ``]``."""
    if text and text[0] in _BRACKET_PAIRS and text[-1] == _BRACKET_PAIRS[text[0]]:
        inner = text[1:-1]
        if text[0] not in inner and _BRACKET_PAIRS[text[0]] not in inner:
            return inner.strip()
    if text.startswith("[") and "]" not in text:
        return text[1:].strip()
    if text.endswith("]") and "[" not in text:
        return text[:-1].strip()
    return text


def normalize_place(raw: Any) -> str | None:
    """One clean city: first of several (``;`` or ``/``), a wrapping bracket pair off (inner brackets
    stay), spaces merged, sine-loco placeholders dropped, and a truncated trailing dotted abbreviation
    completed (``Princeton, N.J`` -> ``Princeton, N.J.``)."""
    if raw is None:
        return None
    first = _PLACE_SEP_RE.split(str(raw))[0]
    first = re.sub(r"\s+", " ", first).strip()
    first = _strip_place_brackets(first)
    first = re.sub(r"\s+", " ", first).strip(" ,:：")
    if not first or _NO_PLACE_RE.match(first):
        return None
    return _PLACE_ABBR_END_RE.sub(lambda m: m.group(1) + ".", first)


def clean_zh_author(name: Any) -> Any:
    """Chinese translated works: ``A. I. 柯斯特利金`` -> ``柯斯特利金`` (only names mixing Latin or
    Cyrillic letters with CJK; pure CJK and pure Latin names are untouched)."""
    if not isinstance(name, str) or not _CJK_RE.search(name) or not _LATIN_RE.search(name):
        return name
    stripped = re.sub(r"^\s*[（(\[【][一-鿿]{1,4}[）)\]】]\s*", "", name)  # nationality prefix （美）
    cleaned = re.sub(r"^[^一-鿿]+|[^一-鿿]+$", "", stripped)
    return cleaned or name


def _name_sur_ini(name: str) -> tuple[str, str]:
    k = _name_key(re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(name))).strip())
    return k[0], k[1]


def _same_name_set(a: list[str], b: list[str]) -> list[int] | None:
    """When ``a`` and ``b`` name the same people (surname plus compatible first initial, one to one),
    return for each name of ``a`` the index of its match in ``b``; else None."""
    if not a or len(a) != len(b):
        return None
    kb = [_name_sur_ini(n) for n in b]
    used: set[int] = set()
    out: list[int] = []
    for n in a:
        sur, ini = _name_sur_ini(n)
        hit = next((j for j, (s2, i2) in enumerate(kb)
                    if j not in used and s2 == sur and sur and (ini == i2 or not ini or not i2)), None)
        if hit is None:
            return None
        used.add(hit)
        out.append(hit)
    return out


def _reorder_by_filename(best: list[str], ol_names: list[str], fn_lists: list[list[str]], fn_text: str) -> list[str]:
    """Filename order (the file name follows the cover) when it names the same people as Open Library."""
    if len(best) < 2:
        return best
    for fl in fn_lists:
        mapping = _same_name_set(fl, best)
        if mapping and (not ol_names or _same_name_set(fl, ol_names)):
            return [best[j] for j in mapping]
    if fn_lists:
        return best
    # no author candidate: order the names by where their surnames occur in the author part of the
    # file name; they must stand together (only given-name-like words between them) and occur once
    text = unicodedata.normalize("NFKC", fn_text)
    low = text.casefold()
    found: list[tuple[int, int, str]] = []
    for n in best:
        sur = _name_sur_ini(n)[0]
        if len(sur) < 3:
            return best
        ms = list(re.finditer(rf"(?<![a-z]){re.escape(sur)}(?![a-z])", low))
        if len(ms) != 1:
            return best
        found.append((ms[0].start(), ms[0].end(), n))
    found.sort()
    for (_, e1, _n1), (s2, _e2, _n2) in zip(found, found[1:]):
        gap = text[e1:s2].split()
        if any(not re.fullmatch(r"[A-Z][\w.\-]*", w) for w in gap) or len(gap) > 3:
            return best
    return [n for _, _, n in found]


def _author_part(raw_name: Any) -> str:
    """Author part of a file name: the second of at least three ``--`` segments, else the stem."""
    stem = re.sub(r"\.(pdf|md|txt)$", "", str(raw_name or ""), flags=re.IGNORECASE)
    segs = [x.strip() for x in stem.split(" -- ")]
    return re.sub(r"[_\s]+", " ", segs[1] if len(segs) >= 3 else stem).strip()


_ED_WORD_RE = re.compile(r"(?<!\d)(\d{1,2})\s*\.?\s*(?:edici[oó]n|[eé]dition|auflage|edizione|edi[cç][aã]o)\b")


def _marker_edition(text: Any) -> tuple[int | None, bool]:
    """Explicit edition marker in free text, never a bare number, 1-30. Second item: foreign-language marker."""
    t = str(text or "").strip()
    if not t or t.isdigit():
        return None, False
    n = parse_edition(t)
    if n and 1 <= n <= 30:
        return n, False
    m = _ED_WORD_RE.search(unicodedata.normalize("NFKC", t).casefold())
    if m and 1 <= int(m.group(1)) <= 30:
        return int(m.group(1)), True
    return None, False


def _edition_gap(
    ol: dict[str, Any], raw_name: Any, fields: dict[str, Any], *, isbn_in_record: bool, conf_ol: str,
    evidence: list[Any],
) -> tuple[int | None, str, str]:
    """Edition number when none was found: Open Library edition name; marker in its subtitle or title
    (only when the record contains our ISBN; a foreign-language marker also needs the same number in
    the file name, PDF metadata or OCR text); the series note; the original file name.
    Returns ``(number, source, confidence)``."""
    if ol:
        n = parse_edition(ol.get("edition_name")) if ol.get("edition_name") else None
        if n:
            return n, "openlibrary", conf_ol
        if isbn_in_record:
            for text in (ol.get("subtitle"), ol.get("title")):
                n, foreign = _marker_edition(text)
                if n and (not foreign or any(parse_edition(e) == n for e in evidence if e)):
                    return n, "openlibrary", conf_ol
    note = fields["series_note"]
    if note["value"] and note["source"] and (note["source"] != "openlibrary" or isbn_in_record):
        n, foreign = _marker_edition(note["value"])
        if n and (not foreign or any(parse_edition(e) == n for e in evidence if e)):
            return n, note["source"], note["confidence"] or "low"
    n = parse_edition(raw_name)
    return (n, "filename", "low") if n and 1 <= n <= 30 else (None, "", "")


def _label(fields: dict[str, Any], kind: str) -> str:
    from deeptutor.services.rag.bib_label import BibDisplayLabel

    title = str(fields["title"]["value"] or "")
    sub = fields["subtitle"]["value"]
    cjk = bool(_CJK_RE.search(title))
    if sub and ((cjk and len(_CJK_RE.findall(title)) <= 4) or (not cjk and len(title) <= 12)):
        title = f"{title}：{sub}" if cjk else f"{title}: {sub}"
    vol = fields["volume"]["value"]
    if (kind in ("book", "manual", "other") and vol and fields["volume"]["source"] in ("filename", "user")
            and _cand_volume(vol) not in _record_volumes(title)):
        title = BibDisplayLabel.append_volume(title, str(vol), cjk=cjk or bool(_CJK_RE.search(title)))
    return title


def records_for(doc: dict[str, Any], per_doc: dict[str, Any] | None, cache: Any) -> tuple[Any, Any]:
    """Open Library and Crossref cache records for one document (first hit along the ISBN chain).

    ``cache`` only needs ``get(kind, key)``. Notes get nothing; DOIs are looked up for papers only.
    """
    def hit(kind: str, key: Any) -> dict[str, Any] | None:
        if not key:
            return None
        try:
            rec = cache.get(kind, str(key))
        except ValueError:  # malformed identifier: never cached
            return None
        return rec if rec and rec.get("status") == "hit" else None

    ol = None
    if doc.get("kind") != "note":
        resolved = ((per_doc or {}).get("isbn") or {}).get("resolved")
        chain = [resolved] if resolved else []
        chain += [doc.get("isbn_primary"), *[a.get("isbn") for a in (doc.get("isbn_alternates") or []) if isinstance(a, dict)]]
        for key in chain:
            ol = hit("isbn", key)
            if ol:
                break
    cr = hit("doi", doc.get("doi_primary")) if doc.get("kind") == "paper" else None
    return ol, cr


# ---------------------------------------------------------------------------- merge


def merge_document(
    cand_doc: dict[str, Any], *, ol_record: dict[str, Any] | None = None, cr_record: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Merge one candidate document with its Open Library or Crossref record."""
    kind = cand_doc.get("kind") or "other"
    fields = {k: _cell() for k in ALL_KEYS}
    review: list[str] = []
    match: dict[str, Any] | None = None
    ol_ok = bool(ol_record) and ol_record.get("status", "hit") == "hit"
    cr_ok = bool(cr_record) and cr_record.get("status", "hit") == "hit"

    fn_title = _first_value(cand_doc, "filename_title")
    out: dict[str, Any] = {
        "source_path": cand_doc.get("source_path"),
        "sha256": cand_doc.get("sha256"),
        "kind": kind,
        "kb": cand_doc.get("kb"),
        "discipline": cand_doc.get("discipline"),
        "fields": fields,
        "match": None,
        "review": review,
        "display_label": "",
    }
    # The physical page count the candidate extraction measured (``extract_candidates``): the file's own length,
    # not a catalogue's. It travels with the merged document so publishing can record it for the source editor.
    count = cand_doc.get("page_count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        out["page_count"] = count

    if kind == "note":
        title = str(fn_title or str(cand_doc.get("citation_label") or "").replace("（笔记）", "") or "")
        fields["title"] = _cell(title or None, "filename", "medium")
        fields["language"] = _cell(_lang_of(title), "filename", "medium")
        out["display_label"] = f"{title}（笔记）"
        return out

    # ---- papers
    if kind == "paper":
        review += list(cand_doc.get("review") or [])
        use_cr = False
        if cr_ok:
            match = score_paper(cand_doc, cr_record)
            use_cr = match["decision"] == "accept"
            if match["decision"] == "review":
                review.append("cr_low_score")
        jc = next(iter(_cl(cand_doc, "journal_cn")), {})
        conf_cr = "high" if match and match["score"] >= 0.85 else "medium"
        if use_cr:
            r = cr_record
            _set_title(fields, r.get("title"), "crossref", conf_cr)
            if r.get("subtitle"):
                fields["subtitle"] = _cell(r["subtitle"], "crossref", conf_cr)
            fields["authors"] = _cell(r.get("authors") or None, "crossref", conf_cr)
            if r.get("publisher"):
                fields["publisher"] = _cell(r["publisher"], "crossref", conf_cr)
            if _year_int(r.get("issued_year")):
                fields["year"] = _cell(_year_int(r["issued_year"]), "crossref", conf_cr)
            fields["doi"] = _cell(r.get("doi") or cand_doc.get("doi_primary"), "crossref", conf_cr)
            for dst, src in (("container_title", "container_title"), ("volume", "volume"), ("issue", "issue"),
                             ("pages", "page"), ("article_number", "article_number"),
                             ("container_short", "short_container_title"), ("type", "type")):
                if r.get(src):
                    fields[dst] = _cell(r[src], "crossref", conf_cr)
            if r.get("type") == "posted-content" and r.get("publisher"):
                fields["preprint_server"] = _cell(r["publisher"], "crossref", conf_cr)
            fields["language"] = _cell(_lang_of(fields["title"]["value"], r.get("language")), "crossref", conf_cr)
        else:
            pk = _pick_title(cand_doc, check_agreement=False, kind="paper")
            if pk["value"]:
                _set_title(fields, pk["value"], pk["source"], pk["conf"])
            names, et_al = split_authors(_first_value(cand_doc, "filename_author") or _first_value(cand_doc, "pdf_author") or "")
            if names:
                a_src = "filename" if _first_value(cand_doc, "filename_author") else "pdf_meta"
                fields["authors"] = _cell(names, a_src, "low")
                if et_al:
                    fields["authors_et_al"] = _cell(True, a_src, "low")
            if jc:
                for dst, key in (("container_title", "journal"), ("volume", "volume"), ("issue", "issue"), ("pages", "pages")):
                    if jc.get(key):
                        fields[dst] = _cell(jc[key], "cn_first_page", "medium")
                if _year_int(jc.get("year")):
                    fields["year"] = _cell(_year_int(jc["year"]), "cn_first_page", "medium")
            if cand_doc.get("doi_primary"):
                fields["doi"] = _cell(cand_doc["doi_primary"], "text_layer", "medium")
            if fields["year"]["value"] is None and _year_int(_first_value(cand_doc, "filename_year")):
                fields["year"] = _cell(_year_int(_first_value(cand_doc, "filename_year")), "filename", "low")
            t = fields["title"]
            if t["value"]:
                fields["language"] = _cell(_lang_of(t["value"]), t["source"], "medium")
        out["match"] = match
        out["review"] = _uniq(review)
        out["display_label"] = _label(fields, kind)
        out["candidates"] = _summarise(cand_doc)
        out["lookup"] = {"crossref": _cr_summary(cr_record if cr_ok else None)}
        return out

    # ---- books, manuals, other
    review += list(cand_doc.get("review") or [])
    cip = _cip(cand_doc)
    segments = parse_segmented_filename(cand_doc.get("raw_name"))
    fn_extra: dict[str, Any] = {}
    use_ol = False
    offer_title = False
    if ol_ok:
        match = score_book(cand_doc, ol_record)
        use_ol = match["decision"] == "accept"
        if not match["isbn_in_record"]:
            review.append("isbn_mismatch")
        if match["volume_conflict"]:
            review.append("volume_conflict")
        if match["volume_unverified"]:
            review.append("volume_unverified")
        if REVIEW_AT - _EPS <= match["score"] < ACCEPT_AT - _EPS:
            review.append("ol_low_score")
        offer_title = (match["decision"] == "review" and match["volume_unverified"] and match["isbn_in_record"]
                       and not match["volume_conflict"] and match["score"] >= ACCEPT_AT - _EPS)
    conf_ol = "high" if match and match["score"] >= 0.85 else "medium"
    ol = ol_record if use_ol else {}

    # title
    if cip:
        _set_title(fields, cip["title"], "cip", "high")
    elif use_ol and ol.get("title"):
        _set_title(fields, ol["title"], "openlibrary", conf_ol)
    elif offer_title and ol_record.get("title"):
        _set_title(fields, ol_record["title"], "openlibrary", "low")
    else:
        pk = _pick_title(cand_doc, check_agreement=True, kind=kind)
        if pk["value"]:
            _set_title(fields, pk["value"], pk["source"], pk["conf"])
        fn_extra = pk["extra"] if pk["source"] == "filename" else {}
        if pk["disagree"] and kind == "book":
            review.append("title_disagreement")
    if use_ol and ol.get("subtitle") and not cip:
        fields["subtitle"] = _cell(ol["subtitle"], "openlibrary", conf_ol)

    # authors: CIP, else the longest clean list among OL, by_statement and the file name
    et_al_src: tuple[bool, str] | None = None
    ol_translators: list[str] = []
    if cip and cip.get("authors"):
        fields["authors"] = _cell(list(cip["authors"]), "cip", "high")
        if cip.get("authors_et_al"):
            et_al_src = (True, "cip")
    else:
        lists: list[tuple[list[str], str, str, bool]] = []
        fn_lists: list[list[str]] = []
        ol_names: list[str] = []
        if use_ol:
            ol_names, ol_trans = clean_ol_authors(ol.get("authors") or [])
            lists.append((ol_names, "openlibrary", conf_ol, False))
            if ol.get("by_statement"):
                bs = re.sub(r"^\s*by\s+", "", str(ol["by_statement"]), flags=re.IGNORECASE)
                m = _ROLE_SUFFIX_RE.search(bs)
                if m and m.start() > 0:
                    if m.group(1).lower() == "translated" and m.group(2):
                        ol_trans += split_authors(m.group(2))[0]
                    bs = bs[: m.start()]
                n, e = split_authors(bs)
                lists.append((clean_ol_authors(n)[0], "openlibrary", conf_ol, e))
            if ol_trans:
                ol_translators = list(dict.fromkeys(ol_trans))
        if segments.get("authors"):
            lists.append((segments["authors"], "filename", "low", bool(segments.get("authors_et_al"))))
            fn_lists.append(list(segments["authors"]))
        fa = _first_value(cand_doc, "filename_author")
        if fa:
            n, e = split_authors(fa)
            lists.append((n, "filename", "low", e))
            fn_lists.append(n)
        if fn_extra.get("authors"):
            lists.append((fn_extra["authors"], "filename", "low", False))
            fn_lists.append(list(fn_extra["authors"]))
        if not lists:
            n, e = _clean_pdf_authors(cand_doc, kind)
            lists.append((n, "pdf_meta", "low", e))
        lists = [x for x in lists if x[0]]
        if lists:
            best = max(lists, key=lambda x: len(x[0]))  # max keeps the first of equal lengths
            names = best[0]
            if use_ol and best[1] == "openlibrary" and not best[3]:
                # the file name follows the cover: its order wins when it names the same people
                fn_text = _author_part(cand_doc.get("raw_name"))
                names = _reorder_by_filename(names, ol_names, fn_lists, fn_text)
            fields["authors"] = _cell(names, best[1], best[2])
            if best[3]:
                et_al_src = (True, best[1])
    if et_al_src:
        fields["authors_et_al"] = _cell(True, et_al_src[1], "medium")
    if cip and cip.get("translators"):
        fields["translators"] = _cell(list(cip["translators"]), "cip", "high")
    elif ol_translators:
        fields["translators"] = _cell(ol_translators, "openlibrary", conf_ol)
    # edition
    if cip and cip.get("edition"):
        fields["edition"] = _cell(str(cip["edition"]), "cip", "high")
    elif use_ol and ol.get("edition_name"):
        fields["edition"] = _cell(ol["edition_name"], "openlibrary", conf_ol)
    elif _first_value(cand_doc, "filename_edition"):
        fields["edition"] = _cell(str(_first_value(cand_doc, "filename_edition")), "filename", "low")
    elif segments.get("edition"):
        fields["edition"] = _cell(str(segments["edition"]), "filename", "low")
    elif fn_extra.get("edition"):
        fields["edition"] = _cell(str(fn_extra["edition"]), "filename", "low")
    else:
        n, src = _edition_from_text(cand_doc)
        if n:
            fields["edition"] = _cell(str(n), src, "low")
    # GB/T 7714—2015 §7.4: a version statement is edition data, never other title information.
    subtitle_cell, edition_cell = fields["subtitle"], fields["edition"]
    subtitle_value, edition_value = SubtitleEdition.resolve(subtitle_cell["value"], edition_cell["value"])
    if subtitle_value != subtitle_cell["value"]:
        fields["subtitle"] = _cell(subtitle_value)
    if edition_value != edition_cell["value"]:
        fields["edition"] = _cell(
            edition_value,
            edition_cell.get("source") or subtitle_cell.get("source"),
            edition_cell.get("confidence") or subtitle_cell.get("confidence"),
        )
    if fields["edition"]["value"] is not None:
        n = parse_edition(fields["edition"]["value"]) or parse_edition(edition_cell["value"])
        if n:
            fields["edition_num"] = _cell(n, fields["edition"]["source"], fields["edition"]["confidence"])
    if fields["edition_num"]["value"] is None:
        evidence = [cand_doc.get("raw_name")] + [
            c.get("value") for k in ("filename_title", "pdf_title", "ocr_title") for c in _cl(cand_doc, k)]
        n, src, conf = _edition_gap(ol, cand_doc.get("raw_name"), fields,
                                    isbn_in_record=bool(match and match["isbn_in_record"]), conf_ol=conf_ol,
                                    evidence=evidence)
        if n:
            if fields["edition"]["value"] is None:
                fields["edition"] = _cell(str(n), src, conf)
            fields["edition_num"] = _cell(n, src, conf)
    # publisher, year, place
    if cip and cip.get("publisher"):
        fields["publisher"] = _cell(cip["publisher"], "cip", "high")
    elif use_ol and ol.get("publishers"):
        fields["publisher"] = _cell("; ".join(dedupe_publishers(ol["publishers"])), "openlibrary", conf_ol)
    elif segments.get("publisher"):
        fields["publisher"] = _cell(segments["publisher"], "filename", "low")
    if cip and _year_int(cip.get("year")):
        fields["year"] = _cell(_year_int(cip["year"]), "cip", "high")
    elif use_ol and _year_of(ol.get("publish_date")):
        fields["year"] = _cell(_year_of(ol["publish_date"]), "openlibrary", conf_ol)
    elif segments.get("year"):
        fields["year"] = _cell(segments["year"], "filename", "low")
    elif fn_extra.get("year"):
        fields["year"] = _cell(fn_extra["year"], "filename", "low")
    zh_book = _lang_of(fields["title"]["value"]) == "zh"
    if cip and normalize_place(cip.get("place")):
        fields["publish_place"] = _cell(normalize_place(cip["place"]), "cip", "high")
    elif zh_book:
        pass  # Chinese books: the place comes from the CIP only, never a placeholder
    elif use_ol and normalize_place(next(iter(ol.get("publish_places") or []), None)):
        fields["publish_place"] = _cell(normalize_place(ol["publish_places"][0]), "openlibrary", conf_ol)
    elif normalize_place(segments.get("place")):
        fields["publish_place"] = _cell(normalize_place(segments["place"]), "filename", "low")
    if fn_extra.get("note") and fields["series_note"]["value"] is None:
        fields["series_note"] = _cell(fn_extra["note"], "filename", "low")
    fields["isbn"] = _isbn_cell(cand_doc)
    if cand_doc.get("doi_primary"):
        fields["doi"] = _cell(cand_doc["doi_primary"], "text_layer", "medium")
    if cand_doc.get("volume"):
        fields["volume"] = _cell(str(cand_doc["volume"]), "filename", "medium")
    t = fields["title"]
    if t["value"]:
        fields["language"] = _cell(_lang_of(t["value"]), t["source"], "medium")
    if fields["language"]["value"] == "zh" and isinstance(fields["authors"]["value"], list):
        fields["authors"]["value"] = [clean_zh_author(a) for a in fields["authors"]["value"]]
    if fields["publish_place"]["value"] is not None:
        fields["publish_place_display"] = _cell(fields["publish_place"]["value"], fields["publish_place"]["source"],
                                                fields["publish_place"]["confidence"])

    if kind == "book" and not cip and not use_ol:
        review.append("no_bibliographic_source")
    has_doi = bool(cand_doc.get("doi_primary") or _cl(cand_doc, "doi"))
    if kind == "book" and not cand_doc.get("isbn_primary") and has_doi:
        review.append("book_doi_only")

    out["match"] = match
    out["review"] = _uniq(review)
    out["display_label"] = _label(fields, kind)
    out["candidates"] = _summarise(cand_doc)
    out["lookup"] = {"openlibrary": _ol_summary(ol_record if ol_ok else None)}
    return out


# ---------------------------------------------------------------------------- labels


def disambiguate_labels(docs: list[dict[str, Any]]) -> list[list[str]]:
    """Make duplicate display labels unique (edition, then year, then volume); return what is left."""
    def groups() -> dict[str, list[dict[str, Any]]]:
        g: dict[str, list[dict[str, Any]]] = {}
        for d in docs:
            g.setdefault(d["display_label"].casefold(), []).append(d)
        return {k: v for k, v in g.items() if len(v) > 1}

    def suffix(d: dict[str, Any], stage: str) -> str:
        from deeptutor.services.rag.bib_label import BibDisplayLabel

        f = d["fields"]
        cjk = bool(_CJK_RE.search(d["display_label"]))
        if stage == "edition" and f.get("edition_num", {}).get("value"):
            n = f["edition_num"]["value"]
            return f" 第{n}版" if cjk else f" ({n} ed.)"
        if stage == "year" and f["year"]["value"]:
            return f" ({f['year']['value']})"
        if stage == "volume" and f["volume"]["value"]:
            vol = f["volume"]["value"]
            if cjk:
                return BibDisplayLabel.append_volume("", str(vol), cjk=True)
            return f" (Vol. {vol})"
        return ""

    for stage in ("edition", "year", "volume"):
        for grp in groups().values():
            for d in grp:
                suf = suffix(d, stage)
                if suf and suf.strip() not in d["display_label"]:
                    d["display_label"] += suf
    return [[d["source_path"] for d in grp] for grp in groups().values()]


# ---------------------------------------------------------------------------- overrides


def _year_from_text(value: Any) -> int | None:
    """A 4-digit year 1400-2100 inside a string such as '2013年'."""
    m = re.search(r"(?<!\d)(1[4-9]\d{2}|20\d{2}|2100)(?!\d)", str(value if value is not None else ""))
    return int(m.group(1)) if m else None


def _override_value(doc: dict[str, Any], field: str, value: Any) -> Any:
    if value == "":
        return None
    if field == "year":
        return _year_from_text(value)
    if field == "authors":
        if isinstance(value, str):
            value = [x.strip() for x in re.split(r"[;；]", value) if x.strip()]
        if isinstance(value, list) and doc.get("kind") == "paper":
            return [x if isinstance(x, dict) else {"name": str(x)} for x in value]
    return value


def apply_overrides_checked(
    merged_docs: list[dict[str, Any]], overrides: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Apply overrides to a copy; returns ``(docs, warnings)``.

    ``overrides`` is keyed by the candidate ``sha256`` (or ``source_path``; both may be present,
    the sha256 entry wins). Unknown field names, a non-``true`` ``accept``, ISBNs that fail the
    checksum and years without a 4-digit year are ignored and counted as warnings. ``""`` or null
    clears a field (also the ISBN). For a changed document the display label is rebuilt with the
    normal label logic and ``edition_num`` follows an edition override.
    """
    warnings = 0
    out: list[dict[str, Any]] = []
    for doc in merged_docs:
        d = copy.deepcopy(doc)
        ov: dict[str, Any] = {}
        for key in (d.get("source_path"), d.get("sha256")):
            if key and isinstance((overrides or {}).get(key), dict):
                ov.update(overrides[key])
        accept = False
        changed = False
        for field, value in ov.items():
            if field == "accept":
                if value is True:
                    accept = True
                else:
                    warnings += 1
                continue
            if field not in ALL_KEYS:
                warnings += 1
                continue
            if value in ("", None):
                new: Any = None
            elif field == "isbn":
                new = normalize_isbn(value) if isinstance(value, str) else None
                if new is None:
                    warnings += 1
                    continue
            elif field == "year":
                new = _year_from_text(value)
                if new is None:
                    warnings += 1
                    continue
            else:
                new = _override_value(d, field, value)
            if field == "publish_place":
                new = normalize_place(new) if isinstance(new, str) else None
                d["fields"]["publish_place_display"] = {"value": new, "source": "user", "confidence": "high"}
            d["fields"][field] = {"value": new, "source": "user", "confidence": "high"}
            changed = True
            if field == "edition":
                n = parse_edition(new) if new is not None else None
                d["fields"]["edition_num"] = {"value": n, "source": "user", "confidence": "high"}
        if "authors" in ov and isinstance(d["fields"]["authors"].get("value"), list):
            title = (d["fields"].get("title") or {}).get("value")
            if _lang_of(title) == "zh":  # same rule as the merge: a Chinese book keeps the Chinese name only
                d["fields"]["authors"]["value"] = [clean_zh_author(a) for a in d["fields"]["authors"]["value"]]
        if changed:
            if d.get("kind") == "note":
                d["display_label"] = f"{d['fields']['title']['value'] or ''}（笔记）"
            else:
                d["display_label"] = _label(d["fields"], d.get("kind") or "other")
        if accept:
            d["review"] = []
        out.append(d)
    return out, warnings


def classify_duplicate_groups(
    docs: list[dict[str, Any]], groups: list[list[str]]
) -> tuple[list[list[str]], list[list[str]]]:
    """Split remaining duplicate-label groups into true duplicate files (same DOI, ISBN or sha256)
    and genuine label collisions."""
    by_path = {d["source_path"]: d for d in docs}
    same_id: list[list[str]] = []
    collisions: list[list[str]] = []
    for g in groups:
        ds = [by_path[p] for p in g if p in by_path]
        def uniform(get: Any) -> bool:
            vals = {get(d) for d in ds}
            return len(vals) == 1 and None not in vals
        if ds and (uniform(lambda d: (d["fields"]["doi"]["value"] or "").lower() or None)
                   or uniform(lambda d: d["fields"]["isbn"]["value"])
                   or uniform(lambda d: d.get("sha256"))):
            same_id.append(g)
        else:
            collisions.append(g)
    return same_id, collisions


def apply_overrides(merged_docs: list[dict[str, Any]], overrides: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply user overrides ``{sha256 or source_path: {field: value, ..., "accept": true}}`` to a copy."""
    return apply_overrides_checked(merged_docs, overrides)[0]


def esc(text: Any) -> str:
    """HTML-escape any value (review page)."""
    return html.escape(str(text if text is not None else ""), quote=True)
