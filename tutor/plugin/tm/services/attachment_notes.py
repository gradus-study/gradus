# MIT-licensed project file (not derived from DeepTutor sources).
"""The fixed sentences that tell a student what of their attachments was not read.

The service adds them after the tutor's words, so they are stored with the reply. In a later turn
they would read as the tutor's own words ("I could not see it"), and a model may repeat them about
a picture it does see: :func:`without_notes` takes them off the history again.
"""
from __future__ import annotations

import dataclasses
import functools
import re
from typing import Any, Mapping, Optional, Sequence, Tuple


def one_line(name: str) -> str:
    """A name on one line, of bounded length."""
    text = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", str(name or "")).split())
    return text if len(text) <= 80 else text[:60] + "…" + text[-19:]


def shown_name(filename: str, kind: str, *, english: bool) -> str:
    """How a note calls an attachment; what Markdown would read as markup is escaped."""
    name = re.sub(r"([\\`*_\[\]<>$|~!])", r"\\\1", one_line(filename))
    if not name:
        return (("the picture you sent" if kind == "image" else "the file you sent") if english
                else ("你发的图片" if kind == "image" else "你发的文件"))
    return f"“{name}”" if english else f"《{name}》"


@dataclasses.dataclass(frozen=True)
class Note:
    """One sentence for the student: what happened, what that means for the reply, what they can do.

    ``advice`` may ask for a picture; ``advice_blind`` replaces it in a turn whose models take none.
    """

    fact: str
    unused: str = ""
    advice: str = ""
    advice_blind: Optional[str] = None

    def text(self, *, blind: bool, end: str, unused: bool = True) -> str:
        advice = self.advice_blind if blind and self.advice_blind is not None else self.advice
        return self.fact + (self.unused if unused else "") + advice + end


NOTES_ZH: Mapping[str, Note] = {
    "unavailable": Note("{names}这次没能取到", "，讲解没有参考它", "，可以再问一次"),
    "gone": Note("{names}已经读不到了", "", "，需要的话请重新发一次"),
    "parsing": Note("{names}还在识别", "，这次的讲解没有参考它", "，过一会儿再问就能用上"),
    "unreadable": Note("{names}打不开", "", "，请换成 JPG 或截图再发一次", ""),
    "unreadable_file": Note("{names}没能识别出内容", "", "，请换成 PDF，或把要问的部分截图发来",
                             "，请换成 PDF 再发一次"),
    "too_long": Note("{names}太长，没有通读", "", "，可以把要问的那几页截图发来", ""),
    "no_room": Note("这次的文件内容太多，{names}没有读到", "",
                     "。可以把要问的那几页截图，或单独重新发一次这个文件", "。可以单独重新发一次这个文件"),
    "partly_read": Note("{names}共 {pages} 页，这次只读了前 {shown} 页", "",
                         "。可以把要问的那几页截图，或单独重新发一次这个文件", "。可以单独重新发一次这个文件"),
    "partly_read_alone": Note("{names}共 {pages} 页，这次只读了前 {shown} 页", "",
                               "。可以把要问的那几页截图发来", ""),
    "cut": Note("{names}内容太长，这次只读了开头的一部分", "", "。可以把要问的那几页截图发来", ""),
    "not_shown": Note("一次最多看 {limit} 张图片，这次没有看{names}"),
    "hidden": Note("这次没能看{names}", "，讲解没有参考它"),
    "page_unread": Note("{names}的第 {list} 页没能识别出来", "", "。要问这一页的话，请把它截图发来", ""),
    "pages_unread": Note("{names}的第 {list} 页没能识别出来", "", "。要问这几页的话，请把它们截图发来", ""),
    "pages_over": Note("{names}的第 {list} 页只能当图片看，一次最多看 {limit} 张，这次没有看到", "",
                       "。可以把要问的那几页截图发来"),
    "page_partial": Note("{names}的第 {list} 页没有认全，可能漏掉一些内容", "", "。要问这一页的话，请把它截图发来", ""),
    "pages_partial": Note("{names}的第 {list} 页没有认全，可能漏掉一些内容", "",
                          "。要问这几页的话，请把它们截图发来", ""),
    # Said by no turn any more; stored replies end with them, and `without_notes` must know them.
    "searched": Note("{names}太长，没有通读，只查了其中相关的部分"),
    "not_read": Note("这次没有看{names}", "，讲解没有参考它", ""),
    "blank": Note("{names}里没有识别出文字", "", "，可以截图发来", ""),
    "scan_unseen": Note("{names}是扫描件，只能当图片看，一次最多看 {limit} 张，这次没有看到它", "",
                         "。可以单独重新发一次"),
    "scan_partly": Note("{names}是扫描件，只能当图片看，一次最多看 {limit} 张，这次只看了其中 {shown} 页", "",
                         "。可以把要问的那几页截图发来"),
}

NOTES_EN: Mapping[str, Note] = {
    "unavailable": Note("{names} could not be fetched this time", ", so this reply does not draw on {it}",
                         ". You can ask again"),
    "gone": Note("{names} can no longer be read", "", ". Please send {it} again if you need {it}"),
    "parsing": Note("{names} {is} still being recognized", ", so this reply does not draw on {it}",
                     ". Ask again in a little while"),
    "unreadable": Note("{names} could not be opened", "", ". Please send {it} again as JPG or as a screenshot", ""),
    "unreadable_file": Note("Nothing could be recognized in {names}", "",
                             ". Please send a PDF, or a screenshot of the part you are asking about",
                             ". Please send a PDF instead"),
    "too_long": Note("{names} {is} too long to read in full", "",
                      ". You can send screenshots of the pages you are asking about", ""),
    "searched": Note("{names} {is} too long to read in full; only the matching passages were looked up"),
    "no_room": Note("The files were too much to read at once, and {names} {was} not read", "",
                     ". You can send screenshots of the pages you are asking about, or send the file again on its own",
                     ". You can send the file again on its own"),
    "partly_read": Note("Only the first {shown} of the {pages} pages of {names} were read this time", "",
                         ". You can send screenshots of the pages you are asking about, or send the file again "
                         "on its own", ". You can send the file again on its own"),
    "partly_read_alone": Note("Only the first {shown} of the {pages} pages of {names} were read this time", "",
                               ". You can send screenshots of the pages you are asking about", ""),
    "cut": Note("{names} is too long; only its beginning was read this time", "",
                 ". You can send screenshots of the pages you are asking about", ""),
    "not_shown": Note("At most {limit} pictures can be viewed at a time; {names} {was} not viewed this time"),
    "hidden": Note("{names} could not be viewed this time", ", so this reply does not draw on {it}"),
    "page_unread": Note("Page {list} of {names} could not be recognized", "",
                         ". To ask about it, please send a screenshot of that page", ""),
    "pages_unread": Note("Pages {list} of {names} could not be recognized", "",
                          ". To ask about them, please send screenshots of those pages", ""),
    "pages_over": Note("Some pages of {names} can only be viewed as pictures, at most {limit} at a time; "
                       "not viewed this time: {list}", "",
                       ". You can send screenshots of the pages you are asking about"),
    "page_partial": Note("Page {list} of {names} was only partly recognized, so something may be missing", "",
                         ". To ask about it, please send a screenshot of that page", ""),
    "pages_partial": Note("Pages {list} of {names} were only partly recognized, so something may be missing", "",
                          ". To ask about them, please send screenshots of those pages", ""),
    "not_read": Note("{names} {was} not looked at this time", ", so this reply does not draw on {it}"),
    "blank": Note("No text was recognized in {names}", "", ". You can send a screenshot instead", ""),
    "scan_unseen": Note("{names} {is} scanned and can only be viewed as pictures, at most {limit} at a time; "
                         "{it} {was} not viewed this time", "", ". You can send the file again on its own"),
    "scan_partly": Note("{names} is scanned and can only be viewed as pictures, at most {limit} at a time; "
                         "only {shown} of its pages were viewed this time", "",
                         ". You can send screenshots of the pages you are asking about"),
}


def note_text(note: Note, names: Sequence[str], *, english: bool, blind: bool,
              they: bool = False, **values: Any) -> str:
    """``note`` about ``names``, agreeing in number; ``they``: English "it" is the subject."""
    many = len(names) > 1
    text = note.text(blind=blind, end="." if english else "。")
    words = {"is": "are" if many else "is", "was": "were" if many else "was",
             "it": ("they" if many else "it") if they else "them" if many else "it"}
    if not english and many:
        text = text.replace("它", "它们")
    text = text.format(names=(", " if english else "、").join(names), **words, **values)
    return text[0].upper() + text[1:]


def without_notes(reply: str) -> str:
    """``reply`` without the notes at its end; the same words anywhere else stay."""
    while True:
        body, gap, last = reply.rstrip().rpartition("\n\n")
        if not gap or not body.strip() or not any(p.fullmatch(last) for p in _patterns()):
            return reply
        reply = body


# A file name may hold a pair of the marks that stand around it.
_NAME_ZH = r"(?:《(?:[^《》\n]|《[^《》\n]*》)+》|你发的图片|你发的文件)"
_NAME_EN = r"(?:“(?:[^“”\n]|“[^“”\n]*”)+”|[Tt]he picture you sent|[Tt]he file you sent)"
_FIELDS = {"limit": r"\d+", "shown": r"\d+", "pages": r"\d+", "list": r"\d+(?:(?:, |、)\d+)*",
           "is": "(?:is|are)", "was": "(?:was|were)", "it": "(?:it|they|them)"}


@functools.cache
def _patterns() -> Tuple[re.Pattern[str], ...]:
    """What :func:`note_text` can say, from the sentences themselves so that the two cannot differ."""
    found = {}
    for notes, name, comma, end in ((NOTES_ZH, _NAME_ZH, "、", "。"), (NOTES_EN, _NAME_EN, ", ", ".")):
        fields = {**_FIELDS, "names": f"{name}(?:{comma}{name})*"}
        for note in notes.values():
            # Stored replies that pointed to academic affairs end without ``unused``.
            for unused in (True, False):
                for blind in (False, True):
                    parts = re.split(r"\{(\w+)\}", note.text(blind=blind, end=end, unused=unused))
                    pattern = "".join(fields[part] if i % 2 else re.escape(part).replace("它", "它们?")
                                      for i, part in enumerate(parts))
                    found[pattern] = re.compile(pattern)
    return tuple(found.values())


__all__ = ["NOTES_EN", "NOTES_ZH", "note_text", "one_line", "shown_name", "without_notes"]
