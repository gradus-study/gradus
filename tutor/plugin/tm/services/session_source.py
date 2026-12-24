"""Turn-local authorization and read budget for archived conversation text."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from pydantic import ValidationError

from ..host.ports import BridgeError
from .conversation_context import summary_archive_ids
from .conversation_context import ContextBudget
from .turn_model import SessionSourceArguments, SessionSourceResponse

MAX_READS = 3

#: What the planner is told to do after a refused read.
READ_HINTS = {
    "invalid_arguments": "Supply a valid JSON object as the tool arguments.",
    "not_allowed_value": "Use one of the values listed in the tool schema at this path.",
    "unknown_id": "Use an existing segment or step id returned by the tools.",
    "required_prompt_missing": "This operation is unavailable this turn; continue without it.",
    "internal_error": "This operation could not be completed. Try a different valid operation.",
}


class SessionSourceReader:
    """The contract owns the counter so replanning cannot reset the per-turn read cap."""

    def __init__(self, owner: Any, contract: dict[str, Any],
                 max_chars: int | None = ContextBudget.CLIP_CAPS[0]) -> None:
        self.owner, self.contract, self.max_chars = owner, contract, max_chars
        self.allowed = contract.get("_session_archive_ids", summary_archive_ids(contract.get("_session_summary", "")))

    @staticmethod
    def error(code: str, hint: str) -> dict[str, Any]:
        return {"ok": False, "errors": [{"code": code, "target": "read_source", "hint": READ_HINTS[hint]}]}

    async def read(self, raw: str, deadline: float) -> dict[str, Any]:
        started = time.monotonic()
        archive_id, offset, chars, code = "", 0, 0, ""
        try:
            count = self.contract.get("_session_source_reads", 0)
            self.contract["_session_source_reads"] = count + 1
            try:
                args = SessionSourceArguments.model_validate(json.loads(raw))
            except (ValueError, TypeError, ValidationError):
                code = "invalid_arguments"
                return self.error(code, code)
            archive_id, offset = args.archive_id, args.offset
            if count >= MAX_READS:
                code = "read_source_limit"
                return self.error(code, "not_allowed_value")
            if archive_id not in self.allowed:
                code = "archive_id_not_in_summary"
                return self.error(code, "unknown_id")
            port = self.owner._bridge_port()
            if port is None or not callable(getattr(port, "session_source", None)):
                code = "session_source_unavailable"
                return self.error(code, "required_prompt_missing")
            remaining = min(10.0, deadline - time.monotonic())
            if remaining <= 0:
                code = "bridge_timeout"
                return self.error(code, "internal_error")
            try:
                async with asyncio.timeout(remaining):
                    payload = await port.session_source(archive_id=archive_id, offset=offset)
                page = SessionSourceResponse.model_validate(payload)
                if (page.archive_id != archive_id or page.offset != offset
                        or offset + len(page.content) > page.total_chars
                        or page.next_offset is not None and (
                            page.next_offset <= offset or page.next_offset > page.total_chars)):
                    code = "bridge_protocol"
                    return self.error(code, "internal_error")
            except (TimeoutError, BridgeError, ValidationError) as exc:
                candidate = getattr(exc, "code", "")
                code = ("bridge_timeout" if isinstance(exc, TimeoutError) else
                        candidate if isinstance(candidate, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", candidate)
                        else "bridge_protocol")
                return self.error(code, "internal_error")
            except Exception:  # Optional archive reads never abort planning or expose exception text.
                code = "session_source_failed"
                return self.error(code, "internal_error")
            # Prefix-only clipping keeps the continuation offset exact; head/tail clipping would skip text.
            content = page.content[:self.max_chars]
            chars = len(content)
            next_offset = offset + chars if chars < len(page.content) else page.next_offset
            return {"ok": True, "archive_id": archive_id, "content": content, "next_offset": next_offset}
        finally:
            self.owner._log("warning" if code else "info", "read_source",
                            archive_id=archive_id, offset=offset, chars=chars,
                            elapsed_ms=round((time.monotonic() - started) * 1000, 2), error_code=code)
