# MIT-licensed project file (not derived from DeepTutor sources).
"""Whether a sentence of the outline or the notes of a point are written in English.

Only letters are counted; nothing is read for its meaning. What the student wrote, formulas, source marks and
the words that explain a new term may be in any language, so they are left out of the count.
"""

from __future__ import annotations

import re

#: Letters of other scripts from this many on, and this share of all letters, make a text one that is not in
#: English. In recorded plans English notes that name terms in Chinese stay under 0.1 and Chinese ones, with
#: their units and abbreviations, are over 0.5; the shortest Chinese sentence there has 11 such letters.
LEAST_OTHER_LETTERS = 10
OTHER_SHARE = 1 / 3
#: Characters read of a text, all its lines together. Quotes or formulas that are never closed take time that grows faster than the text.
MOST_READ = 4000

_LEFT_OUT = re.compile(
    r"\$\$.*?\$\$|\$[^$\n]*\$|\\\(.*?\\\)|\\\[.*?\\\]"  # formulas
    r"|“[^”\n]*”|\"[^\"\n]*\"|‘[^’\n]*’|「[^」\n]*」|『[^』\n]*』|《[^》\n]*》"  # words quoted, titles
    r"|[(（]new\b[^()（）]*(?:[(（][^()（）]*[)）][^()（）]*)*[)）]"  # (new: its meaning)
    r"|\[[^\[\]\n]*\]",  # [3], [fig-1]
    re.S | re.I)
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")
#: From Cyrillic to the scripts of South and East Asia. Greek letters are symbols in notes.
_OTHER = re.compile(r"[\u0400-\u1cff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f]")


def is_english(*lines: str) -> bool:
    """Whether the ``lines`` together are mostly in the Latin alphabet, or have too few other letters to tell.

    A quotation or a formula is looked for within one line, so that a stray mark hides nothing of the next.
    """
    left, read = MOST_READ, []
    for line in lines:
        read.append(_LEFT_OUT.sub(" ", line[:left]))
        left -= len(line[:left])
    text = " ".join(read)
    other = len(_OTHER.findall(text))
    return other < LEAST_OTHER_LETTERS or other < OTHER_SHARE * (other + len(_LATIN.findall(text)))


__all__ = ["is_english"]
