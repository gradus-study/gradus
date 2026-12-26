"""TM 的唯一模型出口：OpenAI Responses API（主协议）与 Chat Completions（第二协议）。

传输层从 urllib 换到官方 `openai` SDK 的 `AsyncOpenAI`；调用点、协议分派、
请求体、超时、重试与取消语义保持不变。只有本文件可以构造模型端点请求。

要点：

- `AsyncOpenAI(max_retries=0)`：SDK 自身不重试；现有重试策略（仅 chat stream 的
  `stream_options` 400 回退）仍在本类里。
- `base_url` 由调用方从现有注册表解析后传入；key 的读取仍由 `ModelRegistry.key_for` 负责。
- 返回 `(text, error)`：`error` 非空即失败。流式中途异常时不保留已收到的部分文本，返回
  `("", "stream_truncated: <异常类型>")`；warning 日志只记调用方/模型、已收到字符数与
  异常类型，不记正文。未收到任何内容时的错误路径不变。
- 超时沿用调用点传入的现有值，并作为每次请求的 SDK timeout。
- 用户邮箱仍以 `X-OpenWebUI-User-Email` 透传，只加在生成类调用上。
- `responses_tools` streams completed calls to a validator and returns output items for stateless replay;
  `chat_tools` preserves assistant tool calls and accepts tool-result messages. Neither changes text-call bodies.
- A model registered with `instructions_as: "developer"` gets its system prompt as a developer-role
  item (Responses `input` / chat `messages`) instead of `instructions` / `system`; some relays drop those.
  Other models keep the original request bytes.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import platform
import re
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import httpx2
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI

from .model_json import read_arguments
from .registry import ModelRegistry
from .stream_watchdog import StreamTimeout, StreamWatchdog

log = logging.getLogger("teaching_manifold")

_DATA_URI_RE = re.compile(r"data:image/[A-Za-z0-9.+-]*;base64,[A-Za-z0-9+/=_\\-]*")
_LONG_B64_RE = re.compile(r"[A-Za-z0-9+/_-]{200,}={0,2}")
_STREAM_USAGE_GRACE_SECONDS = 2.0
# Reasoning has independent ordering on some relays, so only unknown/refusal channels
# after answer text indicate that output may have left the answer channel.
_TEXT_CHANNEL_DELTAS = ("response.output_text.delta", "response.function_call_arguments.delta")
#: The relay's code for a stream its provider broke off.
STREAM_INCOMPLETE = "stream_incomplete"
_REASONING_DELTAS = ("response.reasoning_text.delta", "response.reasoning_summary_text.delta")
_EVENT_TYPE_RE = re.compile(r"[^0-9A-Za-z_.]")


def _system_as_developer(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rename system-role items to developer in place order; replayed tool items keep their positions."""
    return [{**m, "role": "developer"} if isinstance(m, dict) and m.get("role") == "system" else m
            for m in messages]


def _safe_event_type(value: Any) -> str:
    """Upstream event or item type reduced to a short identifier safe for logs."""
    return _EVENT_TYPE_RE.sub("", str(value))[:60] or "unknown"


def _final_output_text(response: dict[str, Any]) -> str | None:
    """Message output_text of a terminal response object, or None when it lists no output."""
    output = response.get("output")
    if not isinstance(output, list):
        return None
    texts: list[str] = []
    for item in output:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if (isinstance(part, dict) and part.get("type") == "output_text"
                        and isinstance(part.get("text"), str)):
                    texts.append(part["text"])
    return "".join(texts)


def _terminal_messages(response: dict[str, Any]) -> list[tuple[Any, dict[int, str]]]:
    """Message items of `response.output` in order: (item id, {content_index: output_text})."""
    messages: list[tuple[Any, dict[int, str]]] = []
    output = response.get("output")
    if not isinstance(output, list):
        return messages
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        texts = {part_index: part["text"]
                 for part_index, part in enumerate(item.get("content") or [])
                 if isinstance(part, dict) and part.get("type") == "output_text"
                 and isinstance(part.get("text"), str)}
        messages.append((item.get("id"), texts))
    return messages


def _has_refusal(item: Any) -> bool:
    return isinstance(item, dict) and any(
        isinstance(p, dict) and p.get("type") == "refusal" for p in item.get("content") or [])


def _item_has_text(item: Any) -> bool:
    return isinstance(item, dict) and item.get("type") == "message" and any(
        isinstance(p, dict) and p.get("type") == "output_text" and p.get("text")
        for p in item.get("content") or [])


def _item_is_nontext_output(item: dict[str, Any]) -> bool:
    """Unknown output items remain failures; reasoning ordering is channel-dependent."""
    kind = str(item.get("type") or "")
    return kind not in ("message", "reasoning") and not kind.endswith("_call")


def _reasoning_text_chars(item: dict[str, Any]) -> int:
    """Count reasoning content and summaries without retaining their text."""
    return sum(len(entry["text"])
               for name in ("content", "summary") for entry in item.get(name) or []
               if isinstance(entry, dict) and isinstance(entry.get("text"), str))


def _output_summary(response: dict[str, Any]) -> dict[str, Any]:
    """Status, incomplete reason and item/part counts of a response object (no text)."""
    summary: dict[str, Any] = {}
    try:
        if not isinstance(response, dict):
            return summary
        if response.get("status") is not None:
            summary["response_status"] = _safe_event_type(response.get("status"))
        details = response.get("incomplete_details")
        if isinstance(details, dict) and details.get("reason") is not None:
            summary["incomplete_reason"] = _safe_event_type(details.get("reason"))
        output = response.get("output")
        if isinstance(output, list):
            types: dict[str, int] = {}
            parts = reasoning_chars = 0
            reasoning_encrypted = False
            for item in output:
                if not isinstance(item, dict):
                    continue
                name = _safe_event_type(item.get("type"))
                if name in types or len(types) < 8:
                    types[name] = types.get(name, 0) + 1
                if item.get("type") == "message":
                    parts += sum(1 for part in item.get("content") or []
                                 if isinstance(part, dict) and part.get("type") == "output_text")
                elif item.get("type") == "reasoning":
                    reasoning_chars += _reasoning_text_chars(item)
                    reasoning_encrypted |= bool(item.get("encrypted_content"))
            summary.update(final_output_items=len(output), final_output_item_types=types,
                           final_output_text_parts=parts,
                           final_output_reasoning_chars=reasoning_chars,
                           final_output_reasoning_encrypted=reasoning_encrypted,
                           final_output_text_chars=len(_final_output_text(response) or ""))
    except Exception:  # noqa: BLE001, S110 - diagnostics must never affect the text
        pass
    return summary


def _snapshot_mismatch(key: tuple[int, int], assembled: str, done: str) -> dict[str, Any]:
    """Describe a done/delta disagreement by lengths, hashes and the first differing offset."""
    first_diff = next((i for i, (a, b) in enumerate(zip(assembled, done)) if a != b),
                      min(len(assembled), len(done)))
    return {"output_index": key[0], "content_index": key[1],
            "delta_chars": len(assembled), "done_chars": len(done), "first_diff": first_diff,
            "delta_sha1": hashlib.sha1(assembled.encode("utf-8", "surrogatepass")).hexdigest()[:10],
            "done_sha1": hashlib.sha1(done.encode("utf-8", "surrogatepass")).hexdigest()[:10]}


class _ResponseTextState:
    """Track ordered text snapshots and unfinished output items during streaming."""

    def __init__(self) -> None:
        self.items: set[int] = set()
        self.finished_items: set[int] = set()
        self.message_items: set[int] = set()
        self.reasoning_items: set[int] = set()
        self.reasoning_snapshot_chars: dict[int, int] = {}
        self.reasoning_delta_chars = 0
        self.reasoning_encrypted = False
        self.item_indices: Dict[str, int] = {}
        self.pending_calls: set[int] = set()
        self.parts: Dict[Tuple[int, int], str] = {}
        self.finished_parts: set[Tuple[int, int]] = set()
        self.completed_text: Dict[Tuple[int, int], str] = {}
        # Done snapshots that replaced different text (lengths/hashes only).
        self.snapshot_mismatches: list[dict[str, Any]] = []
        # Unknown/refusal deltas can replace answer text even when the response completes.
        # Reasoning ordering alone is not evidence of a partial answer.
        self.reasoning_chars_after_text = 0
        self.terminal_reasoning_chars_after_text = 0
        self.trailing_nontext_chars = 0     # non-text delta chars since the last new text
        self.nontext_after_text_chars = 0   # all non-text delta chars after the first text
        self.dropped_delta_chars = 0        # text deltas into parts that were already done
        # Dropped chars per (output_index, content_index) not yet covered by a longer
        # snapshot of that same part; another part's snapshot never clears them.
        self.uncovered_dropped: dict[tuple[int, int], int] = {}
        self.terminal_nontext_items = 0     # non-text output after the answer in response.output
        self.delta_keys: set[tuple[int, int]] = set()   # text parts that received deltas
        self.refusal_seen = False           # a refusal anywhere: delta, part, item or terminal
        self.nontext_delta_types: dict[str, int] = {}

    def _note_replacement(self, key: tuple[int, int], current: str, done: str, *,
                          after_done: bool) -> None:
        # Every done snapshot that replaces different nonempty text is recorded, including a
        # later snapshot over an earlier done one. Diagnostics must never affect the text.
        try:
            if current and done != current:
                self.snapshot_mismatches.append(
                    {**_snapshot_mismatch(key, current, done), "after_done": after_done})
        except Exception:  # noqa: BLE001, S110 - logging must never change the returned text
            pass

    def _snapshot(self, key: Tuple[int, int], text: Any, *, done: bool) -> None:
        # Nonempty done snapshots outrank deltas; late empty/shorter snapshots cannot erase them.
        self.parts.setdefault(key, "")
        if isinstance(text, str):
            if done:
                previous = self.completed_text.get(key)
                if text and (previous is None or len(text) > len(previous)):
                    self._note_replacement(key, self.parts[key], text, after_done=previous is not None)
                    if len(text) > len(self.parts[key]):
                        self.trailing_nontext_chars = 0
                        self.uncovered_dropped.pop(key, None)
                    self.completed_text[key] = self.parts[key] = text
            elif key not in self.completed_text and len(text) > len(self.parts[key]):
                self.parts[key] = text
                self.trailing_nontext_chars = 0
        if done and key in self.completed_text:
            self.finished_parts.add(key)

    def update(self, data: Dict[str, Any]) -> bool:
        """Return whether new output invalidates a tentative usage-only grace."""
        kind = data.get("type")
        item = data.get("item") or {}
        index = data.get("output_index")
        if index is None:
            index = self.item_indices.get(data.get("item_id"), 0)
        new_output = False
        self._note_channel(kind, data)
        if kind in ("response.output_item.added", "response.output_item.done"):
            new_output = (kind.endswith(".added") and index not in self.items
                          and item.get("type") != "reasoning")
            self.items.add(index)
            if item.get("type") == "message":
                self.message_items.add(index)
            elif item.get("type") == "reasoning":
                self.reasoning_items.add(index)
                self.reasoning_snapshot_chars[index] = max(
                    self.reasoning_snapshot_chars.get(index, 0), _reasoning_text_chars(item))
                self.reasoning_encrypted |= bool(item.get("encrypted_content"))
            if item.get("id"):
                self.item_indices[item["id"]] = index
            if kind.endswith(".done"):
                self.finished_items.add(index)
                self.pending_calls.discard(index)
                if _has_refusal(item):
                    self.refusal_seen = True
                for part_index, part in enumerate(item.get("content") or []):
                    if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                        key = (index, part_index)
                        self._snapshot(key, part["text"], done=True)
            elif item.get("type") not in ("message", "reasoning") and index not in self.finished_items:
                self.pending_calls.add(index)
        elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            if index not in self.finished_items:
                self.pending_calls.add(index)
        elif kind in ("response.content_part.added", "response.content_part.done",
                      "response.output_text.delta", "response.output_text.done"):
            key = (index, data.get("content_index", 0))
            part = data.get("part") or {}
            if kind.startswith("response.content_part.") and part.get("type") != "output_text":
                return False
            new_output = key not in self.parts
            self.parts.setdefault(key, "")
            if kind == "response.output_text.delta":
                piece = data.get("delta")
                if isinstance(piece, str) and piece:
                    self.delta_keys.add(key)
                if isinstance(piece, str) and key not in self.finished_parts:
                    self.parts[key] += piece
                    if piece:
                        self.trailing_nontext_chars = 0
                elif isinstance(piece, str):
                    self.dropped_delta_chars += len(piece)
                    self.uncovered_dropped[key] = self.uncovered_dropped.get(key, 0) + len(piece)
            else:
                text = part.get("text") if kind.startswith("response.content_part.") else data.get("text")
                self._snapshot(key, text, done=kind.endswith(".done"))
        return new_output

    def has_text(self) -> bool:
        return any(self.parts.values())

    @property
    def unfinished_delta_parts(self) -> int:
        """Text parts that received deltas but never got a done or item.done snapshot."""
        return sum(1 for key in self.delta_keys if key not in self.finished_parts)

    @property
    def uncovered_dropped_chars(self) -> int:
        return sum(self.uncovered_dropped.values())

    def reconcile_terminal(self, response: dict[str, Any]) -> list[str] | None:
        """Final text parts in `response.output` order, merged with the stream.

        Terminal message items match streamed items by id, or by order among message items
        when ids are missing; each streamed item is used at most once. For a matched part
        the longer raw text wins, so a stale shorter terminal value never replaces streamed
        text. Terminal-only items stay at their terminal position; streamed items the
        terminal output omits stay at their streamed position. None when the terminal
        output lists no message items.
        """
        terminal = _terminal_messages(response)
        if not terminal:
            return None
        streamed = sorted({key[0] for key in self.parts} | self.message_items)
        by_id = dict(self.item_indices)
        identified = set(by_id.values())
        claimed = {by_id[item_id] for item_id, _ in terminal if item_id in by_id}
        used: set[int] = set()
        matches: list[int | None] = []
        for item_id, _ in terminal:
            if item_id in by_id:
                index: int | None = by_id[item_id]
            else:
                # No usable id: the next unmatched streamed message in order. A terminal
                # id we never saw may only take a streamed item that had no id either.
                index = next((i for i in streamed if i not in used and i not in claimed
                              and (not item_id or i not in identified)), None)
            if index is not None and index in used:
                index = None   # never use one streamed item's text twice
            if index is not None:
                used.add(index)
            matches.append(index)
        merged: list[str] = []
        pending = [index for index in streamed if index not in used]

        def streamed_item(index: int) -> list[str]:
            return [self.parts[key] for key in sorted(self.parts) if key[0] == index]

        for (_, texts), index in zip(terminal, matches):
            if index is None:
                merged.extend(texts[part] for part in sorted(texts))
                continue
            while pending and pending[0] < index:
                merged.extend(streamed_item(pending.pop(0)))
            part_indices = sorted({key[1] for key in self.parts if key[0] == index} | set(texts))
            for part in part_indices:
                key = (index, part)
                current, final = self.parts.get(key, ""), texts.get(part, "")
                if len(final) > len(current):
                    self.uncovered_dropped.pop(key, None)
                    current = final
                merged.append(current)
        for index in pending:
            merged.extend(streamed_item(index))
        return merged

    def inspect_terminal(self, response: dict[str, Any]) -> None:
        """Refusal parts anywhere, and non-text output after the answer."""
        try:
            output = response.get("output")
            if not isinstance(output, list):
                return
            if any(_has_refusal(item) for item in output):
                self.refusal_seen = True
            if not self.has_text() and not any(_item_has_text(item) for item in output):
                return
            last_text_item = max((i for i, item in enumerate(output) if _item_has_text(item)),
                                 default=-1)
            self.terminal_nontext_items += sum(
                1 for i, item in enumerate(output)
                if i > last_text_item and isinstance(item, dict) and _item_is_nontext_output(item))
            self.terminal_reasoning_chars_after_text = sum(
                _reasoning_text_chars(item) for i, item in enumerate(output)
                if i > last_text_item and isinstance(item, dict) and item.get("type") == "reasoning")
        except Exception:  # noqa: BLE001, S110 - inspection must never change the parsed text
            pass

    def rejection(self) -> tuple[str, str] | None:
        """(error code, log reason) when the assembled body must not be delivered.

        Checked once on the assembled result, streamed or not: a refusal anywhere fails the
        call, with or without text; non-text output after the last text means the answer left
        the text channel.
        """
        if self.refusal_seen:
            return "content_filtered: refusal", "refusal"
        if self.trailing_nontext_chars or self.terminal_nontext_items:
            return "stream_truncated: nontext_after_text", "nontext_after_text"
        return None

    def _note_channel(self, kind: Any, data: dict[str, Any]) -> None:
        # Counts only; a malformed event must never change the parsed text.
        try:
            if not isinstance(kind, str):
                return
            part = data.get("part") or {}
            if kind.startswith("response.refusal.") or (
                    kind.startswith("response.content_part.") and isinstance(part, dict)
                    and part.get("type") == "refusal"):
                self.refusal_seen = True
            piece = data.get("delta")
            size = len(piece) if isinstance(piece, str) else 0
            if kind in _REASONING_DELTAS:
                self.reasoning_delta_chars += size
                if self.has_text():
                    self.reasoning_chars_after_text += size
                return
            if not self.has_text() or not kind.endswith(".delta") or kind in _TEXT_CHANNEL_DELTAS:
                return
            if size:
                self.trailing_nontext_chars += size
                self.nontext_after_text_chars += size
                name = _safe_event_type(kind)
                if name in self.nontext_delta_types or len(self.nontext_delta_types) < 8:
                    self.nontext_delta_types[name] = self.nontext_delta_types.get(name, 0) + 1
        except Exception:  # noqa: BLE001, S110 - diagnostics must never affect the text
            pass

    @property
    def can_finish(self) -> bool:
        return any(self.parts[key] for key in self.finished_parts) and not self.pending_calls

    @property
    def complete(self) -> bool:
        return (self.can_finish
                and self.message_items <= (self.finished_items | {key[0] for key in self.finished_parts})
                and self.parts.keys() <= self.finished_parts)

    def text_parts(self) -> List[str]:
        return [self.parts[key] for key in sorted(self.parts)]


def _broke_off(exc: Exception) -> bool:
    """Whether a stream ended before its last event, rather than being refused or falling silent.

    An event cut off in the middle cannot be decoded. When what is left of it says that the response failed
    or was stopped (by a filter, for one), the stream did not merely break off.
    """
    if getattr(exc, "code", None) == STREAM_INCOMPLETE:
        return True
    if isinstance(exc, ValueError):
        rest = str(getattr(exc, "doc", ""))
        return not any(kind in rest for kind in ("response.failed", "response.incomplete"))
    cause = exc.__cause__ if isinstance(exc, APIConnectionError) else exc
    return (isinstance(cause, httpx2.TransportError) and not isinstance(cause, httpx2.TimeoutException)
            and not isinstance(exc, APITimeoutError))


def _received_calls(items: Dict[int, Dict[str, Any]], finished: set,
                    tools: Sequence[Dict[str, Any]], aliases: Mapping[str, str]) -> List[Dict[str, Any]]:
    """The output of a stream that broke off, as far as it can be used and sent back; ``[]`` without a call.

    It ends with the last call before the first one that did not arrive whole: a later call may rely on that
    one, as submitting relies on writing. A call is whole when the stream said it was finished and not that it
    is incomplete, it names a tool on offer, and its arguments can be read, as those of a whole reply are, as
    an object with the required fields.

    The API refuses a reasoning item without the item that followed it, and a call whose id points to a
    reasoning item that is not there. So nothing after the last call is kept, and when a reasoning item did
    not arrive whole, all of them go, with the ids of the rest.
    """
    schemas = {tool.get("name"): tool.get("parameters") or {} for tool in tools}
    kept: List[Dict[str, Any]] = []
    end, lost, lost_before_end = 0, False, False
    for index in range(max(items, default=-1) + 1):
        item = items.get(index) or {}
        if item.get("type") == "function_call":
            arguments = read_arguments(item.get("arguments") or "", schemas.get(item.get("name")), aliases).value
            if (index not in finished or item.get("status") == "incomplete" or not item.get("call_id")
                    or item.get("name") not in schemas or arguments is None
                    or not set(schemas[item["name"]].get("required") or ()) <= set(arguments)):
                break
            # The finished arguments can come without the finished item, which would say so itself.
            kept.append({**item, "status": "completed"} if "status" in item else item)
            end, lost_before_end = len(kept), lost
        elif not item.get("type"):
            break
        elif index in finished and item.get("status") != "incomplete":
            kept.append(item)
        else:
            lost = True
    kept = kept[:end]
    if lost_before_end:
        kept = [{key: value for key, value in item.items() if key != "id"}
                for item in kept if item["type"] != "reasoning"]
    return kept


class ModelGateway:
    """Responses / Chat Completions 两条模型通道（流式与非流式）。"""

    _usage: contextvars.ContextVar[Optional[Dict[str, int]]] = contextvars.ContextVar(
        "model_gateway_usage", default=None
    )
    #: The usage the last ``take_usage`` in this context returned, so a caller of ``Pipe._chat`` (the
    #: planner's ``planner_call`` record) can read the tokens of its own call after ``llm_usage``.
    _last_usage: contextvars.ContextVar[Optional[Dict[str, int]]] = contextvars.ContextVar(
        "model_gateway_last_usage", default=None
    )
    _visible_chars: contextvars.ContextVar[int] = contextvars.ContextVar(
        "model_gateway_visible_chars", default=0
    )
    _reasoning_known: contextvars.ContextVar[bool] = contextvars.ContextVar(
        "model_gateway_reasoning_known", default=False
    )
    _reasoning_sources: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
        "model_gateway_reasoning_sources", default=()
    )
    _timing: contextvars.ContextVar[Optional[StreamWatchdog]] = contextvars.ContextVar(
        "model_gateway_timing", default=None
    )
    _snapshot_mismatches: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
        "model_gateway_snapshot_mismatches", default=None
    )
    # How the last Responses call ended and where its output went (counts only).
    _stream_summary: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
        "model_gateway_stream_summary", default=None
    )
    # 对 `stream_options.include_usage` 回 HTTP 400 的上游模型串（进程内记住，之后不再发该字段）
    _no_usage_opt_models: set = set()
    # Scoped by the planner caller; the default path sends the original generation unchanged.
    planner_effort: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
        "planner_effort", default=None
    )

    @classmethod
    def _silence_sdk_debug_logs(cls) -> None:
        """把 openai SDK 的请求日志压到 WARNING：DEBUG 里写什么由 SDK 决定，曾包含完整请求体。

        父 logger 的显式级别会覆盖根 logger 的 DEBUG 配置；子 logger 默认 NOTSET 时继承该级别，
        已自行设过级别的也一并拉高。httpx2 的 INFO（方法/URL/状态码）保持原样。
        """
        sdk_level = logging.WARNING
        logging.getLogger("openai").setLevel(sdk_level)
        for name, logger in list(logging.Logger.manager.loggerDict.items()):
            if name.startswith("openai.") and isinstance(logger, logging.Logger):
                logger.setLevel(sdk_level)

    def __init__(
        self,
        registry: Optional[ModelRegistry] = None,
        user_email: Optional[Callable[[], str]] = None,
        transport: Optional[httpx2.AsyncBaseTransport] = None,
    ) -> None:
        type(self)._silence_sdk_debug_logs()
        self.registry = registry or ModelRegistry()
        self._user_email = user_email
        # 测试注入用；生产为 None，由 SDK 自己创建 httpx2.AsyncClient。
        self._transport = transport

    # ── token 用量 ─────────────────────────────────────────────────────
    @classmethod
    def _set_usage(cls, usage: Any, *, source: str = "usage") -> None:
        normalized = cls.normalize_usage(usage)
        reasoning = cls._reasoning_count(usage)
        previous = cls._usage.get()
        # Relays may send a positive detail count followed by an explicit zero trailer.
        # Keep the largest observation throughout the call, including partial usage objects.
        maximum = max(reasoning or 0, (previous or {}).get("reasoning_tokens", 0))
        if normalized is not None:
            normalized["reasoning_tokens"] = maximum
            cls._usage.set(normalized)
        elif reasoning is not None:
            cls._usage.set({**(previous or {}), "reasoning_tokens": maximum})
        if reasoning is not None:
            cls._reasoning_known.set(True)
            sources = set(cls._reasoning_sources.get())
            sources.update(f"{source}.{path}" for path, _ in cls._reasoning_observations(usage))
            cls._reasoning_sources.set(tuple(sorted(sources)))

    @staticmethod
    def _reasoning_observations(usage: Any) -> list[tuple[str, int]]:
        if not isinstance(usage, dict):
            return []
        candidates = [(name, usage.get(name))
                      for name in ("reasoning_tokens", "completion_reasoning_tokens")]
        for name in ("completion_tokens_details", "output_tokens_details"):
            details = usage.get(name)
            if isinstance(details, dict):
                candidates.extend((f"{name}.{key}", details.get(key))
                                  for key in ("reasoning_tokens", "completion_reasoning_tokens"))
        observations = []
        for path, value in candidates:
            try:
                if value is not None:
                    observations.append((path, max(0, int(value))))
            except (TypeError, ValueError, OverflowError):
                continue
        return observations

    @staticmethod
    def _reasoning_count(usage: Any) -> Optional[int]:
        return max((count for _, count in ModelGateway._reasoning_observations(usage)),
                   default=None)

    @classmethod
    def usage_log_fields(cls) -> Dict[str, Any]:
        timing = cls._timing.get()
        fields = {"visible_output_chars": cls._visible_chars.get(),
                  "reasoning_tokens_known": cls._reasoning_known.get(),
                  "reasoning_sources": list(cls._reasoning_sources.get()),
                  **(timing.log_fields() if timing else dict.fromkeys(
                      ("first_delta_seconds", "first_text_seconds", "response_seconds")))}
        summary = cls._stream_summary.get()
        if summary:
            fields.update({key: value for key, value in summary.items() if key not in fields})
        return fields

    @classmethod
    def stream_timeout_log_fields(cls) -> Dict[str, Any]:
        timing = cls._timing.get()
        return timing.timeout_log_fields() if timing else {
            "last_event_type": "none", "seconds_since_last_event": None,
        }

    @classmethod
    def take_usage(cls) -> Optional[Dict[str, int]]:
        """本次调用记下的 `{prompt_tokens, completion_tokens, reasoning_tokens}`（取后清空）。"""
        value = cls._usage.get()
        cls._usage.set(None)
        cls._last_usage.set(value)
        return value

    @classmethod
    def take_snapshot_mismatches(cls) -> list[dict[str, Any]]:
        """done/delta text disagreements of the last streamed Responses call (taken once)."""
        value = cls._snapshot_mismatches.get() or []
        cls._snapshot_mismatches.set(None)
        return list(value)

    @classmethod
    def clear_usage(cls) -> None:
        cls._snapshot_mismatches.set(None)
        cls._stream_summary.set(None)
        cls._usage.set(None)
        cls._last_usage.set(None)
        cls._visible_chars.set(0)
        cls._reasoning_known.set(False)
        cls._reasoning_sources.set(())
        cls._timing.set(None)

    @classmethod
    def last_usage(cls) -> Optional[Dict[str, int]]:
        """The usage of the last call finished in this context (``None`` when unknown); not cleared on read."""
        return cls._last_usage.get()

    @staticmethod
    def normalize_usage(usage: Any) -> Optional[Dict[str, int]]:
        """Chat（prompt/completion_tokens）与 Responses（input/output_tokens）两种 usage → 统一三项。"""
        if not isinstance(usage, dict):
            return None

        def _i(v: Any) -> int:
            try:
                return int(v or 0)
            except (TypeError, ValueError):
                return 0

        prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        completion = usage.get("completion_tokens", usage.get("output_tokens"))
        reasoning = ModelGateway._reasoning_count(usage)
        if prompt is None and completion is None:
            return None
        result = {
            "prompt_tokens": _i(prompt),
            "completion_tokens": _i(completion),
            "reasoning_tokens": _i(reasoning),
        }
        details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
        if isinstance(details, dict) and details.get("cached_tokens") is not None:
            result["cached_prompt_tokens"] = _i(details["cached_tokens"])
        return result

    # ── 助手 ────────────────────────────────────────────────────────────
    @staticmethod
    def _redact_key(text: str, key: str) -> str:
        candidates = {key}
        try:
            candidates.add(json.dumps(key)[1:-1])
        except Exception:  # noqa: BLE001
            pass
        for value in candidates:
            if value:
                text = text.replace(value, "[redacted]")
        return text

    @staticmethod
    def _redact_secret(text: Any, key: str) -> str:
        """去掉上游错误里可能回显的 key、图片 data URI 与长 base64 串。"""
        safe = str(text or "")
        if key:
            safe = ModelGateway._redact_key(safe, key)
        safe = _DATA_URI_RE.sub("data:image/[redacted]", safe)
        return _LONG_B64_RE.sub("[base64 redacted]", safe)

    @staticmethod
    def extract_response_text(d: Dict[str, Any]) -> str:
        """Responses 非流式响应 → 纯文本。兼容 `output_text` 捷径与 `output[]` 结构遍历。"""
        txt = d.get("output_text") or ""
        for item in d.get("output") or []:
            if item.get("type") == "message":
                for c in item.get("content") or []:
                    if c.get("type") == "output_text":
                        txt += c.get("text") or ""
        return txt.strip()

    def _missing(self, base: str, key: str, model: str) -> Optional[Tuple[str, str]]:
        if not base or not model:
            return "", "未注册/未解析的模型（检查 model_registry.json 与 Valves）"
        if not key:
            return "", "缺少 API key"
        return None

    def _default_headers(self) -> Dict[str, str]:
        ue = ""
        if self._user_email is not None:
            try:
                ue = self._user_email() or ""
            except Exception:  # noqa: BLE001
                ue = ""
        return {"X-OpenWebUI-User-Email": ue} if ue else {}

    def _client(self, base: str, key: str, timeout: float) -> AsyncOpenAI:
        http_client = None
        if self._transport is not None:
            http_client = httpx2.AsyncClient(transport=self._transport, timeout=timeout)
        client = AsyncOpenAI(
            api_key=key,
            base_url=base,
            max_retries=0,
            timeout=timeout,
            http_client=http_client,
            default_headers=self._default_headers() or None,
        )
        # SDK 首次请求会用 asyncio.to_thread 探测平台；这里预先填好同一信息，
        # 避免每个请求多一次线程切换（值只用于 x-stainless-* 观测头）。
        if hasattr(client, "_platform"):
            try:
                client._platform = {
                    "Darwin": "MacOS",
                    "Windows": "Windows",
                    "Linux": "Linux",
                    "FreeBSD": "FreeBSD",
                    "OpenBSD": "OpenBSD",
                }.get(platform.system(), "Unknown")
            except Exception:  # noqa: BLE001
                client._platform = "Unknown"
        return client

    @staticmethod
    def _is_status(e: Exception, status: int) -> bool:
        resp = getattr(e, "response", None)
        return getattr(e, "status_code", None) == status or (
            resp is not None and getattr(resp, "status_code", None) == status
        )

    def _error(self, e: Exception, key: str) -> Tuple[str, str]:
        resp = getattr(e, "response", None)
        if resp is not None:
            code = getattr(e, "status_code", None) or getattr(resp, "status_code", 0)
            try:
                raw = resp.text
            except Exception:  # noqa: BLE001
                raw = ""
            prefix = f"HTTP {code}: "
            return "", self._redact_secret(prefix + raw, key)[: len(prefix) + 200]
        cause = getattr(e, "__cause__", None) or e
        return "", self._redact_secret(f"{type(cause).__name__}: {cause}", key)

    @staticmethod
    def _error_name(e: Exception) -> str:
        """Name what broke: the SDK wraps every transport error of a stream in its own class."""
        cause = e.__cause__ if isinstance(e, APIConnectionError) else None
        return type(cause or e).__name__

    @staticmethod
    async def _close_stream(stream: Any) -> None:
        """Close both the SDK async generator and its underlying response."""
        iterator = getattr(stream, "_iterator", None)
        if iterator is not None and hasattr(iterator, "aclose"):
            try:
                await iterator.aclose()
            except Exception:  # noqa: BLE001
                pass
        try:
            await stream.close()
        except Exception:  # noqa: BLE001
            pass

    def _place_system(self, model: str, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return messages with the system prompt moved to the channel the model's relay obeys.

        The default mode returns the same list object so existing request bodies stay unchanged.
        Raises ValueError for an invalid registry value; callers turn it into a call error.
        """
        if self.registry.instructions_as(model) == "developer":
            return _system_as_developer(messages)
        return messages

    @staticmethod
    def _incomplete_tool_error(reason: Any) -> str:
        """Why a tool response has no usable call: cut off, filtered, or unknown."""
        return {"length": "output_too_long", "max_output_tokens": "output_too_long",
                "content_filter": "content_filtered"}.get(reason, "tool_response_incomplete")

    # ── 公共入口 ────────────────────────────────────────────────────────
    async def chat_tools(
        self, base: str, key: str, model: str, messages: List[Dict[str, Any]],
        max_tokens: int, temperature: float, timeout: float,
        gen: Optional[Dict[str, Any]] = None, *, tools: List[Dict[str, Any]],
        tool_choice: Any = "auto", parallel_tool_calls: bool = True,
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        """Return the assistant message, preserving tool calls for replay with role=tool results."""
        self.clear_usage()
        bad = self._missing(base, key, model)
        if bad:
            return {}, bad[1]
        client = None
        try:
            messages = self._place_system(model, messages)
            client = self._client(base, key, timeout)
            extra: Dict[str, Any] = {}
            ModelRegistry.apply_gen_chatc(extra, gen)
            result = await client.chat.completions.create(
                model=model, messages=messages, max_tokens=max_tokens, temperature=temperature,
                stream=False, tools=tools, tool_choice=tool_choice,
                parallel_tool_calls=parallel_tool_calls, extra_body=extra,
            )
            if isinstance(result, str):
                # The SDK hands a body that is not declared as JSON through as text.
                return {}, self._incomplete_tool_error(None)
            data = result.model_dump(exclude_none=True)
            self._set_usage(data.get("usage"))
            choice = data["choices"][0]
            if choice.get("finish_reason") in ("length", "content_filter"):
                return {}, self._incomplete_tool_error(choice["finish_reason"])
            return choice["message"], None
        except Exception as exc:
            return {}, self._error(exc, key)[1]
        finally:
            if client is not None:
                await client.close()

    async def responses_tools(
        self, base: str, key: str, model: str, input_items: List[Dict[str, Any]],
        max_tokens: int, temperature: float, timeout: float,
        gen: Optional[Dict[str, Any]] = None, *, instructions: str,
        tools: List[Dict[str, Any]], tool_choice: Any = "auto",
        parallel_tool_calls: bool = True, on_tool_call: Optional[Callable[..., Any]] = None,
        first_token_timeout: float | None = None, structured_result: bool = False,
        propagate_exceptions: tuple[type[Exception], ...] = (),
        request_started_at: float | None = None, on_output: Optional[Callable[[str], None]] = None,
        on_cancelled: Optional[Callable[[Dict[str, Any]], None]] = None, aliases: Mapping[str, str] = {},
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        """Stream function calls to the validator before completion; return output items for stateless replay.

        ``on_output`` is told of every event that carries output, with the name of the tool whose call is being
        written, ``"text"`` for the text of an answer and ``""`` for reasoning. Status and keepalive events are
        not output: a relay sends them also while nothing comes.

        A stream that breaks off or falls silent after finished calls still returns those, with ``broke_off`` set
        (:func:`_received_calls`); its usage is unknown. A caller that ends the call itself, by a timeout around
        it, gets nothing returned: ``on_cancelled`` is given that same reply before the cancellation goes on.
        ``aliases`` are names fields may also have in such calls (:func:`~tm.infra.model_json.read_arguments`).

        A callback runs once per call, even when both argument-done and item-done are emitted.
        Cancellation closes the SSE response and the client. No tool arguments enter logs here.
        """
        self.clear_usage()
        bad = self._missing(base, key, model)
        if bad:
            if structured_result:
                return {"status": "failed", "error_reason": "model_unavailable"}, None
            return {}, bad[1]
        client = stream = None
        first_deadline = None
        started = time.monotonic() if request_started_at is None else request_started_at
        try:
            # The developer item goes first so replayed function_call/function_call_output items
            # stay after it, in the order the caller built them.
            prompt: Dict[str, Any] = {"instructions": instructions}
            request_input = input_items
            if self.registry.instructions_as(model) == "developer":
                prompt = {}
                lead = [{"role": "developer", "content": instructions}] if instructions else []
                request_input = lead + _system_as_developer(input_items)
            client = self._client(base, key, timeout)
            extra: Dict[str, Any] = {}
            ModelRegistry.apply_gen_responses(extra, gen)

            async def create():
                return await client.responses.create(
                    model=model, **prompt, input=request_input,
                    tools=tools, tool_choice=tool_choice, parallel_tool_calls=parallel_tool_calls,
                    max_output_tokens=max_tokens, temperature=temperature, stream=True, store=False,
                    extra_body=extra, extra_headers={"Accept": "text/event-stream"},
                )
            if first_token_timeout is not None and first_token_timeout > 0:
                async with asyncio.timeout_at(started + first_token_timeout) as first_deadline:
                    stream = await create()
            else:
                stream = await create()
            return await self._consume_tool_stream(
                stream, on_tool_call, started, tools=tools, first_token_timeout=first_token_timeout,
                structured_result=structured_result, propagate_exceptions=propagate_exceptions,
                on_output=on_output, on_cancelled=on_cancelled, aliases=aliases)
        except propagate_exceptions:
            raise
        except Exception as exc:
            if structured_result:
                reason = "model_unavailable"
                if isinstance(exc, (TimeoutError, httpx2.TimeoutException, APITimeoutError)):
                    reason = "first_token_timeout" if first_deadline is not None and first_deadline.expired() else "model_timeout"
                elif self._is_status(exc, 400):
                    body = getattr(exc, "body", None)
                    code = body.get("code") if isinstance(body, dict) else None
                    reason = {"vision_unsupported": "vision_unsupported", "content_filter": "content_filtered"}.get(code, reason)
                return {"status": "failed", "error_reason": reason}, None
            if getattr(exc, "code", None) == STREAM_INCOMPLETE:
                return {}, STREAM_INCOMPLETE
            return {}, self._error(exc, key)[1]
        finally:
            if stream is not None:
                await self._close_stream(stream)
            if client is not None:
                await client.close()

    async def _consume_tool_stream(
        self, stream: Any, callback: Optional[Callable[..., Any]], started: float,
        *, tools: Sequence[Dict[str, Any]] = (), first_token_timeout: float | None = None,
        structured_result: bool = False, propagate_exceptions: tuple[type[Exception], ...] = (),
        on_output: Optional[Callable[[str], None]] = None,
        on_cancelled: Optional[Callable[[Dict[str, Any]], None]] = None, aliases: Mapping[str, str] = {},
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        items: Dict[int, Dict[str, Any]] = {}
        item_indices: Dict[str, int] = {}
        sent: set = set()
        ready: Dict[int, Tuple[Dict[str, Any], float]] = {}
        finished: set = set()
        next_delivery = 0
        calls: List[Dict[str, Any]] = []
        completed_at: List[float] = []
        first_reasoning = None
        previous_index = None
        first_delta = None
        done_events = []
        raw_usage = None

        def structured(status, reason, response=None):
            response = response or {}
            return {"status": status, "error_reason": reason, "output": response.get("output") or [],
                    "usage": response.get("usage") or raw_usage, "done_events": done_events,
                    "first_delta_seconds": first_delta,
                    "response_seconds": time.monotonic() - started}, None

        def received() -> Dict[str, Any]:
            """The reply made of what arrived before the stream broke off; empty when no call did."""
            output = _received_calls(items, finished, tools, aliases)
            return {"output": output, "broke_off": True, "first_reasoning_seconds": first_reasoning,
                    "tool_calls": [{"id": item["call_id"], "type": "function", "function": {
                        "name": item["name"], "arguments": item["arguments"]}}
                        for item in output if item["type"] == "function_call"],
                    "response_seconds": round(time.monotonic() - started, 4)} if output else {}

        async def deliver(index: int, *, final: bool = False) -> None:
            nonlocal next_delivery
            item = items.get(index, {})
            if final:
                finished.add(index)
            if index not in sent and index not in ready and item.get("type") == "function_call" \
                    and item.get("call_id") and item.get("name"):
                complete = final
                if not complete:
                    try:
                        json.loads(item.get("arguments", ""))
                        complete = True
                    except (ValueError, TypeError):
                        pass
                if complete:
                    call = {"id": item["call_id"], "type": "function",
                            "function": {"name": item["name"], "arguments": item.get("arguments", "")}}
                    ready[index] = (call, round(time.monotonic() - started, 4))
            # Mutating callbacks must follow output order, even when argument streams interleave.
            # Missing indices and unfinished functions block; known non-functions need no callback.
            while next_delivery in items:
                lower = items[next_delivery]
                if next_delivery in ready:
                    call, completed_seconds = ready.pop(next_delivery)
                    sent.add(next_delivery)
                    next_delivery += 1
                    calls.append(call)
                    completed_at.append(completed_seconds)
                    if callback is not None:
                        result = callback(call)
                        if inspect.isawaitable(result):
                            await result
                elif lower.get("type") != "function_call" and (lower.get("type") or next_delivery in finished):
                    next_delivery += 1
                else:
                    break

        iterator = stream.__aiter__()
        while True:
            first_deadline = None
            try:
                if first_token_timeout and first_token_timeout > 0 and first_delta is None:
                    async with asyncio.timeout_at(started + first_token_timeout) as first_deadline:
                        event = await anext(iterator)
                else:
                    event = await anext(iterator)
            except StopAsyncIteration:
                break
            except TimeoutError:
                if first_deadline is not None and first_deadline.expired():
                    return structured("failed", "first_token_timeout") if structured_result else ({}, "first_token_timeout")
                raise
            except propagate_exceptions:
                raise
            except (httpx2.TimeoutException, APITimeoutError):
                if structured_result:
                    return structured("failed", "model_timeout")
                if reply := received():
                    return reply, None
                raise
            except asyncio.CancelledError:
                if on_cancelled is not None and (reply := received()):
                    on_cancelled(reply)
                raise
            except Exception as exc:
                if structured_result:
                    return structured("truncated", "stream_truncated")
                if _broke_off(exc):
                    if reply := received():
                        return reply, None
                    if isinstance(exc, ValueError):
                        return {}, STREAM_INCOMPLETE
                raise
            data = event.model_dump(exclude_none=True)
            kind = data.get("type")
            if (isinstance(kind, str) and kind.endswith(".delta")
                    and isinstance(data.get("delta"), str) and data["delta"] and first_delta is None):
                first_delta = time.monotonic() - started
            if structured_result:
                raw_usage = (data.get("response") or {}).get("usage") or data.get("usage") or raw_usage
                if kind == "response.output_item.done":
                    done_events.append({"output_index": data.get("output_index"), "item": data.get("item")})
                if kind in ("response.completed", "response.failed", "response.incomplete", "error"):
                    response = data.get("response") or {}
                    self._set_usage(response.get("usage"))
                    status = (response.get("status") or "completed") if kind == "response.completed" else {
                        "response.failed": "failed", "response.incomplete": "incomplete", "error": "failed"}[kind]
                    error = response.get("error") or data.get("error") or data
                    code = (response.get("incomplete_details") or {}).get("reason") or error.get("code")
                    reason = None if status == "completed" else "response_incomplete" if status == "incomplete" else "model_unavailable"
                    reason = {"max_output_tokens": "output_too_long", "content_filter": "content_filtered",
                              "content_filtered": "content_filtered", "vision_unsupported": "vision_unsupported"}.get(code, reason)
                    return structured(status if status in ("completed", "incomplete", "failed") else "failed", reason, response)
                # The writer executes calls only after the complete output has been checked.
                continue
            index = data.get("output_index")
            if index is None:
                index = item_indices.get(data.get("item_id"))
            if index is not None:
                if previous_index is not None and previous_index != index:
                    await deliver(previous_index)
                previous_index = index
            if on_output is not None and str(kind).endswith(".delta") and data.get("delta"):
                on_output("" if "reasoning" in kind else str(items.get(index, {}).get("name") or "text"))
            if kind in _REASONING_DELTAS and data.get("delta") and first_reasoning is None:
                first_reasoning = round(time.monotonic() - started, 4)
            if kind in ("response.output_item.added", "response.output_item.done"):
                item = data.get("item") or {}
                if index is None:
                    continue
                old = items.setdefault(index, {})
                old.update(item)
                if item.get("id"):
                    item_indices[item["id"]] = index
                if on_output is not None and item.get("type"):
                    on_output(str(items[index].get("name") or "") if item["type"] == "function_call" else "")
                if kind.endswith(".done") or item.get("type") != "function_call":
                    await deliver(index, final=kind.endswith(".done"))
            elif kind == "response.function_call_arguments.delta" and index is not None:
                item = items.setdefault(index, {})
                item["arguments"] = item.get("arguments", "") + str(data.get("delta") or "")
            elif kind == "response.function_call_arguments.done" and index is not None:
                items.setdefault(index, {})["arguments"] = data.get("arguments", "")
                await deliver(index, final=True)
            elif kind == "response.completed":
                response = data.get("response") or {}
                self._set_usage(response.get("usage"))
                if response.get("status") == "incomplete":
                    return {}, self._incomplete_tool_error(
                        (response.get("incomplete_details") or {}).get("reason"))
                for i, item in enumerate(response.get("output") or []):
                    items.setdefault(i, {}).update(item)
                    await deliver(i, final=True)
                for i in sorted(items):
                    await deliver(i, final=True)
                output = [items[i] for i in sorted(items)]
                return {"output": output, "tool_calls": calls,
                        "first_reasoning_seconds": first_reasoning,
                        "tool_completed_seconds": completed_at,
                        "response_seconds": round(time.monotonic() - started, 4)}, None
            elif kind in ("error", "response.failed", "response.incomplete"):
                response = data.get("response") or {}
                self._set_usage(response.get("usage"))
                error = response.get("error") or data.get("error") or data
                if isinstance(error, dict) and error.get("code") == "vision_unsupported":
                    return {}, "vision_unsupported"
                if isinstance(error, dict) and error.get("code") == STREAM_INCOMPLETE:
                    reply = received()
                    return reply, None if reply else STREAM_INCOMPLETE
                return {}, self._incomplete_tool_error(
                    (response.get("incomplete_details") or {}).get("reason"))
        if structured_result:
            return structured("truncated", "stream_truncated")
        reply = received()
        return reply, None if reply else "stream_truncated: no response.completed"

    async def responses(
        self,
        base: str,
        key: str,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        timeout: float,
        gen: Optional[Dict[str, Any]] = None,
        *,
        stream: bool = False,
        first_token_timeout: Optional[float] = None,
        stall_timeout: Optional[float] = None,
        call_timeout: Optional[float] = None,
        rate_window: Optional[float] = None,
        min_text_rate: Optional[float] = None,
    ) -> Tuple[str, Optional[str]]:
        """Responses API → (text, error)。

        Writer-only deadlines cover initial model activity, upstream stalls and total call time.
        Nonempty reasoning suspends the first-text deadline without counting as answer text.
        None/≤0 disables the corresponding deadline; rejected partial text is discarded.
        """
        return await self._request(
            "responses", bool(stream), base, key, model, messages,
            max_tokens, temperature, timeout, gen, first_token_timeout=first_token_timeout,
            stall_timeout=stall_timeout, call_timeout=call_timeout,
            rate_window=rate_window, min_text_rate=min_text_rate,
        )

    async def chat(
        self,
        base: str,
        key: str,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        timeout: float,
        gen: Optional[Dict[str, Any]] = None,
        *,
        stream: bool = False,
        first_token_timeout: Optional[float] = None,
        stall_timeout: Optional[float] = None,
        call_timeout: Optional[float] = None,
        rate_window: Optional[float] = None,
        min_text_rate: Optional[float] = None,
    ) -> Tuple[str, Optional[str]]:
        """Chat Completions → (text, error)。``first_token_timeout`` 语义同 responses。"""
        return await self._request(
            "chat", bool(stream), base, key, model, messages,
            max_tokens, temperature, timeout, gen, first_token_timeout=first_token_timeout,
            stall_timeout=stall_timeout, call_timeout=call_timeout,
            rate_window=rate_window, min_text_rate=min_text_rate,
        )

    async def _request(
        self,
        protocol: str,
        stream: bool,
        base: str,
        key: str,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        timeout: float,
        gen: Optional[Dict[str, Any]],
        *,
        first_token_timeout: Optional[float] = None,
        stall_timeout: Optional[float] = None,
        call_timeout: Optional[float] = None,
        rate_window: Optional[float] = None,
        min_text_rate: Optional[float] = None,
    ) -> Tuple[str, Optional[str]]:
        self.clear_usage()
        # The absolute call deadline also bounds non-streamed calls: the HTTP client timeout
        # only measures inactivity, so a trickling upstream could otherwise hold them forever.
        timing = StreamWatchdog(first_token_timeout if stream else None,
                                stall_timeout if stream else None, call_timeout,
                                rate_window if stream else None, min_text_rate if stream else None)
        self._timing.set(timing)
        effort = self.planner_effort.get()
        if effort is not None:
            gen = {**(gen or {}), "effort": effort}
        bad = self._missing(base, key, model)
        if bad:
            timing.finish()
            return bad
        try:
            messages = self._place_system(model, messages)
        except ValueError as e:
            timing.finish()
            return "", str(e)
        try:
            client = self._client(base, key, timeout)
        except Exception as e:  # noqa: BLE001
            timing.finish()
            return self._error(e, key)
        try:
            if protocol == "chat":
                return await self._chat_call(
                    client, stream, model, messages, max_tokens,
                    temperature, gen, key, timing=timing,
                )
            return await self._responses_call(
                client, stream, model, messages, max_tokens,
                temperature, gen, key, timing=timing,
            )
        finally:
            timing.finish()
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass

    # ── Responses ──────────────────────────────────────────────────────
    async def _responses_call(
        self,
        client: AsyncOpenAI,
        stream: bool,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        gen: Optional[Dict[str, Any]],
        key: str,
        *,
        timing: StreamWatchdog,
    ) -> Tuple[str, Optional[str]]:
        extra: Dict[str, Any] = {}
        ModelRegistry.apply_gen_responses(extra, gen)
        kwargs: Dict[str, Any] = {
            "model": model,
            "input": messages,
            "max_output_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
            "store": False,
        }
        if extra:
            kwargs["extra_body"] = extra
        if stream:
            kwargs["extra_headers"] = {"Accept": "text/event-stream"}
        try:
            result = await timing.wait(lambda: client.responses.create(**kwargs))
            if stream:
                return await self._consume_responses_stream(
                    result, key, caller="responses", model=model,
                    timing=timing)
            d = result.model_dump(exclude_none=True)
            self._set_usage(d.get("usage"))
            self._set_usage(d, source="response")
            if d.get("error"):
                return "", self._redact_secret(json.dumps(d["error"], ensure_ascii=False), key)[:200]
            txt = self.extract_response_text(d)
            self._visible_chars.set(len(txt))
            self._stream_summary.set(_output_summary(d) or None)  # Counts only
            # The same terminal checks as a streamed response.completed.
            terminal = _ResponseTextState()
            terminal.inspect_terminal(d)
            summary = self._stream_summary.get()
            if summary is not None:
                summary["reasoning_chars_after_text"] = terminal.terminal_reasoning_chars_after_text
            rejection = terminal.rejection()
            if rejection:
                return self._stream_rejected([txt], "responses", model, *rejection)
            reason = (d.get("incomplete_details") or {}).get("reason")
            if d.get("status") == "incomplete" and (txt or reason):
                return self._incomplete_error([txt], "responses", model, reason or "incomplete")
            if d.get("status") not in ("completed", None, "") and not txt:
                return "", f"response.status={d.get('status')}（无文本产出，检查 max_output_tokens 是否过小）"
            return txt, None
        except StreamTimeout as exc:
            return self._stream_timeout([], "responses", model, exc, timing)
        except Exception as e:  # noqa: BLE001
            if stream and isinstance(e, (TimeoutError, httpx2.TimeoutException, APITimeoutError)):
                self._log_stream_timeout("upstream_timeout", timing)
            return self._error(e, key)

    @staticmethod
    def _log_stream_timeout(reason: str, timing: StreamWatchdog) -> None:
        fields = timing.timeout_log_fields()
        log.warning("[stream_timeout] reason=%s last_event_type=%s seconds_since_last_event=%s",
                    reason, fields["last_event_type"], fields["seconds_since_last_event"])

    @staticmethod
    def _stream_timeout(
        buf: List[str], caller: str, model: str, exc: StreamTimeout, timing: StreamWatchdog,
    ) -> Tuple[str, str]:
        ModelGateway._log_stream_timeout(exc.reason, timing)
        return ModelGateway._stream_rejected(buf, caller, model, exc.reason, exc.reason)

    @staticmethod
    def _stream_rejected(
        buf: List[str], caller: str, model: str, code: str, reason: str
    ) -> Tuple[str, str]:
        """丢弃不完整的部分文本，记 warning（只记调用方/模型、字符数与原因），返回指定错误码。"""
        log.warning(
            "[stream] 丢弃截断的部分内容 caller=%s model=%s chars=%d err=%s",
            caller, model, sum(len(x) for x in buf), reason,
        )
        return "", code

    @staticmethod
    def _stream_truncated(
        buf: List[str], caller: str, model: str, reason: str
    ) -> Tuple[str, str]:
        """丢弃截断的部分文本，记 warning（只记调用方/模型、字符数与原因），返回可重试错误。"""
        return ModelGateway._stream_rejected(
            buf, caller, model, f"stream_truncated: {reason}", reason
        )

    @staticmethod
    def _upstream_error_reason(d: Dict[str, Any]) -> str:
        """上游 ``error`` 事件 → 短原因：只取 type/code（字符集白名单、各 ≤40 字），不取 message（可能回显提示词）。"""
        body = d.get("error") if isinstance(d.get("error"), dict) else d
        parts = []
        for name in ("type", "code"):
            v = body.get(name) if isinstance(body, dict) else None
            if v not in (None, "") and not (name == "type" and v == "error"):
                parts.append(f"{name}={re.sub(r'[^0-9A-Za-z_.:-]', '', str(v))[:40]}")
        return ("upstream_error " + " ".join(parts)).strip()[:200]

    @staticmethod
    def _incomplete_error(
        buf: List[str], caller: str, model: str, reason: str
    ) -> Tuple[str, str]:
        """按结束原因映射流式未完成错误：content_filter / length 不可重试，其余返回原因。"""
        if reason == "content_filter":
            return ModelGateway._stream_rejected(
                buf, caller, model, "content_filtered", f"content_filter ({reason})"
            )
        if reason in ("max_output_tokens", "length"):
            return ModelGateway._stream_rejected(
                buf, caller, model, "output_too_long", f"length ({reason})"
            )
        return ModelGateway._stream_rejected(
            buf, caller, model, f"response.incomplete ({reason})", f"response.incomplete ({reason})"
        )

    @classmethod
    def _stream_usage(cls, data: Dict[str, Any]) -> None:
        cls._set_usage(data.get("usage"), source="data.usage")
        cls._set_usage(data, source="data")
        response = data.get("response")
        if isinstance(response, dict):
            cls._set_usage(response.get("usage"), source="response.usage")
            cls._set_usage(response, source="response")

    async def _collect_stream_usage(self, iterator: Any, timing: StreamWatchdog) -> Dict[str, Any]:
        """Bound accounting after final text; a missing trailer cannot invalidate it."""
        terminal: Dict[str, Any] = {}
        deadline = time.monotonic() + _STREAM_USAGE_GRACE_SECONDS
        if timing.call_timeout > 0:
            deadline = min(deadline, timing.started + timing.call_timeout)
        try:
            # Stay in the caller task so usage ContextVars reach llm_usage.
            async with asyncio.timeout_at(deadline):
                while True:
                    data = (await iterator.__anext__()).model_dump(exclude_none=True)
                    timing.event(data.get("type", "chat.usage" if data.get("usage") else "chat.delta"))
                    self._stream_usage(data)
                    if data.get("type") in ("response.completed", "response.incomplete", "response.failed", "error"):
                        terminal = data
                        break
                    usage = self._usage.get() or {}
                    if "prompt_tokens" in usage and "completion_tokens" in usage:
                        break
        except (StopAsyncIteration, TimeoutError):
            pass
        except Exception:  # noqa: BLE001
            # Transport errors after final text affect accounting only.
            pass
        usage = self._usage.get() or {}
        if "prompt_tokens" not in usage or "completion_tokens" not in usage:
            self._usage.set(None)
            self._reasoning_known.set(False)
        return terminal

    @classmethod
    def _set_stream_summary(cls, state: _ResponseTextState, terminal: dict[str, Any],
                            terminal_event: str, grace_exit: str | None, grace_deltas: bool,
                            delta_text_chars: int | None) -> None:
        """Record counts for `llm_usage`; never raises and never touches the text."""
        try:
            summary: dict[str, Any] = {
                "terminal_event": terminal_event,
                "output_items": len(state.items),
                "text_parts": len(state.parts),
                "reasoning_items": len(state.reasoning_items),
                # Snapshots may repeat deltas; the larger count suffices for content presence.
                "reasoning_text_chars": max(state.reasoning_delta_chars,
                                            sum(state.reasoning_snapshot_chars.values())),
                "reasoning_encrypted": state.reasoning_encrypted,
                # Terminal snapshots can repeat streamed reasoning; do not double-count it.
                "reasoning_chars_after_text": max(state.reasoning_chars_after_text,
                                                 state.terminal_reasoning_chars_after_text),
                "reasoning_sources": list(cls._reasoning_sources.get()),
                "nontext_after_text_chars": state.nontext_after_text_chars,
                "trailing_nontext_chars": state.trailing_nontext_chars,
                "nontext_delta_types": dict(state.nontext_delta_types),
                "dropped_delta_chars": state.dropped_delta_chars,
                "refusal_seen": state.refusal_seen,
                "uncovered_dropped_chars": state.uncovered_dropped_chars,
                "unfinished_delta_parts": state.unfinished_delta_parts,
                "terminal_nontext_items": state.terminal_nontext_items,
                "grace_exit": grace_exit,
                "grace_deltas": grace_deltas,
                "used_final_output": delta_text_chars is not None,
            }
            if delta_text_chars is not None:
                summary["delta_text_chars"] = delta_text_chars
            summary.update(_output_summary(terminal))
            cls._stream_summary.set(summary)
        except Exception:  # noqa: BLE001, S110 - logging must never change the returned text
            pass

    async def _consume_responses_stream(
        self, stream: Any, key: str, *, caller: str = "", model: str = "",
        first_token_timeout: Optional[float] = None,
        stall_timeout: Optional[float] = None,
        call_timeout: Optional[float] = None,
        rate_window: Optional[float] = None,
        min_text_rate: Optional[float] = None,
        timing: Optional[StreamWatchdog] = None,
    ) -> Tuple[str, Optional[str]]:
        buf: List[str] = []
        completed = False
        text_state = _ResponseTextState()
        usage_deadline: Optional[float] = None
        # How a bounded grace ended, whether deltas still arrived inside it, and
        # whether the terminal response's own output text replaced the delta text.
        grace_exit: str | None = None
        grace_deltas = False
        terminal: dict[str, Any] = {}
        terminal_event = "none"
        delta_text_chars: int | None = None
        timing = timing or StreamWatchdog(
            first_token_timeout, stall_timeout, call_timeout, rate_window, min_text_rate)
        self._timing.set(timing)
        try:
            iterator = stream.__aiter__()
            while True:
                try:
                    if usage_deadline is None:
                        ev = await timing.wait(iterator.__anext__)
                    else:
                        # Keep processing events in this task; new items can reopen output.
                        async with asyncio.timeout_at(usage_deadline):
                            ev = await iterator.__anext__()
                except StopAsyncIteration:
                    completed = text_state.can_finish
                    grace_exit = "eof" if usage_deadline is not None else None
                    break
                except Exception:
                    if usage_deadline is None:
                        raise
                    # A missing accounting trailer cannot invalidate completed output;
                    # deltas still arriving in the grace are checked after the loop.
                    completed = True
                    grace_exit = "timeout"
                    break
                d = ev.model_dump(exclude_none=True)
                t = d.get("type")
                timing.event(t)
                finished_part_count = len(text_state.finished_parts)
                had_pending_calls = bool(text_state.pending_calls)
                in_grace = usage_deadline is not None
                if text_state.update(d):
                    usage_deadline = None
                if text_state.pending_calls:
                    usage_deadline = None
                if usage_deadline is None:
                    grace_deltas = False
                elif in_grace and isinstance(t, str) and t.endswith(".delta"):
                    grace_deltas = True   # diagnostics only (llm_usage summary)
                buf = text_state.text_parts()
                if isinstance(t, str) and t.endswith(".delta"):
                    piece = d.get("delta")
                    timing.delta(text=piece if t == "response.output_text.delta"
                                 and isinstance(piece, str) and piece else False,
                                 reasoning=t in _REASONING_DELTAS
                                 and isinstance(piece, str) and bool(piece))
                self._stream_usage(d)
                if timing.first_text is None and any(buf):
                    timing.delta(text="".join(buf))
                resp = d.get("response")
                if not isinstance(resp, dict):
                    resp = {}
                if t in ("error", "response.failed"):
                    terminal_event = t
                if t == "error":
                    return self._stream_truncated(buf, caller, model, self._upstream_error_reason(d))
                elif t == "response.failed":
                    err = resp.get("error") or d
                    return "", self._redact_secret(json.dumps(err, ensure_ascii=False), key)[:200]
                elif t in ("response.incomplete", "response.completed"):
                    terminal, terminal_event = resp, t
                    if t == "response.incomplete" or resp.get("status") == "incomplete":
                        reason = (resp.get("incomplete_details") or {}).get("reason") or "incomplete"
                        return self._incomplete_error(buf, caller, model, reason)
                    # The terminal output, merged per item and part, fills in text
                    # the parser missed; a stale shorter terminal value never wins.
                    text_state.inspect_terminal(resp)
                    merged = text_state.reconcile_terminal(resp)
                    joined = "".join(buf)
                    if merged is not None and "".join(merged) != joined:
                        delta_text_chars = len(joined)
                        buf = merged
                        log.warning("[stream] response.output 补全了增量拼接的正文 caller=%s model=%s "
                                    "delta_chars=%d final_chars=%d", caller, model,
                                    len(joined), len("".join(buf)))
                    completed = True
                    break
                usage = self._usage.get() or {}
                if (usage_deadline is not None
                        and "prompt_tokens" in usage and "completion_tokens" in usage):
                    completed = True
                    grace_exit = "usage"
                    break
                # Bound missing item/part trailers after a completed text part. New output
                # reopens streaming until its completion; reasoning never delays delivery.
                if (usage_deadline is None and text_state.can_finish
                        and (text_state.complete or len(text_state.finished_parts) > finished_part_count
                             or had_pending_calls)):
                    usage_deadline = time.monotonic() + _STREAM_USAGE_GRACE_SECONDS
                    if timing.call_timeout > 0:
                        usage_deadline = min(usage_deadline, timing.started + timing.call_timeout)
        except StreamTimeout as exc:
            return self._stream_timeout(buf, caller, model, exc, timing)
        except Exception as e:  # noqa: BLE001
            # 坏 SSE 行由 SDK 抛 JSONDecodeError；中途异常 → 丢弃部分文本，走可重试的截断错误。
            if isinstance(e, (TimeoutError, httpx2.TimeoutException, APITimeoutError)):
                self._log_stream_timeout("upstream_timeout", timing)
            if buf:
                return self._stream_truncated(buf, caller, model, self._error_name(e))
            return self._error(e, key)
        finally:
            timing.finish()
            self._visible_chars.set(sum(len(piece) for piece in buf))
            if text_state.snapshot_mismatches:
                self._snapshot_mismatches.set(list(text_state.snapshot_mismatches))
            self._set_stream_summary(text_state, terminal, terminal_event, grace_exit, grace_deltas,
                                     delta_text_chars)
            await self._close_stream(stream)
        if not completed:
            return self._stream_truncated(buf, caller, model, "no response.completed")
        # Checked once on the assembled result, whatever path assembled it.
        rejection = text_state.rejection()
        if rejection:
            return self._stream_rejected(buf, caller, model, *rejection)
        # Without `response.completed`, independent of any grace state: dropped text that no
        # longer snapshot of its own part covered is lost, and a text part that received
        # deltas but never got a done snapshot is partial. A late delta followed by
        # `response.completed` stays accepted.
        if terminal_event != "response.completed":
            if text_state.uncovered_dropped_chars:
                return self._stream_truncated(buf, caller, model, "deltas_after_done")
            if text_state.unfinished_delta_parts:
                return self._stream_truncated(buf, caller, model, "unfinished_part")
        if usage_deadline is not None:
            usage = self._usage.get() or {}
            if "prompt_tokens" not in usage or "completion_tokens" not in usage:
                self._usage.set(None)
                self._reasoning_known.set(False)
        return "".join(buf).strip(), None

    # ── Chat Completions ───────────────────────────────────────────────
    async def _chat_call(
        self,
        client: AsyncOpenAI,
        stream: bool,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        gen: Optional[Dict[str, Any]],
        key: str,
        *,
        timing: StreamWatchdog,
    ) -> Tuple[str, Optional[str]]:
        extra: Dict[str, Any] = {}
        ModelRegistry.apply_gen_chatc(extra, gen)
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
        }
        if extra:
            kwargs["extra_body"] = extra
        with_usage_opt = stream and model not in self._no_usage_opt_models
        if with_usage_opt:
            kwargs["stream_options"] = {"include_usage": True}
        if stream:
            kwargs["extra_headers"] = {"Accept": "text/event-stream"}
        try:
            try:
                result = await timing.wait(lambda: client.chat.completions.create(**kwargs))
            except Exception as e:  # noqa: BLE001
                if with_usage_opt and self._is_status(e, 400):
                    kwargs.pop("stream_options", None)
                    result = await timing.wait(lambda: client.chat.completions.create(**kwargs))
                    # Only now is the option known to be the cause: a request refused for its pictures
                    # fails again here and must not cost the model its usage counts.
                    self._no_usage_opt_models.add(model)
                    log.info("[usage] usage_opt_out mid=%s", model)
                else:
                    raise
            if stream:
                return await self._consume_chat_stream(
                    result, key, caller="chat", model=model,
                    timing=timing)
            d = result.model_dump(exclude_none=True)
            self._set_usage(d.get("usage"))
            choice = d["choices"][0]
            text = (choice["message"].get("content") or "").strip()
            self._visible_chars.set(len(text))
            if choice.get("finish_reason") in ("length", "content_filter"):
                return self._incomplete_error([text], "chat", model, choice["finish_reason"])
            return text, None
        except StreamTimeout as exc:
            return self._stream_timeout([], "chat", model, exc, timing)
        except Exception as e:  # noqa: BLE001
            if stream and isinstance(e, (TimeoutError, httpx2.TimeoutException, APITimeoutError)):
                self._log_stream_timeout("upstream_timeout", timing)
            return self._error(e, key)

    async def _consume_chat_stream(
        self, stream: Any, key: str, *, caller: str = "", model: str = "",
        first_token_timeout: Optional[float] = None,
        stall_timeout: Optional[float] = None,
        call_timeout: Optional[float] = None,
        rate_window: Optional[float] = None,
        min_text_rate: Optional[float] = None,
        timing: Optional[StreamWatchdog] = None,
    ) -> Tuple[str, Optional[str]]:
        buf: List[str] = []
        finish_reason: Optional[str] = None
        timing = timing or StreamWatchdog(
            first_token_timeout, stall_timeout, call_timeout, rate_window, min_text_rate)
        self._timing.set(timing)
        try:
            # 旧版对流里的 error 字段不做特殊处理；SDK 若因此抛 APIError，同样走下面的通用分支。
            iterator = stream.__aiter__()
            while True:
                try:
                    chunk = await timing.wait(iterator.__anext__)
                except StopAsyncIteration:
                    break
                d = chunk.model_dump(exclude_none=True)
                timing.event("chat.usage" if d.get("usage") else "chat.delta")
                if d.get("usage"):
                    self._set_usage(d.get("usage"))
                for ch in d.get("choices") or []:
                    fr = ch.get("finish_reason")
                    if fr:
                        finish_reason = fr
                    delta = ch.get("delta") or {}
                    if fr:
                        timing.event("chat.finish")
                    reasoning = any(isinstance(delta.get(name), str) and delta[name]
                                    for name in ("reasoning_content", "reasoning"))
                    if reasoning and not fr:
                        timing.event("chat.reasoning.delta")
                    piece = delta.get("content")
                    timing.delta(text=piece if isinstance(piece, str) and piece else False,
                                 reasoning=reasoning)
                    if piece:
                        buf.append(piece)
                if finish_reason:
                    if finish_reason not in ("length", "content_filter"):
                        await self._collect_stream_usage(iterator, timing)
                    break
        except StreamTimeout as exc:
            return self._stream_timeout(buf, caller, model, exc, timing)
        except Exception as e:  # noqa: BLE001
            # 坏 SSE 行由 SDK 抛 JSONDecodeError；中途异常 → 丢弃部分文本，走可重试的截断错误。
            if isinstance(e, (TimeoutError, httpx2.TimeoutException, APITimeoutError)):
                self._log_stream_timeout("upstream_timeout", timing)
            if buf:
                return self._stream_truncated(buf, caller, model, self._error_name(e))
            return self._error(e, key)
        finally:
            timing.finish()
            self._visible_chars.set(sum(len(piece) for piece in buf))
            await self._close_stream(stream)
        if not finish_reason:
            log.warning(
                "[stream] 缺少 finish_reason，按完整文本返回 caller=%s model=%s chars=%d",
                caller, model, sum(len(x) for x in buf),
            )
            # As on the Responses path: no terminal event. The text is still delivered; the
            # record shows how often this happens.
            self._stream_summary.set({"terminal_event": "none"})
            return "".join(buf).strip(), None
        if finish_reason == "content_filter":
            return self._incomplete_error(buf, caller, model, "content_filter")
        if finish_reason == "length":
            return self._incomplete_error(buf, caller, model, "length")
        return "".join(buf).strip(), None


# 模块导入时先落一次；`__init__` 再落一次，覆盖宿主在导入后把 openai logger 调回 DEBUG 的情况。
ModelGateway._silence_sdk_debug_logs()
