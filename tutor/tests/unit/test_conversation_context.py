"""Conversation history and the shared 60% context guard."""

from tm.services.conversation_context import (
    ContextBudget,
    ConversationContext,
    TokenEstimate,
    context_window,
)


def test_I8_last_four_turns_before_the_current_message():
    msgs = []
    for i in range(6):
        msgs += [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": f"a{i}"}]
    msgs.append({"role": "user", "content": "now"})
    turns = ConversationContext.turns(msgs)
    assert [t["student"] for t in turns] == ["u2", "u3", "u4", "u5"]
    assert [t["teacher"] for t in turns] == ["a2", "a3", "a4", "a5"]
    assert "now" not in ConversationContext.render(turns)

def test_I8_guard_compresses_the_oldest_turn_first_then_drops_sources():
    turns = [{"student": "学生原话", "teacher": "第一行摘要\n" + "长" * 5000}] + [
        {"student": f"s{i}", "teacher": "t"} for i in range(3)]
    sources = ["源" * 1000 for _ in range(5)]
    t, s, _u, actions = ContextBudget.fit(turns, sources, "", "", window=128_000)
    assert actions == [] and s == sources                # fits: unchanged
    window = int((ContextBudget.PROMPT_RESERVE_TOKENS + 5600) / ContextBudget.SHARE)
    t, s, _u, actions = ContextBudget.fit(turns, sources, "", "", window=window)
    assert actions[0] == "compress_turn" and t[0]["student"] == "学生原话" and t[0]["teacher"] == "（摘要）第一行摘要"
    window = int((ContextBudget.PROMPT_RESERVE_TOKENS + 2500) / ContextBudget.SHARE)
    t, s, _u, actions = ContextBudget.fit(turns, sources, "", "", window=window)
    assert actions[0] == "compress_turn" and "drop_source" in actions and 1 <= len(s) < 5
    assert s == sources[: len(s)]                        # dropped from the end
    assert ContextBudget.window({"context_window": 32_000}) == 32_000
    assert ContextBudget.window(None) == ContextBudget.window({}) == 128_000

def test_T1_guard_clips_turns_and_the_current_message_when_still_over():
    turns = [{"student": "学" * 4000, "teacher": "t" * 10}, {"student": "问" * 4000, "teacher": "答" * 4000}]
    window = int((ContextBudget.PROMPT_RESERVE_TOKENS + 1500) / ContextBudget.SHARE)
    t, s, user, actions = ContextBudget.fit(turns, ["源" * 100], "现" * 6000, "", window=window)
    assert "compress_turn" in actions and "clip_text" in actions
    total = (ContextBudget.PROMPT_RESERVE_TOKENS + TokenEstimate.of(user)
             + TokenEstimate.of(ConversationContext.render(t)) + TokenEstimate.of("源" * 100))
    assert total <= int(window * ContextBudget.SHARE)
    assert user.startswith("现") and user.endswith("现") and ContextBudget.CUT_MARK in user

def test_T1_guard_reports_when_it_cannot_fit():
    t, s, user, actions = ContextBudget.fit([], ["源" * 50_000], "短", "", window=1000)
    assert actions[-1] == "over_budget"

def test_T1_guard_drops_sources_before_clipping():
    turns = [{"student": "s", "teacher": "t"}]
    sources = ["源" * 3000 for _ in range(4)]
    window = int((ContextBudget.PROMPT_RESERVE_TOKENS + 7000) / ContextBudget.SHARE)
    t, s, user, actions = ContextBudget.fit(turns, sources, "现在", "", window=window)
    assert "drop_source" in actions and "clip_text" not in actions and user == "现在" and len(s) == 2

def test_T1_window_is_the_smaller_of_planner_and_writer():
    class Reg:
        def resolve_model(self, mid):
            return {"context_window": {"p": 200_000, "w": 32_000}[mid]}

    class Owner:
        _reg_obj = Reg()

        def _planner_id(self, valves, complexity):
            return "p"

        def _complexity(self, action):
            return "simple"


    assert context_window(Owner(), None, writer_id="w") == 32_000
    assert context_window(Owner(), None) == 200_000
