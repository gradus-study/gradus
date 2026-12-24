"""服务模式的课程身份：来自 DeepTutor 的 `metadata.deeptutor.course`。

接口 v1（schema `deeptutor.course.v1`）：

- `status == "bound"`：课程 = `canonical_name`（展示与契约用），`course_id` 是键
  （日志用，不显示给学生）；学科取 `discipline`（加 `discipline_sub`），
  只有 `discipline == ""` 时才回落 Kev 当轮判定。
- 其他状态（`pending` / `declined` / `none`）、数据块缺失或 `schema` 不是 v1：课程 = None，学科走 Kev。
- `workspace_id` 与 `superseded_turn_id` 只读取并记日志；
  `mastery_path_id` 不使用。

学科在每轮 `begin_turn` 里归一一次（`Pipe._split_disc`：小写、`DISC_ALIASES`、
子类须在 `DISC_SUBS` 内）。`other` 原样保留，选科行与契约显示 `other`；但它在默认学科查表
（`frozen_discipline`）与按课程查学科（`discipline_for`，替代 `course_registry.json`）里都按“未确认”处理。

服务模式下课程不再来自 lesson.db（不读教案、不问 JEV 课程问题、
不认 `tm_params.course`）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, ClassVar

log = logging.getLogger("teaching_manifold")


class DeepTutorCourse:
    """一轮请求里 `metadata.deeptutor` 的课程视图（只读，缺字段一律按空串处理）。"""

    SCHEMA: ClassVar[str] = "deeptutor.course.v1"
    BOUND: ClassVar[str] = "bound"
    #: 学科取值里表示“未确认”的值（冻结口径）。
    UNCONFIRMED: ClassVar[str] = "other"

    def __init__(self, *, status: str = "", course_id: str = "", canonical_name: str = "",
                 discipline: str = "", discipline_sub: str = "", workspace_id: str = "",
                 superseded_turn_id: str = "", present: bool = False, schema: str = "",
                 top_course_id: str | None = None, books: tuple[str, ...] = ()) -> None:
        self.status = status
        self.course_id = course_id
        self.canonical_name = canonical_name
        self.discipline = discipline
        self.discipline_sub = discipline_sub
        self.workspace_id = workspace_id
        self.superseded_turn_id = superseded_turn_id
        self.present = present
        self.schema = schema
        self.top_course_id = top_course_id
        #: Document keys of the course's registered books (``books``).
        self.books = tuple(books)

    #: 写入日志 / journal 的自由格式 id 的长度上限。
    MAX_ID_CHARS: ClassVar[int] = 128

    @staticmethod
    def _text(block: Mapping[str, Any], key: str) -> str:
        value = block.get(key)
        return value.strip() if isinstance(value, str) else ""

    @classmethod
    def _id_text(cls, block: Mapping[str, Any], key: str) -> str:
        return cls._text(block, key)[: cls.MAX_ID_CHARS]

    @classmethod
    def from_metadata(cls, metadata: Any) -> DeepTutorCourse:
        deeptutor = metadata.get("deeptutor") if isinstance(metadata, Mapping) else None
        if not isinstance(deeptutor, Mapping):
            return cls()
        block = deeptutor.get("course")
        course = block if isinstance(block, Mapping) else {}
        top = deeptutor.get("course_id")
        return cls(
            status=cls._text(course, "status"),
            course_id=cls._id_text(course, "course_id"),
            canonical_name=cls._text(course, "canonical_name"),
            discipline=cls._text(course, "discipline"),
            discipline_sub=cls._text(course, "discipline_sub"),
            workspace_id=cls._id_text(deeptutor, "workspace_id"),
            superseded_turn_id=cls._id_text(deeptutor, "superseded_turn_id"),
            present=isinstance(block, Mapping),
            schema=cls._text(course, "schema"),
            top_course_id=top.strip()[: cls.MAX_ID_CHARS] if isinstance(top, str) else None,
            books=cls._books(course),
        )

    @classmethod
    def _books(cls, block: Mapping[str, Any]) -> tuple[str, ...]:
        raw = block.get("books")
        if not isinstance(raw, list):
            return ()
        return tuple(dict.fromkeys(b.strip()[:256] for b in raw[:16] if isinstance(b, str) and b.strip()))

    def with_discipline(self, discipline: str, discipline_sub: str) -> DeepTutorCourse:
        """同一视图，学科换成归一后的值。"""
        return DeepTutorCourse(
            status=self.status, course_id=self.course_id, canonical_name=self.canonical_name,
            discipline=discipline, discipline_sub=discipline_sub, workspace_id=self.workspace_id,
            superseded_turn_id=self.superseded_turn_id, present=self.present, schema=self.schema,
            top_course_id=self.top_course_id, books=self.books)

    @property
    def schema_ok(self) -> bool:
        return self.schema == self.SCHEMA

    @property
    def bound(self) -> bool:
        """已绑定：schema 为 v1，且两项身份都在（`course_id` 是键，`canonical_name` 是展示名）。"""
        return (self.schema_ok and self.status == self.BOUND
                and bool(self.course_id) and bool(self.canonical_name))

    @property
    def course(self) -> str | None:
        return self.canonical_name if self.bound else None

    @property
    def course_key(self) -> str:
        """日志的课程键：绑定时为 `course_id`，否则为空串。"""
        return self.course_id if self.bound else ""

    @property
    def confirmed_discipline(self) -> bool:
        """绑定且块内学科非空、也不是 `other`（未确认）。"""
        return self.bound and bool(self.discipline) and self.discipline != self.UNCONFIRMED

    def problems(self) -> list[str]:
        """与冻结接口 v1 不一致之处（只用于告警日志，不改变行为；课程块优先）。"""
        out: list[str] = []
        if self.present and not self.schema_ok:
            out.append("schema_mismatch")
        if self.present and self.status == self.BOUND and not (self.course_id and self.canonical_name):
            out.append("bound_without_identity")
        if self.top_course_id is not None and self.present and self.top_course_id != self.course_id:
            out.append("course_id_mismatch")
        return out

    def log_fields(self) -> dict[str, Any]:
        return {
            "status": self.status or ("missing" if not self.present else ""),
            "course_id": self.course_id,
            "workspace_id": self.workspace_id,
            "superseded_turn_id": self.superseded_turn_id,
        }


class ServiceCourseSource:
    """服务模式下每轮的课程与学科来源（持有人 = `Pipe`）。"""

    #: `/tm-course` 在服务模式下的固定回复（课程归 DeepTutor 管理，TM 不读写 profile.db）。
    MANAGED_REPLY: ClassVar[str] = "课程由 DeepTutor 管理"

    def __init__(self, owner: Any) -> None:
        self._p = owner
        self.current = DeepTutorCourse()

    def begin_turn(self, metadata: Any) -> DeepTutorCourse:
        """每轮开头解析一次课程块并归一学科；记录 workspace_id / superseded_turn_id（只记录）。"""
        raw = DeepTutorCourse.from_metadata(metadata)
        self.current = self._normalised(raw)
        self._report(raw)
        return self.current

    def _normalised(self, course: DeepTutorCourse) -> DeepTutorCourse:
        """学科经 `Pipe._split_disc`；归一失败时保留原值（小写）并告警。"""
        if not course.discipline:
            return course.with_discipline("", "")
        raw = course.discipline + (":" + course.discipline_sub if course.discipline_sub else "")
        split: Callable[[str], tuple[str, str]] | None = getattr(self._p, "_split_disc", None)
        try:
            discipline, sub = (split(raw) if split is not None
                               else (course.discipline.lower(), course.discipline_sub.lower()))
        except Exception as exc:  # noqa: BLE001 - 归一失败不得影响回合
            self._warn("deeptutor_course_discipline_unnormalised", err=type(exc).__name__)
            discipline, sub = course.discipline.lower(), ""
        return course.with_discipline(discipline, sub)

    def _report(self, raw: DeepTutorCourse) -> None:
        """一条 info（身份与留痕字段）+ 每个不一致点一条 warning。日志失败不影响回合。"""
        try:
            fields = self.current.log_fields()
            self._journal("info", "deeptutor_course", **fields)
            log.info("[tm] deeptutor_course status=%s course_id=%s workspace_id=%s superseded_turn_id=%s",
                     fields["status"], fields["course_id"], fields["workspace_id"],
                     fields["superseded_turn_id"])
            for problem in raw.problems():
                self._warn("deeptutor_course_" + problem, schema=raw.schema, status=raw.status,
                           course_id=raw.course_id, top_course_id=raw.top_course_id)
        except Exception as exc:  # noqa: BLE001 - 日志不得影响回合
            log.debug("[tm] deeptutor_course report failed: %s", type(exc).__name__)

    def _warn(self, code: str, **kv: Any) -> None:
        self._journal("warning", code, **kv)
        log.warning("[tm] %s %s", code, kv)

    def _journal(self, level: str, code: str, **kv: Any) -> None:
        try:
            self._p._log(level, code, **kv)
        except Exception as exc:  # noqa: BLE001 - 日志不得影响回合
            log.debug("[tm] %s journal failed: %s", code, type(exc).__name__)

    def course_and_source(self) -> tuple[str | None, str]:
        cur = self.current
        if cur.bound:
            return cur.course, "DeepTutor 课程"
        return None, f"DeepTutor 未绑定（{cur.status or '无课程块'}）"

    def discipline_for(self, course: str | None) -> str | None:
        """服务模式下按课程名查学科（替代 `course_registry.json`）：只认本轮绑定课程的已确认学科。

        未绑定、块内学科为空或为 `other`（未确认）、或查询的不是本轮绑定课程 → None
        （调用方按“未确认学科”回落到 Kev/关键词判定）。
        """
        cur = self.current
        if not (cur.confirmed_discipline and course) or course != cur.canonical_name:
            return None
        return cur.discipline

    @property
    def frozen_discipline(self) -> tuple[str, str]:
        """默认学科查表用的“已确认学科”（冻结口径：`other` = 未确认 → ("", "")）。"""
        cur = self.current
        if not cur.confirmed_discipline:
            return "", ""
        return cur.discipline, cur.discipline_sub

    async def discipline(self, user_text: str) -> tuple[str, str, str]:
        """→ (学科, 来源说明, 子类)。绑定且块内学科非空就用它（归一后；`other` 原样）；否则 Kev 当轮判定。"""
        cur = self.current
        if cur.bound and cur.discipline:
            sub = cur.discipline_sub
            label = cur.canonical_name + (":" + sub if sub else "")
            return cur.discipline, f"DeepTutor 课程学科（{label}）", sub
        discipline, source = await self._p._kev_discipline(user_text)
        return discipline, source, ""


__all__ = ["DeepTutorCourse", "ServiceCourseSource"]
