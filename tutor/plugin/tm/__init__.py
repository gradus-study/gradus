"""教学服务的核心包：`teaching_pipe.py` 的一轮讲解由这里的各层完成。

分层约定：

| 层 | 目录 | 职责 |
|---|---|---|
| domain   | `tm/domain/`   | 纯值对象（无 IO、无副作用） |
| infra    | `tm/infra/`    | 基础设施适配（日志 / 模型注册表 / 传输 / 判分器 / 学习档案 / KB 目录） |
| services | `tm/services/` | 应用服务（检索 / 规划 / 写作 / 学科 / 课程） |
| pipeline | `tm/pipeline/` | 编排（`TeachingContext` + Stage 序列） |

**加载方式**：普通包。`plugin/` 是包根（tm-service 的 `app.py` 与 `tests/conftest.py` 各把它放进
`sys.path` 一次），`import tm` 只有这一条路径，包内同名类只有一份（`BridgeError` 等按类型匹配）。

⚠ 本包是**必需依赖**：加载失败时 `Pipe.__init__` 会大声报错并把原因挂进 `_boot_issues`，
不静默降级。
"""

from .infra.journal import Journal
from .infra.judge import JevClient
from .infra.model_gateway import ModelGateway
from .infra.registry import ModelRegistry

# 每轮状态容器（`Pipe` 侧同名 property 转发；见 `tm/pipeline/context.py`）。
from .pipeline.context import TeachingContext
from .services.contract import ContractBuilder
from .services.discipline import DisciplineResolver
from .services.practice import MasterySnapshotView, PracticeCardPlanner
from .services.required_prompts import RequiredPrompts, RequiredPromptsMissing

VERSION = "1.13.0"

__all__ = ["Journal", "JevClient", "ModelRegistry", "ModelGateway",
           "DisciplineResolver",
           "ContractBuilder",
           "MasterySnapshotView", "PracticeCardPlanner",
 "TeachingContext",
           "RequiredPrompts", "RequiredPromptsMissing", "VERSION"]
