"""Deterministic Unicode-word, CJK-bigram, and plural normalization for FTS5."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import re

_CJK = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
_CJK_RUN = re.compile(f"{_CJK}+")
_WORD = re.compile(r"[^\W_]+(?:[._'+\-/][^\W_]+)*", re.UNICODE)

# High-frequency English function words dropped from OR full-text queries when
# at least one content token remains, keeping FTS5 bm25() from scanning
# near-universal posting lists.
ENGLISH_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "might",
        "more",
        "most",
        "not",
        "of",
        "on",
        "or",
        "other",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "under",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


def _singularize_ascii_word(value: str) -> str:
    """Apply the deliberately small English plural map shared by ingest/query."""
    word = value.casefold()
    if len(word) < 4 or not word.isascii() or not word.isalpha() or word.endswith("ss"):
        return word
    if word.endswith("ies"):
        return f"{word[:-3]}y"
    if word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    """Split Han runs into bigrams and non-CJK Unicode into normalized words.

    Masking Han characters before matching words keeps mixed text such as
    ``A矩阵B`` from becoming one token. Greek and other non-ASCII Unicode words
    remain supported; only ASCII words receive plural normalization. Repeated
    tokens are kept so full-text indexing preserves term frequency.
    """
    source = str(text or "")
    pieces: list[tuple[int, list[str]]] = []
    for match in _CJK_RUN.finditer(source):
        run = match.group(0)
        if len(run) == 1:
            pieces.append((match.start(), [run]))
        else:
            pieces.append(
                (
                    match.start(),
                    [run[index : index + 2] for index in range(len(run) - 1)],
                )
            )

    non_cjk = "".join(" " if _CJK_RUN.fullmatch(character) else character for character in source)
    for match in _WORD.finditer(non_cjk):
        pieces.append((match.start(), [_singularize_ascii_word(match.group(0))]))

    tokens: list[str] = []
    for _, values in sorted(pieces, key=lambda item: item[0]):
        tokens.extend(values)
    return tokens


def filter_query_tokens(tokens: list[str], *, preserve: frozenset[str] = frozenset()) -> list[str]:
    """Deduplicate tokens and drop English stopwords unless preserved or none remain."""
    unique = list(dict.fromkeys(tokens))
    filtered = [token for token in unique if token not in ENGLISH_STOPWORDS or token in preserve]
    return filtered or unique


def query_tokens(text: str, *, strip_stopwords: bool = True) -> list[str]:
    """Tokenize a search query, preserving uppercase academic identifiers.

    In mixed-case or CJK-mixed queries, uppercase tokens that collide with
    stopwords (such as ``vitamin A``, ``matrix I``, ``NOT gate``, ``维生素 A``,
    ``矩阵 I``, ``NOT 门``) are kept. Purely ASCII all-uppercase prose (at least
    three alphabetic words, all uppercase) still drops stopwords.
    """
    source = str(text or "")
    raw_tokens = tokenize(source)
    unique = list(dict.fromkeys(raw_tokens))
    if not strip_stopwords or not unique:
        return unique
    has_cjk = _CJK_RUN.search(source) is not None
    non_cjk = "".join(" " if _CJK_RUN.fullmatch(character) else character for character in source)
    raw_words = [match.group(0) for match in _WORD.finditer(non_cjk)]
    ascii_alpha_words = [
        word for word in raw_words if word.isascii() and any(char.isalpha() for char in word)
    ]
    is_all_upper = (
        not has_cjk
        and len(ascii_alpha_words) >= 3
        and all(word.isupper() for word in ascii_alpha_words)
    )
    preserved: set[str] = set()
    if not is_all_upper:
        for raw in raw_words:
            if raw.isupper():
                normalized = _singularize_ascii_word(raw)
                if normalized in ENGLISH_STOPWORDS:
                    preserved.add(normalized)
    return filter_query_tokens(unique, preserve=frozenset(preserved))


def fts_expression(tokens: list[str], *, any_term: bool = False) -> str:
    """Build a safe FTS5 expression from normalized, punctuation-free tokens."""
    unique = list(dict.fromkeys(tokens))
    if not unique:
        return ""
    operator = " OR " if any_term else " AND "
    return operator.join(f'"{token}"' for token in unique)


__all__ = [
    "ENGLISH_STOPWORDS",
    "filter_query_tokens",
    "fts_expression",
    "query_tokens",
    "tokenize",
]
