# Modified by the Gradus project, 2026.
"""Setup job compatibility for the built-in document parser."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

JobAction = Literal["install_engine", "download_models"]

@dataclass(frozen=True, slots=True)
class JobOutcome:
    ok: bool
    action: str
    engine: str
    state: str = ""
    message: str = ""
    lines: list[str] = field(default_factory=list)
    still_running: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "engine": self.engine,
            "state": self.state,
            "message": self.message,
            # Only the tail is returned to the model: the full log streamed to
            # the user live, and a pip transcript would otherwise crowd out the
            # turn's context for no decision-making value.
            "log_tail": self.lines[-20:],
            "still_running": self.still_running,
        }


def available_jobs() -> list[dict[str, Any]]:
    """The built-in parser requires no installation or model downloads."""
    return []


async def run_job(
    action: str,
    engine: str,
    *,
    on_line: Callable[[str], Awaitable[None]] | None = None,
) -> JobOutcome:
    """Reject unavailable installation and download actions."""
    normalized = str(action or "").strip().lower()
    engine_id = str(engine or "").strip().lower().replace("-", "_")
    if normalized == "install_engine":
        message = f"There is no one-step install for the '{engine_id}' engine."
    elif normalized == "download_models":
        message = f"The '{engine_id}' engine has no model download step."
    else:
        message = f"Unknown setup job '{action}'."
    return JobOutcome(ok=False, action=normalized, engine=engine_id, message=message)


__all__ = ["JobAction", "JobOutcome", "available_jobs", "run_job"]
