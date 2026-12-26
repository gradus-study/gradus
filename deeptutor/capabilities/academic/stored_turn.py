# MIT-licensed project file (not derived from DeepTutor sources).
"""What the conversation keeps of an academic turn's working material.

Later turns pay for the whole exchange out of a history budget that is smaller than one long
tool result, and an exchange that does not fit pushes out the conversation before it. The agent
works with the full material; afterwards what is long and can be read again is only named.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import Any

from deeptutor.capabilities.academic.course_tools import (
    CONFIRMED_TOOLS,
    WRITE_OUTLINE,
    outline_names,
)
from deeptutor.capabilities.academic.reading import without_steps
from deeptutor.services.llm.provider_core.openai_responses import split_tool_call_id

#: Longer texts are not kept.
MAX_KEPT_TOKENS = 500
#: Ends the first line of a result that says by itself what the rest is.
BODY = "\n<sent_file "
#: Their results are what the student wrote, which no later call brings back.
_STUDENT_WORDS = frozenset({"ask_user"}) | CONFIRMED_TOOLS
#: Arguments that hold the text of a file, and whether the call put that text into it.
_FILE_TEXTS = {
    "write_file": {"content": True},
    "edit_file": {"old_text": False, "new_text": True},
}
#: What these tools answer when the file was changed (tools/file_tools.py); it names the path.
_SAVED = re.compile(r"Successfully (?:wrote \d+ bytes to|edited) (.+)", re.DOTALL)
#: As much of a file's text as tells which one it was.
_OPENING_CHARS = 200


def condense(
    turn: dict[str, Any],
    count_tokens: Callable[[str], int],
    can_read: Callable[[str], bool],
) -> None:
    """Change the record of a finished turn in place.

    ``can_read`` tells whether a later turn can open a path of the workspace.
    """

    def is_long(text: str) -> bool:
        # A token has at least one byte, so a short text need not be counted.
        return len(text.encode()) > MAX_KEPT_TOKENS and count_tokens(text) > MAX_KEPT_TOKENS

    asked: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for message in turn["messages"]:
        for call in message.get("tool_calls") or []:
            asked[call["id"]] = (message, call)
        content = message.get("content")
        if message["role"] == "tool" and isinstance(content, str):
            request, call = asked[message["tool_call_id"]]
            tool = str(call["function"].get("name") or "")
            saved = _SAVED.fullmatch(content) if tool in _FILE_TEXTS else None
            if saved:
                _shorten_file_texts(request, call, saved[1], is_long, can_read)
            if tool == WRITE_OUTLINE:
                _shorten_outline(request, call, is_long)
            if tool not in _STUDENT_WORDS:
                message["content"] = _result(tool, without_steps(tool, content), is_long)
        elif message["role"] == "user" and isinstance(content, list):
            message["content"] = _without_pictures(content)


def _result(tool: str, content: str, is_long: Callable[[str], bool]) -> str:
    if not is_long(content):
        return content
    head, body, _ = content.partition(BODY)
    what = f"{head} " if body else ""
    return f"[{what}Not kept after that turn; call {tool} again if it is needed.]"


def _shorten_file_texts(
    message: dict[str, Any],
    call: dict[str, Any],
    path: str,
    is_long: Callable[[str], bool],
    can_read: Callable[[str], bool],
) -> None:
    try:
        arguments = json.loads(call["function"].get("arguments") or "")
    except (TypeError, ValueError):
        return
    if not isinstance(arguments, dict):
        return
    texts = _FILE_TEXTS[call["function"]["name"]]
    long = [k for k in texts if isinstance(arguments.get(k), str) and is_long(arguments[k])]
    if not long or not can_read(path):
        return
    for key in long:
        text = arguments[key]
        # Said in full: from a bare cut the model could learn to write files that short.
        note = f"Shortened in this record only: the call itself had all {len(text)} characters"
        note += (
            f" and saved them. To see the file as it is now, call workspace_read with path={json.dumps(path, ensure_ascii=False)}."
            if texts[key]
            else ", which were replaced."
        )
        arguments[key] = f"{text[:_OPENING_CHARS]}\n[... {note}]"
    _replace_arguments(message, call, arguments)


def _shorten_outline(
    message: dict[str, Any], call: dict[str, Any], is_long: Callable[[str], bool]
) -> None:
    """Keep the names of a long outline: what the student saw on the card and talks about."""
    raw = call["function"].get("arguments") or ""
    try:
        arguments = json.loads(raw)
    except (TypeError, ValueError):
        return
    if not isinstance(arguments, dict) or not is_long(raw):
        return
    arguments["sections"] = (
        "[Shortened in this record only: the call itself had every point in full.]\n"
        + outline_names(arguments.get("sections"))
    )
    _replace_arguments(message, call, arguments)


def _replace_arguments(
    message: dict[str, Any], call: dict[str, Any], arguments: dict[str, Any]
) -> None:
    shortened = json.dumps(arguments, ensure_ascii=False)
    call["function"]["arguments"] = shortened
    # The Responses API gets its own copy of the call instead of the one above.
    call_id, _ = split_tool_call_id(call["id"])
    state = message.get("_provider_response_state") or {}
    for item in state.get("responses_output_items") or []:
        if item.get("type") == "function_call" and item.get("call_id") == call_id:
            item["arguments"] = shortened


def _without_pictures(parts: list[Any]) -> str:
    texts = [part["text"] for part in parts if part.get("type") == "text"]
    pictures = sum(part.get("type") == "image_url" for part in parts)
    if pictures:
        texts.append(f"[{pictures} picture(s) were shown here during that turn.]")
    return "\n\n".join(texts)


__all__ = ["BODY", "MAX_KEPT_TOKENS", "condense"]
