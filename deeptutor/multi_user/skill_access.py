# Modified by the Gradus project, 2026.
"""Skill visibility guards for non-admin users."""

from __future__ import annotations

from typing import Any

from deeptutor.access.skills import (
    assert_skill_allowed as assert_skill_allowed,
)
from deeptutor.access.skills import (
    assigned_skill_ids as assigned_skill_ids,
)
from deeptutor.access.skills import (
    assigned_skill_infos as assigned_skill_infos,
)


def _admin_skill_service():
    """Return a SkillService rooted at the admin workspace (for assigned-skill loads)."""
    from deeptutor.services.skill.service import get_admin_skill_service

    return get_admin_skill_service()





def assigned_skill_detail(name: str) -> dict[str, Any] | None:
    """Return the SkillDetail-shape dict for an admin-assigned skill, or None.

    Caller must already have verified the skill is assigned to the current user
    (e.g. via ``assert_skill_allowed``).
    """
    try:
        detail = _admin_skill_service().get_detail(name)
    except Exception:
        return None
    payload = detail.to_dict()
    payload.update({"source": "admin", "assigned": True, "read_only": True})
    return payload




