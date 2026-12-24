"""一轮讲解的领域模型是外来事实、语义判断及交接结果的类型声明。

类型只使用术语表概念；Result、Inputs、Key、Budget、Wire 等是代码名称。
上游 JSON 只出现在入口适配处，不把原始 metadata 或 mastery_tier 交给调用方。
内容类型和学科取值分别沿用 retrieval_types.VALID_TYPES、DisciplineVerdict，
不复制词表。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Final,
    Literal,
    NotRequired,
    Protocol,
    TypeAlias,
    TypedDict,
)

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from .discipline import DisciplineVerdict
from .source_identity import MaterialKind


class AboutMeResponse(BaseModel):
    """Saved learner material, not instructions, mastery evidence, or grading input."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["dt.about_me.v1"]
    address: Annotated[StrictStr, Field(
        max_length=40, pattern=r"^(?:[^\s](?:[^\n\r\x0b\x0c\x85\u2028\u2029]*[^\s])?)?$")]
    free_text: Annotated[StrictStr, Field(max_length=2000)]

if TYPE_CHECKING:
    from .turn_support import LearnerRoute


@dataclass(frozen=True)
class SessionKey:
    """User-bound session identity."""

    user_id: str
    session_id: str


MAX_RETRIEVAL_REQUESTS: Final[int] = 4
RECENT_CONTEXT_MESSAGES: Final[int] = 8
MAX_PLANNER_FOLLOW_UP_SEARCHES: Final[int] = 1
PLANNER_FOLLOW_UP_INTENT_ID: Final[str] = "need_more"


class SessionSourceArguments(BaseModel):
    """Read-only archive locator; booleans and coerced numeric strings are invalid offsets."""

    model_config = ConfigDict(extra="forbid")
    archive_id: StrictStr = Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")
    offset: StrictInt = Field(default=0, ge=0)


class SessionSourceRequest(SessionSourceArguments):
    """App-owned dt.session_source.v1 request; credentials never appear in repr."""

    schema_version: Literal["dt.session_source.v1"] = "dt.session_source.v1"
    grant: StrictStr = Field(repr=False)
    user_id: StrictStr
    turn_id: StrictStr


class SessionSourceResponse(BaseModel):
    """App-owned archive page, validated before any text reaches the planner."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["dt.session_source.v1"]
    archive_id: StrictStr = Field(pattern=r"^hs-tutor-[A-Za-z0-9_-]+$")
    content: StrictStr
    offset: StrictInt = Field(ge=0)
    next_offset: StrictInt | None = Field(ge=0)
    total_chars: StrictInt = Field(ge=0)


class LearningRecordRequest(BaseModel):
    """App-owned dt.learning_record.v1 request; owner, workspace and turn come from the per-turn grant."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["dt.learning_record.v1"] = "dt.learning_record.v1"
    grant: StrictStr = Field(repr=False)
    kp_id: StrictStr
    limit: StrictInt = Field(default=20, ge=1, le=50)


class LearningRecordExplanationTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["explanation_turn"]
    turn_id: StrictStr
    session_id: StrictStr
    at: float
    relation: Literal["teach", "qa"]
    coverage: Literal["partial", "complete"]
    learner_said: StrictStr
    taught: StrictStr


class LearningRecordAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["attempt"]
    turn_id: StrictStr
    session_id: StrictStr
    at: float
    question_id: StrictStr
    result: Literal["correct", "incorrect", "partial"]
    scored: bool


class LearningRecordResponse(BaseModel):
    """App-owned learning record page, newest first, validated before any text reaches the planner."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["dt.learning_record.v1"]
    kp_id: StrictStr
    entries: list[Annotated[LearningRecordExplanationTurn | LearningRecordAttempt,
                            Field(discriminator="kind")]] = Field(max_length=50)


class CancelEvent(Protocol):
    """Code-level event view accepted by JevClient, including asyncio/threading events."""

    def is_set(self) -> bool:
        """Return whether the caller has cancelled this turn."""
        ...


Cancellation: TypeAlias = CancelEvent | Callable[[], bool]
SearchBlocker: TypeAlias = Literal["missing_grant"]


ExplanationState = Literal["not_started", "in_progress", "explained", "explained_qa_only"]


@dataclass(frozen=True)
class MasteryFacts:
    """测得的掌握度：level 为 0–1 或 None；untested 表示没有计分作答，不是答错。"""

    level: float | None
    status: Literal["untested", "learning", "mastered"]


@dataclass(frozen=True)
class ExplanationTurnFacts:
    """知识点学习记录里的一条讲解轮；两句摘要是事实，不是下一轮的讲法。"""

    turn_id: str
    session_id: str
    at: float
    relation: Literal["teach", "qa"]
    coverage: Literal["partial", "complete"]
    learner_said: str
    taught: str


@dataclass(frozen=True)
class KnowledgePointFacts:
    """知识水平中的一个前置知识点；讲解状态与掌握度都是学务记录的事实。

    只投影 ``mastery_snapshot.v3`` 声明的事实字段；没有层级、阈值或讲法结论。
    """

    id: str
    name: str
    learning_objective: str | None
    explanation_state: ExplanationState
    mastery: MasteryFacts


@dataclass(frozen=True)
class PreviousKnowledgePoint:
    """当前知识点之前讲的那个知识点（不是大纲上的前一个节点），附它最后一条讲解轮。"""

    id: str
    name: str
    learning_objective: str | None
    last_turn: ExplanationTurnFacts | None


@dataclass(frozen=True)
class KnowledgeLevel:
    """精简视图里当前知识点之外的知识水平：至多 8 个前置知识点与上一个知识点。"""

    prerequisites: tuple[KnowledgePointFacts, ...]
    previous: PreviousKnowledgePoint | None


@dataclass(frozen=True)
class CurrentKnowledgePoint:
    """当前知识点，直接来自 current：学习目标、讲解状态、掌握度与至多 5 条最近讲解轮（由旧到新）。"""

    module_id: str | None
    module_title: str | None
    knowledge_point_id: str
    knowledge_point_name: str
    learning_objective: str | None
    explanation_state: ExplanationState
    mastery: MasteryFacts
    recent_turns: tuple[ExplanationTurnFacts, ...]


@dataclass(frozen=True)
class Course:
    """课程与学科；缺失时明确未知，不按课程名字自行猜学科。"""

    id: str
    name: str
    subject: DisciplineVerdict | None


@dataclass(frozen=True)
class CourseMaterials:
    """课程资料和现有传输书库；课程书籍只加权，不限制检索。

    preferred_books 保留 bound course.books 已供应的 document key，不从书名
    或 knowledge_bases 猜标识。空书目表示无偏好，仍可检索其他书。
    knowledge_bases 仅保留请求的既有 KB 路由，不由模型按课程书目收窄。
    这些已供应的标识也是第一阶段已知书目的闭集，不代表完整书目目录。
    题目与答案由学务供应；不能因课程绑定自动构造书目限定或任何页码过滤。
    """

    knowledge_bases: tuple[str, ...]
    preferred_books: tuple[str, ...] = ()


@dataclass(frozen=True)
class TurnMessage:
    """Code-level message view; preserve ordered history and non-text content.

    Lists become tuples without changing their parts; a mapping remains a mapping.
    There is no independently writable flattened text that can drift from content.
    """

    role: str
    content: str | tuple[Mapping[str, Any], ...] | Mapping[str, Any]

    @property
    def text(self) -> str:
        """Derive text without rewriting the original content.

        A string is returned verbatim. For a mapping or ordered tuple of mappings,
        take string-valued ``text`` only from parts whose type is ``text`` or
        ``input_text`` and join them with a newline; no text parts yields "".
        Do not strip, stringify other values, read image URLs as text or perform OCR.
        This is transport decoding, not semantic judgment or a domain word list.
        """
        if isinstance(self.content, str):
            return self.content
        parts = (self.content,) if isinstance(self.content, Mapping) else self.content
        return "\n".join(
            part["text"] for part in parts
            if part.get("type") in ("text", "input_text") and isinstance(part.get("text"), str)
        )


@dataclass(frozen=True)
class StyleCard:
    """Code-level view of the contract's two strings, with no persona selection.

    description/example retain the existing contract constraints and text;
    no stripping or rewriting. An all-empty card is represented by None at the
    domain boundary. Phase 1 always supplies None, including for a nonempty source.
    The type permits future consumption without a signature or contract change.
    """

    description: str
    example: str


@dataclass(frozen=True)
class TurnInputs:
    """供规划器和 JEV 使用的输入，不含写作器专用的 style card。

    knowledge_level=None 表示快照缺失或 unavailable；空的前置知识点不是伪造的低水平。
    current 为 None 表示不在课程游标上（或快照缺失）；不用名称回填。history 不包含本轮消息；turn_text 保留本轮原话。
    interests_background 本阶段为 None；「关于我」在规划前独立读取，不进判分或 JEV。
    不用 "unknown"、空元组或空字符串表示缺失。真正的空集合仍表示已知无项。
    """

    session: SessionKey
    turn_id: str
    knowledge_level: KnowledgeLevel | None
    current_knowledge_point: CurrentKnowledgePoint | None
    interests_background: None
    course: Course | None
    course_materials: CourseMaterials
    turn_text: str
    history: tuple[TurnMessage, ...]


@dataclass(frozen=True)
class WriterInputs:
    """Writer-only style passed alongside the closed blueprint, never to planning/JEV.

    Phase 1 style_card=None. The host passes only this view and the blueprint to
    the writer, not TurnInputs, progress, credentials or the complete TurnModel.
    """

    style_card: StyleCard | None


JudgmentStatus = Literal["jev", "generated", "fallback", "unavailable", "uncertain"]


@dataclass(frozen=True)
class NavigationResult:
    """学习导航：JEV 从 current、真实候选中按语义选择。

    continue 用 current 的 id；return 只能选择真实候选 id。next 不带 id：精简视图
    （mastery_snapshot.v3）不列当前知识点之后的点，游标由学务按学习导航移动。
    new_topic是跳去既非下一个也非回到的另一大纲知识点，同样只选真实候选 id。
    off_syllabus 的 knowledge_point_id 必须为 None，不改变学务 current。
    不可用或不确定：action=None、knowledge_point_id=None，进度保持不动。
    """

    status: JudgmentStatus
    action: Literal["continue", "next", "return", "new_topic", "off_syllabus"] | None
    knowledge_point_id: str | None


@dataclass(frozen=True)
class RequestCriteria:
    """请求标准：内容类型、优先的书、学科及限定的书。

    类型取自 retrieval_types；preferred_books 使用课程资料的 document key，
    仅提高排序，不排除其他书。空元组表示无偏好，不是不可用。
    discipline 是本次请求的学科，不是学生画像。restricted_books 默认空，表示不限书；
    只在本轮明确要求从具体已知书目取材料且 JEV 确认后启用，限定到书，
    永不限定章或页。未知书目或未确认的限定整体丢弃，保留请求并标记。
    学务供应题目和答案，不据此构造习题页范围检索。
    """

    content_types: tuple[str, ...]
    preferred_books: tuple[str, ...]
    discipline: DisciplineVerdict | None
    restricted_books: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetrievalRequest:
    """检索请求：说完整的待讲内容与请求标准，不是检索关键词。

    按对象拆分比较或综述；省略的话题由前文和进度补全。fallback 只标记提出
    检索请求失败后的一份原话请求，不表示已经补全成功。规划器补检索用同型。
    restriction_dropped 标记未知书目或未经本轮明确要求确认的限定已被丢弃；
    不是整份请求的 fallback，也不发送给证据。该标记一经产生不可在校验时清除。
    material_kind 说明要学生发来的内容还是参考材料；前者不使用 criteria。
    """

    content: str
    criteria: RequestCriteria
    fallback: bool = False
    restriction_dropped: bool = False
    material_kind: MaterialKind = "reference"


@dataclass(frozen=True)
class RequestFormingInputs:
    """提出请求的专用输入；不含身份、凭据、风格或知识水平。

    recent_context 保留原顺序，至多最后 RECENT_CONTEXT_MESSAGES 条。
    """

    turn_text: str
    recent_context: tuple[TurnMessage, ...]
    course: Course | None
    course_materials: CourseMaterials


FormRelation = Literal["teach", "qa"]
FormHandoff = Literal["none", "outline", "practice", "study_plan"]
FormLength = Literal["short", "normal", "long"]


@dataclass(frozen=True)
class RequestForm:
    """「提出请求」的结果：对本轮的结构化理解。已没有产生或读取它的生产代码。

    focus：本轮在讲什么，指代已解开（"那里"、"继续"都落到具体内容）。
    relation：teach 需要讲；qa 一句直接回答即可。
    navigation：学习导航意图，沿用 NavigationResult.action 词表；这里只是
    意图，进度由学务推进，知识点由 JEV 闭集选择。
    handoff：none，或交给学务的 outline / practice / study_plan。
    answer_check：学生提交自己的作答并要求判断。
    requests：检索请求，至多 MAX_RETRIEVAL_REQUESTS 条，可为空（不需要材料）；
    每条 content 是已解开指代的完整自然语言，不是关键词。
    plan / plan_reason：是否调用规划器及一行理由；取代 contract.plan_decision
    的结果。length：给写作器的篇幅软提示。
    fallback：True 表示模型失败（非法 JSON、校验失败、超时、网关错误）后的
    兜底：focus=原话、teach、continue、none、answer_check=False、plan=True、
    一条原话请求（通用默认材料类型，RetrievalRequest.fallback=True）、normal。
    兜底不回退到 12 类动作。
    """

    focus: str
    relation: FormRelation
    navigation: Literal["continue", "next", "return", "new_topic", "off_syllabus"]
    handoff: FormHandoff
    answer_check: bool
    requests: tuple[RetrievalRequest, ...]
    plan: bool
    plan_reason: str
    length: FormLength
    fallback: bool = False
    learner_route: LearnerRoute | None = None
    reading: str = ""
    alt_readings: tuple[str, ...] = ()
    needs_clarify: bool = False
    dbl_delim: int = 0  # Pre-normalization delimiter count; no request text enters logs.


@dataclass(frozen=True)
class RetrievalRequestsResult:
    """提出检索请求的结果，JEV 只闭集校验请求标准。

    requests 至多 MAX_RETRIEVAL_REQUESTS；超出的 deferred 只能在后续轮次重新
    规划，不能占本轮或补检索名额，也不承诺已经保存。不可用时明说
    未取得哪方面资料，再凭自身知识讲解并注明。模型失败以原话和动作默认类型
    回退并标记 fallback；过期、无 grant 不派发。无课程书目只表示无偏好。
    """

    status: JudgmentStatus
    requests: tuple[RetrievalRequest, ...]
    deferred: tuple[RetrievalRequest, ...]
    unavailable_reason: SearchBlocker | Literal[
        "jev_unavailable", "jev_uncertain", "deadline_exceeded"
    ] | None


@dataclass(frozen=True)
class PracticeResult:
    """练习请求：JEV 判断是否要题，并抽取要求；不是材料检索意图。

    不可用或不确定：requested=None，不发送练习请求，不替学生选题型。
    题型、难度是现有 practice_request 代码值；未知用 None 留给规划器。
    requested=True 时，requirements 保留学生本轮要求，前文仍供规划器理解。
    practice_only=True 时，初始检索和规划器补检索均不派发；未知用 None。
    """

    status: JudgmentStatus
    requested: bool | None
    requirements: str | None
    question_type: str | None
    difficulty: str | None
    explicit_answer_request: bool | None
    practice_only: bool | None = None


@dataclass(frozen=True)
class TurnJudgments:
    """提出检索请求和闭集语义判断的结果，分别标明来源和可靠性。"""

    navigation: NavigationResult
    retrieval_requests: RetrievalRequestsResult
    practice: PracticeResult


@dataclass(frozen=True)
class RetrievalAccess:
    """Code-level transport credentials, excluded from repr and model prompts."""

    grant: str | None = field(repr=False)
    workspace: str


class DeadlineCancelSearchBudget:
    """One per-turn deadline, cancellation signal and mutable search counters.

    deadline is an absolute time.monotonic() instant; cancel_event is the same event
    or callback passed to every JEV call. The caller creates exactly one object for
    the turn and injects it into prepare_turn; both ports share it, including
    retries. Deadline/cancellation and counters cannot be reset by repeated entry.
    Caps are MAX_RETRIEVAL_REQUESTS and MAX_PLANNER_FOLLOW_UP_SEARCHES.
    Failed dispatched searches still consume their slot. No retry, replan or repeated
    caller may reset the budget. Only retrieval_request owns reservation.
    """

    __slots__ = (
        "__cancel_event",
        "__deadline",
        "__initial_searches",
        "__planner_follow_up_searches",
        "__reserved_requests",
        "__normalized_reservations",
    )

    def __init__(self, *, deadline: float, cancel_event: Cancellation) -> None:
        """Bind a finite monotonic deadline and cancellation signal; start counters.

        deadline may already have expired: judgments then use their unavailable
        fallbacks without starting JEV calls. Neither field may be rebound.
        """
        if isinstance(deadline, bool) or not math.isfinite(deadline):
            raise ValueError("deadline must be finite")
        if not callable(cancel_event) and not callable(getattr(cancel_event, "is_set", None)):
            raise ValueError("cancel_event must be an event or callback")  # noqa: TRY004
        self.__deadline = float(deadline)
        self.__cancel_event = cancel_event
        self.__initial_searches = 0
        self.__planner_follow_up_searches = 0
        self.__reserved_requests: list[RetrievalRequest] = []
        self.__normalized_reservations: list[RetrievalRequest] = []

    @property
    def deadline(self) -> float:
        """Read the fixed monotonic cutoff; no setter or public storage slot exists."""
        return self.__deadline

    @property
    def cancel_event(self) -> Cancellation:
        """Read the fixed signal reference; it may be set, but cannot be replaced."""
        return self.__cancel_event

    @property
    def reserved_requests(self) -> tuple[RetrievalRequest, ...]:
        """Read normalized reservations for both origins, in dispatch order.

        Includes restriction_dropped for planner follow-ups whose supplied value
        cannot be changed in place. Failed dispatched searches retain the record.
        This per-turn record is not persisted or serialized to models or logs.
        Callers neither append records nor reserve a second time.
        """
        return tuple(self.__normalized_reservations)

    @property
    def _follow_up_used(self) -> bool:
        """Internal read-only check; retrieval_request ignores repeated supplements first."""
        return self.__planner_follow_up_searches >= MAX_PLANNER_FOLLOW_UP_SEARCHES

    def _reserve(
        self,
        origin: Literal["retrieval_request", "planner_follow_up"],
        *,
        request: RetrievalRequest,
        normalized_request: RetrievalRequest,
    ) -> Literal["reserved", "planner_follow_up_exhausted"]:
        """Private to retrieval_request; reserve after validation, before dispatch.

        Initial-slot overrun is caller misuse and raises ValueError. A used
        follow-up slot returns "planner_follow_up_exhausted", changing no counters;
        check this before duplicate detection, including for the same need again.
        The fifth total slot belongs exclusively to a planner follow-up; unused
        initial slots do not create extra follow-ups. deferred needs cannot use it.
        A duplicate initial need is caller misuse and raises ValueError.
        A cancelled turn raises asyncio.CancelledError; an expired deadline is
        checked by retrieval_request before reservation and consumes no slot.
        """
        signal = self.__cancel_event
        if signal() if callable(signal) else signal.is_set():
            raise asyncio.CancelledError
        if origin == "planner_follow_up":
            if self.__planner_follow_up_searches >= MAX_PLANNER_FOLLOW_UP_SEARCHES:
                return "planner_follow_up_exhausted"
            self.__planner_follow_up_searches += 1
        elif origin == "retrieval_request":
            if self.__initial_searches >= MAX_RETRIEVAL_REQUESTS:
                raise ValueError("retrieval-request search cap exceeded")
            if request in self.__reserved_requests:
                raise ValueError("duplicate initial retrieval request")
            self.__initial_searches += 1
            self.__reserved_requests.append(request)
        else:
            raise ValueError("unknown retrieval origin")
        self.__normalized_reservations.append(normalized_request)
        return "reserved"


@dataclass(frozen=True)
class TurnModel:
    """单一入口返回的讲解模型；调用方不再读取外来字段。

    此对象只交给宿主编排，不整体传给模型。规划器仅收 inputs 和 judgments，
    两者不含 style card。写作器收封闭蓝图及并列的 writer_inputs，永不读 inputs、
    progress 或存储。writer_inputs 不进入规划器或 JEV 的序列化载荷。
    检索适配器使用 access 和 budget；它们不得序列化到模型提示或日志。
    """

    inputs: TurnInputs
    judgments: TurnJudgments
    writer_inputs: WriterInputs
    access: RetrievalAccess = field(repr=False)
    budget: DeadlineCancelSearchBudget = field(repr=False)


class RetrievalIntentWire(TypedDict):
    """Existing three-key intent; validate required_types against retrieval_types.VALID_TYPES.

    intent_id remains an existing retrieval intent code; a planner follow-up always uses
    PLANNER_FOLLOW_UP_INTENT_ID ("need_more"), matching BridgeClient.supplement.
    """

    intent_id: str
    intent_text: str
    required_types: list[str]


class DisciplineWire(TypedDict):
    """Existing DisciplineVerdict.to_wire shape; reuse its vocabularies and validation."""

    main: str
    source: str
    sub: NotRequired[str | None]
    confidence: NotRequired[float | None]


class RetrievalScopeWire(TypedDict):
    """Search v5 book-only scope, present only for a confirmed explicit restriction.

    Keep the exact restricted books. No page bounds, inferred chapter ranges,
    exclusions or automatic intersection with preferred books.
    """

    document_keys: list[str]


class RetrievalSearchWire(TypedDict):
    """Search v5 fields; weights by default, optional explicit book-only restriction."""

    schema_version: Literal["dt.retrieval_search.v5"]
    grant: str
    user_id: str
    turn_id: str
    workspace: str
    kb_names: list[str]
    query: str
    material_kind: MaterialKind
    intent: RetrievalIntentWire
    prefer_document_keys: list[str]
    scope: NotRequired[RetrievalScopeWire]
    discipline: DisciplineWire | None


@dataclass(frozen=True)
class RetrievalRefusal:
    """Internal no-dispatch result, not a new retrieval wire field or event.

    planner_follow_up_exhausted requires note="need_more_ignored:already_used";
    retain existing evidence/outcome and append the note without another search.
    Other reasons require a note naming the material not obtained and the
    disclosed own-knowledge fallback, without falsely claiming a search ran.
    Refusals consume no slot; existing evidence is retained.
    """

    reason: SearchBlocker | Literal[
        "planner_follow_up_exhausted",
        "jev_unavailable", "jev_uncertain", "deadline_exceeded", "practice_only",
    ]
    note: str


@dataclass(frozen=True)
class AcademicOutputs:
    """交给学务的结果；navigation 是内部挂接依据，不新增导航事件。

    practice_request 和 learning_events 是现有事件的 data，交给现有 relay
    校验和补信封。没有完成的讲解不能凭空生成学习事件。
    """

    navigation: NavigationResult
    practice_request: Mapping[str, Any] | None
    learning_events: tuple[Mapping[str, Any], ...]
