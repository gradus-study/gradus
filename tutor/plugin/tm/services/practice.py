"""题卡练习请求与 DeepTutor 掌握度快照。

在 tm-service 下：

- **掌握度只读**：学务在每轮请求的 `metadata.deeptutor.mastery_snapshot`
  （`deeptutor.mastery_snapshot.v3` 精简视图）里附上当前、前置与上一个知识点的事实；
  `MasterySnapshotView` 供本轮焦点、续学定题与题卡读取。
- 练习归学务，讲解只转交（`tm.stream_event.v6`），不在讲解轮次选题。
  保留的题卡载荷构造器不负责判断学生意图。

`practice_request` 载荷**不含**答案、解析或期望答案：只说练什么、怎么练、证据在哪。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ..infra.prompt_registry import PromptRegistry
from .snapshot_validation import SnapshotChecker, SnapshotV3
from .source_identity import is_book

_PROMPTS = PromptRegistry()

#: 「继续学 / 接着学」一类的续学请求：原话里必须出现一个续学词（``_RESUME_CUES``），且去掉课程名、路径名与
#: 下面这些词后什么都不剩 = 没有点名本轮主题，由快照的 ``current``（路径游标）定目标。这是续学判定**唯一**的
#: 词表；问进度、表达困惑、只有标点或空文本都不算续学，剩下任何内容都按学生点名的主题处理。
_RESUME_CUES = re.compile(
    r"继续|接着|接下来|往下|下一(?:节|个|步|部分|课|章)|恢复|回到"
    r"|\b(?:continue|go\s+on|keep\s+going|next|resume|where\s+we\s+left\s+off)\b",
    re.IGNORECASE)
_RESUME_WORDS = re.compile(
    r"继续|接着|接下来|往下|下一(?:节|个|步|部分|课|章)?|开始|恢复|回到|进度|课程|这门课|上课|学习|学|讲解|讲"
    r"|我们|咱们|我|想|要|请|帮我|一下|再|进行|吧|啊|呀|呢|了|的"
    r"|\b(?:continue|go\s+on|keep\s+going|next|resume|let'?s|lets|learning|learn|studying|study|please|with|the"
    r"|course|lesson|where\s+we\s+left\s+off)\b",
    re.IGNORECASE)
_RESUME_REST = re.compile(r"[\s\W_]+", re.UNICODE)


class MasteryDifficulty:
    """One home for the target level and the practice difficulty band, read from the measured mastery value.

    ``target_level`` is the single "1".."5" label shared by the production-move event and the practice request;
    ``practice_difficulty`` is easy/medium/hard. Both read the point's ``mastery.level`` (0–1) from snapshot v3;
    an untested point (level null) has no target level and the medium practice band.
    """

    NEUTRAL_LEVEL = "3"
    LOW_MASTERY = 0.4
    HIGH_MASTERY = 0.8
    PRACTICE_MEDIUM = 0.75

    @staticmethod
    def _level(point: Mapping[str, Any] | None) -> float | None:
        mastery = point.get("mastery") if isinstance(point, Mapping) else None
        value = mastery.get("level") if isinstance(mastery, Mapping) else None
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    @classmethod
    def target_level(cls, point: Mapping[str, Any] | None) -> str:
        mastery = cls._level(point)
        if mastery is None:
            return ""
        if mastery < cls.LOW_MASTERY:
            return "2"
        if mastery < cls.HIGH_MASTERY:
            return "3"
        return "4"

    @classmethod
    def practice_difficulty(cls, point: Mapping[str, Any] | None) -> str:
        mastery = cls._level(point)
        if mastery is None:
            return "medium"
        if mastery < cls.LOW_MASTERY:
            return "easy"
        if mastery < cls.PRACTICE_MEDIUM:
            return "medium"
        return "hard"


class MasterySnapshotView:
    """Read-only view of ``deeptutor.mastery_snapshot.v3`` (absent, unavailable or invalid = inactive).

    Parsing goes through :class:`SnapshotChecker` only; an invalid snapshot never activates the view.
    ``points()`` lists the snapshot's own points as flat rows: prerequisites, then the previous point, then
    the current point. That order says only that the others come before the current point.
    """

    def __init__(self, snapshot: Mapping[str, Any] | None = None) -> None:
        parsed = SnapshotChecker.parse(dict(snapshot)) if isinstance(snapshot, Mapping) else None
        self.parsed: SnapshotV3 | None = parsed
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
        return {**self.parsed.current.model_dump(), "module_id": self.parsed.module_id,
                "module_title": self.parsed.module_title}

    def points(self) -> list[Mapping[str, Any]]:
        if not self.active:
            return []
        snap = self.parsed
        rows: list[dict[str, Any]] = []
        for point in snap.prerequisites or []:
            rows.append({"id": point.kp_id, "name": point.name, "role": "prerequisite",
                         "learning_objective": point.learning_objective,
                         "explanation_state": point.explanation_state, "mastery": point.mastery.model_dump()})
        if snap.previous is not None and all(r["id"] != snap.previous.kp_id for r in rows):
            rows.append({"id": snap.previous.kp_id, "name": snap.previous.name, "role": "previous",
                         "learning_objective": snap.previous.learning_objective,
                         "explanation_state": None, "mastery": None})
        if snap.current is not None:
            rows.append({"id": snap.current.kp_id, "name": snap.current.name, "role": "current",
                         "learning_objective": snap.current.learning_objective,
                         "explanation_state": snap.current.explanation_state,
                         "mastery": snap.current.mastery.model_dump()})
        return rows

    def point_by_id(self, kp_id: Any) -> Mapping[str, Any] | None:
        """The point with this id, or ``None`` (an empty or missing id never resolves)."""
        text = str(kp_id or "")
        if not text:
            return None
        return next((point for point in self.points() if point["id"] == text), None)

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

class PracticeCardPlanner:
    """服务模式下把练习动作变成一个 `practice_request`（持有人 = `Pipe`）。"""

    #: 触发动作 → 题型。填空以 short 表示。
    QUESTION_TYPE = "choice"
    #: 证明类只练习不计分：没有 proof 题型，按知识点/教学点词面识别。
    #: 英文按词边界（"Improved Euler" 不是证明）；中文按"证明"。
    PROOF_PATTERN = re.compile(r"证明|\b(?:prove|proves|proved|proving|proof|proofs)\b", re.IGNORECASE)
    MAX_SOURCE_REFS = 5
    #: 任何模式下写作器都不自编练习题、选项或参考答案。题目只来自书上的习题；
    #: 找不到时 DeepTutor 向学生显示“本节暂无习题”，写作器不要自行补题。
    WRITER_NOTE = _PROMPTS.get("practice/writer_note")

    @classmethod
    def forbid_inline_questions(cls, handoff: str, contract: dict[str, Any], *,
                                runtime_dir: str = "") -> bool:
        """练习类动作在任何阀门开关下都给写作器挂“不得自编题”说明。"""
        if str(handoff or "") != "practice":
            return False
        contract["practice_card_note"] = (
            cls.WRITER_NOTE if not runtime_dir
            else PromptRegistry(runtime_dir).maybe("practice/writer_note", cls.WRITER_NOTE))
        return True

    def __init__(self, owner: Any) -> None:
        self._p = owner
        self.view = MasterySnapshotView()
        self.request: dict[str, Any] | None = None
        self._sent = False

    def begin_turn(self, metadata: Any) -> None:
        """每轮开头：接收 DeepTutor 的掌握度快照。"""
        self.request = None
        self._sent = False
        self.view = MasterySnapshotView.from_metadata(metadata)

    def enabled(self) -> bool:
        return bool(getattr(self._p.valves, "enable_practice_cards", True))

    def _skip(self, reason: str, handoff: str) -> None:
        """plan() 不出卡时留痕，G-real 失败时可区分原因。"""
        try:
            self._p._log("info", "practice_plan_skip", reason=reason, handoff=str(handoff or ""))
        except Exception:  # noqa: BLE001 - 日志不得影响出卡
            pass

    def plan(self, handoff: str, contract: dict[str, Any], *, step: str = "") -> dict[str, Any] | None:
        """为本轮动作组一个练习请求；不触发则返回 None。触发时给 contract 挂写作器说明。"""
        question_type = self.QUESTION_TYPE if handoff == "practice" else None
        if question_type is None:
            self._skip("no_practice_handoff", handoff)
            return None
        self.forbid_inline_questions(
            handoff, contract,
            runtime_dir=str(getattr(self._p.valves, "runtime_dir", "") or ""))
        if not self.enabled():
            self._skip("disabled", handoff)
            return None
        # 只在快照可用、且能落到带 id 的知识点时发 practice_request；否则只挂不自编题说明。
        # 学生还有未判定的开放题时不出新题（DeepTutor 一题一卡，不替换已作答的题）。
        if not self.view.active:
            self._skip("snapshot_not_ready", handoff)
            return None
        if self.view.snapshot.get("open_question"):
            self._skip("open_question_exists", handoff)
            return None
        # 练习挂在本轮 JEV 焦点上（闭集选择）；不做名称匹配，也没有掌握度回退。
        # 课外或判断不可用 = 没有焦点节点，不发练习请求。
        focus = getattr(self._p, "_turn_focus", None)
        point = focus.point() if focus is not None else None
        if not point or not point.get("id"):
            self._skip("no_turn_focus", handoff)
            return None
        name = str(point.get("name") or "").strip()
        if not name:
            self._skip("no_knowledge_point_name", handoff)
            return None
        request: dict[str, Any] = {
            "knowledge_point": name,
            "question_type": question_type,
            "difficulty": self._difficulty(point),
            "requirements": self._requirements(
                handoff, name, question_type,
                runtime_dir=str(getattr(self._p.valves, "runtime_dir", "") or "")),
            "source_refs": self._source_refs(),
            # 仅考研意图时放开真题；现在没有考研意图判定，恒为 False。
            "source_policy": {"allow_exam_questions": False},
            "practice_only": self._practice_only(name, step),
        }
        request["knowledge_point_id"] = str(point["id"])
        self.request = request
        contract["practice_card"] = True
        return request

    def drop(self, reason: str) -> bool:
        """本轮已 plan 出请求却不会发出（拒答 / 写作器 fatal / 异常）：留痕并作废请求。

        仅当请求已设置且尚未发出时记 `practice_request_dropped`；之后 `emit()` 返回假。
        原因码：refused_hard / writer_fatal / exception。
        """
        if self.request is None or self._sent:
            return False
        self._sent = True
        try:
            self._p._log("warning", "practice_request_dropped", reason=reason,
                         qtype=self.request.get("question_type"),
                         kp=str(self.request.get("knowledge_point") or "")[:40])
        except Exception:  # noqa: BLE001 - 留痕失败不得影响回合
            pass
        return True

    async def emit(self, emitter: Any) -> bool:
        """正文发完后发出练习请求（每轮至多一次）。"""
        if self.request is None or self._sent or not emitter:
            return False
        self._sent = True
        try:
            await emitter({"type": "practice_request", "data": dict(self.request)})
        except Exception as exc:  # noqa: BLE001 - 发不出题卡不影响正文
            self._p._log("warning", "practice_request_emit_failed", err=f"{type(exc).__name__}")
            return False
        self._p._log("info", "practice_request", qtype=self.request["question_type"],
                     kp=self.request["knowledge_point"][:40],
                     practice_only=self.request["practice_only"])
        return True

    @staticmethod
    def _difficulty(point: Mapping[str, Any] | None) -> str:
        return MasteryDifficulty.practice_difficulty(point)

    @staticmethod
    def _requirements(handoff: str, name: str, question_type: str, *,
                      runtime_dir: str = "") -> str:
        registry = PromptRegistry(runtime_dir or None)
        kind = registry.get("practice/kind_choice")
        aim = registry.get("practice/aim_recommend")
        return registry.render("practice/requirements", name=name, kind=kind, aim=aim)

    def _practice_only(self, name: str, step: str) -> bool:
        return bool(self.PROOF_PATTERN.search(f"{name} {step}"))

    def _source_refs(self) -> list[dict[str, Any]]:
        """本轮检索证据的定位（document_key / page / chunk），只取桥接检索的结构化条目。"""
        refs: list[dict[str, Any]] = []
        flow = getattr(self._p, "_bridge_flow_obj", None)
        outcome = getattr(flow, "last_outcome", None) if flow is not None else None
        books = [item for item in getattr(outcome, "items", None) or []
                 if is_book(getattr(item, "source_identity", None))]
        for item in books[: self.MAX_SOURCE_REFS]:
            key = str(getattr(item, "document_key", "") or "").strip()
            if not key:
                continue
            page = getattr(item, "page", None)
            refs.append({
                "document_key": key[:300],
                "page": page if isinstance(page, (int, str)) and not isinstance(page, bool) else None,
                "chunk": str(getattr(item, "chunk_id", "") or "")[:300] or None,
            })
        return refs


__all__ = ["MasteryDifficulty", "MasterySnapshotView", "PracticeCardPlanner"]
