"""Every task model the backend runs is named on the settings page, in every web locale.

The web suite checks the same thing, but it does not run on a pull request that
only changes the backend, which is how a new task kind usually arrives. This
copy runs with the backend tests so the missing wording is caught in that PR.
"""

from __future__ import annotations

import json
import pathlib
import re

from deeptutor.services.model_selection.tasks import TASK_KINDS

WEB = pathlib.Path(__file__).resolve().parents[2] / "web"
PAGE = WEB / "components/settings/TaskModelsWorkspace.tsx"
LOCALES = ("en", "zh", "ja")


def _page_text() -> dict[str, tuple[str, str]]:
    source = PAGE.read_text(encoding="utf-8")
    start = source.index("const TASK_TEXT: Record<string, { label: string; detail: string }> = {")
    block = source[start : source.index("\n};", start)]
    return {
        kind: (label, detail)
        for kind, label, detail in re.findall(
            r'(\w+): \{\s*label: "([^"]+)",\s*detail: "([^"]+)",\s*\}', block
        )
    }


def test_every_task_kind_has_a_name_and_a_sentence_on_the_settings_page() -> None:
    text = _page_text()
    unnamed = [str(spec.kind) for spec in TASK_KINDS if str(spec.kind) not in text]
    assert unnamed == [], f"name these task models on the settings page: {unnamed}"


def test_the_settings_page_wording_exists_in_every_locale() -> None:
    strings = [s for pair in _page_text().values() for s in pair]
    for locale in LOCALES:
        catalog = json.loads((WEB / f"locales/{locale}/app.json").read_text(encoding="utf-8"))
        missing = [s for s in strings if s not in catalog]
        assert missing == [], f"add to web/locales/{locale}/app.json: {missing}"
