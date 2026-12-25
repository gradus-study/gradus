"""讲解入口防腐层是一轮请求到讲解模型的翻译接口。

输入映射
    知识水平       metadata.deeptutor.mastery_snapshot（v3）的 prerequisites、previous → inputs.knowledge_level
    当前知识点     同一快照的 current（学习目标、讲解状态、掌握度、最近讲解轮）→ inputs.current_knowledge_point
    兴趣与背景     无来源 → inputs.interests_background=None
    学生自述       dt.about_me.v1 → 轮次契约 _about_me；规划前读取，不进 JEV 或判分
    语言风格       style_card → writer_inputs.style_card=None（两字符串 StyleCard，仅写作器）
    课程与学科     metadata.deeptutor.course → inputs.course
    课程资料       course.books → inputs.course_materials.preferred_books（只加权）
    传输书库       knowledge_bases → inputs.course_materials.knowledge_bases（既有路由）
    本轮原话与前文 messages → inputs.turn_text、inputs.history
    讲解进度       earlier_turns 的要点、会话摘要与最近原文

输出映射
    证据           judgments.retrieval_requests → retrieval_request → dt.retrieval_search.v5
                   content → query；类型 → intent.required_types；学科 → discipline
                   preferred_books → prefer_document_keys；明确限定的书 → scope.document_keys
                   默认不发送 scope；永不发送页码范围或 learner_hint
                   不派发时返回 RetrievalRefusal（原因及 note，不新增 wire 字段）
    学务学习导航   judgments.navigation → academic_outputs.navigation、learning_event.kp_id
    学务练习请求   judgments.practice → academic_outputs.practice_request
    学务学习事件   已发生的学习事件 → academic_outputs.learning_events

接口与导入
    调用方只调用 ``prepare_turn`` 获取 TurnModel。_judge_turn 是入口内部的集中
    语义判断接口；retrieval_request、academic_outputs 适配现有输出。
    services 容纳讲解编排，turn_model 声明值类型，会话记录由通用域供应。
    不从学务导入 Python 类型，不把 HTTP 请求模型引入讲解包。

行为说明
    请求参数是已经按现有契约校验的 JSON mapping，不是可宽松读取的新契约。
    只经注入端口调用生成与 JEV；不接线、不保存或发送事件。

要点
    提出检索请求独立于规划；JEV 只做闭集判断。不用正则或词表理解原话。
    提出请求失败时标记原话 fallback，复用现有动作默认类型。不发 learner_hint。
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from typing import Any, Literal, Protocol

from .academic_contracts import (
    MAX_EVENTS_PER_TURN,
    PIPE_KEYS,
    PracticeRequestData,
    carries_practice_answer,
    learning_event_wire,
)
from .discipline import DisciplineVerdict
from .retrieval_types import FALLBACK_CONTENT_TYPES, VALID_TYPES
from .attachment_notes import without_notes
from .snapshot_validation import SnapshotChecker
from .turn_model import (
    SessionKey,
    MAX_RETRIEVAL_REQUESTS,
    PLANNER_FOLLOW_UP_INTENT_ID,
    RECENT_CONTEXT_MESSAGES,
    AcademicOutputs,
    Cancellation,
    Course,
    CourseMaterials,
    CurrentKnowledgePoint,
    DeadlineCancelSearchBudget,
    ExplanationTurnFacts,
    KnowledgeLevel,
    KnowledgePointFacts,
    MasteryFacts,
    NavigationResult,
    PracticeResult,
    PreviousKnowledgePoint,
    RequestCriteria,
    RequestFormingInputs,
    RetrievalAccess,
    RetrievalRefusal,
    RetrievalRequest,
    RetrievalRequestsResult,
    RetrievalSearchWire,
    SearchBlocker,
    TurnInputs,
    TurnJudgments,
    TurnMessage,
    TurnModel,
    WriterInputs,
)
from .turn_support import (
    await_budget,
    check_cancel,
    drop_unknown_book_restriction,
    valid_retrieval_request,
)
from .turn_prompts import turn_judgment_questions


class JudgePort(Protocol):
    """Structural seam for the existing JevClient.score; no provider implementation.

    No new subject, move or knowledge-kind vocabulary is defined by this port.
    A synchronous score may run off the event loop in the eventual adapter.
    """

    def score(
        self,
        state: str,
        questions: dict[str, Any],
        timeout: float = 0.0,
        cancel_event: Cancellation | None = None,
        deadline: float | None = None,
        max_state: int = 4000,
    ) -> dict[str, Any] | None:
        """Return existing JEV answers, or None on timeout/unavailability.

        Malformed or unsupported answers are treated as unavailable per judgment;
        private progress and request text must not be logged.
        Pass budget.cancel_event and budget.deadline unchanged on every invocation.
        The client checks cancellation before requests/during backoff and clips
        timeouts/retries to the remaining deadline; it cannot forcibly abort an
        already running HTTP request. max_state preserves the existing client seam.
        """
        ...


class RequestFormingPort(Protocol):
    """提出检索请求的结构化模型端口，位于检索和规划之前。

    No adapter exists. Inputs exclude style, identity, knowledge facts and credentials. No persistence
    or private-input logging. Both this port and JEV share the caller's budget.
    """

    async def form_requests(
        self, inputs: RequestFormingInputs, *, budget: DeadlineCancelSearchBudget
    ) -> tuple[RetrievalRequest, ...] | None:
        """Resolve omitted context and return at most four requests, or None.

        Content is complete natural language, not keywords. Criteria choose types
        from retrieval_types.VALID_TYPES, preferred course books, discipline and include-answer.
        restricted_books defaults to empty. Only an explicit book restriction in
        this turn may propose known document keys; no inherited/course-default restriction.
        Unknown books clear the whole restriction and set restriction_dropped,
        retaining the request. The boundary confirms explicit intent via JEV.
        Comparisons/surveys split by object; exercise selection is not retrieval.
        Academic affairs supplies exercise questions/answers; never form page filters.
        Failure/timeout falls back to one flagged raw-text request with generic material types.
        Cancellation propagates; no request starts after the supplied deadline.
        """
        ...


def _is_tutoring_memory(text: str) -> bool:
    """The app's learning-mode summary: one compact JSON object ``{"version": 1, "covered_archive_ids": [...],
    learner_state / preferences / open_items / teaching_history / source_anchors: [...]}``
    (``deeptutor/capabilities/mastery/memory.py``, ``_summary_instruction``)."""
    if not text.lstrip().startswith("{"):
        return False
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return (isinstance(value, dict) and value.get("version") == 1
            and isinstance(value.get("covered_archive_ids"), list))


#: What the app sends in place of the latest exchange when that alone exceeds its history budget: a
#: ``user`` row addressed to a model, right before the student's message
#: (``deeptutor/capabilities/mastery/memory.py``, ``MasteryContextBuilder.build``). It has no other mark.
_RECALL_POINTER = re.compile(
    r"\[Tutoring history retained in exact recall\]\n"
    r"The latest prior exchange exceeds the inline history budget\. "
    r"Use read_source with source_id=(?P<archive_id>hs-tutor-[A-Za-z0-9_-]+)? for its original details\. "
    r"Do not infer missing answers, understanding, or preferences\.")


def _recall_pointer(rows: Sequence[Mapping[str, Any]]) -> re.Match[str] | None:
    """The pointer, which the app only sends as the one turn before the student's message.

    The same words with other turns around them were typed by the student.
    """
    turns = [row for row in rows if row.get("role") != "system"]
    if len(turns) != 2 or rows[-2:] != turns or any(row.get("role") != "user" for row in turns):
        return None
    content = turns[0].get("content")
    return _RECALL_POINTER.fullmatch(content) if isinstance(content, str) else None


def _message_rows(messages: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [m for m in (messages or ()) if isinstance(m, Mapping) and isinstance(m.get("role"), str)]


def oversized_exchange_id(messages: Sequence[Mapping[str, Any]]) -> str:
    """The archive id of the latest exchange when the app sent a pointer instead of its text."""
    match = _recall_pointer(_message_rows(messages))
    return (match["archive_id"] or "") if match else ""


def split_session_summary(
    messages: Sequence[Mapping[str, Any]],
) -> tuple[str, tuple[TurnMessage, ...]]:
    """防腐层：把 app 的会话摘要行读成 session_summary，不再丢弃。

    app 把摘要写成 messages 开头的 ``{"role": "system", "content": <摘要>}``（context_builder
    ``_build_history``；适配器只留 role 与 content，没有别的标记）。学习模式的摘要是 tutoring
    memory 的 JSON 对象（``version: 1`` 加 ``covered_archive_ids`` 与各数组），所以按这个格式
    认：第一条用户或助手消息之前的 system 行里，内容为该格式的第一条才是摘要；
    人设等其他 system 行不是摘要、原样留在其余消息里，内容缺失（None）也不报错。
    app 用来代替超长上一轮的内部提示行（``_RECALL_POINTER``）角色是 user，但不是学生的话，
    在这里去掉；它指向的编号由 oversized_exchange_id 读。
    返回 (摘要原文, 其余消息)；摘要不解析、不改写，没有则为 ""。其余消息保持原顺序与
    原内容，供 recent_context 取最后 RECENT_CONTEXT_MESSAGES 条；其余读历史的地方
    （状态卡 ConversationContext 等）行为不变。例外：助手消息末尾关于附件的固定说明
    去掉，它不是导师的话。
    """
    rows = _message_rows(messages)
    if _recall_pointer(rows):
        del rows[-2]
    summary = ""
    for i, row in enumerate(rows):
        if row["role"] != "system":
            break
        content = row.get("content")
        content = tuple(content) if isinstance(content, list) else content
        text = TurnMessage("system", content if content is not None else "").text
        if _is_tutoring_memory(text):
            summary = text
            del rows[i]
            break
    rows = [{**row, "content": without_notes(row["content"])}
            if row["role"] == "assistant" and isinstance(row.get("content"), str) else row for row in rows]
    rest = tuple(
        TurnMessage(m["role"], tuple(m["content"]) if isinstance(m.get("content"), list)
                    else (m.get("content") if m.get("content") is not None else ""))
        for m in rows
    )
    return summary, rest


async def prepare_turn(
    request: Mapping[str, Any],
    *,
    judge: JudgePort,
    request_former: RequestFormingPort,
    budget: DeadlineCancelSearchBudget,
) -> TurnModel:
    """Translate one validated incoming turn and form requests before planning.

    Input: existing tm.turn_request.v6 JSON, injected JEV port and
    the caller's one DeadlineCancelSearchBudget. Output: TurnModel with every
    input listed above and the typed result, retaining that same budget, never allocating another.
    RequestFormingPort resolves context and proposes retrieval requests; JEV chooses
    navigation/practice and validates request criteria in one closed-set batch.
    Whitelist the mastery_snapshot.v3 facts; the snapshot carries no tier or threshold.
    Absent/unavailable snapshots produce unknown knowledge_level/current; reject
    malformed snapshots (including any other version) with ValueError, never relaxing
    the schema check. current is None off the course cursor. Course id/name/subject come from a valid bound course only.
    Course books are preferences only, taken from the existing bound course.books;
    KB names remain transport routing, not inferred book identifiers or hard scope.
    Empty course books mean no preference and do not block retrieval.
    Normalize preferences/interests-background in inputs and style in writer_inputs
    to None under the approved first-phase design even if transport is richer.
    Never put style card in TurnInputs or serialize it to the planner/JEV; the host
    passes writer_inputs alongside the closed blueprint to the writer only.
    Preserve ordered messages; take the last user message as this turn and preceding
    messages as history, using TurnMessage.text for turn_text without trimming. If no user
    message exists, raise ValueError; never use assistant text as the question.

    Missing/empty retrieval_grant marks material search unavailable (missing_grant),
    not a ValueError: requests/deferred are empty, other judgments still run,
    and the planner must say which material was not obtained, then explain from its
    own knowledge with that basis stated. Pass this blocker into _judge_turn; never
    send credentials to JEV or imply that a blocked search was actually performed.
    Both ports share budget.deadline/cancel_event; use a multi-question JEV call,
    as with INTENT_QUESTIONS. Expiry uses typed unavailable fallbacks;
    cancellation raises asyncio.CancelledError, stops new work and never saves.
    JEV unavailability returns _judge_turn's typed fallbacks.
    """
    check_cancel(budget)
    metadata = request.get("metadata") or {}
    deeptutor = metadata.get("deeptutor") or {}
    knowledge, current = _knowledge(metadata, deeptutor.get("mastery_snapshot"))
    course_block = deeptutor.get("course")
    course = None
    if isinstance(course_block, Mapping) and course_block.get("status") == "bound":
        if (course_block.get("schema") != "deeptutor.course.v1"
                or not course_block.get("course_id") or not course_block.get("canonical_name")):
            raise ValueError("invalid bound course")
        discipline = course_block.get("discipline")
        subject = None
        if discipline:
            if discipline not in DisciplineVerdict.VALID_MAIN:
                raise ValueError("invalid course discipline")
            subject = DisciplineVerdict.normalize(
                discipline, source="course", sub=course_block.get("discipline_sub") or ""
            )
        course = Course(course_block["course_id"], course_block["canonical_name"], subject)
    messages = tuple(
        TurnMessage(m["role"], tuple(m["content"]) if isinstance(m["content"], list) else m["content"])
        for m in request["messages"]
    )
    index = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user"), None)
    if index is None:
        raise ValueError("turn has no user message")
    key = SessionKey(request["user"]["id"], request["session_id"])
    check_cancel(budget)
    materials = CourseMaterials(
        tuple(dict.fromkeys(request.get("knowledge_bases") or ())),
        tuple(dict.fromkeys(course_block.get("books") or ())) if course else (),
    )
    inputs = TurnInputs(
        session=key, turn_id=request["turn_id"], knowledge_level=knowledge,
        current_knowledge_point=current, interests_background=None,
        course=course, course_materials=materials, turn_text=messages[index].text,
        history=messages[:index],
    )
    grant = request.get("retrieval_grant") or None
    blocker: SearchBlocker | None = "missing_grant" if grant is None else None
    judgments = await _judge_turn(
        inputs, judge=judge, request_former=request_former,
        budget=budget, search_blocker=blocker,
    )
    return TurnModel(inputs, judgments, WriterInputs(None), RetrievalAccess(
        grant, request.get("workspace") or ""
    ), budget)


async def _judge_turn(
    inputs: TurnInputs,
    *,
    judge: JudgePort,
    request_former: RequestFormingPort,
    budget: DeadlineCancelSearchBudget,
    search_blocker: SearchBlocker | None = None,
) -> TurnJudgments:
    """Private semantic orchestration with independent typed failure results.

    Request forming consumes raw text/recent context/course/materials.
    JEV consumes these proposals and real navigation candidates: one batch chooses
    navigation, practice yes/no, explicit answer and validates each request's
    criteria. It never generates text or completes an open question.
    Unavailable navigation holds progress without attachment; unavailable practice
    yields requested=None/no event. Rejected criteria yield no matching request
    and a reason the reply can state. Forming failure alone uses flagged raw text and generic material types.
    Pure practice suppresses retrieval; mixed turns retain explanatory requests.
    No regex, name matching or word-list fallback is permitted.
    """
    generated = None
    try:
        generated = await await_budget(
            request_former.form_requests(RequestFormingInputs(
                inputs.turn_text, inputs.history[-RECENT_CONTEXT_MESSAGES:],
                inputs.course, inputs.course_materials,
            ), budget=budget),
            budget,
        )
        if not _valid_generation(generated):
            generated = None
        else:
            generated = tuple(drop_unknown_book_restriction(
                need, known_documents=inputs.course_materials.preferred_books,
            ) for need in generated)
    except Exception:  # noqa: BLE001 -- model-port failure is a typed fallback.
        # No exception text is logged: provider exceptions may contain private input.
        generated = None
    check_cancel(budget)
    level = inputs.knowledge_level
    points = {p.id: p.name for p in (level.prerequisites if level else ())}
    if level and level.previous:
        points.setdefault(level.previous.id, level.previous.name)
    current = inputs.current_knowledge_point
    if current:
        points[current.knowledge_point_id] = current.knowledge_point_name
    proposed = generated if generated is not None and search_blocker is None else ()
    questions = turn_judgment_questions(
        points, len(proposed),
    )
    state = json.dumps({
        "inputs": asdict(inputs),
        "valid_types": sorted(VALID_TYPES),
        "proposed_requests": [asdict(need) for need in proposed],
    }, ensure_ascii=False)
    result = None
    try:
        result = await await_budget(asyncio.to_thread(
            judge.score, state, questions, timeout=max(0.0, budget.deadline - time.monotonic()),
            cancel_event=budget.cancel_event, deadline=budget.deadline, max_state=max(4000, len(state)),
        ), budget)
    except Exception:  # noqa: BLE001 -- JEV failure cannot prevent an answer.
        result = None
    check_cancel(budget)
    answers = result.get("answers") if isinstance(result, dict) else None
    answers = answers if isinstance(answers, dict) else {}
    status = "uncertain" if answers else "unavailable"
    action = _choice(answers.get("navigation"), questions["navigation"]["criteria"])
    kp_id = None
    if action == "continue":
        kp_id = current.knowledge_point_id if current else None
    elif action in ("return", "new_topic"):
        picked = _choice(answers.get("knowledge_point"), questions.get("knowledge_point", {}).get("criteria", {}))
        kp_id = {f"kp_{i}": point_id for i, point_id in enumerate(points)}.get(picked)
        if kp_id is None:
            action = None
    navigation = NavigationResult("jev" if action else status, action, kp_id)
    requested = _yes_no(answers.get("practice"))
    practice = PracticeResult(
        "jev" if requested is not None else status, requested,
        inputs.turn_text if requested else None,
        _optional_choice(answers, questions, "question_type") if requested else None,
        _optional_choice(answers, questions, "difficulty") if requested else None,
        _yes_no(answers.get("explicit_answer")),
        _yes_no(answers.get("practice_only")) if requested is True else None,
    )
    reason = search_blocker
    if reason is not None:
        materials = RetrievalRequestsResult("unavailable", (), (), reason)
    elif practice.practice_only is True:
        materials = RetrievalRequestsResult("jev", (), (), None)
    elif time.monotonic() >= budget.deadline:
        materials = RetrievalRequestsResult("unavailable", (), (), "deadline_exceeded")
    elif generated is None:
        need = RetrievalRequest(inputs.turn_text, RequestCriteria(
            FALLBACK_CONTENT_TYPES, inputs.course_materials.preferred_books,
            inputs.course.subject if inputs.course else None,
        ), fallback=True)
        materials = RetrievalRequestsResult("fallback", (need,), (), None)
    else:
        valid_requests = []
        for i, need in enumerate(proposed):
            if (not valid_retrieval_request(need) or need.fallback
                    or not set(need.criteria.preferred_books) <= set(inputs.course_materials.preferred_books)
                    or _yes_no(answers.get(f"criteria_{i}")) is not True):
                continue
            restriction_answer = answers.get(f"restriction_{i}")
            # A tied yes/no score is not an explicit restriction confirmation.
            restriction_confirmed = (
                _yes_no(restriction_answer) is True and restriction_answer["noul"] > .5
            )
            drop_restriction = bool(need.criteria.restricted_books) and not restriction_confirmed
            valid_requests.append(replace(
                need, criteria=replace(
                    need.criteria,
                    restricted_books=() if drop_restriction else need.criteria.restricted_books,
                ),
                restriction_dropped=need.restriction_dropped or drop_restriction,
            ))
        valid = tuple(valid_requests)
        rejected = len(valid) != len(proposed)
        # Filtering restrictions may make proposals equal. Audit flags
        # must not create duplicate searches or disappear when requests merge.
        unique: dict[RetrievalRequest, RetrievalRequest] = {}
        for request in valid:
            key = replace(request, restriction_dropped=False)
            if key not in unique:
                unique[key] = request
            elif request.restriction_dropped:
                unique[key] = replace(unique[key], restriction_dropped=True)
        valid = tuple(unique.values())
        materials = RetrievalRequestsResult(
            ("uncertain" if answers else "unavailable") if rejected else "generated",
            valid[:MAX_RETRIEVAL_REQUESTS], valid[MAX_RETRIEVAL_REQUESTS:],
            ("jev_uncertain" if answers else "jev_unavailable") if rejected else None,
        )
    return TurnJudgments(navigation, materials, practice)


def retrieval_request(
    turn: TurnModel,
    need: RetrievalRequest,
    *,
    origin: Literal["retrieval_request", "planner_follow_up"],
) -> RetrievalSearchWire | RetrievalRefusal:
    """Adapt one RetrievalRequest to dt.retrieval_search.v5, reserving once.

    content -> query verbatim; material_kind -> material_kind; criteria.content_types -> intent.required_types;
    criteria.preferred_books -> prefer_document_keys (ranking weights only);
    criteria.discipline -> discipline. kb_names retains the incoming transport
    routing, independently of book preferences. Only nonempty confirmed
    criteria.restricted_books produces scope={"document_keys": exactly_those_books}.
    Empty restrictions omit scope entirely. Never page ranges, learner_hint,
    student facts, history, style or progress.
    The planner uses this same type for its one follow-up, intent_id="need_more".

    No grant, expired budget or unavailable initial criteria returns
    RetrievalRefusal with no reservation. Empty course books or KB lists
    do not block dispatch; empty preferred_books means no preference. A repeated
    planner follow-up returns need_more_ignored:already_used, retaining evidence.
    A practice-only turn refuses both origins without consuming any search slot.
    Cancellation propagates. ValueError is reserved for caller misuse: invalid
    criteria, duplicate/unadmitted initial request, initial cap overrun, or using
    deferred requests this turn. Deferred means later turns, not a fifth slot.
    Planner follow-ups may be independently formed even when initial forming used
    fallback; their content and criteria remain the planner's responsibility.
    Unknown restrictions are cleared in full, never intersected. A planner follow-up
    may retain only a whole book set already explicitly confirmed by this turn's
    JEV batch; otherwise clear and flag it rather than inferring intent locally.
    Normalized requests, including restriction_dropped, are readable from
    budget.reserved_requests after reservation; flags never enter the evidence wire.
    Only this function reserves; accepted dispatch failures still consume the slot.
    This adapter performs no I/O and leaves evidence selection to the planner.
    """
    check_cancel(turn.budget)
    if origin not in ("retrieval_request", "planner_follow_up"):
        raise ValueError("unknown retrieval origin")
    if turn.judgments.practice.practice_only is True:
        return RetrievalRefusal("practice_only", "practice_only:no_retrieval")
    # A second planner supplement is ignored even if its new payload is unusable.
    if origin == "planner_follow_up" and turn.budget._follow_up_used:
        return RetrievalRefusal("planner_follow_up_exhausted", "need_more_ignored:already_used")
    result = turn.judgments.retrieval_requests
    reason = (
        "missing_grant" if not turn.access.grant else
        "deadline_exceeded" if time.monotonic() >= turn.budget.deadline else
        result.unavailable_reason if origin == "retrieval_request" and not result.requests else None
    )
    if reason:
        return _refusal(reason, need)
    if not valid_retrieval_request(need):
        raise ValueError("invalid retrieval request")
    if origin == "retrieval_request" and need not in result.requests:
        raise ValueError("initial need was not admitted (deferred belongs to later turns)")
    if need in result.deferred:
        raise ValueError("deferred needs cannot use this turn's follow-up")
    if need.fallback and (
        result.status != "fallback" or need not in result.requests
        or need.content != turn.inputs.turn_text
    ):
        raise ValueError("unapproved raw-text fallback")
    normalized = drop_unknown_book_restriction(
        need, known_documents=turn.inputs.course_materials.preferred_books,
    )
    if normalized.criteria.restricted_books and not any(
        set(candidate.criteria.restricted_books) == set(normalized.criteria.restricted_books)
        for candidate in result.requests
    ):
        normalized = replace(
            normalized, criteria=replace(normalized.criteria, restricted_books=()),
            restriction_dropped=True,
        )
    reservation = turn.budget._reserve(origin, request=need, normalized_request=normalized)
    if reservation == "planner_follow_up_exhausted":
        return RetrievalRefusal("planner_follow_up_exhausted", "need_more_ignored:already_used")
    wire: RetrievalSearchWire = {
        "schema_version": "dt.retrieval_search.v5", "grant": turn.access.grant,
        "user_id": turn.inputs.session.user_id, "turn_id": turn.inputs.turn_id,
        "workspace": turn.access.workspace,
        "kb_names": list(turn.inputs.course_materials.knowledge_bases),
        "query": need.content, "material_kind": need.material_kind,
        "intent": {
            "intent_id": (PLANNER_FOLLOW_UP_INTENT_ID if origin == "planner_follow_up"
                          else "request_forming"),
            "intent_text": need.content, "required_types": list(need.criteria.content_types),
        },
        "prefer_document_keys": list(need.criteria.preferred_books),
        "discipline": need.criteria.discipline.to_wire() if need.criteria.discipline else None,
    }
    if normalized.criteria.restricted_books:
        wire["scope"] = {"document_keys": list(normalized.criteria.restricted_books)}
    return wire


def academic_outputs(
    turn: TurnModel,
    *,
    practice_request: Mapping[str, Any] | None = None,
    learning_events: Sequence[Mapping[str, Any]] = (),
) -> AcademicOutputs:
    """Adapt navigation and planner-produced events to existing academic outputs.

    Input events/data must satisfy tm.practice_request.v1 / tm.learning_event.v3;
    use the existing validators and relays, without extra envelope/payload fields.
    Return at most one practice_request (and only if requested=True), carrying the
    completed requirements; unknown required type/topic must be resolved by planning
    or clarification before emission. No inferred difficulty from mastery_tier.

    navigation is the typed internal result for attribution: off_syllabus/unknown
    yields no outline-node attachment, including practice_request.knowledge_point_id
    and learning_event.kp_id. Omit those optional keys; never fall back to current.
    continue uses supplied current, return/next use a real JEV-selected id; academic
    affairs alone records/advances its current point. No new navigation wire field
    is emitted. Learning events describe only supplied, actually completed activity.
    Existing relay declarations, event caps and answer-free constraints still apply.
    Reject inconsistent attachment or unrequested practice with ValueError.
    """
    navigation = turn.judgments.navigation
    kp_id = navigation.knowledge_point_id if (
        navigation.status == "jev" and navigation.action not in (None, "off_syllabus")
    ) else None

    def attach(data: Mapping[str, Any], key: str) -> dict[str, Any]:
        out = {k: v for k, v in data.items() if v is not None}
        if out.get(key) and out[key] != kp_id:
            raise ValueError("event attachment conflicts with navigation")
        out.pop(key, None)
        if kp_id is not None:
            out[key] = kp_id
        return out

    practice = None
    if practice_request is not None:
        verdict = turn.judgments.practice
        if verdict.requested is not True or not verdict.requirements:
            raise ValueError("unrequested or unresolved practice request")
        practice = attach(practice_request, "knowledge_point_id")
        practice["requirements"] = verdict.requirements
        if carries_practice_answer(practice):
            raise ValueError("practice_request must not carry an answer")
        practice = PracticeRequestData.model_validate(practice).model_dump(
            exclude_unset=True, exclude_none=True
        )
    if len(learning_events) > MAX_EVENTS_PER_TURN:
        raise ValueError("learning event cap exceeded")
    # The edge retains declaration checks, envelopes and buffering; only shared
    # plugin-owned validators are used here, with no event emission.
    events = []
    for event in learning_events:
        if set(event) - set(PIPE_KEYS):
            raise ValueError("learning event must contain data only, not an envelope")
        data = attach(event, "kp_id")
        learning_event_wire(
            data, session_id=turn.inputs.session.session_id, turn_id=turn.inputs.turn_id,
            course_id=turn.inputs.course.id if turn.inputs.course else "",
            seq=len(events), created_at=time.time(),
        )
        events.append(data)
    return AcademicOutputs(navigation, practice, tuple(events))


def _knowledge(metadata: Mapping[str, Any], snapshot: Any) -> tuple[
    KnowledgeLevel | None, CurrentKnowledgePoint | None
]:
    """Reject an invalid snapshot v3 (the edge already failed the turn), then whitelist its facts."""
    if snapshot is None:
        return None, None
    if SnapshotChecker.errors(dict(metadata)):
        raise ValueError("invalid mastery snapshot")
    snap = SnapshotChecker.parse(snapshot)
    if snap is None or snap.status != "ready":
        return None, None

    def mastery(fact: Any) -> MasteryFacts:
        return MasteryFacts(fact.level, fact.status)

    def turn(row: Any) -> ExplanationTurnFacts:
        return ExplanationTurnFacts(row.turn_id, row.session_id, row.at, row.relation, row.coverage,
                                    row.learner_said, row.taught)

    level = KnowledgeLevel(
        tuple(KnowledgePointFacts(p.kp_id, p.name, p.learning_objective, p.explanation_state, mastery(p.mastery))
              for p in snap.prerequisites or ()),
        PreviousKnowledgePoint(snap.previous.kp_id, snap.previous.name, snap.previous.learning_objective,
                               turn(snap.previous.last_turn) if snap.previous.last_turn else None)
        if snap.previous else None,
    )
    raw = snap.current
    current = None if raw is None else CurrentKnowledgePoint(
        snap.module_id, snap.module_title, raw.kp_id, raw.name, raw.learning_objective,
        raw.explanation_state, mastery(raw.mastery), tuple(turn(t) for t in raw.recent_turns),
    )
    return level, current


def _valid_generation(result: Any) -> bool:
    """Reject duplicate model values as a whole-call fallback, not caller misuse."""
    return (
        isinstance(result, tuple)
        and all(valid_retrieval_request(n) and not n.fallback for n in result)
        and all(value not in result[:i] for i, value in enumerate(result))
    )


def _yes_no(answer: Any) -> bool | None:
    if not isinstance(answer, Mapping):
        return None
    p = answer.get("noul")
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 <= p <= 1:
        return None
    return p >= 0.5


def _choice(answer: Any, options: Mapping[str, Any]) -> str | None:
    """Accept only real closed-set keys and finite, unambiguous confidence."""
    if not isinstance(answer, Mapping):
        return None
    probabilities = answer.get("probabilities")
    if isinstance(probabilities, Mapping) and probabilities:
        if any(k not in options or isinstance(v, bool) or not isinstance(v, (int, float))
               or not math.isfinite(v) or not 0 <= v <= 1 for k, v in probabilities.items()):
            return None
        ordered = sorted(probabilities, key=probabilities.get, reverse=True)
        key = ordered[0]
        runner_up = probabilities[ordered[1]] if len(ordered) > 1 else 0
        return key if probabilities[key] >= 0.5 and probabilities[key] - runner_up >= 0.1 else None
    key, confidence = answer.get("choice"), answer.get("confidence")
    if (not isinstance(key, str) or key not in options or isinstance(confidence, bool)
            or not isinstance(confidence, (int, float)) or not math.isfinite(confidence)):
        return None
    return key if 0.5 <= confidence <= 1 else None


def _optional_choice(answers: Mapping[str, Any], questions: Mapping[str, Any], key: str) -> str | None:
    picked = _choice(answers.get(key), questions[key]["criteria"])
    return None if picked == "unknown" else picked


def _refusal(reason: Any, need: RetrievalRequest) -> RetrievalRefusal:
    return RetrievalRefusal(
        reason, f"本轮未取得“{need.content}”的课程资料（{reason}）；请明说缺少这方面材料，"
                "再凭自身知识讲解并注明依据。",
    )
