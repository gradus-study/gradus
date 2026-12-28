"""The dialogue writer's message building and streamed call (offline, fake gateway)."""

import asyncio

from plans import assumption, claim, line, teaching_plan
import pytest

from tm.infra.model_gateway import ModelGateway
from tm.infra.prompt_registry import PromptRegistry
from tm.infra.registry import ModelRegistry
from tm.services import dialogue_writer as dw
from tm.services.bridge import BridgeSource
from tm.services.dialogue_arms import EffectiveArm
from tm.services.teaching_plan import read_plan

PROMPTS = PromptRegistry()
ARM = EffectiveArm(arm="a", writer_model="chat-writer")

BASE = {
    "notes": "采样后 $f$ 与 $f+f_s$ 的样本相同；滤波器分不开",
    "asks": "问学生 $f_s=8$ kHz 时 9 kHz 看起来像哪个频率", "shape": "A short explanation",
}


def make_plan(**changes):
    return read_plan(teaching_plan(**{**BASE, **changes}))


HISTORY = [
    {"role": "user", "content": "为什么采样前要先滤波？fs 不够会怎样？"},
    {"role": "assistant", "content": "你觉得 $f_s$ 太低时，高频成分会去哪？"},
    {"role": "system", "content": "ignored"},
    {"role": "assistant", "content": ""},
]

SOURCE = BridgeSource(title="信号与系统", locator_kind="page", page=12, section=None,
                      chunk_type="定义", score=2.1, chunk_id="c1", block_ids=(),
                      text="采样定理：$f_s>2f_{max}$ 时可以无失真恢复。")
NOTATION = dw.CourseNotation(table="# Course notation\n信号与系统：$x[n]$ 离散时间信号",
                             writings=frozenset({"x[n]"}))


def build(plan=None, history=HISTORY, user_text="后面用数字滤波器滤掉就行吧", sources=(),
          notation=NOTATION, **kwargs):
    return dw.build_writer_messages(plan or make_plan(), history, user_text, sources, notation,
                                    ARM, prompts=PROMPTS, **kwargs)


# ── message building ──────────────────────────────────────────────────────────────


def block_of(system, tag):
    """The body of the data block ``<tag>`` (the writer prompt itself mentions the tag names)."""
    start = system.rindex("\n<%s>\n" % tag) + len(tag) + 4
    return "\n" + system[start:system.index("</%s>" % tag, start)]


def test_system_starts_with_the_writer_prompt_and_conversation_follows():
    request = build()
    assert request.system.startswith(PROMPTS.get(dw.SYSTEM_ASSET).strip())
    assert [m["role"] for m in request.messages] == ["system", "user", "assistant", "user"]
    assert request.messages[-1]["content"] == "后面用数字滤波器滤掉就行吧"
    assert request.messages[0]["content"] == request.system


def test_without_sources_there_is_no_addendum_and_no_sources_block():
    request = build()
    assert "\n<sources>\n" not in request.system
    assert request.sources == "" and request.source_count == 0


def test_with_sources_the_addendum_and_numbered_sources_are_added_in_order():
    request = build(sources=[SOURCE, SOURCE], reply_language="zh-TW")
    assert "<sources_input>" in request.system
    order = [request.system.rindex(mark) for mark in (
        "\n<reply_language>zh-TW</reply_language>", "\n<voice_card>\n",
        "\n<notation_context>\n", "\n<turn_plan>\n", "\n<sources>\n")]
    assert order == sorted(order)
    assert request.system.endswith("</sources>")
    assert request.source_count == 2
    assert '<source id="1" locator="信号与系统, p.12">' in request.sources
    assert '<source id="2"' in request.sources
    # Source text is XML-escaped.
    assert "$f_s&gt;2f_{max}$" in request.sources


def test_default_voice_is_always_attached_and_unknown_id_falls_back():
    card = PROMPTS.get(dw.DEFAULT_VOICE_ASSET).strip()
    assert block_of(build().system, "voice_card").strip() == card
    assert dw.voice_card("not-selected", prompts=PROMPTS) == card
    assert "<!--" not in card
    assert build(history=[]).system.count("\n<voice_card>\n") == 1


def test_empty_language_has_no_runtime_tag():
    system = build(reply_language="").system[len(PROMPTS.get(dw.SYSTEM_ASSET).strip()):]
    assert "<reply_language>" not in system


def test_reply_language_is_xml_escaped_without_translating_the_code():
    system = build(reply_language="x<&").system
    assert "\n<reply_language>x&lt;&amp;</reply_language>" in system


def test_sources_over_budget_keep_their_ids():
    long = BridgeSource(**{**SOURCE.__dict__, "text": "很长的段落。" * 3000})
    request = build(sources=[long, SOURCE], evidence_tokens=300)
    assert request.source_count == 2
    assert '<source id="2"' in request.sources
    assert build(sources=[SOURCE, SOURCE]).source_ids == (1, 2)


def test_source_ids_leave_out_omitted_sources():
    long = BridgeSource(**{**SOURCE.__dict__, "text": "很长的段落。" * 3000})
    request = build(sources=[SOURCE, long, SOURCE], evidence_tokens=40)
    assert 'status="omitted"' in request.sources
    omitted = {int(n) for n in __import__("re").findall(r'<source id="(\d+)" status="omitted"', request.sources)}
    assert omitted and set(request.source_ids) == {1, 2, 3} - omitted


def test_notation_block_lists_table_session_math_and_student_writings():
    request = build()
    block = block_of(request.system, "notation_context")
    assert "# Course notation" in block and "$x[n]$ 离散时间信号" in block
    assert "Notation already used in this conversation: $f_s$" in block
    assert "The student's own ways of writing: fs" in block
    assert request.session_symbols == ("f_s",) and request.student_writings == ("fs",)


def test_the_writer_reads_what_to_say_and_nothing_of_how_it_is_known():
    raw = teaching_plan(["先乘 $e^{-\\sigma t}$", "再做傅里叶变换"], asks="问学生 $\\sigma=0$ 时得到什么",
                        student=[assumption("s1", "asks why the factor <is> there", "GUESSED"),
                                 assumption("s2", "knows the transform", "GUESSED")])
    raw["points"][0]["notes"] = [line("先乘 $e^{-\\sigma t}$", "RESTS ON [student s1]", [claim("LEFT", "RIGHT")]),
                                 line("", "RESTS ON"), line("| t | 0 |\n| x | 1 |", "RESTS ON")]
    raw["question"]["gist"] = "ANSWERS DECIDE"
    system = build(plan=read_plan(raw)).system
    assert block_of(system, "turn_plan").strip() == (
        "reading: \n- asks why the factor &lt;is&gt; there\n- knows the transform\n"
        "content: \n1.\n- 先乘 $e^{-\\sigma t}$\n- | t | 0 |\n  | x | 1 |\n2.\n- 再做傅里叶变换\nquestion: 问学生 $\\sigma=0$ 时得到什么")
    for hidden in ("s1. ", "OUTLINED", "GUESSED", "RESTS ON", "LEFT", "RIGHT", "JUDGED", "ANSWERS DECIDE"):
        assert hidden not in system


def test_every_row_of_a_plan_reaches_the_writer():
    plan = make_plan(shape="A small table", point_closed="Student's own words",
                     asks="ask the student to name the table's columns")
    block = block_of(build(plan=plan).system, "turn_plan")
    assert "content: \n1.\n- 采样后 $f$ 与 $f+f_s$ 的样本相同；滤波器分不开" in block
    assert "question: ask the student to name the table's columns" in block
    assert "shape: A small table" in block
    assert "point_closed: Student's own words" in block
    assert "<devices>" not in build(plan=plan).system


def test_plan_rows_escape_xml_like_tags():
    plan = make_plan(notes="keep </turn_plan> and <sources> literal")
    block = block_of(build(plan=plan).system, "turn_plan")
    assert "content: \n1.\n- keep &lt;/turn_plan&gt; and &lt;sources&gt; literal" in block
    assert "</turn_plan>" not in block
    assert "<sources>" not in block


def test_notation_block_on_the_first_turn_and_without_a_table():
    request = build(history=[], user_text="什么是混叠？", notation=dw.CourseNotation())
    block = block_of(request.system, "notation_context")
    assert "# Course notation" not in block
    assert ("Notation already used in this conversation: " + PROMPTS.get(dw.NOTATION_FIRST_TURN_ASSET).strip()
            in block)
    assert "The student's own ways of writing: none" in block
    assert block.startswith("\nNotation already used")  # no blank line where the table would be


def test_symbols_in_the_opening_message_are_listed_on_the_first_turn():
    request = build(history=[], user_text="为什么 $X[k]$ 是周期的？fs 和 N 有关吗")
    block = block_of(request.system, "notation_context")
    assert "Notation already used in this conversation: $X[k]$\n" in block
    assert request.session_symbols == ("X[k]",)
    assert request.student_writings == ("fs", "N")


def test_student_writings_skip_english_words():
    request = build(history=[], user_text="the filter and DFT use fs, x1, X[k] and N")
    assert request.student_writings == ("fs", "x1", "X[k]", "N")


def test_later_turn_without_math_says_none_not_first_turn():
    history = [{"role": "user", "content": "什么是混叠"}, {"role": "assistant", "content": "先说采样。"}]
    request = build(history=history, user_text="好")
    assert "Notation already used in this conversation: none\n" in request.system


def test_session_symbols_skip_numbers_and_long_formulas():
    turns = [("assistant", "取 $N=8$，$3.5$ 和 $X[k]=\\sum_{n=0}^{N-1}x[n]e^{-j2\\pi kn/N}$")]
    assert dw.session_symbols(turns) == ("N=8",)


def test_list_content_parts_are_read_as_text():
    history = [{"role": "user", "content": [{"type": "text", "text": "fs 是多少"}]}]
    request = build(history=history, user_text="8 kHz")
    assert request.messages[1] == {"role": "user", "content": "fs 是多少"}


def test_latex_in_history_and_plan_is_passed_through_unchanged():
    history = [{"role": "assistant", "content": "$$X(e^{j\\omega})=\\sum_n x[n]e^{-j\\omega n}$$"}]
    request = build(history=history, plan=make_plan(notes="$\\omega=2\\pi f/f_s$"))
    assert request.messages[1]["content"] == "$$X(e^{j\\omega})=\\sum_n x[n]e^{-j\\omega n}$$"
    assert "content: \n1.\n- $\\omega=2\\pi f/f_s$" in request.system


def test_course_notation_reads_the_packaged_table():
    notation = dw.course_notation("", "engineering", "DFT 采样")
    assert notation.table.startswith(PROMPTS.get("notation/table_header").split("\n")[0])
    assert "x[n]" in notation.writings
    assert dw.course_notation("/nonexistent-runtime", "engineering").writings  # packaged fallback


# ── the writer call ────────────────────────────────────────────────────────────────

HANG = "hang"


def _registry():
    provider = {"p": {"base_url": "http://stub/v1", "api_key_fallback": "k"}}
    return ModelRegistry({
        "providers": provider,
        "generation": {"gen_reason": {"effort": "low", "temperature": 0.4, "max_tokens": 900},
                       "gen_thinking": {"thinking": {"on": False}, "effort": "high"}},
        "models": [
            {"id": "chat-writer", "provider": "p", "model": "chat-wire", "protocol": "chat",
             "generation": "gen_planner"},
            {"id": "resp-writer", "provider": "p", "model": "resp-wire"},
        ]})


class FakeGateway:
    """Scripted gateway: each call pops ``(text, error)`` or ``(text, error, usage, fields)``.

    Usage defaults to one small token pair per call; ``fields`` are what
    ``usage_log_fields`` reports for that call.
    """

    def __init__(self, replies):
        self.registry = _registry()
        self.replies = list(replies)
        self.calls = []
        self._pending = None
        self._fields = {"first_text_seconds": 0.25}

    def take_usage(self):
        value, self._pending = self._pending, None
        return value

    def usage_log_fields(self):
        return dict(self._fields)

    async def _next(self, name, args, kwargs):
        self.calls.append((name, args, kwargs))
        self._pending = {"prompt_tokens": 10, "completion_tokens": 3}
        reply = self.replies.pop(0)
        if reply == HANG:
            await asyncio.Event().wait()
        if isinstance(reply, Exception):
            raise reply
        if len(reply) == 4:
            text, error, self._pending, fields = reply
            self._fields = {"first_text_seconds": 0.25, **fields}
            return text, error
        return reply

    async def chat(self, *args, **kwargs):
        return await self._next("chat", args, kwargs)

    async def responses(self, *args, **kwargs):
        return await self._next("responses", args, kwargs)


def write(gateway, arm=ARM, **context):
    ctx = dw.WriterContext(gateway=gateway, **context)
    return asyncio.run(dw.write_turn(arm, build(), ctx))


def test_streams_on_the_registry_protocol_at_minimal_effort():
    gateway = FakeGateway([("  不对：混叠在采样时就发生了。  ", None)])
    result = write(gateway)
    assert isinstance(result, dw.WriterResult)
    assert result.text == "不对：混叠在采样时就发生了。"
    assert result.model == "chat-writer" and result.attempts == 1
    assert result.usage == {"prompt_tokens": 10, "completion_tokens": 3}
    assert result.first_text_seconds == 0.25
    name, args, kwargs = gateway.calls[0]
    assert name == "chat"
    base, key, model, messages, max_tokens, temperature, timeout, gen = args
    assert (base, model) == ("http://stub/v1", "chat-wire")
    assert messages == [dict(m) for m in build().messages]
    # The writer generation applies, except its effort: writers run at the lowest level.
    assert gen == {"effort": "minimal", "temperature": 0.4, "max_tokens": 900}
    assert (max_tokens, temperature, timeout) == (900, 0.4, 240.0)
    assert kwargs == {"stream": True, "first_token_timeout": 30.0, "stall_timeout": 45.0,
                      "call_timeout": 240.0}


def test_responses_protocol_and_default_model_and_disabled_deadlines():
    gateway = FakeGateway([("好。", None)])
    result = write(gateway, arm=EffectiveArm(arm=""),
                   default_model="resp-writer", generation="gen_thinking",
                   first_token_timeout=0, stall_timeout=-1)
    assert result.model == "resp-writer"
    name, args, kwargs = gateway.calls[0]
    assert name == "responses"
    assert args[7] == {"thinking": {"on": False}, "effort": "minimal"}
    assert kwargs == {"stream": True, "call_timeout": 240.0}
    assert args[4:6] == (2200, 0.5)  # context defaults when the generation has none


def test_planner_effort_scope_does_not_reach_the_writer():
    token = ModelGateway.planner_effort.set("high")
    try:
        seen = []

        class Probe(FakeGateway):
            async def chat(self, *args, **kwargs):
                seen.append(ModelGateway.planner_effort.get())
                return await super().chat(*args, **kwargs)

        write(Probe([("好。", None)]))
        assert seen == [None]
        assert ModelGateway.planner_effort.get() == "high"
    finally:
        ModelGateway.planner_effort.reset(token)


def test_empty_reply_is_retried_once():
    gateway = FakeGateway([("  ", None), ("第二次。", None)])
    result = write(gateway)
    assert result.text == "第二次。" and result.attempts == 2
    assert result.usage == {"prompt_tokens": 20, "completion_tokens": 6}


def test_two_empty_replies_fail():
    result = write(FakeGateway([("", None), ("", None)]))
    assert isinstance(result, dw.WriterFailure)
    assert result.reason == "empty_reply" and result.attempts == 2


@pytest.mark.parametrize("error", ["HTTP 400: bad request", "output_too_long: length",
                                   "content_filtered: policy"])
def test_other_gateway_errors_fail_without_retry(error):
    gateway = FakeGateway([("", error), ("unused", None)])
    result = write(gateway)
    assert isinstance(result, dw.WriterFailure)
    assert result.reason == "call_failed" and result.attempts == 1 and len(gateway.calls) == 1
    assert result.detail == error and result.retry_reason is None


@pytest.mark.parametrize("error,reason,detail", [
    ("first_text_timeout", "timeout", "first_text_timeout"),
    ("stall", "timeout", "stall"),
    ("slow_stream", "timeout", "slow_stream"),
    ("call_timeout", "timeout", "call_timeout"),
    ("stream_truncated: unfinished_part", "truncated", "unfinished_part"),
    ("stream_truncated: APIError", "truncated", "APIError"),
    ("content_filtered: refusal", "truncated", "refusal"),
])
def test_deadlines_and_truncation_codes_retry_once_without_streaming(error, reason, detail):
    gateway = FakeGateway([("", error), ("第二次完整。", None)])
    result = write(gateway)
    assert isinstance(result, dw.WriterResult)
    assert result.text == "第二次完整。" and result.attempts == 2 and result.retry_reason == detail
    first, second = gateway.calls
    assert first[2]["stream"] is True and "stall_timeout" in first[2]
    assert second[2] == {"stream": False, "call_timeout": 240.0}
    failed = write(FakeGateway([("", error), ("", error)]))
    assert isinstance(failed, dw.WriterFailure)
    assert (failed.reason, failed.detail, failed.attempts) == (reason, detail, 2)
    assert failed.retry_reason == detail


LOW_RATIO = ({"prompt_tokens": 10, "completion_tokens": 800, "reasoning_tokens": 0},
             {"visible_output_chars": 30})


def test_low_visible_ratio_is_retried():
    gateway = FakeGateway([("被截断的半句。", None, *LOW_RATIO), ("完整的回答。", None)])
    result = write(gateway)
    assert result.text == "完整的回答。" and result.retry_reason == "low_visible_ratio"
    assert gateway.calls[1][2]["stream"] is False


def test_open_ending_twice_delivers_the_longer_draft():
    # Two drafts flagged only by open_ending are
    # delivered (the longer one; the first on a tie) instead of failing the turn.
    cut = "采样之后，" + "频率为 f 和 f+fs 的两个正弦在每个采样时刻取到的值完全一样，" * 8 + "所以滤波器"
    longer = cut + "的截止频率"
    result = write(FakeGateway([(cut, None), (longer, None)]))
    assert isinstance(result, dw.WriterResult)
    assert (result.text, result.attempts, result.retry_reason) == (longer, 2, "open_ending")
    assert result.open_ending_delivered is True
    tie = write(FakeGateway([(cut, None), (cut[:-1] + "器", None)]))
    assert tie.text == cut and tie.open_ending_delivered is True


def test_open_ending_after_a_different_problem_still_fails():
    cut = "采样之后，" + "频率为 f 和 f+fs 的两个正弦在每个采样时刻取到的值完全一样，" * 8 + "所以滤波器"
    result = write(FakeGateway([("", "stall"), (cut, None)]))
    assert isinstance(result, dw.WriterFailure)
    assert (result.reason, result.detail, result.attempts) == ("truncated", "open_ending", 2)
    short = write(FakeGateway([("所以滤波器", None)]))
    assert short.text == "所以滤波器"  # under 200 characters the ending check does not apply


def test_mixed_retry_reports_the_second_problem():
    result = write(FakeGateway([("", "stall"), ("", None)]))
    assert (result.reason, result.retry_reason) == ("empty_reply", "stall")


def test_raised_exception_is_a_call_failure():
    result = write(FakeGateway([RuntimeError("boom")]))
    assert result.reason == "call_failed" and result.detail == "RuntimeError"


def test_budget_timeout():
    result = write(FakeGateway([HANG]), budget_seconds=0.05)
    assert isinstance(result, dw.WriterFailure)
    assert result.reason == "timeout" and result.usage == {"prompt_tokens": 10, "completion_tokens": 3}
    assert result.detail == "writer budget exhausted"


def test_raised_timeout_without_a_budget_is_not_called_a_budget():
    result = write(FakeGateway([TimeoutError()]))
    assert (result.reason, result.detail) == ("timeout", "writer call timed out")


def test_unregistered_or_missing_model_is_unavailable():
    assert write(FakeGateway([]), arm=EffectiveArm(arm="a",
                                                   writer_model="nope")).reason == "model_unavailable"
    result = write(FakeGateway([]), arm=EffectiveArm(arm=""))
    assert result.reason == "model_unavailable" and result.attempts == 0


def test_latex_reply_is_returned_unchanged():
    reply = "不对：$f$ 和 $f+f_s$ 的样本一样，\n$$x[n]=\\cos(2\\pi f n/f_s)$$\n那 9 kHz 像哪个频率？"
    assert write(FakeGateway([(reply, None)])).text == reply


@pytest.mark.parametrize("error", ["HTTP 529: 当前服务集群负载较高", "HTTP 500: busy",
                                   "HTTP 429: rate limited"])
def test_transient_upstream_error_is_retried_once(error, monkeypatch):
    monkeypatch.setattr(dw, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    gateway = FakeGateway([("", error), ("第二次。", None)])
    result = write(gateway)
    assert isinstance(result, dw.WriterResult)
    assert result.text == "第二次。" and result.attempts == 2
    assert result.retry_reason == error.split(":", 1)[0]


def test_transient_upstream_error_twice_fails(monkeypatch):
    monkeypatch.setattr(dw, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    gateway = FakeGateway([("", "HTTP 529: busy"), ("", "HTTP 529: busy"), ("unused", None)])
    result = write(gateway)
    assert isinstance(result, dw.WriterFailure)
    assert result.reason == "call_failed" and result.attempts == 2 and len(gateway.calls) == 2
