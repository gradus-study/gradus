"""Read-only mastery snapshot view and resume-request recognition."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from .snapshot_validation import SnapshotChecker, SnapshotV4

#: 「继续学 / 接着学」一类的续学请求：原话里必须出现一个续学词（``_RESUME_CUES``），且去掉课程名、路径名与
#: 下面这些词后什么都不剩 = 没有点名本轮主题，由快照的 ``current``（路径游标）定目标。这是续学判定**唯一**的
#: 词表；问进度、表达困惑、只有标点或空文本都不算续学，剩下任何内容都按学生点名的主题处理。
_RESUME_CUES = re.compile(
    r"继续|接着|接下来|往下|下一(?:节|个|步|部分|课|章)|恢复|回到"
    r"|\b(?:continue|go\s+on|keep\s+going|next|resume|where\s+we\s+left\s+off)\b",
    re.IGNORECASE,
)
_RESUME_WORDS = re.compile(
    r"继续|接着|接下来|往下|下一(?:节|个|步|部分|课|章)?|开始|恢复|回到|进度|课程|这门课|上课|学习|学|讲解|讲"
    r"|我们|咱们|我|想|要|请|帮我|一下|再|进行|吧|啊|呀|呢|了|的"
    r"|\b(?:continue|go\s+on|keep\s+going|next|resume|let'?s|lets|learning|learn|studying|study|please|with|the"
    r"|course|lesson|where\s+we\s+left\s+off)\b",
    re.IGNORECASE,
)
_RESUME_REST = re.compile(r"[\s\W_]+", re.UNICODE)


class MasterySnapshotView:
    """Read-only view of ``deeptutor.mastery_snapshot.v4`` (absent, unavailable or invalid = inactive).

    Parsing goes through :class:`SnapshotChecker` only; an invalid snapshot never activates the view.
    ``points()`` lists the snapshot's own points as flat rows: prerequisites, then the previous point, then
    the current point. That order says only that the others come before the current point.
    """

    def __init__(self, snapshot: Mapping[str, Any] | None = None) -> None:
        parsed = SnapshotChecker.parse(dict(snapshot)) if isinstance(snapshot, Mapping) else None
        self.parsed: SnapshotV4 | None = parsed
        self.snapshot: Mapping[str, Any] = snapshot if parsed is not None else {}

    @classmethod
    def from_metadata(cls, metadata: Any) -> MasterySnapshotView:
        deeptutor = (metadata or {}).get("deeptutor") if isinstance(metadata, Mapping) else None
        snapshot = deeptutor.get("mastery_snapshot") if isinstance(deeptutor, Mapping) else None
        return cls(snapshot)

    @property
    def active(self) -> bool:
        return self.parsed is not None and self.parsed.status == "ready"

    def current(self) -> Mapping[str, Any] | None:
        """The current point with its module, or ``None`` off the cursor."""
        if not self.active or self.parsed.current is None:
            return None
        return {
            **self.parsed.current.model_dump(),
            "module_id": self.parsed.module_id,
            "module_title": self.parsed.module_title,
        }

    def points(self) -> list[Mapping[str, Any]]:
        if not self.active:
            return []
        snap = self.parsed
        rows: list[dict[str, Any]] = []
        for point in snap.prerequisites or []:
            rows.append(
                {
                    "id": point.kp_id,
                    "name": point.name,
                    "role": "prerequisite",
                    "learning_objective": point.learning_objective,
                    "explanation_state": point.explanation_state,
                    "mastery": point.mastery.model_dump(),
                }
            )
        if snap.previous is not None and all(r["id"] != snap.previous.kp_id for r in rows):
            rows.append(
                {
                    "id": snap.previous.kp_id,
                    "name": snap.previous.name,
                    "role": "previous",
                    "learning_objective": snap.previous.learning_objective,
                    "explanation_state": None,
                    "mastery": snap.previous.mastery.model_dump(),
                }
            )
        if snap.current is not None:
            rows.append(
                {
                    "id": snap.current.kp_id,
                    "name": snap.current.name,
                    "role": "current",
                    "learning_objective": snap.current.learning_objective,
                    "explanation_state": snap.current.explanation_state,
                    "mastery": snap.current.mastery.model_dump(),
                    "conditions": [condition.model_dump() for condition in snap.current.conditions],
                }
            )
        return rows

    @staticmethod
    def is_resume_request(user_text: str | None, *names: str | None) -> bool:
        """学生只说「继续学习<课程>」「接着学」、没有点名主题 → True。纯函数，空文本为 False。"""
        text = str(user_text or "").strip()
        if not text:
            return False
        for name in sorted({str(n or "").strip() for n in names} - {""}, key=len, reverse=True):
            text = text.replace(name, " ")
        if not _RESUME_CUES.search(text):
            return False
        return not _RESUME_REST.sub("", _RESUME_WORDS.sub(" ", text))

    def current_topic(self) -> str:
        """The current point's name, else its module title; ``""`` off the cursor."""
        current = self.current()
        if current is None:
            return ""
        return str(current.get("name") or current.get("module_title") or "").strip()
