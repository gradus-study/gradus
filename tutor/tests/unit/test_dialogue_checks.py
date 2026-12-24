"""Code checks C1–C10 on a dialogue writer reply (pure, no model calls)."""

import pytest

from tm.services import dialogue_checks as dc
from tm.services import dialogue_planner as dp

BASE = {
    "reading": "s", "point": "p", "shape": "short explanation", "point_closed": "", "handoff": "none",
    "content_notes": "采样定理", "question_goal": "问学生 8 kHz 采样时最高能表示多少频率",
}


def plan(**changes):
    raw = dict(BASE)
    raw.update(changes)
    result = dp.validate_plan(raw)
    assert isinstance(result, dp.TurnPlan), result
    return result


ASKS = plan()
NO_QUESTION = plan(question_goal="none", content_notes="直接答")
GOOD = "采样频率要大于信号最高频率的两倍，这就是采样定理。按这个说法，$f_s=8$ kHz 时最高能表示多少？"


def codes(findings):
    return [(f.check, f.code) for f in findings]


def test_a_good_reply_has_no_findings():
    assert dc.run_checks(ASKS, GOOD) == []


# ── C1 ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["我笔记里写的是两倍", "按我的计划里，下周学 DFT",
                                  "CT 扫描的层厚是多少", "OCR 模型怎么训练",
                                  "搜索引擎的检索结果怎么排序"])
def test_leaves_student_words_alone(text):
    assert dc.check_internal_words(text) == []


def test_internal_words():
    findings = dc.check_internal_words("按规划器的底稿，下一步讲采样。")
    assert codes(findings) == [("C1", "internal_word")]
    assert findings[0].detail == "底稿,规划器" and findings[0].action == "log"
    assert dc.check_internal_words(GOOD) == []


def test_flags_remarks_about_our_copy_of_a_source():
    findings = dc.check_internal_words("图中的电阻记作 $R$（扫描文本里显示成 $\\mathcal R$）。")
    assert codes(findings) == [("C1", "internal_word")]
    assert findings[0].detail == "扫描文本" and findings[0].action == "log"


# ── C2 ────────────────────────────────────────────────────────────────────────────


def test_html_entities_are_repaired():
    reply = "当 $f_s &gt; 2f_{max}$ 且 $a&lt;b$ 时 &amp; 成立"
    findings = dc.check_math_markup(reply)
    assert codes(findings) == [("C2", "html_entity")]
    assert findings[0].action == "repair" and not findings[0].blocking
    fixed = dc.restore_entities(reply)
    assert fixed == "当 $f_s > 2f_{max}$ 且 $a<b$ 时 & 成立"
    assert dc.restore_entities(fixed) == fixed
    assert dc.check_math_markup(fixed) == []
    # Only the escapes the writer copies; other entities stay as written.
    assert dc.restore_entities("&nbsp;&copy;") == "&nbsp;&copy;"


def test_unpaired_dollar():
    assert codes(dc.check_math_markup("当 $f_s 大于两倍时")) == [("C2", "unpaired_dollar")]
    assert dc.check_math_markup("$$x[n]$$ 和 $a$，价格 \\$5") == []


# ── C3 ────────────────────────────────────────────────────────────────────────────


def test_two_questions_in_the_last_paragraph():
    reply = "先看一个例子。\n采样会丢什么？丢掉的还能找回来吗？"
    assert dc.metrics(ASKS, reply)["last_paragraph_question_marks"] == 2
    assert dc.run_checks(ASKS, reply) == []


def test_missing_question_when_the_plan_has_an_intent():
    assert dc.run_checks(ASKS, "采样定理说要大于两倍。") == []
    assert dc.metrics(ASKS, "那最高能表示多少？）")["ends_with_question"]


def test_question_without_intent():
    assert dc.run_checks(NO_QUESTION, "答案是 4 kHz。你明白为什么吗？") == []
    assert dc.run_checks(NO_QUESTION, "答案是 4 kHz。") == []


@pytest.mark.parametrize("reply", ["其他频率分量要怎么处理？", "别的采样率需要多高？"])
def test_subject_questions_starting_with_other_are_questions(reply):
    assert dc.ends_with_question(reply)
    assert dc.run_checks(NO_QUESTION, reply) == []


@pytest.mark.parametrize("reply", ["还有哪里想再看看？", "还有什么想问的吗？", "其他地方需要再讲讲吗？"])
def test_open_invitations(reply):
    assert not dc.ends_with_question(reply)


def test_open_invitation_is_not_a_question():
    wrap = plan(question_goal="none", point_closed="学生说出了答案", content_notes="确认")
    assert dc.run_checks(wrap, "对，就是采样那一步。还有哪里想再看看？") == []


def test_question_marks_inside_math_do_not_count():
    assert dc.metrics(ASKS, "设 $a?b$，那最高能表示多少？")["last_paragraph_question_marks"] == 1


# ── C4 ────────────────────────────────────────────────────────────────────────────


def test_numbers_are_recorded_over_four():
    findings = dc.check_numbers("取 1、2、3、4、5 五个样本。")
    assert codes(findings) == [("C4", "many_numbers")]
    assert findings[0].severity == "info" and findings[0].action == "log"
    assert dc.check_numbers("取 1、2、3、4 四个样本。") == []
    assert dc.count_numbers("$x_1+y_{12}+2^{10}$ 和 x2、\\frac12") == 1  # only the base 2


# ── C5 ────────────────────────────────────────────────────────────────────────────


def test_math_and_whitespace_do_not_count():
    probe = plan(content_notes="none")
    reply = "字" * 80 + " \n $x[n]=\\sum_k a_k$ $$X[k]=\\sum_n x[n]$$"
    assert dc.metrics(probe, reply)["prose_len"] == 80
    assert dc.run_checks(probe, reply) == []


# ── C6 / C7 ───────────────────────────────────────────────────────────────────────

HISTORY = [{"role": "assistant", "content": "设采样频率为 $f_s$。"}]


def test_new_symbols_over_three():
    reply = "写成 $x[n]=A\\cos(\\omega n)$，其中 $\\omega=2\\pi f/f_s$ 是 $\\Omega$。"
    fresh = dc.new_symbols(reply, HISTORY)
    assert "f_s" not in fresh and "\\pi" not in fresh and "\\cos" not in fresh
    assert codes(dc.check_new_symbols(reply, HISTORY)) == [("C6", "many_new_symbols")]
    assert dc.check_new_symbols("用 $f_s$ 和 $N$。", HISTORY) == []


def test_counts_the_latest_student_message_as_prior():
    reply = "写成 $x[n]=A\\cos(\\omega n)$。"
    assert dc.new_symbols(reply, [], "我写的是 $x[n]$ 和 $A$") == ["\\omega"]
    assert codes(dc.run_checks(ASKS, reply + "那呢？", user_text="$x[n]$, $A$, $\\omega$")) == []


def test_set_comparison_not_substrings():
    # "f" was never used on its own; "f_s" was. A substring test would call "f" old.
    assert dc.new_symbols("取 $f$。", HISTORY) == ["f"]
    assert dc.new_symbols("取 $f_{s}$。", HISTORY) == []


def test_ignores_text_arguments_and_operators():
    reply = ("$\\text{Hz}$、$\\mathrm{dB}$、$\\operatorname{Re}$、"
             "$a \\leq b \\times c \\approx \\sqrt{2} \\Rightarrow \\log \\max \\cdots$")
    assert dc.new_symbols(reply) == ["a", "b", "c"]
    assert dc.symbols("\\frac{f}{f_s}") == ["f", "f_s"]
    assert dc.symbols("\\sum_n x_n \\omega_c") == ["x_n", "\\omega_c"]


def test_symbols_off_the_table():
    table = {"x[n]", "f;\\ \\omega = 2\\pi f"}
    assert codes(dc.check_off_table("令 $\\Omega_c$ 为截止频率。", HISTORY, table)) == [
        ("C7", "off_table_symbol")]
    assert dc.check_off_table("令 $x[n]$ 中的 $\\omega$ 为角频率。", HISTORY, table) == []
    assert dc.check_off_table("令 $\\Omega_c$ 为截止频率。", HISTORY, ()) == []


# ── C8 / C9 ───────────────────────────────────────────────────────────────────────


def test_pleasantries():
    findings = dc.check_pleasantries("好问题！综上所述，采样要够快。")
    assert codes(findings) == [("C8", "pleasantry")] and findings[0].detail == "好问题,综上所述"
    assert dc.check_pleasantries(GOOD) == []


def test_empty_reply_retries_and_stops_other_checks():
    assert codes(dc.run_checks(ASKS, "  \n")) == [("C9", "empty_reply")]
    finding = dc.check_empty("")[0]
    assert finding.action == "retry" and finding.severity == "error" and finding.blocking
    assert dc.check_empty(GOOD) == []


# ── C10 ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("reply", [
    "所以 h<1/L 并不限制区间。那么 h<1/L 会不会限制区间？",
    "所以 $h<1/L$ 并不限制区间。那么 $h<1/L$ 会不会限制区间？",
    "所以结果是 42。那么结果是 42 吗？",
    "所以结果是 3.14。那么结果是 3.14 吗？",
])
def test_repeated_questions_are_neither_judged_nor_logged(reply):
    findings = dc.run_checks(ASKS, reply)
    assert findings == []


@pytest.mark.parametrize("reply", [
    "取 h<1/L 时结果是 2。那么 h<1/L 时结果是 3 吗？",
    "所以 h<1/L 并不限制区间。那么 h<2/L 会不会限制区间？",
    "所以 h<1/L 并不限制区间。",
    "h<1/L 会不会限制区间？那么 h<1/L 会不会限制区间？",
    "取 x=2 时温度是 30。那么 x=2 时速度是多少？",
    "取 12 时结果成立。那么取 2 时结果成立吗？",
    "结果是 42 [1]。那么结果是 1 吗？",
    "所以 h<1/L 并不限制区间。那么为什么 h<1/L 不限制区间？",
    "？",
])
def test_leaves_variants_and_unanswered_questions_alone(reply):
    assert dc.run_checks(ASKS, reply, source_ids=(1,)) == []


# ── citations ─────────────────────────────────────────────────────────────────────


def test_citations_must_match_a_source():
    assert dc.check_citations("采样定理 [1]，见 [1, 2]。", (1, 2)) == []
    findings = dc.check_citations("采样定理 [3]。", (1, 2))
    assert codes(findings) == [("CIT", "unknown_citation")]
    assert codes(dc.check_citations("采样定理 [1]。", ())) == [("CIT", "unknown_citation")]
    assert dc.check_citations("序列 $x[1]$ 的值", ()) == []


def test_an_interval_or_a_list_is_not_an_unknown_citation():
    assert dc.run_checks(ASKS, "在 [0, 1] 上取 [3, 1, 2] 吗？", source_ids=(1,)) == []


def test_omitted_source_ids_are_not_citable():
    assert codes(dc.check_citations("见 [2]。", (1, 3))) == [("CIT", "unknown_citation")]


@pytest.mark.parametrize("text", ["序列 x[0] 和 X[1] 的值", "取 f_s[2] 与 a][3]"])
def test_indexing_outside_math_is_not_a_citation(text):
    assert dc.check_citations(text, ()) == []


def test_does_not_count_citation_marks():
    assert dc.count_numbers("采样定理 [1]，见 [2, 3]。") == 0
    assert dc.count_numbers("x[0] 和 3") == 2


def test_run_checks_orders_findings_and_counts_sources():
    reply = "好问题！按底稿 &lt; 说 [2]。" + "字" * 400
    found = codes(dc.run_checks(ASKS, reply, source_ids=(1,)))
    assert found == [("C1", "internal_word"), ("C2", "html_entity"), ("CIT", "unknown_citation")]


def test_metrics_counts_only():
    values = dc.metrics(ASKS, GOOD, history=HISTORY, table_writings={"f_{s}"})
    assert values["ends_with_question"] is True and "length_cap" not in values
    assert values["numbers"] == 1 and values["new_symbols"] == 0
    assert values["off_table_symbols"] == 0
    assert dc.metrics(ASKS, GOOD)["off_table_symbols"] is None


@pytest.mark.parametrize("reply", [
    "不对：$f$ 与 $f+f_s$ 的样本相同，\n$$x[n]=\\cos\\left(2\\pi \\frac{f}{f_s} n\\right)$$\n那 $9$ kHz 像哪个频率？",
    "对。$\\omega=2\\pi f$，所以 $\\omega$ 越大转得越快。那 $\\omega=\\pi$ 时每个样本转多少？",
])
def test_latex_replies_pass(reply):
    assert dc.run_checks(ASKS, reply, history=HISTORY) == []


def test_compares_table_tokens_as_a_set():
    # "\\Omega_c" contains no table token; "\\omega" is in a writing but not as a substring test.
    table = {"\\omega_c", "X(e^{j\\omega})"}
    assert dc.table_symbols(table) == {"\\omega_c", "X", "e", "j", "\\omega"}
    assert codes(dc.check_off_table("令 $\\Omega$ 为截止。", HISTORY, table)) == [
        ("C7", "off_table_symbol")]
    assert dc.check_off_table("令 $\\omega_c$ 为截止。", HISTORY, table) == []


def test_restore_entities_is_one_pass():
    assert dc.restore_entities("&amp;lt;") == "&lt;"


def test_teaching_metrics_never_trigger_action():
    text = "好问题！\n## 比较\n- 取 1、2、3、4、5。\n" + "字" * 800 + "\n你明白了吗？还有呢？"
    assert dc.run_checks(ASKS, text) == []
    assert dc.metrics(ASKS, text)["numbers"] == 5
    assert dc.metrics(ASKS, text)["prose_len"] > 800
    assert dc.metrics(ASKS, text)["pleasantries"] == 1
    assert dc.metrics(ASKS, text + "好问题！")["pleasantries"] == 1  # distinct phrase hits


def test_evaluation_counts_survive_without_returning_teaching_findings():
    text = "好问题，综上所述，取 $a+b+c+d+e$ 和 1、2、3、4、5。"
    values = dc.metrics(ASKS, text, table_writings={"x"})
    assert values["numbers"] == 5
    assert values["new_symbols"] == values["off_table_symbols"] == 5
    assert values["pleasantries"] == 2
    assert dc.metrics(ASKS, "一个普通回答。")["pleasantries"] == 0
    assert dc.run_checks(ASKS, text) == []
