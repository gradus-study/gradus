# MIT-licensed project file (not derived from DeepTutor sources).
"""What dialogue tutoring knows about the turns that no longer fit the conversation.

The app condenses older turns into one JSON summary (``deeptutor/capabilities/mastery/memory.py``)
and keeps every exchange word for word. The planner reads the notes with the id of the exchange
each rests on and may open one (``read_earlier_turn``); the writer reads the notes without ids.
Neither is given them as something the student said this turn or as a source to cite.
"""
from __future__ import annotations

import dataclasses
import json
import re
import time
from html import escape
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from tm.infra.model_json import read_arguments

from .conversation_context import history_math, summary_archive_ids
from .session_source import SessionSourceReader
from .attachment_notes import without_notes
from .turn_boundary import oversized_exchange_id, split_session_summary
from .turn_model import SessionSourceArguments

#: Seconds one read may take when the planner has no budget of its own.
READ_TIMEOUT_SECONDS = 10.0
#: Reads per turn, and how much of an exchange one read shows.
MAX_READS = 3
PART_CHARS = 4000

#: The app's note lists in reading order, with the heading each gets.
SECTIONS: Tuple[Tuple[str, str], ...] = (
    ("preferences", "What the student asked for"),
    ("learner_state", "What the student has shown"),
    ("open_items", "Left open"),
    ("deferred", "Put off until later"),
    ("teaching_history", "What was taught"),
    ("source_anchors", "Passages used"),
)
#: Where a passage was found helps the planner search again; the writer could only miscite it.
_PLANNER_ONLY = frozenset({"source_anchors"})
_ARCHIVE_ID = re.compile(r"hs-tutor-[A-Za-z0-9_-]+", re.I)
#: Stands for a removed id while the text around it is tidied; every id becomes one character, so the
#: patterns below need no nested repetition.
_GONE = "\x00"
_BRACKETED = re.compile(r"[ \t]?([\[(（【])([^\[\](（）)【】\n]*)([\])）】])")
_SEPARATOR = re.compile(r"([,，、;；])")
#: What a bracket still says once its ids are gone, when it only pointed at them.
_POINTING_WORDS = re.compile(r"\b(?:see|cf|and|or|in|from|exchanges?|archives?|turns?)\b|参见|参考|见|和|与|及|[\s.:：]", re.I)
_LOOSE = re.compile(r"\x00(?:[\s,，、;；]*\x00)*")
_CJK = re.compile(r"[\u3400-\u9fff]")

#: Tool feedback by the reader's error code; every other code is a read that broke.
_READ_ERRORS = {
    "invalid_arguments": "Invalid arguments: give an archive_id and, for another part of a long exchange, "
                         "an offset below its total_chars.",
    "read_source_limit": "Limit reached (three reads per turn). Plan with what you have.",
    "archive_id_not_in_summary": "Unknown archive_id. Use one shown in <session_summary>, "
                                 "<earlier_points> or <missing_turn>.",
}
_READ_FAILED = ("That exchange could not be read this time. Plan from its summary note or its points; "
                "do not state exact words or steps they do not give.")


def strip_archive_ids(text: str) -> str:
    """``text`` without archive ids, which mean nothing outside the planner's own tool.

    A bracket keeps what else it holds (``[1, hs-tutor-16]`` stays ``[1]``) and goes when it held only ids;
    an id inside a sentence becomes words, so the sentence still reads.
    """
    text = _ARCHIVE_ID.sub(_GONE, text)
    if _GONE not in text:
        return text
    return _LOOSE.sub(_in_words, _BRACKETED.sub(_tidy_bracket, text))


def _tidy_bracket(match: re.Match[str]) -> str:
    opening, inner, closing = match.groups()
    if _GONE not in inner:
        return match[0]
    pieces = _SEPARATOR.split(inner)
    kept = [part.replace(_GONE, "").strip(" :：") for part in pieces[::2]
            if _GONE not in part or _POINTING_WORDS.sub("", part.replace(_GONE, ""))]
    kept = [part for part in kept if part]
    if not kept:
        return ""
    separator = pieces[1] if len(pieces) > 1 else ""
    lead = match[0][:match[0].index(opening)]
    return lead + opening + (separator + " " if separator in ",;" else separator).join(kept) + closing


def _in_words(match: re.Match[str]) -> str:
    around = match.string[max(0, match.start() - 2):match.end() + 2]
    return "之前那一轮" if _CJK.search(around) else "an earlier turn"


@dataclasses.dataclass(frozen=True)
class SessionMemory:
    """The notes on earlier turns of one conversation.

    Attributes:
        notes: ``(section, note, archive ids)`` in :data:`SECTIONS` order.
        missing: the id of the exchange right before the student's message when it alone was
            too long for the app to send, else ``""``.
        archive_ids: the ids this turn may open.
        unread_chars: length of the system text in front of the conversation when no note could
            be read from it, else 0.
    """

    notes: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = ()
    missing: str = ""
    archive_ids: frozenset[str] = frozenset()
    unread_chars: int = 0

    @classmethod
    def read(cls, messages: Sequence[Mapping[str, Any]]) -> "SessionMemory":
        summary, rest = split_session_summary(messages)
        missing = oversized_exchange_id(messages)
        # split_session_summary only returns a JSON object of the app's format.
        data = json.loads(summary) if summary else {}
        notes = []
        for section, _heading in SECTIONS:
            entries = data.get(section)
            for entry in entries if isinstance(entries, list) else ():
                if not isinstance(entry, Mapping):
                    continue
                note = " ".join(history_math(str(entry.get("note") or "")).split())
                ids = entry.get("archive_ids")
                if note:
                    notes.append((section, note, tuple(
                        item for item in ids if isinstance(item, str) and _ARCHIVE_ID.fullmatch(item))
                        if isinstance(ids, list) else ()))
        ids = summary_archive_ids(summary) | ({missing} if missing else set())
        # The app sends no other system text in service mode, so what is left there is a summary too.
        unread = summary + "".join(row.text.strip() for row in rest if row.role == "system")
        return cls(tuple(notes), missing, frozenset(ids), 0 if notes else len(unread))

    @property
    def earlier_turns(self) -> bool:
        """Whether the conversation began before the messages sent with this turn."""
        return bool(self.notes or self.missing or self.unread_chars)

    def without_notes(self) -> "SessionMemory":
        """Only the pointer to the missing exchange: the notes do not fit the context."""
        return SessionMemory((), self.missing, frozenset({self.missing} if self.missing else ()))

    def opening(self, archive_ids: Iterable[str]) -> "SessionMemory":
        """The same notes, with further exchanges that may be opened."""
        return dataclasses.replace(self, archive_ids=self.archive_ids.union(archive_ids))

    def for_planner(self, *, can_read: bool) -> str:
        """The planner's block; ids are shown only when it can open them."""
        rows = [(section, note + (f" [{', '.join(ids)}]" if can_read and ids else ""))
                for section, note, ids in self.notes]
        parts = [_block(rows)] if rows else []
        if self.missing:
            attribute = f' archive_id="{escape(self.missing)}"' if can_read else ""
            parts.append(f"<missing_turn{attribute}>The exchange right before the student's latest message "
                         "was too long to be shown here.</missing_turn>")
        return "\n".join(parts)

    def for_writer(self) -> str:
        """The writer's block: no ids and no passages, so nothing in it can be cited."""
        rows = [(section, strip_archive_ids(note)) for section, note, _ids in self.notes
                if section not in _PLANNER_ONLY]
        return _block(rows) if rows else ""


def _block(rows: Sequence[Tuple[str, str]]) -> str:
    lines = ["<session_summary>"]
    for section, heading in SECTIONS:
        notes = [note for name, note in rows if name == section]
        if notes:
            lines += [heading + ":", *("- " + escape(note, quote=False) for note in notes)]
    return "\n".join([*lines, "</session_summary>"])


class EarlierTurns:
    """The planner's reads of the exchanges its summary cites; at most three per turn.

    An exchange is fetched whole and shown in parts, so a part never starts inside a stored citation mark.
    """

    def __init__(self, owner: Any, memory: SessionMemory) -> None:
        self._owner = owner
        self._memory = memory
        self._texts: Dict[str, str] = {}
        self.reads: List[Dict[str, Any]] = []

    async def read(self, raw: str, deadline: Optional[float] = None) -> Dict[str, Any]:
        """A part of the exchange as ``Student:`` / ``Tutor:`` text, or ``{"error": ...}``.

        Without an offset the part is the beginning, except for the missing exchange: the student's message
        continues from its end.
        """
        if len(self.reads) >= MAX_READS:
            return self._error("read_source_limit")
        sent = read_arguments(raw)
        if sent.problem:
            return {"error": sent.problem}
        try:
            args = SessionSourceArguments.model_validate(sent.value)
        except (ValueError, TypeError):
            return self._error("invalid_arguments")
        text = self._texts.get(args.archive_id)
        if text is None:
            text, code = await self._fetch(args.archive_id, deadline if deadline is not None
                                           else time.monotonic() + READ_TIMEOUT_SECONDS)
            if code:
                return self._error(code)
            self._texts[args.archive_id] = text
        offset = args.offset
        if "offset" not in args.model_fields_set and args.archive_id == self._memory.missing:
            offset = max(0, len(text) - PART_CHARS)
        if offset >= len(text):
            return self._error("invalid_arguments")
        part = text[offset:offset + PART_CHARS]
        self.reads.append({"archive_id": args.archive_id, "offset": offset, "chars": len(part),
                           "total_chars": len(text)})
        out = {"archive_id": args.archive_id, "offset": offset, "total_chars": len(text), "text": part}
        if offset + len(part) < len(text):
            out["next_offset"] = offset + len(part)
        return out

    def _error(self, code: str) -> Dict[str, Any]:
        self.reads.append({"error": code})
        return {"error": _READ_ERRORS.get(code, _READ_FAILED)}

    async def _fetch(self, archive_id: str, deadline: float) -> Tuple[str, str]:
        """The whole exchange as dialogue and ``""``, or ``""`` and an error code."""
        content, offset = "", 0
        while offset is not None:
            # A reader counts reads per turn; these are pages of one, so each page gets its own.
            reader = SessionSourceReader(self._owner, {"_session_archive_ids": self._memory.archive_ids},
                                         max_chars=None)
            page = await reader.read(json.dumps({"archive_id": archive_id, "offset": offset}), deadline)
            if not page.get("ok"):
                return "", str(page["errors"][0]["code"])
            content += page["content"]
            offset = page.get("next_offset")
        text = _exchange_text(content)
        return (text, "") if text else ("", "session_source_failed")


def _exchange_text(content: str) -> str:
    """An archived exchange as dialogue; empty when it holds none."""
    from .dialogue_turn import strip_citation_markup

    try:
        messages = json.loads(content)["messages"]
        rows = []
        for message in messages:
            label = {"user": "Student: ", "assistant": "Tutor: "}.get(message.get("role"))
            body = message.get("content")
            if isinstance(body, list):
                body = "\n".join(str(part.get("text") or "[image]") for part in body
                                 if isinstance(part, Mapping))
            body = without_notes(str(body or "")) if message.get("role") == "assistant" else str(body or "")
            body = strip_citation_markup(history_math(body)).strip()
            if label and body:
                rows.append(label + body)
        return "\n\n".join(rows)
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""
