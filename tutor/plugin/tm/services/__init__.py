"""应用服务层（起，从 `teaching_pipe.Pipe` 逐步抽出）。

| 类 | 收编的方法（Pipe 侧保留同名转发桩） |
|---|---|
| `DisciplineResolver` | 学科判定与解析（`_select_discipline` / `_kev_discipline` / `_course_discipline` / `_split_disc`） |
| `ContractBuilder` | 契约构建（`_build_contract`） |
| `ServiceCourseSource` / `DeepTutorCourse` | 服务模式课程身份：课程与学科来自 `metadata.deeptutor.course`，不读 lesson.db |
| `PracticeCardPlanner` | 服务模式题卡练习请求+ `MasterySnapshotView`（DeepTutor 掌握度只读快照） |

约定（与 `tm.infra` 同款）：方法名去掉前导下划线；构造签名 `__init__(self, owner)`，
`self._p` = 构造传入的 facade（`Pipe`）。**类内互调一律走 `self._p.<原名>`** ——
18 套回归大量**直接替换 Pipe 实例属性**打桩（如
`p._select_discipline = ...`），实例属性会遮蔽桩，抓成局部变量就拿不到补丁。
"""

from . import (
    citation_sources,
    dialogue_attachments,
    dialogue_turn,
    moves,
    presentation,
    turn_outcome,
    turn_points,
)
from .bridge import (
    BridgeOutcome,
    BridgeRetrievalFlow,
    BridgeSource,
    BridgeSourceFormatter,
    TopKPolicy,
)
from .contract import ContractBuilder
from .course_source import DeepTutorCourse, ServiceCourseSource
from .discipline import DisciplineResolver, DisciplineVerdict
from .learning_moves import LearningMoveEmitter
from .notation import (
    NotationConvention,
    NotationEntry,
    NotationSelector,
    NotationTable,
    NotationVariant,
)
from .practice import MasterySnapshotView, PracticeCardPlanner
from .required_prompts import RequiredPrompts, RequiredPromptsMissing
from .retrieval_types import IntentSpec
from .turn_focus import TurnFocus

__all__ = ["DisciplineResolver", "DisciplineVerdict",
           "ContractBuilder",
           "BridgeOutcome", "BridgeRetrievalFlow", "BridgeSource",
           "BridgeSourceFormatter", "TopKPolicy", "IntentSpec",
           "MasterySnapshotView", "PracticeCardPlanner",

           "DeepTutorCourse", "ServiceCourseSource",
           "NotationConvention", "NotationEntry", "NotationSelector", "NotationTable", "NotationVariant",
           "RequiredPrompts", "RequiredPromptsMissing",
           "citation_sources", "dialogue_turn", "moves", "LearningMoveEmitter",
           "turn_outcome",
           "TurnFocus"]
