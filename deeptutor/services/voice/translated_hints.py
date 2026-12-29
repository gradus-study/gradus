"""Messages the voice service shows to users, which the interface must translate.

They are read from the source, so a new message is listed as soon as it is written: the
first argument of every ``VoiceSetupError`` and ``VoiceSettingsError``, and every
``public_message`` and ``configuration_note`` (the settings page shows it under a voice model),
spelled out or named by a module constant, and the fixed failure texts in ``failures.py``. ``tests/api/test_voice_routes.py``
checks each has a translation, and ``web/scripts/i18n_audit.mjs`` runs this file to count them as
used, because no web code spells them.

Standard library only: the web checks run it without the backend installed.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

_FOLDER = Path(__file__).resolve().parent
_ERRORS = frozenset({"VoiceSetupError", "VoiceSettingsError"})
_SHOWN = frozenset({"public_message", "configuration_note"})


def _text(node: ast.expr, constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def translated_hints() -> list[str]:
    """Every message the voice service may show, in source order, without repeats."""
    trees = [ast.parse(path.read_text(encoding="utf-8")) for path in sorted(_FOLDER.rglob("*.py"))]
    constants = {
        target.id: node.value.value
        for tree in trees
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    # failures.py answers with a few fixed texts, kept as its module constants.
    failures = ast.parse((_FOLDER / "failures.py").read_text(encoding="utf-8"))
    hints: list[str] = [
        node.value.value
        for node in failures.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    ]
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            found = []
            if getattr(node.func, "id", "") in _ERRORS and node.args:
                found.append(_text(node.args[0], constants))
            found += [
                _text(keyword.value, constants)
                for keyword in node.keywords
                if keyword.arg in _SHOWN
            ]
            hints += [text for text in found if text and text not in hints]
    return hints


if __name__ == "__main__":
    print(json.dumps(translated_hints(), ensure_ascii=False))
