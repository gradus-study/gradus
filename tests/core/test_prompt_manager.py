#!/usr/bin/env python
# Modified by the Gradus project, 2026.
"""
Unit tests for the unified PromptManager.
"""

import pytest

from deeptutor.services.prompt import PromptManager, get_prompt_manager


class TestPromptManager:
    """Test cases for PromptManager."""

    def setup_method(self):
        """Reset singleton and cache before each test."""
        PromptManager._instance = None
        PromptManager._cache = {}

    def test_singleton_pattern(self):
        """Test that PromptManager uses singleton pattern."""
        pm1 = PromptManager()
        pm2 = PromptManager()
        assert pm1 is pm2

    def test_get_prompt_manager_returns_singleton(self):
        """Test that get_prompt_manager returns the same instance."""
        pm1 = get_prompt_manager()
        pm2 = get_prompt_manager()
        assert pm1 is pm2

    def test_load_prompts_research_module(self):
        """Test loading prompts for research module."""
        pm = get_prompt_manager()
        prompts = pm.load_prompts(
            module_name="research",
            agent_name="pipeline",
            language="en",
        )
        assert isinstance(prompts, dict)
        # pipeline.yaml carries one section per phase, each of which has
        # its own ``system`` body.
        assert (
            any(
                isinstance(prompts.get(phase), dict) and "system" in prompts[phase]
                for phase in ("rephrase", "decompose", "research_step", "report")
            )
            or prompts == {}
        )

    def test_load_prompts_chat_module(self):
        """Chat prompts must include the tool-routing system instructions."""
        pm = get_prompt_manager()
        prompts = pm.load_prompts(
            module_name="chat",
            agent_name="agentic_chat",
            language="en",
        )
        assert "tool-specific guidance" in prompts["loop"]["system"]

    def test_caching(self):
        """Test that prompts are cached after first load."""
        pm = get_prompt_manager()

        # First load
        prompts1 = pm.load_prompts("research", "pipeline", "en")

        # Second load should return cached version
        prompts2 = pm.load_prompts("research", "pipeline", "en")

        assert prompts1 is prompts2

    def test_get_prompt_helper(self):
        """Test the get_prompt helper method."""
        pm = get_prompt_manager()

        test_prompts = {
            "system": {
                "role": "You are a helpful assistant",
                "task": "Answer questions",
            },
            "simple_key": "Simple value",
        }

        # Test nested access
        role = pm.get_prompt(test_prompts, "system", "role")
        assert role == "You are a helpful assistant"

        # Test simple access (no field)
        simple = pm.get_prompt(test_prompts, "simple_key")
        assert simple == "Simple value"

        # Test fallback
        missing = pm.get_prompt(test_prompts, "nonexistent", "field", "fallback_value")
        assert missing == "fallback_value"

    def test_language_fallback(self):
        """Test language fallback chain."""
        pm = get_prompt_manager()

        # Even with a potentially missing language, should fallback
        prompts = pm.load_prompts("research", "pipeline", "zh")
        assert isinstance(prompts, dict)

    def test_reload_prompts(self):
        """Test force reload bypasses cache."""
        pm = get_prompt_manager()

        # Load and cache
        prompts1 = pm.load_prompts("research", "pipeline", "en")

        # Force reload
        prompts2 = pm.reload_prompts("research", "pipeline", "en")

        # They should be equal but not the same object
        assert prompts1 == prompts2
        # After reload, cache should have fresh entry
        cache_key = "research_pipeline_en"
        assert cache_key in pm._cache


class TestPromptManagerLanguages:
    """Test language handling."""

    def setup_method(self):
        PromptManager._instance = None
        PromptManager._cache = {}

    def test_english_prompts(self):
        """English chat prompts contain the general and loop instructions."""
        pm = get_prompt_manager()
        prompts = pm.load_prompts("chat", "agentic_chat", "en")
        assert prompts["general"]
        assert prompts["loop"]["system"]

    def test_chinese_prompts(self):
        """The compatibility language argument still loads chat instructions."""
        pm = get_prompt_manager()
        prompts = pm.load_prompts("chat", "agentic_chat", "zh")
        assert prompts["general"]
        assert prompts["loop"]["system"]

    def test_invalid_language_falls_back(self):
        """Test that invalid language code falls back gracefully."""
        pm = get_prompt_manager()
        # Should not raise, should fallback
        prompts = pm.load_prompts("research", "pipeline", "invalid")
        assert isinstance(prompts, dict)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
