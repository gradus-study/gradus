"""Injected queries and commands used during session turn composition."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TurnCompositionProviders:
    """Lazy owner providers; each call runs in the turn's captured scope."""

    explanation_history: Callable[[Any], Any]
    persona_context: Callable[[str], str]
