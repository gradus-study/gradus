"""Deterministic Unicode-word, CJK-bigram, and plural normalization for FTS5."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import re

_CJK = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
_CJK_RUN = re.compile(f"{_CJK}+")
_WORD = re.compile(r"[^\W_]+(?:[._'+\-/][^\W_]+)*", re.UNICODE)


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


def fts_expression(tokens: list[str], *, any_term: bool = False) -> str:
    """Build a safe FTS5 expression from normalized, punctuation-free tokens."""
    unique = list(dict.fromkeys(tokens))
    if not unique:
        return ""
    operator = " OR " if any_term else " AND "
    return operator.join(f'"{token}"' for token in unique)


__all__ = ["fts_expression", "tokenize"]
