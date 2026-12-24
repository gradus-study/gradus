# Modified by the Gradus project, 2026.
"""Bounded topic material and action projections for academic turn hooks."""

from __future__ import annotations

import logging

from deeptutor.learning.turn_hooks import TopicManifest

logger = logging.getLogger(__name__)


class TopicTurnContext:
    """Academic projections supplied without exposing repositories."""

    @staticmethod
    def topic_manifest(path_id: str) -> TopicManifest:
        """Load materials synchronously; callers offload the complete assembly."""
        try:
            from deeptutor.learning.storage import LearningStore
            from deeptutor.learning.topic_materials import (
                build_topic_materials,
                render_topic_manifest,
            )

            store = LearningStore()
            progress = store.load(path_id)
            topic = store.get_topic(path_id, progress=progress) if progress else None
            if topic is None or not topic.sources:
                return TopicManifest("", {})
            materials = build_topic_materials(topic.sources)
            if materials.warnings:
                logger.warning(
                    "Mastery topic %s: %d material(s) could not be loaded: %s",
                    path_id,
                    len(materials.warnings),
                    ", ".join(materials.warnings),
                )
            manifest, index = render_topic_manifest(materials)
            return TopicManifest(manifest, index)
        except Exception:
            logger.exception("Failed to build topic materials for mastery path %s", path_id)
            return TopicManifest("", {})

    @staticmethod
    def topic_action_context(path_id: str, *, materials: TopicManifest) -> str:
        """Render existing bounded topic facts for standalone actions."""
        if not path_id:
            return ""
        lines = [f"Mastery topic id: {path_id}"]
        try:
            from deeptutor.learning.storage import LearningStore

            store = LearningStore()
            progress = store.load(path_id)
            topic = store.get_topic(path_id, progress=progress) if progress else None
            if topic is not None:
                lines.append(
                    f"Goal: {topic.metadata.goal or topic.metadata.description or progress.name}"
                )
            if progress is not None:
                from deeptutor.learning.turn_focus import TurnFocusProjection

                TurnFocusProjection.project_cursor(progress)
                lines.append(f"Current learning stage: {progress.current_stage.value}")
                module = next(
                    (m for m in progress.modules if m.id == progress.current_module_id), None
                )
                if module is not None:
                    lines.append(f"Current module: {module.name}")
                    if 0 <= progress.current_kp_index < len(module.knowledge_points):
                        lines.append(
                            "Current knowledge point: "
                            + module.knowledge_points[progress.current_kp_index].name
                        )
        except Exception:
            logger.info("Mastery action state unavailable for %s", path_id, exc_info=True)
        if materials.manifest:
            lines.append("Topic source manifest:\n" + materials.manifest)
        remaining, excerpts = 12_000, []
        for source_id, text in materials.source_index.items():
            if remaining <= 0:
                break
            limit = min(4_000, remaining)
            excerpt = text.strip()
            if len(excerpt) > limit:
                excerpt = excerpt[:limit].rstrip() + "\n...[truncated]"
            if excerpt:
                excerpts.append(f"--- {source_id} ---\n{excerpt}")
                remaining -= len(excerpt)
        if excerpts:
            lines.append("Topic source excerpts:\n" + "\n\n".join(excerpts))
        lines.append(
            "Use this topic as context for the requested action. Do not change mastery progress "
            "unless the turn is running the guided tutor loop."
        )
        return "\n\n".join(lines)
