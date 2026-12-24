#!/usr/bin/env python
# Modified by the Gradus project, 2026.
"""
Unified Prompt Manager - Single source of truth for all prompt loading.
Supports multi-language, caching, and language fallbacks.
"""

from pathlib import Path
import re
from typing import Any

import yaml

from deeptutor.runtime.home import PACKAGE_ROOT
from deeptutor.services.config import parse_language


class PromptPackError(LookupError):
    """A module-owned prompt pack is missing, unreadable, or malformed."""


class PromptManager:
    """Unified prompt manager with singleton pattern and global caching."""

    _instance: "PromptManager | None" = None
    _cache: dict[str, dict[str, Any]] = {}
    _PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

    # Modules that are not under deeptutor/agents/ directory
    # Map module_name → on-disk path component under deeptutor/
    NON_AGENT_MODULES: dict[str, str] = {
        "capabilities": "capabilities",
        "explore_context": "capabilities/explore_context",
        # A capability that owns a whole loop keeps its prompt pack beside its
        # code rather than under agents/, so the pack and the tools it
        # describes are read and reviewed together.
        "mastery": "capabilities/mastery",
        "academic": "capabilities/academic",
    }

    def __new__(cls) -> "PromptManager":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def load_prompts(
        self,
        module_name: str,
        agent_name: str,
        language: str = "en",
        subdirectory: str | None = None,
    ) -> dict[str, Any]:
        """
        Load prompts for an agent (always English; *language* is accepted for compatibility).

        Args:
            module_name: Module name (chat, research, question)
            agent_name: Agent name (filename without .yaml)
            language: Deprecated/ignored; prompts are maintained in English only
            subdirectory: Optional subdirectory within the module's prompt pack

        Returns:
            Loaded prompt configuration dictionary
        """
        _ = language
        cache_key = self._build_cache_key(module_name, agent_name, "en", subdirectory)

        if cache_key in self._cache:
            return self._cache[cache_key]

        prompts = self._load_en_prompt_file(module_name, agent_name, subdirectory)
        # A missing resource is usually a packaging or startup-layout problem.
        # Do not cache the empty result permanently: a later retry must be able
        # to see resources that become available after startup.
        if prompts:
            self._cache[cache_key] = prompts
        return prompts

    def load_ui_strings(
        self,
        module_name: str,
        agent_name: str,
        language: str = "en",
        subdirectory: str | None = None,
    ) -> dict[str, Any]:
        """Load localized UI strings (``status``, ``notices``, and ``labels``) for *language*.

        Regional codes fall back to their base locale (e.g. ``zh-tw`` -> ``zh``),
        and languages without localized UI files fall back to ``en``.
        """
        lang_code = parse_language(language)
        cache_key = f"{self._build_cache_key(module_name, agent_name, lang_code, subdirectory)}_ui"

        if cache_key in self._cache:
            return self._cache[cache_key]

        ui_strings = self._load_ui_strings_with_fallback(
            module_name, agent_name, lang_code, subdirectory
        )
        if ui_strings:
            self._cache[cache_key] = ui_strings
        return ui_strings

    def _build_cache_key(
        self,
        module_name: str,
        agent_name: str,
        lang_code: str,
        subdirectory: str | None,
    ) -> str:
        """Build unique cache key."""
        subdir_part = f"_{subdirectory}" if subdirectory else ""
        return f"{module_name}_{agent_name}_{lang_code}{subdir_part}"

    def _load_en_prompt_file(
        self,
        module_name: str,
        agent_name: str,
        subdirectory: str | None,
    ) -> dict[str, Any]:
        """Load the English prompt file for a module/agent."""
        for prompts_dir in self._candidate_prompt_dirs(module_name):
            prompt_file = self._resolve_prompt_path(prompts_dir, "en", agent_name, subdirectory)
            if prompt_file and prompt_file.exists():
                try:
                    with open(prompt_file, encoding="utf-8") as f:
                        return yaml.safe_load(f) or {}
                except Exception as e:
                    print(f"Warning: Failed to load {prompt_file}: {e}")
                    continue

        print(f"Warning: No prompt file found for {module_name}/{agent_name}")
        return {}

    def _load_ui_strings_with_fallback(
        self,
        module_name: str,
        agent_name: str,
        lang_code: str,
        subdirectory: str | None,
    ) -> dict[str, Any]:
        """Load only ``status``, ``notices``, and ``labels`` sections with ``lang -> base -> en`` fallback."""
        prompt_dirs = self._candidate_prompt_dirs(module_name)
        base_lang = lang_code.split("-", 1)[0]
        candidates = list(dict.fromkeys([lang_code, base_lang, "en"]))

        for prompts_dir in prompt_dirs:
            for lang in candidates:
                prompt_file = self._resolve_prompt_path(prompts_dir, lang, agent_name, subdirectory)
                if prompt_file and prompt_file.exists():
                    try:
                        with open(prompt_file, encoding="utf-8") as f:
                            data = yaml.safe_load(f) or {}
                    except Exception as e:
                        print(f"Warning: Failed to load {prompt_file}: {e}")
                        continue
                    if not isinstance(data, dict):
                        continue
                    ui: dict[str, Any] = {}
                    for section in ("status", "notices", "labels"):
                        value = data.get(section)
                        if isinstance(value, dict):
                            ui[section] = value
                    if ui:
                        return ui

        return {}

    def _candidate_prompt_dirs(self, module_name: str) -> list[Path]:
        """Return legacy and current prompt roots for a module."""
        if module_name in self.NON_AGENT_MODULES:
            # The mapped value is the on-disk path, which is not always the
            # module name (a capability-owned pack lives one level deeper).
            component = self.NON_AGENT_MODULES[module_name]
            legacy_dir = PACKAGE_ROOT / "src" / component / "prompts"
            current_dir = PACKAGE_ROOT / "deeptutor" / component / "prompts"
            return [legacy_dir, current_dir]

        legacy_dir = PACKAGE_ROOT / "src" / "agents" / module_name / "prompts"
        current_dir = PACKAGE_ROOT / "deeptutor" / "agents" / module_name / "prompts"
        return [legacy_dir, current_dir]

    def _resolve_prompt_path(
        self,
        prompts_dir: Path,
        lang: str,
        agent_name: str,
        subdirectory: str | None,
    ) -> Path | None:
        """Resolve prompt file path, supporting subdirectory and recursive search."""
        lang_dir = prompts_dir / lang

        if not lang_dir.exists():
            return None

        # If subdirectory specified, look there first
        if subdirectory:
            direct_path = lang_dir / subdirectory / f"{agent_name}.yaml"
            if direct_path.exists():
                return direct_path

        # Try direct path
        direct_path = lang_dir / f"{agent_name}.yaml"
        if direct_path.exists():
            return direct_path

        # Recursive search in subdirectories
        found = list(lang_dir.rglob(f"{agent_name}.yaml"))
        if found:
            return found[0]

        return None

    @classmethod
    def load_module_prompts(
        cls,
        prompts_dir: str | Path,
        language: str = "en",
    ) -> dict[str, Any]:
        """Load one module-owned pack from ``<prompts_dir>/en.yaml``.

        *language* is accepted for call-site compatibility and ignored; prompt
        packs are maintained in English only.
        """
        _ = language
        root = Path(prompts_dir)
        cache_key = f"module_{root.resolve()}_en"
        if cache_key in cls._cache:
            return cls._cache[cache_key]

        prompt_file = root / "en.yaml"
        if prompt_file.exists():
            try:
                with open(prompt_file, encoding="utf-8") as f:
                    prompts = yaml.safe_load(f) or {}
            except Exception as e:
                raise PromptPackError(f"Failed to load prompt pack {prompt_file}: {e}") from e
            if not isinstance(prompts, dict) or not prompts:
                raise PromptPackError(
                    f"Prompt pack {prompt_file} must be a non-empty mapping"
                )
            cls._cache[cache_key] = prompts
            return prompts

        raise PromptPackError(f"No English prompt pack in {root} (expected {prompt_file})")

    @classmethod
    def render(cls, template: str, **values: Any) -> str:
        """Fill ``{name}`` placeholders only; JSON braces stay literal.

        Prompt packs contain JSON examples whose braces are not fields, so
        ``str.format`` cannot be used here.
        """

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            return str(values[key]) if key in values else match.group(0)

        return cls._PLACEHOLDER.sub(replace, template)

    def get_prompt(
        self,
        prompts: dict[str, Any],
        section: str,
        field: str | None = None,
        fallback: str = "",
    ) -> str:
        """
        Safely get prompt from loaded configuration.

        Args:
            prompts: Loaded prompt dictionary
            section: Top-level section name
            field: Optional nested field name
            fallback: Default value if not found

        Returns:
            Prompt string or fallback
        """
        if section not in prompts:
            return fallback

        value = prompts[section]

        if field is None:
            return value if isinstance(value, str) else fallback

        if isinstance(value, dict) and field in value:
            result = value[field]
            return result if isinstance(result, str) else fallback

        return fallback

    def clear_cache(self, module_name: str | None = None) -> None:
        """
        Clear cached prompts.

        Args:
            module_name: If provided, only clear cache for this module
        """
        if module_name:
            keys_to_remove = [k for k in self._cache if k.startswith(f"{module_name}_")]
            for key in keys_to_remove:
                del self._cache[key]
        else:
            self._cache.clear()

    def reload_prompts(
        self,
        module_name: str,
        agent_name: str,
        language: str = "en",
        subdirectory: str | None = None,
    ) -> dict[str, Any]:
        """Force reload prompts, bypassing cache."""
        _ = language
        cache_key = self._build_cache_key(module_name, agent_name, "en", subdirectory)

        if cache_key in self._cache:
            del self._cache[cache_key]

        return self.load_prompts(module_name, agent_name, "en", subdirectory)


# Global singleton instance
_prompt_manager: PromptManager | None = None


def get_prompt_manager() -> PromptManager:
    """Get the global PromptManager instance."""
    global _prompt_manager
    if _prompt_manager is None:
        _prompt_manager = PromptManager()
    return _prompt_manager


__all__ = ["PromptManager", "PromptPackError", "get_prompt_manager"]
