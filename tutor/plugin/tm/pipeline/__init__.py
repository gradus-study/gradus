"""编排层（起）。

| 对象 | 职责 |
|---|---|
| `TeachingContext` | `Pipe` 的**每轮状态**容器（声明式字段 + 默认值；`Pipe` 侧同名 property 转发） |

约定与 `tm.infra` / `tm.services` 同款：只依赖显式传入的协作者，不依赖宿主全局状态。
`Pipe` 侧的转发 property 区块在 `plugin/teaching_pipe.py`（`__init__` 之后），
字段语义与默认值理由见 `context.py` 的字段注释 —— **默认值必须与各
`getattr(self._p, "_X", <default>)` 调用点逐字一致**（那是既有行为的一部分）。

下一步（独立的一刀）：把 `_flow` 的段落拆成 Stage 序列，Stage 从这里读写状态。
"""

from .context import TeachingContext

__all__ = ["TeachingContext"]
