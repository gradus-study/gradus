import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def code_keyword_lines(source):
    return [
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and any(
            kw.arg == "code" or (
                kw.arg is None and isinstance(kw.value, ast.Dict)
                and any(isinstance(key, ast.Constant) and key.value == "code"
                        for key in kw.value.keys)
            ) for kw in node.keywords)
    ]


def test_plugin_calls_never_pass_code_as_a_keyword():
    violations = []
    for path in sorted((ROOT / "plugin").rglob("*.py")):
        violations.extend(
            f"{path.relative_to(ROOT)}:{line}"
            for line in code_keyword_lines(path.read_text(encoding="utf-8")))
    assert not violations, "code= can collide with a logger event argument: " + ", ".join(violations)


@pytest.mark.parametrize("callee", ["_log", "log", "_lf", "record", "journal.log", "_warn", "other"])
@pytest.mark.parametrize("keyword", ['code="x"', '**{"code": "x"}'])
def test_code_keyword_guard_covers_aliases_and_literal_splats(callee, keyword):
    assert code_keyword_lines(f'{callee}("warning", "event", {keyword})') == [1]
    assert code_keyword_lines(f'{callee}("warning", "event", reason="x")') == []
