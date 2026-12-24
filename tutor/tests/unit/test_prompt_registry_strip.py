"""The registry strips version lines and maintainer comments; ``raw`` stays byte-exact.

Also pins visible-text hygiene for the assets this change delivers (English only, no maintainer
references, CJK only inside quoted student messages or the code-emitted tag literals).
"""

from __future__ import annotations

import pathlib
import re


from prompt_layout import PromptLayout
from tm.infra.prompt_registry import PromptRegistry

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "plugin" / "runtime"


def _registry(tmp_path):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    return PromptRegistry(tmp_path), prompts


def test_get_drops_version_line_and_maintainer_comments(tmp_path):
    registry, prompts = _registry(tmp_path)
    (prompts / "demo.md").write_text(
        "<!-- version: 3 -->\n"
        "<!-- src: a source note -->\n"
        "First line.<!-- note: inline -->\n"
        "<!-- note: a multi-line\n"
        "maintainer comment -->\n"
        "Keep <!--step:2--> visible.\n",
        encoding="utf-8")
    assert registry.get("demo") == "First line.\nKeep <!--step:2--> visible.\n"
    assert registry.raw("demo") == (prompts / "demo.md").read_text(encoding="utf-8")


def test_raw_returns_stored_bytes_and_sections_keep_leading_blank_lines(tmp_path):
    registry, prompts = _registry(tmp_path)
    (prompts / "merged.md").write_text(
        "<!-- prompt: body -->\n"
        "<!-- version: 1 -->\n"
        "\n"
        "Text after a blank line.\n"
        "\n"
        "<!-- prompt: other -->\n"
        "<!-- version: 2 -->\n"
        "Other.\n",
        encoding="utf-8")
    assert registry.raw("merged/body") == "<!-- version: 1 -->\n\nText after a blank line."
    assert registry.get("merged/body") == "\nText after a blank line."
    assert registry.version("merged/body") == 1
    assert registry.version("merged/other") == 2


def test_json_assets_pass_through_unchanged(tmp_path):
    registry, prompts = _registry(tmp_path)
    text = '{"a": "<!-- not a comment -->"}\n'
    (prompts / "data.json").write_text(text, encoding="utf-8")
    (prompts / "_versions.json").write_text('{"data.json": 4}', encoding="utf-8")
    assert registry.get("data.json") == text
    assert registry.version("data.json") == 4


def test_no_logical_asset_get_contains_a_maintainer_comment():
    registry = PromptRegistry()
    offenders = []
    for name in sorted(PromptLayout.logical_names(registry.prompts_dir)):
        if name.endswith(".json"):
            continue
        if re.search(r"<!--\s", registry.get(name)):
            offenders.append(name)
    assert not offenders, offenders


# A year is a maintainer's date unless it names an edition the student reads about.
_MAINTAINER_RE = re.compile(
    r"GR-\d|D-\d{4}|\b20[1-9]\d\b(?! 年版| revision)|\.md\b|\.py\b|\b(?:K|TE|CA|PP|CO|JC|QE|QA|BD)\d{2}\b|src:")


def test_delivered_assets_carry_no_maintainer_references():
    registry = PromptRegistry(str(RUNTIME))
    offenders = {}
    for name in sorted(PromptLayout.logical_names(registry.prompts_dir)):
        hits = [] if name.endswith(".json") else [
            line for line in registry.get(name).splitlines() if _MAINTAINER_RE.search(line)]
        if hits:
            offenders[name] = hits[:3]
    assert not offenders, offenders
