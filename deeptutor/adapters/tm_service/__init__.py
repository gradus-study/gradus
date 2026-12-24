"""Thin HTTP adapter for the standalone Teaching-Manifold service."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from .capability import TmMasteryCapability
from .config import TmServiceSettings
from .errors import TmServiceError

__all__ = ["TmMasteryCapability", "TmServiceError", "TmServiceSettings"]
