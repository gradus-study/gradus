"""每轮状态容器 `TeachingContext`（起，收编 `Pipe` 上散落的实例属性）。

**为什么需要它**：`Pipe` 一直用**实例属性当隐式全局状态**（`_bundle_meta` / `_tier_override` …），写入点散在 facade（`self._X = …`）与各 service
（`self._p._X = …`）里，读取点多数写成 `getattr(self._p, "_X", <default>)` ——
**那个 default 就是这些状态的语义**（缺省 = “本轮还没走到那一步”）。
本对象把这些名字变成一个**声明式字段表**：字段默认值 = 各 `getattr` 调用点的 default
（逐字一致，见每个字段的注释），`Pipe` 侧只保留**同名 property 转发**（get + set）。
因此所有既有赋值/读取点**零改动**，测试从外部整包替换实例属性
（`p._bundle_meta = {...}`、`p._tier_override = {}`）也照旧可用 —— 但**必须**走 property 的 setter。

**不在这里的东西**（有意留在 `Pipe` 上）：
- 注入的服务/依赖句柄（`_disc` `_cb` `_judge`
  `_llm` `_journal` `_reg_obj` `_registry` `_tm`）；
- 启动期诊断 `_boot_issues`（启动期，不随轮次复位）。

Stage 化（`_flow` 拆 Stage 序列）是后续独立的一刀，本文件只负责**状态收口**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass
class TeachingContext:
    """`Pipe` 的**每轮状态**（一个 `Pipe` 实例 = 一轮对话，每轮新建实例）。"""

    # ── 行为路由 / 会话侧参数（在 `Pipe.pipe()` 首段按轮解析出来后落盘）────────────
    tier_override: Dict[str, str] = field(default_factory=dict)
    """档位覆盖：`{"writer": …, "planner": …}`，来自会话侧 `[TM]{...}` 的 `writer_tier`/`planner_tier`。

    写：`Pipe.pipe()`（`self._tier_override = {...}`）。读：`_writer_id` / `_planner_id`
    （`getattr(self, "_tier_override", {})`）。
    默认值 = 那些 getattr 的 default `{}`（缺键 = 走注册表 default 链路）。
    """

    disc_frozen: Tuple[str, str] = ("", "")
    """课程**冻结的学科分类** `(学科, 子类)`（建教案时人工确认；空串 = 没冻结）。

    写：`Pipe.pipe()`（`self._disc_frozen = …` 取自课程块）。
    读：`ContractBuilder`（`getattr(self._p, "_disc_frozen", ("", ""))`）。
    默认值 = 该 getattr 的 default `("", "")`。
    """

    # ── 检索/写作的每轮状态 ─────────────────────────────────────────────────────
    bundle_meta: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    """SOURCE_BUNDLE 编号 → 来源元数据 `{i: {"src": …}}`（渲染 `[c:N]` → 文末来源列表用）。

    写：`citation_sources.number_bundle`（`{}` → 逐条填）、`Pipe.__init__`（`{}`）。
    读：`citation_sources`。默认值 = `{}`。
    """
