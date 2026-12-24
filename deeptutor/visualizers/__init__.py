# Modified by the Gradus project, 2026.
"""Pluggable visualization types and historical output compatibility."""

from .protocol import (
    VISUALIZATION_RESULT_KEY,
    VISUALIZE_MODE_KEY,
    VisualizationEnvelope,
    VisualizerManifest,
    VisualizerPlugin,
)
from .registry import VisualizerRegistry, get_visualizer_registry

__all__ = [
    "VISUALIZATION_RESULT_KEY",
    "VISUALIZE_MODE_KEY",
    "VisualizationEnvelope",
    "VisualizerManifest",
    "VisualizerPlugin",
    "VisualizerRegistry",
    "get_visualizer_registry",
]
