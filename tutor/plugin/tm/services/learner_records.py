"""Planner-only, turn-local learner records; never shared writer material or log text."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from ..host.ports import BridgeError, BridgeFatalError
from ..infra.model_json import read_arguments
from .sp_messages import XmlText

MAX_RECORD_READS = 3
RECORD_READ_SECONDS = 10.0
UNAVAILABLE = "Learner records could not be read this turn. Continue with what is available."


class RecordArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: StrictStr = Field(pattern=r"^[mtc][0-9]{1,3}$")
    page: StrictInt | None = Field(default=None, ge=1)


class LearnerRecords:
    """Count every invocation before parsing; only the backend authorizes the source."""

    def __init__(self, owner: Any, summary: Mapping[str, Any]) -> None:
        self._owner = owner
        self._summary = summary
        self._refs = {
            row["ref"]
            for key in ("mastery", "traits", "conversations")
            for row in summary.get(key, ())
        }
        self.calls = 0

    def prompt(self) -> str:
        return XmlText.element("learner_record", json.dumps(self._summary, ensure_ascii=False))

    async def read(self, raw: str, deadline: float | None = None) -> dict[str, Any]:
        self.calls += 1
        if self.calls > MAX_RECORD_READS:
            return {"error": "Limit reached (three learner record calls per turn)."}
        try:
            sent = read_arguments(raw)
            if sent.problem:
                return {"error": "Invalid learner record arguments."}
            args = RecordArguments.model_validate(sent.value)
        except (ValidationError, ValueError, RecursionError):
            return {"error": "Invalid learner record arguments."}
        if "page" in args.model_fields_set and (not args.ref.startswith("c") or args.page is None):
            return {"error": "Only conversations accept a page, starting at 1."}
        if args.ref not in self._refs:
            return {"error": "Record not found in this turn's learner record."}
        remaining = RECORD_READ_SECONDS
        if deadline is not None:
            remaining = min(remaining, deadline - time.monotonic())
        if remaining <= 0:
            return {"error": UNAVAILABLE}
        try:
            port = self._owner._bridge_port()
            if port is None:
                return {"error": UNAVAILABLE}
            kwargs = {"ref": args.ref}
            if args.page is not None:
                kwargs["page"] = args.page
            async with asyncio.timeout(remaining):
                return dict(await port.learner_record_detail(**kwargs))
        except BridgeFatalError:
            raise
        except (BridgeError, TimeoutError):
            return {"error": UNAVAILABLE}
        except Exception:  # noqa: BLE001 - optional records must not abort teaching
            return {"error": UNAVAILABLE}
