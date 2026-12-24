"""Prompt versions and the golden lock move together.

Every logical asset declares a version; a model-visible change must bump it, and a bump
without a model-visible change is rejected too. The lock is regenerated with
``python tests/support/prompt_versions.py --write`` after an approved prompt change.
"""

from __future__ import annotations

import hashlib
import json
import pathlib

import pytest

from prompt_layout import PromptLayout
from prompt_versions import LOCK_PATH, collect
from tm.infra.prompt_registry import PromptRegistry

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_dialogue_readme_is_documentation_not_a_prompt() -> None:
    registry = PromptRegistry()
    assert "dialogue/README" not in PromptLayout.logical_names(registry.prompts_dir)
    with pytest.raises(ValueError, match="documentation"):
        registry.get("dialogue/README")


def test_every_logical_asset_declares_a_version() -> None:
    registry = PromptRegistry()
    names = sorted(PromptLayout.logical_names(registry.prompts_dir))
    assert names
    for name in names:
        assert registry.version(name) >= 1, name
    # The JSON version map covers exactly the JSON assets, no md strays.
    versions_file = pathlib.Path(registry.prompts_dir) / "_versions.json"
    mapping = json.loads(versions_file.read_text(encoding="utf-8"))
    json_assets = {
        str(path.relative_to(registry.prompts_dir)).replace("\\", "/")
        for path in pathlib.Path(registry.prompts_dir).rglob("*.json")
        if path.name != "_versions.json"
    }
    assert set(mapping) == json_assets


def test_versions_and_lock_hashes_move_together() -> None:
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    current = collect()
    for name, entry in current.items():
        if name not in lock:
            continue
        if entry["sha256"] != lock[name]["sha256"]:
            assert entry["version"] > lock[name]["version"], \
                f"{name}: model-visible text changed; bump the version"
        else:
            assert entry["version"] == lock[name]["version"], \
                f"{name}: version moved without a model-visible change"


def test_lock_and_tree_cover_the_same_assets() -> None:
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    registry = PromptRegistry()
    names = set(PromptLayout.logical_names(registry.prompts_dir))
    assert set(lock) == names
    # The lock hashes the same bytes the registry serves.
    for name in sorted(names):
        digest = hashlib.sha256(registry.get(name).encode("utf-8")).hexdigest()
        assert lock[name]["sha256"] == digest, name
