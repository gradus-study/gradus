"""Purpose-based knowledge-base routing for teaching retrieval.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import json
from pathlib import Path

from deeptutor.multi_user.models import KnowledgeResource

VALID_KB_PURPOSES = frozenset(
    {
        "textbook",
        "manual",
        "exam_prep",
        "exercise_bank",
        "curriculum",
        "literature",
        "contest",
    }
)


@dataclass(frozen=True, slots=True)
class KbPurposeResolution:
    """The textbook KB selected for one teaching turn."""

    kb_name: str | None
    reason: str
    status: str
    ambiguous: bool = False
    warnings: list[str] = field(default_factory=list)
    #: The name that finds this library, also when an own library has the same bare name.
    ref: str | None = None


class KbPurposeResolver:
    """Read and apply the persisted ``purpose`` field on KB config entries."""

    @classmethod
    def _config_path(cls, resource: KnowledgeResource) -> Path:
        base = Path(resource.base_dir)
        if base.name == resource.name:
            base = base.parent
        return base / "kb_config.json"

    @classmethod
    def read(
        cls,
        resource: KnowledgeResource,
    ) -> tuple[str | None, bool]:
        """Return ``(purpose, invalid)``; missing values are untagged."""
        try:
            payload = json.loads(cls._config_path(resource).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, False
        entries = payload.get("knowledge_bases") if isinstance(payload, dict) else None
        entry = entries.get(resource.name) if isinstance(entries, dict) else None
        raw = entry.get("purpose") if isinstance(entry, dict) else None
        if raw in (None, ""):
            return None, False
        if not isinstance(raw, str):
            return None, True
        if raw not in VALID_KB_PURPOSES:
            return None, True
        return raw, False

    @classmethod
    def resolve(
        cls,
        names: Sequence[str],
        *,
        resolver: Callable[[str], KnowledgeResource | None],
        purpose: str = "textbook",
        reader: Callable[[KnowledgeResource], tuple[str | None, bool]] | None = None,
    ) -> KbPurposeResolution:
        """Resolve one purpose over grant-authorized, unique KB names."""
        selected: list[tuple[str, str]] = []
        warnings: list[str] = []
        for name in dict.fromkeys(str(item) for item in names if str(item)):
            resource = resolver(name)
            if resource is None:
                warnings.append(f"untagged_kb_ignored:{name}")
                continue
            value, invalid = (reader or cls.read)(resource)
            if invalid:
                warnings.append(f"invalid_kb_purpose:{name}")
            if value is None:
                warnings.append(f"untagged_kb_ignored:{name}")
                continue
            if value == purpose:
                selected.append((resource.name, name))

        warnings = list(dict.fromkeys(warnings))
        if len(selected) > 1:
            return KbPurposeResolution(
                kb_name=None,
                reason="kb_purpose_ambiguous",
                status="error",
                ambiguous=True,
                warnings=warnings,
            )
        if not selected:
            return KbPurposeResolution(
                kb_name=None,
                reason="no_textbook_kb",
                status="skipped",
                warnings=warnings,
            )
        return KbPurposeResolution(
            kb_name=selected[0][0],
            ref=selected[0][1],
            reason="textbook",
            status="accepted",
            warnings=warnings,
        )


__all__ = [
    "KbPurposeResolution",
    "KbPurposeResolver",
    "VALID_KB_PURPOSES",
]
