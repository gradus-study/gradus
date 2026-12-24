"""Optional, turn-local saved learner material; never evidence or a grading input."""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import ValidationError

from ..host.ports import BridgeError
from ..infra.prompt_registry import PromptRegistry
from .sp_messages import XmlText
from .turn_model import AboutMeResponse


async def read_about_me(owner: Any) -> dict[str, str]:
    """Read once at the turn boundary, before either planner; callers retain the result on the contract."""
    code = ""
    result: dict[str, str] = {}
    try:
        port = owner._bridge_port()
        if port is None or not callable(getattr(port, "about_me", None)):
            code = "about_me_unavailable"
        else:
            async with asyncio.timeout(10.0):
                page = AboutMeResponse.model_validate(await port.about_me())
            result = {"address": page.address, "free_text": page.free_text}
    except TimeoutError:
        code = "bridge_timeout"
    except ValidationError:
        code = "bridge_protocol"
    except BridgeError as exc:
        # Supplier error strings may contain learner text; log fixed local codes only.
        code = {"grant_missing": "grant_missing", "unauthorized": "unauthorized",
                "bridge_timeout": "bridge_timeout"}.get(exc.code, "about_me_failed")
    except Exception:  # noqa: BLE001 - optional material must not abort a turn
        code = "about_me_failed"
    if code:
        owner._log("warning", "about_me", error_code=code)
    else:
        owner._log("info", "about_me", address_chars=len(result["address"]),
                   free_text_chars=len(result["free_text"]))
    return result


def student_information(contract: dict[str, Any], runtime_dir: str = "") -> str:
    """Keep quoted learner text out of sources and escape markup that could forge prompt blocks."""
    about = contract.get("_about_me") or {}
    if not (about.get("address") or about.get("free_text")):
        return ""
    return XmlText.element("student_information", "\n".join((
        PromptRegistry(runtime_dir or None).get("student_information"),
        XmlText.element("address", about.get("address") or ""),
        XmlText.element("about_me", about.get("free_text") or ""),
    )), raw=True)
