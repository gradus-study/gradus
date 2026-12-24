"""Outline prompt and outline model role.

The prompt gates read the mastery_loop prompt pack (zh) through the same loader the tools use. study and review
are frozen as they stand at HEAD (fixtures/study_zh.txt, fixtures/review_zh.txt).
"""

from __future__ import annotations

import pytest

from tests.acceptance.course_draft.helpers import (
    DISCIPLINE_KEYS,
    OUTLINE_KIND,
    mastery_prompt_pack,
)

OLD_RULE = "全部都要用上"
OLD_RULE_TWO = "要不要把某某也包括进来"


def _outline_zh() -> str:
    pack = mastery_prompt_pack("zh")
    session = pack.get("session")
    assert isinstance(session, dict), "mastery_loop prompt pack has no session section"
    return str(session.get("outline") or "")


def test_old_use_all_materials_rule_is_gone():
    """The outline prompt does not say "use all the selected materials, do not ask which"."""
    outline = _outline_zh()
    assert OLD_RULE not in outline, "outline prompt still says to use all selected materials"
    assert OLD_RULE_TWO not in outline, "outline prompt still forbids asking about extra materials"


def test_outline_lets_the_agent_recommend_materials():
    """The outline prompt lets the agent recommend materials beyond the selection."""
    assert "recommend" in _outline_zh().lower(), "outline prompt does not mention recommending materials"




def test_discipline_block_is_wired_in():
    """A discipline block with one non-empty entry per TM discipline stem is present."""
    pack = mastery_prompt_pack("zh")
    block = pack.get("discipline")
    assert isinstance(block, dict), "mastery_loop prompt pack has no discipline mapping"
    missing = [key for key in DISCIPLINE_KEYS if not str(block.get(key) or "").strip()]
    assert not missing, f"discipline entries missing or empty: {missing}"


def test_outline_model_role_is_listed_under_mastery():
    """The settings page lists an outline call under the mastery group."""
    from deeptutor.services.model_selection.tasks import task_kind_payload

    rows = [row for row in task_kind_payload() if row.get("id") == OUTLINE_KIND]
    assert rows, f"no task kind {OUTLINE_KIND!r} in task_kind_payload()"
    assert rows[0].get("group") == "mastery", rows[0]


def test_outline_kind_has_no_override_by_default():
    """With no override the outline role inherits the main model (task_override -> None)."""
    from deeptutor.services.model_selection.tasks import TaskKind, task_override

    TaskKind(OUTLINE_KIND)  # the member must exist
    assert task_override({}, OUTLINE_KIND) is None
    assert task_override({"overrides": {}}, OUTLINE_KIND) is None


def test_outline_role_falls_back_to_the_main_model(monkeypatch: pytest.MonkeyPatch):
    """With no catalog configured, the outline scope yields None, which means 'inherit'."""
    from deeptutor.services.model_selection import tasks as tasks_module
    from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope

    class EmptyCatalog:
        def load(self):
            return {}

    monkeypatch.setattr(tasks_module, "get_model_catalog_service", lambda: EmptyCatalog())
    kind = TaskKind(OUTLINE_KIND)
    with task_llm_scope(kind) as installed:
        assert installed is None
