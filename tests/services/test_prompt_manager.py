# Modified by the Gradus project, 2026.
"""Prompt manager path resolution tests."""

from __future__ import annotations

from deeptutor.services.prompt import get_prompt_manager


def test_prompt_manager_loads_prompts_from_deeptutor_tree() -> None:
    manager = get_prompt_manager()
    manager.clear_cache()

    prompts = manager.load_prompts(
        module_name="chat",
        agent_name="agentic_chat",
        language="en",
    )

    assert "general" in prompts


def test_load_prompts_always_returns_english_regardless_of_language() -> None:
    manager = get_prompt_manager()
    manager.clear_cache()

    en_prompts = manager.load_prompts("chat", "agentic_chat", language="en")
    zh_prompts = manager.load_prompts("chat", "agentic_chat", language="zh")
    ja_prompts = manager.load_prompts("chat", "agentic_chat", language="ja")

    assert zh_prompts == en_prompts
    assert ja_prompts == en_prompts


def test_load_ui_strings_localizes_zh_and_falls_back_to_en() -> None:
    manager = get_prompt_manager()
    manager.clear_cache()

    zh_ui = manager.load_ui_strings("chat", "agentic_chat", language="zh")
    zh_tw_ui = manager.load_ui_strings("chat", "agentic_chat", language="zh-tw")
    en_ui = manager.load_ui_strings("chat", "agentic_chat", language="en")
    ja_ui = manager.load_ui_strings("chat", "agentic_chat", language="ja")

    assert set(zh_ui.keys()) <= {"status", "notices", "labels"}
    assert "labels" in zh_ui and zh_ui["labels"]
    assert zh_ui != en_ui
    assert zh_tw_ui == zh_ui
    assert ja_ui == en_ui


def test_load_ui_strings_includes_localized_labels() -> None:
    manager = get_prompt_manager()
    manager.clear_cache()

    for module_name, agent_name, expected in (
        ("chat", "agentic_chat", ("exploring", "探索")),
        ("research", "pipeline", ("rephrase", "澄清主题")),
    ):
        zh_ui = manager.load_ui_strings(module_name, agent_name, language="zh")
        ja_ui = manager.load_ui_strings(module_name, agent_name, language="ja")
        en_ui = manager.load_ui_strings(module_name, agent_name, language="en")

        key, zh_label = expected
        assert zh_ui["labels"][key] == zh_label
        assert ja_ui == en_ui
        assert ja_ui["labels"][key] != zh_label


def test_load_ui_strings_localizes_mastery_notices() -> None:
    manager = get_prompt_manager()
    manager.clear_cache()

    zh_ui = manager.load_ui_strings("mastery", "mastery_loop", language="zh")
    en_ui = manager.load_ui_strings("mastery", "mastery_loop", language="en")
    ja_ui = manager.load_ui_strings("mastery", "mastery_loop", language="ja")

    for key in ("profile_not_saved",):
        assert zh_ui["notices"][key]
        assert en_ui["notices"][key]
        assert zh_ui["notices"][key] != en_ui["notices"][key]
    assert ja_ui == en_ui
