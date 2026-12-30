"""Internal teaching contract assembled without action routing."""

from __future__ import annotations

from typing import Any, Dict, Optional


class ContractBuilder:
    """契约构建（持有人 = `Pipe`）。"""

    def __init__(self, owner: Any) -> None:
        self._p = owner

    @staticmethod
    def attach_request_fields(contract: Dict[str, Any], metadata: Any) -> None:
        """`tm.turn_request.v10` 的 `style_card` 仅给写作器，不进 JEV。
        字段缺失不补默认值——服务层已拒收缺字段的请求，这里不静默回落。
        另记 `workspace_mode`：学习模式下写作器按它决定单个网页来源能否作为证据。"""
        meta = metadata if isinstance(metadata, dict) else {}
        for key in ("style_card",):
            if key in meta:
                contract[key] = meta[key]
        deeptutor = meta.get("deeptutor")
        if isinstance(deeptutor, dict) and isinstance(deeptutor.get("learner_record"), dict):
            contract["_learner_record"] = deeptutor["learner_record"]
        contract["workspace_mode"] = (
            deeptutor.get("workspace_mode") if isinstance(deeptutor, dict) else None
        )

    @staticmethod
    def attach_node_mode(
        contract: Dict[str, Any], metadata: Any, *, focus_point: Optional[Dict[str, Any]] = None
    ) -> Optional[str]:
        """Resume at the snapshot's current point; snapshot v4 carries no outline node mode.

        A turn with neither anchor nor topic whose text only asks to go on ("继续学习<课程>", "接着学") resumes at
        the snapshot's ``current`` point: ``contract["topic"]`` becomes the current point's name and
        ``contract["topic_source"]`` is ``"snapshot_current"``. Any other text is the learner's own topic and wins.
        ``node_mode`` is never set (the blueprint keeps its standard mode). Returns ``"no_ready_snapshot"`` without
        a ready snapshot, else ``None``. ``focus_point`` is accepted for the caller's wiring and not read."""
        from .snapshot_view import MasterySnapshotView

        del focus_point
        view = MasterySnapshotView.from_metadata(metadata)
        if not view.active:
            return "no_ready_snapshot"
        anchor = contract.get("step_anchor")
        step = anchor.get("step") if isinstance(anchor, dict) else None
        if (
            not step
            and not contract.get("topic")
            and view.current_topic()
            and view.is_resume_request(contract.get("user_text"), contract.get("course"))
        ):
            contract["topic"] = view.current_topic()
            contract["topic_source"] = "snapshot_current"
        return None

    @staticmethod
    def attach_notation(contract: Dict[str, Any], metadata: Any) -> None:
        """Copy the snapshot's ``notation`` list into the contract (empty list when absent).

        The app producer owns ordering and the 60-item cap; this side only reads and applies the
        fallbacks, so a missing field behaves as "no snapshot notation" and never errors.
        """
        from .notation_first_use import read_notation_snapshot

        notation = read_notation_snapshot(metadata)
        if isinstance(contract, dict):
            contract["notation"] = notation

    def build_contract(
        self, course, topic, discipline, cur, user_text, steps=None, step_idx: int = 0
    ) -> Dict[str, Any]:
        forbidden = []
        step_anchor = None
        if steps and 0 <= step_idx < len(steps):
            step_anchor = {
                "idx": step_idx,
                "step": steps[step_idx]["step"],
                "status": steps[step_idx]["status"],
            }
        return {
            "course": course,
            "topic": topic,
            "discipline": discipline,
            "source": (cur or {}).get("content_ref") if cur else "",
            "forbidden_scope": forbidden,
            "check_required": True,
            "stop_after_response": True,
            "step_anchor": step_anchor,
            "user_text": user_text,
        }
