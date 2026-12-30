"""Activity query supplied by the conversation owner at application composition."""

from collections.abc import Callable

_lookup: Callable[[str], float | None] | None = None


def install_attachment_activity_lookup(lookup: Callable[[str], float | None]) -> None:
    """Bind the conversation's public activity query before running retention sweeps."""
    global _lookup
    _lookup = lookup


def attachment_last_active_at(session_id: str) -> float | None:
    """Read activity through the installed port; refuse an unconfigured sweep."""
    if _lookup is None:
        raise RuntimeError("Attachment activity lookup has not been installed")
    return _lookup(session_id)
