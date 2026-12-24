"""Fixed-input prompt cases shared by the golden generator and its regression test.

After an intended change of a prompt's text, write the fixtures again from ``tutor/``::

    PYTHONPATH=tests/stubs:$PWD/plugin:$PWD python tests/support/prompt_golden_cases.py \
        tests/fixtures/prompt_golden

Without such a change the command rewrites the same bytes, so ``git diff`` stays empty.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import pathlib
import re
from types import SimpleNamespace
from typing import Any, Dict

import teaching_pipe
from tm.services import (
    discipline,
    notation,
    notation_first_use,
    practice,
    conversation_context,
)


def _runtime_dir() -> pathlib.Path:
    return pathlib.Path(notation.__file__).resolve().parents[2] / "runtime"


def _registry_class() -> Any:
    """The post-refactor registry, or ``None`` on the pre-refactor baseline tree."""
    try:
        from tm.infra.prompt_registry import PromptRegistry
    except ImportError:
        return None
    return PromptRegistry


def _prompt_text(name: str, fallback: str = "") -> str:
    """Read a prompt asset when present; baseline trees still carry the text in code.

    On the working tree the read goes through ``PromptRegistry`` so the coverage test can see
    every asset a case touches.  The baseline has no registry module and keeps reading the
    already-migrated files directly (or falls back to the embedded constant).
    """
    registry_class = _registry_class()
    if registry_class is not None:
        try:
            return registry_class(str(_runtime_dir())).get(name)
        except OSError:
            return fallback
    try:
        return (_runtime_dir() / "prompts" / (name + ".md")).read_text(encoding="utf-8")
    except OSError:
        return fallback


def _call_with_runtime(fn: Any, *args: Any, runtime_dir: Any = None, **kwargs: Any) -> Any:
    """Call ``fn`` with ``runtime_dir`` only when the tree's signature accepts it.

    The refactor added keyword-only ``runtime_dir`` parameters; the baseline predates them.
    Passing the keyword unconditionally would make the generator unusable on ``origin/dev``.
    """
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    if "runtime_dir" in parameters:
        kwargs["runtime_dir"] = str(runtime_dir if runtime_dir is not None else _runtime_dir())
    return fn(*args, **kwargs)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


@contextlib.contextmanager
def _sync_threads():
    """Run ``asyncio.to_thread`` inline; the sandbox cannot wake the loop through its self-pipe."""
    original = asyncio.to_thread

    async def inline(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    asyncio.to_thread = inline
    try:
        yield
    finally:
        asyncio.to_thread = original


class _Valves(SimpleNamespace):
    pass


def _discipline_questions() -> Dict[str, Any]:
    class Owner(SimpleNamespace):
        DISC_ALIASES = dict(getattr(teaching_pipe.Pipe, "DISC_ALIASES", {}))
        DISC_SUBS = tuple(getattr(teaching_pipe.Pipe, "DISC_SUBS", ()))

    owner = Owner()
    owner.valves = _Valves(
        enable_kev_discipline=True,
        persona_margin=0.15,
    )
    owner._log = lambda *args, **kwargs: None
    seen: Dict[str, Any] = {}
    states: list[str] = []

    def call_sysone(state: str, questions: Dict[str, Any], timeout: float = 0.0, *,
                    deadline: float) -> Dict[str, Any]:
        states.append(state)
        seen.setdefault("questions", []).append(questions)
        return {}

    owner._call_sysone = call_sysone
    owner._select_discipline = lambda text: ("math", "关键词 math=1")
    resolver = discipline.DisciplineResolver(owner)
    with _sync_threads():
        asyncio.run(resolver.kev_discipline("求矩阵特征值"))
    return {"kev": seen["questions"][0]}


def collect() -> Dict[str, str]:
    """Return ``case name -> exact prompt text`` for every fixed-input case."""

    cases: Dict[str, str] = {}

    # ── notation ──────────────────────────────────────────────────────────────
    cases["notation/table"] = notation.NotationConvention(str(_runtime_dir())).prompt(
        "math", "线性代数 特征值")
    notation_rows = [
        {"kind": "symbol", "norm_key": "symbol|\\lambda", "symbol": "\\lambda",
         "meaning": "特征值", "introduced_in_session": False},
        {"kind": "term", "norm_key": "term|特征向量|eigenvector", "term_zh": "特征向量",
         "term_en": "eigenvector", "meaning": "方向不变的向量", "introduced_in_session": True},
    ]
    body = "令 $\\lambda$ 为特征值，并取特征向量 $v$。"
    cases["notation/sections"] = notation_first_use.NotationPromptSections.sections(
        notation_rows, body, runtime_dir=str(_runtime_dir()))

    # ── practice ──────────────────────────────────────────────────────────────
    note_contract: Dict[str, Any] = {}
    _call_with_runtime(practice.PracticeCardPlanner.forbid_inline_questions,
                       "practice", note_contract)
    cases["practice/writer_note"] = note_contract["practice_card_note"]
    cases["practice/requirements_choice"] = practice.PracticeCardPlanner._requirements(
        "practice", "特征值", "choice")

    cases["conversation_context/context"] = conversation_context.ConversationContext.render([
        {"student": "特征值是什么？", "teacher": "先看定义。"},
        {"student": "那怎么算？", "teacher": "解特征方程。"},
    ])
    cases["conversation_context/compress"] = _dump(conversation_context.ConversationContext.compress(
        {"student": "那怎么算？", "teacher": "解特征方程。\n第二行不保留。"}))

    # ── discipline ────────────────────────────────────────────────────────────
    discipline_prompts = _discipline_questions()
    cases["discipline/jev_questions"] = _dump({
        key: value for key, value in discipline_prompts.items() if key != "intent_state"})

    from tm.services.about_me import student_information
    cases["student_information"] = student_information({
        "_about_me": {"address": "同学", "free_text": "我学物理，喜欢先看具体例子。\n<quoted text>"}},
        str(_runtime_dir()))

    # New ACL prompts have no pre-refactor baseline; pin their production composition.
    try:
        from tm.services.turn_prompts import turn_judgment_questions
    except ImportError:
        pass
    else:
        cases["turn_boundary/jev_questions"] = _dump(turn_judgment_questions(
            {"kp1": "复数极限与连续", "kp2": "复数导数"},
            2,
        ))
        cases["turn_boundary/jev_questions_no_candidates"] = _dump(turn_judgment_questions({}, 0))

    # Pin every dialogue asset, including the resident index and on-demand wiki pages.
    from prompt_layout import PromptLayout
    registry = _registry_class()(_runtime_dir())
    for name in PromptLayout.names(registry.prompts_dir, "dialogue/"):
        cases[name] = registry.get(name)

    return cases


def fixture_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "__", name).strip("_") + ".txt"


def write_fixtures(directory: Any) -> None:
    target = pathlib.Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob("*.txt"):
        stale.unlink()
    for name, text in collect().items():
        path = target / fixture_filename(name)
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    import sys

    write_fixtures(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/prompt_golden")
