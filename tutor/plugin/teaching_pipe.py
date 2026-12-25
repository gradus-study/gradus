"""
title: Teaching Manifold — 理论教学主管道
author: Gradus
version: 1.0.0
license: MIT
description: >
  一轮讲解的管线，由 tm-service 加载并逐轮驱动（`Pipe`）。

  链路（每阶段 emit status）：
    课程与学科 → 本轮契约（课程、「关于我」、符号快照）
    → 对话式讲解 `tm.services.dialogue_turn`：规划器（自己发起检索）→ 写作器
    → 规划器把这一轮交给学务时不写作，只发 `handoff` 事件
    → 流式发出 → `sources`、`turn_focus` 事件 → 写 evidence_digest(1 行)
  失败时只给一句固定提示，请学生重试，没有第二条链。

  讲义链的写作器与验收已删除。
  模型/端点集中在 model_registry.json + Valves。

"""

import os
import re
import json
import time
import contextvars
import asyncio
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple, AsyncGenerator

from pydantic import BaseModel, Field
from tm.services.discipline import retrieval_scope


log = logging.getLogger("teaching_manifold")
# `tm` 是普通包：`plugin/` 在 sys.path 上（service 的 app.py 与测试的 conftest 各加一次），
#   只有这一条 import 路径，包内同名类只有一份（`BridgeError` 等可直接按类型匹配）。
import tm  # noqa: E402

from tm.host.ports import BridgeFatalError  # noqa: E402
from tm.infra.prompt_registry import PromptRegistry  # noqa: E402

# 透传用户邮箱给上游网关（按用户统计 token 用量）。
# 用 ContextVar 而非实例属性：`pipe`/`_flow` 在请求 Task 里执行，`asyncio.to_thread`
# 会复制上下文传给工作线程 → 生成类调用（writer/planner/检索出词）都能读到，
# 且并发请求互不串扰。
_USER_EMAIL: "contextvars.ContextVar[str]" = contextvars.ContextVar("tm_user_email", default="")

# ===========================================================================
# 文件工具（带 mtime 缓存）
# ===========================================================================
_FCACHE: Dict[str, Tuple[float, str]] = {}


def _read_text(path: str, default: str = "", makedirs: bool = False) -> str:
    try:
        if makedirs:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        mt = os.path.getmtime(path)
    except OSError:
        return default
    hit = _FCACHE.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        with open(path, "r", encoding="utf-8") as f:
            txt = f.read()
    except OSError:
        return default
    _FCACHE[path] = (mt, txt)
    return txt


_HOST_CONTEXT: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "tm_host_ports", default=None
)


def _host_ports(host=None):
    """Return the injected host (explicit argument, else the one bound to this context).

    `Pipe` binds an injected host into a context variable so module-level helpers
    resolve the same host without relying on constructor mutation or a
    process-global adapter.
    """
    if host is not None:
        return host
    contextual = _HOST_CONTEXT.get()
    if contextual is not None:
        return contextual
    raise RuntimeError("no host ports injected (Pipe needs an explicit host)")


class _CtxFallback:
    """`tm` 包缺失（`tm is None`）时的**属性袋**兜底，只为让 `Pipe` 的属性转发不炸在构造期。

    这不是“静默回落”：`Pipe.__init__` 在 `tm is None` 时已经 `log.error` 并把
    `tm_package` 记进 `_boot_issues`（教学链路整体不可用），且该分支后面几行
    （`tm.ModelRegistry(...)`）本来就会先炸。本类也**不复制** `TeachingContext`
    的字段默认值 —— 那种状态下 `pipe()` 根本走不到读状态那几步。
    """


class Pipe:
    class Valves(BaseModel):
        # ── 端点与密钥（换供应商只改这里 + model_registry.json）────────────
        gomodel_api_key: str = Field(os.environ.get("GOMODEL_API_KEY", ""), description="gomodel 统一路由平台 key。留空读环境变量 GOMODEL_API_KEY，再退注册表 api_key_fallback。")
        openrouter_api_key: str = Field(os.environ.get("OPENROUTER_API_KEY", ""), description="OpenRouter key（Jev 判分器用）。留空读环境变量。")

        # ── 判分器（SystemOne 家族）─────────────────────────────────────────
        # 判分用 Jev：概率更决断（内部分辨率更高），没有 Kev 那种
        #   "confidence 常年偏低、阈值要反复调"的中间变量问题。
        # provider 表在
        #   registry 的 `systemone` 块里（`default_provider: jev`），下面这些 valves 只用于
        #   排障时的**显式覆盖**（正常无需设置）。
        #   `enable_kev_discipline` 阀门名字里的 "kev" 只是旧称 —— 判定器是
        #   Jev（改名收益不抵破坏存量 valves 的风险，故只在此说明）。
        systemone_provider: str = Field("", description="判分器 provider 显式覆盖。留空取 registry `systemone.default_provider`（当前只有 jev 一个 provider，故正常无需设置）。")
        systemone_endpoint: str = Field("", description="判分器端点显式覆盖。留空取 registry `systemone.providers[<provider>].endpoint`（jev→JEV 判分端点）。")
        systemone_api_key: str = Field("", description="判分器 key 显式覆盖。留空按 provider 回落 key_valve（openrouter_api_key）→ 环境变量 OPENROUTER_API_KEY。")
        systemone_model: str = Field("", description="判分器模型显式覆盖。留空取 registry `systemone.providers[<provider>].model`（jev→typesafe/jev-1.16）。")
        systemone_timeout: float = Field(45.0, description="判分器单次超时（秒）。Jev 走公网，从 20 提到 45。")

        # ── 模型注册表 ────────────────────────────────────────────────
        registry_json: str = Field("", description="注册表 JSON 全文（优先级最高，热改免同步容器文件）。留空则读 model_registry_path 文件。")
        model_registry_path: str = Field(os.path.join(PromptRegistry.DEFAULT_RUNTIME_DIR, "model_registry.json"), description="模型/端点注册表文件（registry_json 留空时的回退源）。")
        model_capabilities_path: str = Field(os.path.join(PromptRegistry.DEFAULT_RUNTIME_DIR, "model_capabilities.json"), description="哪些模型能看图；键是注册表里的 `model`，没列出的按不能处理。")
        runtime_dir: str = Field(PromptRegistry.DEFAULT_RUNTIME_DIR, description="运行期提示词目录（planner/writer/jev 判据）。")

        # ── 规划器 / 写作器（留空则取注册表默认）────────────────────────
        planner_model: str = Field("", description="规划器模型 id（注册表 id）。留空取注册表 default_planner。")
        planner_second_model: str = Field("", description="规划器久无输出时，再发的那一份请求用的模型 id（注册表 id，可以指向另一家供应商）。留空、或不能用 Responses 协议流式调用工具的，用规划器自己的模型。")
        writer_model: str = Field("", description="写作器模型 id（注册表 id）。留空取注册表 default_writer。")
        planner_calculation_check: bool = Field(True, description="启用对话规划器的计算验算工具，每轮最多三次。")
        writer_first_token_timeout_seconds: float = Field(30.0, description="写作器流式调用在出现首个非空正文 delta 之前允许的最长无推理间隔，秒：从请求发出起算，每收到一个非空 reasoning delta 重新计时；keepalive 等其他事件不算。停滞上限与单次调用总时限不受影响。超时取消，至多重试一次。0 或负数关闭。")
        writer_stall_timeout_seconds: float = Field(45.0, description="写作器收到正文后，等待下一个上游进展事件的秒数；部分渠道在最后一段正文与完成事件之间会静默约 20 秒。超时取消，至多重试一次。0 或负数关闭。")
        writer_call_timeout_seconds: float = Field(240.0, description="写作器单次流式调用总时限（含建立连接），秒。超时取消，至多重试一次。0 或负数关闭。")
        # Dialogue tutoring; tm.services.dialogue_arms resolves the effective setup per account.
        dialogue_experiment: Any = Field(default_factory=dict, description="规划器、写作模型与材料来源的实验分组，空 = 关闭：{salt, accounts: [user id], arms: {名称: {planner_model, jev, writer_model, retrieval: normal|off|unrelated|fixture（默认 normal；off = 对话轮不检索、写作器无来源；unrelated = 用 unrelated_query 代替检索内容，标准与过滤不变；fixture = 从 TM_DIALOGUE_FIXTURE_DIR/<fixture_set>.json 载入控制材料，不调用 bridge）, unrelated_query（retrieval=unrelated 时必填）, fixture_set（retrieval=fixture 时必填，匹配 [a-z0-9_-]{1,40}）}}}。旧配置里的 claim_check、mode 键忽略并记日志。名单内账号按 sha256(salt+user_id) 排序后轮流分到各组（组名按字母序）；配置无效时记日志并视为关闭。")
        writer_evidence_max_tokens: int = Field(12000, ge=256, description="写作器证据总预算（估算 token）：来源 XML 合计；按检索排名保留，超额截断。")

        # ── 思考/effort 显式契约（不走模型默认；每个阶段从注册表 generation 取）──
        force_explicit_generation: bool = Field(True, description="强制每阶段用注册表 generation 显式指定思考/effort，不走网关默认。")
        inject_global_notation: bool = Field(True, description="写作器注入「本课程符号约定」全局符号表（按学科选取）；关闭后写作器提示词与旧版逐字一致。")
        notation_first_use: bool = Field(True, description="符号与术语首次使用：规划器列出 new_notation、写作器首次出现处定义/一句回顾、发出 notation_introduced；关闭后提示词与旧版逐字一致且不发事件。")
        enable_kev_discipline: bool = Field(True, description="学科分类接 Kev choice（关键词回落兜底）。")
        enable_practice_cards: bool = Field(True, description="题卡载荷构造开关；主管线不在讲解轮次选题。")

        # ── 检索（可插拔；v1 默认关，接上后端再开）──────────────────────
        enable_retrieval: bool = Field(True, description="是否启用知识库检索阶段（默认开；三段来源纪律依赖它）。")
        retrieval_keep_k: int = Field(4, description="source_bundle 保留段数（写作器上下文预算不变，召回广但只保留高分段）。")


        persona_margin: float = Field(0.05, description="Kev/意图 choice 优势门控：top1 概率须超出次名至少该值才采信（历史字段名保留）。")
        # ── 审计（可选派发；读摘要）──────────────────────────────────

        # ── 生成参数 ────────────────────────────────────────────────
        request_timeout: float = Field(240.0, description="单次模型调用超时（秒）。流式下为单次读取超时。")

        # ── manifold 行为 ───────────────────────────────────────────
        debug: bool = Field(True, description="通过 status 事件回报每阶段（排错视角）。")
        emit_learning_events: bool = Field(True, description="每个正常完成的教学轮次发一条结构化 learning_event（move_executed，教学动作词表）；仅服务模式且请求声明接收时才会到达 DeepTutor。")
        status_feedback: bool = Field(True, description="面向学生的进度反馈（消息上方动态提示），与 debug 排错通道独立。")

    class UserValves(BaseModel):
        # 档位由会话侧 `[TM]{...}` 的结构化键承载，缺键 = 走 default 链路；这两个字段只为旧配置兼容读取
        #   （见 _writer_id/_planner_id）。
        writer_tier: str = Field("", description="[已降级为兼容项] 写作器档位改由会话侧 [TM]{...} 的 writer_tier 键承载（缺键=default）。")
        planner_tier: str = Field("", description="[已降级为兼容项] 规划器档位改由会话侧 [TM]{...} 的 planner_tier 键承载（缺键=default）。")

    def _prompt_registry(self) -> PromptRegistry:
        """Prompt reader for this turn: ``valves.runtime_dir`` is authoritative."""
        return PromptRegistry(getattr(self.valves, "runtime_dir", "") or None)

    def __init__(
        self,
        host: Any = None,
        valves: Optional[Mapping[str, Any]] = None,
        cancel_event: Any = None,
    ):
        """Build one turn.

        `host` and `valves` are the standalone-service injection points.
        """
        self.valves = self.Valves(**dict(valves or {}))
        self._cancel_event = cancel_event

        # 启动期降级要**看得见**：这几个 try 不能写成“内层 log 又被 except: pass 包住”，
        #   出事只在 docker 日志里一闪（tm.log 甚至还没建）。这里逐个记 + 汇总进 `_boot_issues`。
        self._boot_issues: List[str] = []
        # ── OO 核心包 `tm` + Journal（必需依赖；失败**大声**报错，无静默回落）──
        #   Journal 在 makedirs/哨兵之前构造，好让启动哨兵本身也走它。
        self._journal = None
        self._tm = tm
        log.info("tm 包已加载（v%s）", getattr(tm, "VERSION", "?"))
        try:
            self._journal = tm.Journal(lambda: self.valves.runtime_dir)
        except Exception as _e:
            self._boot_issues.append("journal")
            log.error("Journal 构造失败（日志将只进进程日志）：%s", _e)

        if host is not None:
            self._host = host
        else:
            try:
                self._host = _host_ports()
            except Exception as _e:
                self._host = None
                self._boot_issues.append("host_ports")
                log.error("[HOST] 宿主端口解析失败（教学链路依赖宿主的调用不可用）：%s", _e)
        _HOST_CONTEXT.set(self._host)

        # ── 每轮状态容器（声明式）：散落在 `Pipe` 与各 service 上的
        #   `self._X = …` / `self._p._X = …` 全部收进 `tm.pipeline.TeachingContext`。
        #   属性转发（get + set）见下面 `__init__` 之后的 property 区块；字段语义与
        #   默认值（= 各 `getattr(..., "_X", <default>)` 的 default）见
        #   `plugin/tm/pipeline/context.py`。`tm` 缺失时用属性袋兜底 —— 那种状态下
        #   `tm_package` 已在上面 `log.error` + 记进 `_boot_issues`，不是静默回落。
        try:
            self._ctx = tm.TeachingContext()
        except Exception as _e:
            self._boot_issues.append("teaching_context")
            log.error("TeachingContext 构造失败（每轮状态转发不可用）：%s", _e)
            self._ctx = _CtxFallback()
        try:  # 运行期产物目录不随部署包分发，装载时按需创建
            os.makedirs(os.path.join(self.valves.runtime_dir, "logs"), exist_ok=True)
        except Exception as _e:
            self._boot_issues.append("logs_dir")
            log.error("运行期 logs 目录创建失败 → tm.log 不可写（将回落进程日志）：%s", _e)
        try:
            self._append_rot("tm_debug.log",
                             "[init] v2.5 sentinel pid=%s t=%s" % (os.getpid(), time.strftime("%H:%M:%S")))
        except Exception as _e:
            self._boot_issues.append("sentinel")
            log.warning("启动哨兵写入失败（tm_debug.log）：%s", _e)
        self._registry = self._load_registry()
        # 注册表解析服务（模型/端点/protocol/generation/tiers 的唯一入口）。
        #   `self._registry` 仍是**同一个 raw dict**（诊断日志与测试夹具依赖它的形状）。
        try:
            self._reg_obj = tm.ModelRegistry(self._registry, self.valves)
        except Exception as _e:
            self._boot_issues.append("model_registry")
            log.error("ModelRegistry 构造失败：%s", _e)
            self._reg_obj = tm.ModelRegistry({}, self.valves)
        # 唯一模型出口（Responses / Chat Completions × 流式/非流式）。
        #   邮箱 getter 传进来，避免出口层依赖教学管道的模块级 ContextVar。
        try:
            self._llm = tm.ModelGateway(self._reg, lambda: _USER_EMAIL.get(""))
        except Exception as _e:
            self._boot_issues.append("model_gateway")
            log.error("ModelGateway 构造失败：%s", _e)
            self._llm = tm.ModelGateway(self._reg)
        # 章节检索器服务（catalog 两阶段定位 + 直读切章）。
        try:
            self._disc = tm.DisciplineResolver(self)
        except Exception as _e:
            self._boot_issues.append("discipline_resolver")
            log.error("DisciplineResolver 构造失败：%s", _e)
            self._disc = None
        # Internal contract assembly.
        try:
            self._cb = tm.ContractBuilder(self)
        except Exception as _e:
            self._boot_issues.append("contract_builder")
            log.error("ContractBuilder 构造失败：%s", _e)
            self._cb = None
        # 题卡练习请求 + DeepTutor 掌握度快照。
        try:
            self._practice = tm.PracticeCardPlanner(self)
        except Exception as _e:  # noqa: BLE001 - same boot pattern as the other services
            self._boot_issues.append("practice_planner")
            log.error("PracticeCardPlanner 构造失败（本轮不发题卡）：%s", _e)
            self._practice = None
        # This turn's knowledge points and turn_focus event; _flow creates it.
        self._turn_focus = None
        # 课程身份（`metadata.deeptutor.course`）。
        #   缺这两件（构造失败）一律**失败关闭**：不许退回 lesson.db 路径或空课程。
        self._course_src = None
        try:
            self._course_src = tm.services.ServiceCourseSource(self)
        except Exception as _e:  # noqa: BLE001 - same boot pattern as the other services
            self._boot_issues.append("service_course_source")
            log.error("ServiceCourseSource 构造失败：%s", _e)
        self._require_service_components()
        # 「刚讲过」进程内状态（不落盘）。
        # JEV 客户端：provider 表来自 registry 的 `systemone` 块（默认 jev）。
        #   registry 缺失时 JevClient 用内置默认（同样只有 jev）。
        try:
            self._judge = tm.JevClient((self._registry or {}).get("systemone"), self.valves)
        except Exception as _e:
            self._boot_issues.append("judge")
            log.error("JevClient 构造失败（判分链路整体不可用）：%s", _e)
            self._judge = None
        self._bundle_meta = {}

    # ============================================================== 每轮状态转发（get + set）
    # 这些名字原本就是 `Pipe` 的实例属性（facade 的 `self._X = …` 与各 service 的
    # `self._p._X = …` 直接写在实例 `__dict__` 上）。现在统一落到声明式的 `self._ctx`
    # （`tm.pipeline.TeachingContext`），下面只做**同名转发**：
    #   · 全部既有赋值/读取点**零改动** —— 包括 `getattr(self._p, "_X", <default>)` 的默认值
    #     语义：字段默认值逐字等于那些 default（见 `tm/pipeline/context.py` 的字段注释）；
    #   · **必须有 setter**：测试会从外部整包替换实例属性（`p._bundle_meta = {...}`、
    #     `p._tier_override = {}`、`p._disc_frozen = (...)`），只读 property 会让这些赋值报错。

    @property
    def _tier_override(self):
        """→ `TeachingContext.tier_override`（每轮状态统一收口）。"""
        return self._ctx.tier_override

    @_tier_override.setter
    def _tier_override(self, v):
        self._ctx.tier_override = v

    @property
    def _disc_frozen(self):
        """→ `TeachingContext.disc_frozen`（每轮状态统一收口）。"""
        return self._ctx.disc_frozen

    @_disc_frozen.setter
    def _disc_frozen(self, v):
        self._ctx.disc_frozen = v

    @property
    def _bundle_meta(self):
        """→ `TeachingContext.bundle_meta`（每轮状态统一收口）。"""
        return self._ctx.bundle_meta

    @_bundle_meta.setter
    def _bundle_meta(self, v):
        self._ctx.bundle_meta = v

    # ------------------------------------------------------------------ 基础
    # ── 注册表解析在 `tm.infra.registry.ModelRegistry` ─────────
    @property
    def _reg(self):
        """注册表解析服务（模型/端点/protocol/generation/tiers 的唯一入口）。

        **每次访问都把 `raw` 同步到 `self._registry`** —— 旧行为允许外部直接替换
        `p._registry = <dict>`（测试夹具与排障就这么干），缓存对象若不跟着变，
        就会读到过期的 tiers/models。
        """
        _r = getattr(self, "_reg_obj", None)
        if _r is None:
            _r = self._reg_obj = tm.ModelRegistry(self._registry, self.valves)
        else:
            _r.raw = self._registry
        return _r

    def _load_registry(self) -> Dict[str, Any]:
        """返回**解析后的 raw dict**。实现见 `tm.ModelRegistry.load`（含“valves 坏 JSON
        绝不静默回落文件”契约）。`self._registry` 的 dict 形状被多处依赖（诊断日志、测试夹具），
        故保持不变；解析服务另由 `self._reg` 承担。"""
        return tm.ModelRegistry.load(self.valves, _read_text).raw

    def _key_for(self, provider: str) -> str:
        """判分器之外的模型调用 key（gomodel 走 valve → env → registry fallback）。"""
        return self._reg.key_for(provider)

    def _resolve_model(self, mid: str) -> Optional[Dict[str, Any]]:
        """按注册表 id 或底层 model 名匹配。"""
        return self._reg.resolve_model(mid)

    def _provider_of(self, mid: str) -> Tuple[str, str, str, str]:
        """→ (base_url, api_key, model_name, protocol)。未注册不静默回退，直接返回空 → 上层报错。"""
        return self._reg.provider_of(mid)

    def _course_discipline(self, course: Optional[str]) -> Optional[str]:
        """→ tm.services.DisciplineResolver。"""
        return self._disc.course_discipline(course)

    # ══════════════════════════════════════════════════════════════════════════
    # 课程**学科分类**（人工确认、建教案时冻结）
    #   图论题“数学的图论 vs CS 的图论”两者都讲得通，但**学科规范与约束不同**，
    #   所以不能每轮让 AI 打标 —— 学科分类应在**创建教案时由人确认**，之后**管线只读不写**。
    #   读优先级：profile.db:courses.discipline_type（冻结值，支持 `medical:clinical` 子类）
    #             → course_registry.json 的 discipline（全局默认）→ JEV/Kev 当轮判定 → neutral
    # ══════════════════════════════════════════════════════════════════════════
    DISC_ALIASES = {"medicine": "medical", "med": "medical", "医": "medical", "医学": "medical"}
    DISC_SUBS = ("physiology", "molecular", "clinical", "anatomy", "evidence")

    @classmethod
    def _split_disc(cls, raw: str) -> Tuple[str, str]:
        """`medical:clinical` → ("medical","clinical")；别名归一、小写。"""
        return tm.services.DisciplineResolver.split_disc(raw)

    # ── 注册表解析在 `tm.infra.registry.ModelRegistry` ──────────
    #   下面这些方法退化为**转发**（调用点与签名不变）；实现只有一份，
    #   且 `ModelRegistry.load()` 的“valves 坏 JSON 绝不静默回落文件”契约集中在类里。
    def _pick_by_tier(self, role: str, tier: str, discipline: str = "") -> str:
        return self._reg.pick_by_tier(role, tier, discipline)

    def _gen(self, ref) -> Dict[str, Any]:
        return self._reg.gen(ref)

    def _gen_for_model(self, mid: str) -> Dict[str, Any]:
        return self._reg.gen_for_model(mid)

    @staticmethod
    def _apply_gen_responses(body: Dict[str, Any], gen: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return tm.ModelRegistry.apply_gen_responses(body, gen)

    @staticmethod
    def _apply_gen_chatc(body: Dict[str, Any], gen: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return tm.ModelRegistry.apply_gen_chatc(body, gen)

    @staticmethod
    def _uid_of(user) -> str:
        """__user__ → uid（取不到给空串）。"""
        try:
            return str((user or {}).get("id") or "")
        except Exception:
            return ""

    @staticmethod
    def _course_from_label(label: str) -> str:
        """从回显的视野标签里取出纯课程名（“大学物理（physics，已学 1 节）”→“大学物理”）。

        出词模型会把提示词里给的整行照抄回来（含学科/已学节数），直接拿去查注册表会 miss，
        于是学科判不出、KB 限域静默回落到全库——这里统一剥掉括号补充说明。
        """
        s = (label or "").strip()
        for sep in ("（", "("):
            if sep in s:
                s = s.split(sep)[0]
        return s.strip()

    def _writer_id(self, user_valves, hint_model: str, discipline: str = "") -> str:
        # 请求里显式指定的模型优先（若已注册）
        hint = hint_model or ""
        if hint and hint not in ("auto", "") and self._resolve_model(hint):
            return hint
        if self.valves.writer_model:
            return self.valves.writer_model
        # 档位三源优先级：会话侧 [TM]{...} 的 writer_tier（self._tier_override）
        #   → UserValves.writer_tier（兼容旧配置）→ ""（= 注册表 default 链路）。
        tier = (getattr(self, "_tier_override", {}) or {}).get("writer", "") \
            or (getattr(user_valves, "writer_tier", "") if user_valves else "")
        pick = self._pick_by_tier("writer", tier or "standard", discipline)
        return pick or self._registry.get("default_writer", "")

    def _writer_gen(self, discipline: str = "") -> str:
        """写作档（generation 名）：**按学科取写作管道，绝不用模型自带 generation**。

        同一个模型可能同时当规划器，自带档位是规划档（effort=high）；写作器照抄它
        会慢到数分钟。档位取自注册表 `pipelines`（学科→{model_id, generation}）。取不到 → `gen_reason`（中性写作档，effort=low）。
        """
        d = (discipline or "").strip().lower()
        key = {"math": "pipe_math", "medicine": "pipe_medicine", "medical": "pipe_medicine",
               "chemistry": "pipe_medicine", "cs": "pipe_cs",
               "engineering": "pipe_cs"}.get(d, "pipe_neutral")
        p = (self._registry.get("pipelines") or {}).get(key) or {}
        return str(p.get("generation") or "gen_reason")
    def _planner_id(self, user_valves, complexity: str = "simple") -> str:
        if self.valves.planner_model:
            return self.valves.planner_model
        # 同 _writer_id：会话侧 [TM] 键 → 旧 UserValves → ""（= default）
        tier = (getattr(self, "_tier_override", {}) or {}).get("planner", "") \
            or (getattr(user_valves, "planner_tier", "") if user_valves else "")
        pick = self._pick_by_tier("planner", tier if tier in ("simple", "complex") else complexity)
        return pick or self._registry.get("default_planner", "")

    # ------------------------------------------------------------------ 台账
    def _require_service_components(self) -> None:
        """必需件：`ServiceCourseSource`。缺失 → 抛错（不静默降级）。"""
        missing = []
        if getattr(self, "_course_src", None) is None:
            missing.append("ServiceCourseSource")
        if missing:
            # 路径只进日志；异常消息（会进 pipeline_error）保持通用，不含文件系统路径。
            log.error("service mode requires %s, but the tm package does not provide it",
                      " + ".join(missing))
            raise RuntimeError(
                "service mode requires %s, but the tm package does not provide it"
                % (" + ".join(missing)))

    # ------------------------------------------------------------------ 教案状态机（v2）
    # ------------------------------------------------------------------ 内联审计（甲）
    # ------------------------------------------------------------------ 乙（深审）派发
    # ------------------------------------------------------------------ 模型调用
    # ------------------------------------------------------------------ 判分器
    # 判分器实现收拢在 `tm.infra.judge.JevClient`：provider 表来自 registry
    #   的 `systemone` 块（默认 jev）。下面两个方法退化为
    #   **兼容转发**（19 个调用点与签名不变；可增量迁到 `self._judge.score(...)`）。
    #   换判定底座= 改 registry 的 `default_provider`，不改代码。
    def _sysone_cfg(self) -> Tuple[str, str, str]:
        """判分器 `(endpoint, key, model)`（兼容接口；实现见 JevClient.cfg）。"""
        if self._judge is None:
            return "", "", ""
        _prov, ep, key, model = self._judge.cfg()
        return ep, key, model

    def _sysone(self, state: str, questions: Dict[str, Any],
                timeout: float = 0.0, *, max_state: Optional[int] = None,
                deadline: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """判分器调用（默认 Jev；SystemOne 家族，非 chat）。失败降级不阻塞教学链路。
        `max_state`（可选）：正文截断上限；缺省走 JevClient 默认 4000。"""
        if self._judge is None:
            log.warning("判分器不可用（JevClient 未构造）→ 跳过")
            return None
        _kw = {} if max_state is None else {"max_state": max_state}
        if deadline is not None:
            _kw["deadline"] = deadline   # 跨重试的总截止时刻（time.monotonic()）
        return self._judge.score(
            state,
            questions,
            timeout,
            cancel_event=getattr(self, "_cancel_event", None),
            **_kw,
        )

    def _call_sysone(self, state: str, questions: Dict[str, Any], timeout: float = 0.0, *,
                     deadline: Optional[float] = None, max_state: Optional[int] = None,
                     attempt_timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """带总截止时刻（与可选的每次尝试超时）调用判分器。

        实例上被测试替身替换过的 `_sysone`（常见三参 lambda）按原调用形状调用：不传 `deadline`，
        `timeout` 用调用点原值（必说覆盖调用传 timeout=0.0）；`max_state` 照旧传。
        真判分器路径用 `attempt_timeout`（给出时）作为每次尝试的超时。"""
        _kw = {} if max_state is None else {"max_state": max_state}
        if "_sysone" in self.__dict__:
            return self._sysone(state, questions, timeout, **_kw)
        to = attempt_timeout if attempt_timeout is not None else timeout
        return self._sysone(state, questions, to, deadline=deadline, **_kw)

    # ------------------------------------------------------------------ 传输层
    # 主协议 = OpenAI Responses API（SSE 流式）。
    #     第二协议 = Chat Completions，模型级 protocol:"chat" 时才走。
    # 两条通道都收进 `tm.infra.model_gateway.ModelGateway`；本层只做协议分派。

    def _check_cancelled(self) -> None:
        """Stop before the next model call once the owning HTTP turn is aborted."""
        marker = getattr(self, "_cancel_event", None)
        if marker is None:
            return
        cancelled = marker() if callable(marker) else getattr(marker, "is_set", lambda: False)()
        if cancelled:
            raise asyncio.CancelledError()

    # ------------------------------------------------------------------ 事件
    async def _emit(self, emitter, desc: str, done: bool = False, *, stage: str):
        if not (self.valves.debug and emitter):
            return
        try:
            await emitter({"type": "status", "data": {"description": desc, "stage": stage, "done": done}})
        # emitter 抛异常**不能无声**（`debug=False` 是显式选择，仍沉默）。
        except Exception as e:
            log.warning("_emit 失败（status 事件发不出去）：%s", e)

    def _bridge_port(self):
        host = getattr(self, "_host", None)
        retrieval = getattr(host, "retrieval", None)
        return getattr(retrieval, "bridge", None)

    def _bridge_flow(self, emitter):
        port = self._bridge_port()
        if port is None:
            return None
        cached = getattr(self, "_bridge_flow_obj", None)
        if (
            cached is not None
            and getattr(self, "_bridge_flow_emitter", None) is emitter
        ):
            return cached

        async def _emit_bridge(text):
            await self._emit(emitter, text, stage="retrieval")

        cached = self._tm.services.BridgeRetrievalFlow(
            port,
            self._tm.services.TopKPolicy,
            _emit_bridge,
            self._log,
        )
        cached.discipline_scope, cached.discipline_scope_reason = retrieval_scope(self)
        cached.default_discipline = getattr(self, "_discipline_verdict", None)
        self._bridge_flow_obj = cached
        self._bridge_flow_emitter = emitter
        return cached

    async def _bridge_retrieve(self, user_text, emitter, contract=None, requests=None, given_ids=(),
                               given_assets=()):
        """Retrieve each formed request; without ``requests`` the question itself is the query.

        ``given_ids`` and ``given_assets``: chunk ids of the material and asset ids of the figures the
        turn already has, left out of the answer."""
        if requests is not None and not requests:
            # 本轮不需要材料：不检索，也不留上一次检索的失败码。
            if contract is not None:
                contract.pop("_retrieval_error", None)
            return [], "本轮不需要检索"
        flow = self._bridge_flow(emitter)
        if flow is None:
            return tm.services.turn_outcome.retrieval_unavailable(self, contract)
        flow.used_disciplines = []
        flow.discipline_scope, flow.discipline_scope_reason = retrieval_scope(self)
        flow.default_discipline = getattr(self, "_discipline_verdict", None)
        if requests is not None:
            outcome = await flow.retrieve_requests(requests, given_ids=given_ids, given_assets=given_assets)
        else:
            outcome = await flow.retrieve(query=user_text or "")
        if contract is not None:
            # Retrieval failure is not the same answer as "the KB had nothing relevant": keep the
            # bridge code on the turn for the persisted fallback reason.
            _code = getattr(outcome, "error_code", None)
            if isinstance(_code, str) and _code:
                contract["_retrieval_error"] = _code
                self._log("warning", "retrieval_bridge_failed", error_code=_code,
                          sources=len(getattr(outcome, "sources", None) or ()))
            else:
                contract.pop("_retrieval_error", None)
        tm.services.bridge.record_search_state(contract, outcome)
        return outcome.sources, outcome.note

    # ── 用户态阶段叙事（与 debug 排错通道并行、独立开关）──────────────────
    async def _stage(self, emitter, desc: str, stage: str):
        """面向学生的进度提示：status 事件逐条替换，最终由 pipe() finally 置 done。"""
        if not (self.valves.status_feedback and emitter):
            return
        try:
            await emitter({"type": "status", "data": {"description": desc, "stage": stage, "done": False}})
        except Exception as e:
            log.warning("_stage 失败（进度行发不出去）：%s", e)

    async def _await_with_progress(self, coro, emitter, msg: str, every: float = 12.0,
                                   stage: str = "writing"):
        """长等待（写作器/审核可达数十秒）期间周期性刷新 progress 行，
        让学生知道 AI 还在工作、而不是卡死。
        **这不是真流式**：真流式读/用要把未验收的正文先发出去、验收后再改写，与本项目
        “验收链不可绕过”直接冲突。这里只做
        回退档 ——“可见进度”。"""
        task = asyncio.ensure_future(coro)
        waited = 0.0
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=every)
                if task in done:
                    return task.result()
                waited += every
                label = f"{msg}（仍在进行，约 {int(waited)}s…）"
                if self.valves.status_feedback:
                    await self._stage(emitter, label, stage)
                else:
                    # 关闭进度行时仍须发保活 status，否则静默超过客户端读超时（约 180 s）会断流。
                    await self._emit_keepalive(emitter, label, stage)
        finally:
            if not task.done():
                task.cancel()

    # ================================================================== 主流程
    async def pipe(
        self,
        body: Dict[str, Any],
        __user__: Optional[Dict[str, Any]] = None,
        __metadata__: Optional[Dict[str, Any]] = None,
        __request__: Any = None,
        __event_emitter__: Any = None,
    ) -> AsyncGenerator[Any, None]:
        self._check_cancelled()
        t0 = time.time()
        # 透传用户邮箱：写进 ContextVar，供 ModelGateway 读到。
        try:
            _USER_EMAIL.set(str((__user__ or {}).get("email") or "") if isinstance(__user__, dict) else "")
        except Exception as _e:
            # 只写 `pass` 会让上游按用户计费打标静默失效（只影响分账可见性）
            self._log("warning", "usage_tag_unavailable", err=str(_e)[:120])
        state: Dict[str, bool] = {}
        self._discipline_verdict = None     # 本轮学科判定（Pipe 复用时防上轮残留）
        try:
            async for chunk in self._flow(body, __user__, __metadata__, __event_emitter__, __request__, state=state):
                yield chunk
        except BridgeFatalError:
            # 契约不兼容：整轮不可继续。标 err 后原样上抛，由 tm-service 收尾成 error(code) + done。
            state["err"] = True
            raise
        except Exception as e:
            state["err"] = True
            log.exception("teaching manifold 异常")
            # The student sees fixed copy only (never the exception class or text). The `[管道异常]`
            #   prefix stays: tm-service turns a chunk with it into the turn's `error(pipeline_error)`.
            yield self.pipeline_error_reply(e)
        finally:
            # A handed-over turn is not done here: academic affairs goes on with it, and its stream may
            # carry no `output` stage (tm.stream_event.v7).
            if state.get("err") or not state.get("handoff"):
                await self._emit(__event_emitter__, f"完成（{time.time()-t0:.1f}s）", done=True, stage="output")
                if self.valves.status_feedback and __event_emitter__:
                    try:
                        _msg = "⚠️ 中断" if state.get("err") else "✅ 完成"
                        await __event_emitter__({"type": "status", "data": {
                            "description": f"{_msg}（{time.time()-t0:.1f}s）", "stage": "output", "done": True}})
                    except Exception:
                        pass

    def _bridge_item_for(self, source):
        """格式化后的来源串 → 其 BridgeSource（桥接模式；否则 None）。写作器据此给 bundle 带 chunk_id。"""
        flow = getattr(self, "_bridge_flow_obj", None)
        fn = getattr(flow, "item_for", None)
        return fn(source) if callable(fn) else None

    async def _flow(self, body, __user__, __metadata__, emitter, __request__=None,
                    state: Optional[dict] = None) -> AsyncGenerator[Any, None]:
        self._discipline_verdict = None
        _retrieval_flow = getattr(self, "_bridge_flow_obj", None)
        if _retrieval_flow is not None:
            _retrieval_flow.used_disciplines = []
            _retrieval_flow.discipline_scope, _retrieval_flow.discipline_scope_reason = ((), "no_search")
        user_valves = None
        uid = ""
        if isinstance(__user__, dict):
            uid = str(__user__.get("id") or "")
            uv = __user__.get("valves")
            user_valves = uv if uv is not None else None

        model_in = (body.get("model") or "")
        messages = body.get("messages") or []
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                c = m.get("content")
                user_text = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
                break

        # Slash commands are answered deterministically, for every role, without any model call.
        # `/tm-course`: course identity belongs to DeepTutor (fixed "managed" reply).
        # Every other `/tm-*` (the former maintenance commands) is removed.
        _cmd = user_text.strip()
        if _cmd.startswith("/tm-course"):
            yield tm.services.ServiceCourseSource.MANAGED_REPLY
            return
        if _cmd.startswith("/tm-"):
            yield self.REMOVED_COMMAND_REPLY
            return

        try:
            _turn_language = str((((__metadata__ or {}).get("deeptutor") or {}).get("language")) or "")
        except Exception:  # noqa: BLE001
            _turn_language = ""
        self._turn_language = _turn_language   # the writer's ``<output_language>``
        # By reference; the service streams these notes after a delivered reply.
        _refs = tm.services.dialogue_attachments.attachment_refs((__metadata__ or {}).get("attachments"))
        _earlier = tm.services.turn_points.earlier_turns((__metadata__ or {}).get("earlier_turns"))
        self._attachment_notes = ()
        self._turn_id = str((__metadata__ or {}).get("turn_id") or "")  # names the raw-draft dump
        # 服务模式：课程与学科只来自 `metadata.deeptutor.course`（不读 lesson.db、不认 tm_params.course）。
        _csrc = getattr(self, "_course_src", None)
        if _csrc is not None:
            _csrc.begin_turn(__metadata__)
        # ── 0. 读教案/画像 + 课程绑定 + 选科 ─────────────────────
        await self._emit(emitter, "① 读教案/画像 + 课程绑定…", stage="progress_review")
        await self._stage(emitter, "📖 回顾你的学习档案与教案进度…", "progress_review")
        course, course_src = (_csrc.course_and_source() if _csrc is not None
                              else (None, "DeepTutor 课程不可用"))
        # 结构化触发块参数（router 注入）：用户显式指定的 course/writer 优先于自动解析
        tm_params = {}
        try:
            tm_params = dict(((__metadata__ or {}).get("tm_params")) or {})
        except Exception:
            tm_params = {}
        # 档位通道：会话侧 [TM]{...} 的结构化键（缺键 = 注册表 default 链路）。
        #   不放用户阀门。
        self._tier_override = {
            "writer": str(tm_params.get("writer_tier") or "").strip(),
            "planner": str(tm_params.get("planner_tier") or "").strip(),
        }
        await self._emit(emitter, f"① 课程解析 → {course or '未定'}（{course_src}）", stage="progress_review")
        # 学科优先级：**课程冻结的学科分类**（建教案时人工确认 → 之后管线只读）
        #   → registry 全局默认 → JEV/Kev 当轮判定（图论这类"数学/CS 都对"的题就靠冻结值定死）。
        # 绑定课程的学科取数据块（原样，含子类）；数据块学科为空或未绑定 → Kev 当轮判定。
        if getattr(self, "_disc", None) is not None:
            self._disc.last_verdict = None
            self._disc.retrieval_candidates = ()
        if _csrc is not None:
            discipline, disc_src, _disc_sub = await _csrc.discipline(user_text)
        else:
            discipline, disc_src = await self._kev_discipline(user_text)
            _disc_sub = ""
        _bound_course = bool(_csrc is not None and _csrc.current.confirmed_discipline)
        _verdict_cls = getattr(getattr(self, "_tm", None), "services", None)
        _verdict_cls = getattr(_verdict_cls, "DisciplineVerdict", None)
        if _verdict_cls is None:
            if not getattr(self, "_logged_missing_verdict_cls", False):
                self._logged_missing_verdict_cls = True
                self._log("warning", "discipline_verdict_cls_missing")
        else:
            if _bound_course:
                self._discipline_verdict = _verdict_cls.normalize(
                    discipline, source="course", sub=_disc_sub, confidence=1.0
                )
            elif getattr(getattr(self, "_disc", None), "last_verdict", None) is not None:
                self._discipline_verdict = self._disc.last_verdict
            else:
                self._discipline_verdict = _verdict_cls.from_resolution(
                    discipline, disc_src, sub=_disc_sub
                )
            _port = self._bridge_port()
            if _port is not None:
                _port.set_discipline(self._discipline_verdict)
        # 默认学科查表：`other` 视为未确认；选科行仍显示块内学科。
        self._disc_frozen = _csrc.frozen_discipline if _csrc is not None else ("", "")
        await self._emit(emitter, f"① 选科 → {discipline}（{disc_src}）", stage="progress_review")
        topic = None
        await self._emit(emitter, f"② 课程={course or '—'}｜topic=首入/未定｜教案=none", stage="progress_review")

        # The turn's knowledge points and its one turn_focus event; tm.services.dialogue_focus decides the event.
        self._turn_focus = tm.services.TurnFocus(self)
        self._turn_focus.begin_turn(__metadata__)
        contract = self._build_contract(course, topic, discipline, None, user_text)
        # Saved learner material is read once, never passed to JEV or grading.
        from tm.services.about_me import read_about_me
        contract["_about_me"] = await read_about_me(self)
        tm.services.ContractBuilder.attach_request_fields(contract, __metadata__)
        _nm = tm.services.ContractBuilder.attach_node_mode(contract, __metadata__)
        try:
            tm.services.ContractBuilder.attach_notation(contract, __metadata__)
        except Exception as _e:  # noqa: BLE001 - notation is optional; a bad snapshot must not break the turn
            contract["notation"] = []
            self._log("warning", "notation_snapshot_failed", err=type(_e).__name__)
        if _nm and _nm != "no_ready_snapshot":
            self._log("info", "node_mode_unresolved", reason=_nm)   # a snapshot without a nameable target node

        # Every explanation turn is planned and written by tm.services.dialogue_turn.
        _reply = await tm.services.dialogue_turn.run(self, tm.services.dialogue_turn.TurnInputs(
            messages=messages, user_text=user_text, uid=uid, user_valves=user_valves, model_in=model_in,
            discipline=discipline, contract=contract, attachments=_refs, earlier_turns=_earlier), emitter)
        if isinstance(_reply, tm.services.dialogue_turn.DialogueHandoff):
            if emitter:
                # The service holds it back until this turn has ended without an error.
                await emitter({"type": "handoff", "data": {"request": _reply.request}})
            state["handoff"] = True
            return
        if isinstance(_reply, tm.services.dialogue_turn.DialogueFailure):
            # No second chain: the student gets one fixed message and can ask again.
            state["err"] = True
            await tm.services.turn_outcome.record_failure(
                self, _reply.code, emitter, reason=getattr(_reply, "reason", ""))
            yield tm.services.turn_outcome.FAILURE_REPLIES[_reply.code]
            return
        for i in range(0, len(_reply.text), 48):
            yield _reply.text[i:i + 48]
            await asyncio.sleep(0)
        self._attachment_notes = _reply.attachment_notes
        await tm.services.dialogue_turn.finish(self, emitter, _reply)
        await self._finish_fixed_reply(emitter, uid, course, topic, discipline, user_text, _reply.text)

    # ================================================================== 选科
    def _select_discipline(self, text: str) -> Tuple[str, str]:
        """→ tm.services.DisciplineResolver。"""
        return self._disc.select_discipline(text)

    REMOVED_COMMAND_REPLY = "该命令已移除"

    PLANNER_HEARTBEAT_S = 15.0   # < 20 s；DT 客户端读超时 180 s、无心跳

    async def _emit_keepalive(self, emitter, desc: str, stage: str) -> None:
        """Emit a stream keep-alive status event regardless of ``valves.debug``."""
        if self.valves.debug or emitter is None:
            await self._emit(emitter, desc, stage=stage)
            return
        try:
            await emitter({"type": "status", "data": {"description": desc, "stage": stage, "done": False}})
        except Exception as e:
            log.warning("_emit_keepalive 失败（status 事件发不出去）：%s", e)

    async def _await_with_heartbeat(self, job, emitter, label: str):
        """Await ``job``; every ``PLANNER_HEARTBEAT_S`` seconds send one status event (never body text).

        The job's exceptions pass through; a cancelled wait cancels the job and lets it finish.
        """
        task = asyncio.ensure_future(job)
        t0 = time.monotonic()
        try:
            while True:
                done, _pending = await asyncio.wait({task}, timeout=self.PLANNER_HEARTBEAT_S)
                if task in done:
                    return task.result()
                await self._emit_keepalive(emitter, f"{label}…（已 {int(time.monotonic() - t0)} 秒）",
                                           "planning")
        except BaseException:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise

    # ======================= 学习意图分类器 + Kev 学科 =======================
    async def _kev_discipline(self, text: str) -> Tuple[str, str]:
        """Kev choice 学科分类，失败回落关键词。"""
        return await self._disc.kev_discipline(text)

    # ================================================================== contract
    def _build_contract(self, course, topic, discipline, cur, user_text,
                        steps=None, step_idx: int = 0) -> Dict[str, Any]:
        """→ tm.services.ContractBuilder。"""
        return self._cb.build_contract(course, topic, discipline, cur, user_text, steps, step_idx)

    # ================================================================== 检索

    # ── 主检索：与启发式检索同架构，**唯一不同是范围来源** ─────


    # ================================================================== 引用渲染
    CIT_MARK_RE = re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]")

    @staticmethod
    def _loc_cleanup(loc: str) -> str:
        return re.sub(r"c:\s*\d+", "", loc or "").strip(" ,;")

    def _number_bundle(self, sources: List[str], items: Optional[List[Any]] = None) -> str:
        """SOURCE_BUNDLE 条目编号：[S:N] 前缀供写作器 [c:N] 对号；记录元数据供渲染器生成文末列表。
        `items`（与 sources 对齐的 BridgeSource）给出时元数据另带 chunk_id 等。"""
        return self._tm.services.citation_sources.number_bundle(self, sources, items=items)

    def _render_citations(self, text: str, discipline: str) -> str:
        """引用后置渲染器（确定性，无模型）：
        [c:N] → IEEE 方括号数字（按首现顺序）；定位符按学科分流：
        数学/工程留在文内 [N, loc]（AMS/IEEE），医学下沉文末条目（Vancouver）；
        文末“参考与引用”由 SOURCE_BUNDLE 元数据自动生成，写作器输出不含书目信息。"""
        return self._tm.services.citation_sources.render_citations(self, text, discipline)

    # ================================================================== 符号与术语首次使用
    async def _emit_notation_events(self, emitter, contract, text) -> None:
        """Emit one ``notation_introduced`` event per planner item that appears in the final body.

        The existing service relay owns validation, identity and buffering. Anything wrong in
        this optional step is logged and skipped: it must never fail the turn.
        """
        if not bool(getattr(self.valves, "notation_first_use", True)):
            return
        if not (emitter and bool(getattr(self.valves, "emit_learning_events", True))):
            return
        try:
            from tm.services.notation_first_use import NotationSnapshotReader, select_emissions

            payloads = select_emissions(contract.get("new_notation") or [], text)
            known = NotationSnapshotReader.keys(contract.get("notation"))
            for payload in payloads:
                if payload.get("norm_key") in known:
                    continue
                await emitter({"type": "learning_event",
                               "data": {"event_type": "notation_introduced", "payload": payload}})
        except Exception as e:  # noqa: BLE001 - optional feature, never breaks the answer
            log.warning("notation events skipped: %s: %s", type(e).__name__, e)

    #: Fixed copy for a turn that raised (``[管道异常]`` is tm-service's fatal-content marker).
    PIPELINE_ERROR_PREFIX = "\n\n[管道异常] "
    PIPELINE_ERROR_REPLY = tm.services.turn_outcome.FAILURE_REPLIES["turn_failed"]

    @classmethod
    def pipeline_error_reply(cls, error: BaseException) -> str:
        """The student-facing chunk for an exception that ended the turn (no exception class or text)."""
        return cls.PIPELINE_ERROR_PREFIX + cls.PIPELINE_ERROR_REPLY

    # ================================================================== 审计
    # ================================================================== 审计
    # 日志与证据摘要在 `tm.infra.journal.Journal`。
    #   下列四个方法是**转发**；`Journal` 不可用时写进程 logger
    #   并留结构化日志，不静默降级。
    def _log(self, level: str, code: str, **kv) -> None:
        if self._journal is not None:
            self._journal.log(level, code, **kv)
            return
        try:
            getattr(log, level, log.info)("[tm] %s %s (Journal 不可用)", code, kv)
        except Exception:
            pass

    def _append_rot(self, filename: str, line: str) -> None:
        if self._journal is not None:
            self._journal.append_rot(filename, line)
            return
        self._log("error", "journal_unavailable", what="append_rot:%s" % filename)

    async def _finish_fixed_reply(self, emitter, uid, course, topic, discipline, q, a) -> None:
        """A fixed reply that ends the turn (e.g. “submit the card first”): one digest, emitted and logged."""
        line = self._evidence_digest(uid, course, topic, discipline,
                                     {"ok": True, "hard": [], "soft": []}, q, a)
        await self._emit(emitter, f"⑨ {line}", stage="review")
        self._append_digest_log(line)

    def _evidence_digest(self, uid, course, topic, discipline, verdict, q, a) -> str:
        _J = (self._journal if self._journal is not None
              else (getattr(tm, "Journal", None) if tm is not None else None))
        if _J is None:
            return "evd|journal-unavailable"
        return _J.evidence_digest(uid, course, topic, discipline, verdict or {}, q, a)

    def _append_digest_log(self, line: str):
        if self._journal is not None:
            self._journal.append_digest_log(line)
            return
        self._log("error", "journal_unavailable", what="append_digest_log")
