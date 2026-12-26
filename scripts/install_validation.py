# MIT-licensed project file (not derived from DeepTutor sources).
"""Offline validation shared by installation smoke checks."""

from __future__ import annotations


def validate_capability_contracts(
    contracts: set[str], capability: str, *, full: bool
) -> None:
    expected = {"chat", capability}
    if not expected <= contracts:
        raise RuntimeError(
            "Installed capability contracts missing: "
            + ", ".join(sorted(expected - contracts))
        )
    if capability == "chat" and not full and contracts != {"chat"}:
        raise RuntimeError(
            "Minimal core installation exposes unexpected capability contracts: "
            + ", ".join(sorted(contracts - {"chat"}))
        )
