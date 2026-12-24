"""Unit tests for ``Pipe`` step-1 ``DisciplineVerdict`` construction, ``set_discipline`` wiring, and turn reset."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

import teaching_pipe
import tm
from tm.services.discipline import DisciplineVerdict


class _StopAfterStep1(RuntimeError):
    """Sentinel raised right after step-1 discipline wiring to stop ``_flow`` cleanly."""


class _FakeCourseSource:
    def __init__(self, *, confirmed_discipline: str = "", discipline_val: str = "neutral",
                 disc_src: str = "未定", sub: str = "") -> None:
        self.current = SimpleNamespace(confirmed_discipline=confirmed_discipline)
        self._discipline_val = discipline_val
        self._disc_src = disc_src
        self._sub = sub
        self.frozen_discipline = ("", "")

    def begin_turn(self, _metadata: Any) -> None:
        return None

    def course_and_source(self) -> tuple[str | None, str]:
        return ("线性代数", "DeepTutor") if self.current.confirmed_discipline else (None, "未绑定")

    async def discipline(self, _user_text: str) -> tuple[str, str, str]:
        return self._discipline_val, self._disc_src, self._sub


def _bare_pipe(port: Any = None, *, course_src: Any = None, disc: Any = None) -> teaching_pipe.Pipe:
    pipe = teaching_pipe.Pipe.__new__(teaching_pipe.Pipe)
    pipe.valves = teaching_pipe.Pipe.Valves(enable_retrieval=True, debug=False)
    pipe._ctx = tm.TeachingContext()
    pipe._cancel_event = None
    pipe._journal = None
    pipe._tm = tm
    pipe._host = SimpleNamespace(retrieval=SimpleNamespace(bridge=port)) if port is not None else None
    pipe._practice = None
    pipe._course_src = course_src
    pipe._disc = disc
    pipe._log = lambda *a, **k: None
    return pipe


def _stub_step1_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    async def emit(self, emitter, desc, done=False, *, stage):
        return None

    async def stage(self, emitter, desc, stage):
        return None

    def stop_at_contract(self, *args, **kwargs):
        raise _StopAfterStep1()

    monkeypatch.setattr(teaching_pipe.Pipe, "_emit", emit)
    monkeypatch.setattr(teaching_pipe.Pipe, "_stage", stage)
    monkeypatch.setattr(teaching_pipe.Pipe, "_build_contract", stop_at_contract)


def _run_flow_step1(pipe: teaching_pipe.Pipe, text: str = "解释特征值") -> None:
    body = {"model": "stub", "messages": [{"role": "user", "content": text}]}

    async def run() -> None:
        with pytest.raises(_StopAfterStep1):
            async for _chunk in pipe._flow(body, {"id": "u1"}, {}, None, state={}):
                pass

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        loop.close()


def test_pipe_verdict_branch_bound_course_and_set_discipline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Branch 1: bound course with confirmed discipline uses source=course, confidence=1.0 and calls set_discipline."""
    _stub_step1_boundary(monkeypatch)
    seen: list[Any] = []

    class _PortWithSetter:
        def set_discipline(self, verdict: Any) -> None:
            seen.append(verdict)

    port = _PortWithSetter()
    csrc = _FakeCourseSource(
        confirmed_discipline="medical:clinical",
        discipline_val="medical:clinical",
        disc_src="DeepTutor 课程学科（临床）",
        sub="clinical",
    )
    pipe = _bare_pipe(port=port, course_src=csrc)
    _run_flow_step1(pipe)

    expected = DisciplineVerdict(main="medical", source="course", sub="clinical", confidence=1.0)
    assert pipe._discipline_verdict == expected
    assert seen == [expected]


def test_pipe_verdict_branch_last_verdict_from_disc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Branch 2: unbound course uses ``self._disc.last_verdict`` when populated by ``kev_discipline``."""
    _stub_step1_boundary(monkeypatch)
    expected = DisciplineVerdict(main="physics", source="jev", confidence=0.82)

    class _FakeDisc:
        last_verdict: DisciplineVerdict | None = expected

    class _PortWithDiscipline:
        discipline: Any = None

        def set_discipline(self, verdict: Any) -> None:
            self.discipline = verdict

    async def fake_kev(self, _text: str) -> tuple[str, str]:
        self._disc.last_verdict = expected
        return "physics", "Kev 分类"

    monkeypatch.setattr(teaching_pipe.Pipe, "_kev_discipline", fake_kev)
    port = _PortWithDiscipline()
    pipe = _bare_pipe(port=port, course_src=None, disc=_FakeDisc())
    _run_flow_step1(pipe)

    assert pipe._discipline_verdict == expected
    assert port.discipline == expected


def test_pipe_verdict_branch_from_resolution_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Branch 3: when ``last_verdict`` is None, falls back to ``DisciplineVerdict.from_resolution``."""
    _stub_step1_boundary(monkeypatch)

    class _FakeDisc:
        last_verdict = DisciplineVerdict(main="math", source="jev", confidence=0.9)

    async def fake_kev(self, _text: str) -> tuple[str, str]:
        # Intentionally leave _disc.last_verdict as reset (None) to hit branch 3.
        return "cs", "关键词命中：算法"

    monkeypatch.setattr(teaching_pipe.Pipe, "_kev_discipline", fake_kev)
    pipe = _bare_pipe(port=None, course_src=None, disc=_FakeDisc())
    _run_flow_step1(pipe)

    assert pipe._discipline_verdict == DisciplineVerdict(main="cs", source="keyword")


def test_pipe_resets_discipline_verdict_at_turn_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reusing a ``Pipe`` instance across turns must not leak ``_discipline_verdict`` on early exit or failure."""
    _stub_step1_boundary(monkeypatch)
    csrc = _FakeCourseSource(
        confirmed_discipline="math",
        discipline_val="math",
        disc_src="DeepTutor 课程学科（高数）",
    )
    pipe = _bare_pipe(port=None, course_src=csrc)
    _run_flow_step1(pipe)
    assert pipe._discipline_verdict == DisciplineVerdict(main="math", source="course", confidence=1.0)

    # Turn 2 via pipe(): fails inside _flow before step-1 discipline resolution; verdict must be reset to None.
    async def boom_flow(self, *args, **kwargs):
        raise RuntimeError("boom before step 1")
        yield  # pragma: no cover

    monkeypatch.setattr(teaching_pipe.Pipe, "_flow", boom_flow)
    body = {"model": "stub", "messages": [{"role": "user", "content": "hi"}]}

    async def drain_pipe() -> list[Any]:
        return [c async for c in pipe.pipe(body, {"id": "u1"}, {})]

    loop = asyncio.new_event_loop()
    try:
        chunks = loop.run_until_complete(drain_pipe())
    finally:
        loop.close()
    # The student chunk is fixed copy behind the fatal marker, never the exception class or text.
    assert any(str(c).lstrip().startswith("[管道异常]") for c in chunks)
    assert not any("RuntimeError" in str(c) or "boom" in str(c) for c in chunks)
    assert pipe._discipline_verdict is None

    # Also verify _flow itself resets _discipline_verdict at entry (e.g. slash command early return).
    monkeypatch.undo()
    pipe._discipline_verdict = DisciplineVerdict(main="math", source="course", confidence=1.0)

    async def drain_cmd() -> list[Any]:
        cmd_body = {"model": "stub", "messages": [{"role": "user", "content": "/tm-course"}]}
        return [c async for c in pipe._flow(cmd_body, {"id": "u1"}, {}, None, state={})]

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(drain_cmd())
    finally:
        loop.close()
    assert pipe._discipline_verdict is None


def test_kev_low_margin_with_keyword_hit_sends_source_none() -> None:
    """Low JEV margin + keyword fallback hit: internal discipline keeps keyword, wire verdict is source=none."""
    from tm.services.discipline import DisciplineResolver

    class _Owner:
        DISC_ALIASES: dict = {}
        DISC_SUBS: tuple = ()

    owner = _Owner()
    owner.valves = SimpleNamespace(enable_kev_discipline=True, persona_margin=0.05, runtime_dir="")
    owner._call_sysone = lambda *_a, **_k: {
        "answers": {"discipline": {"probabilities": {"math": 0.40, "physics": 0.38}}}
    }
    owner._select_discipline = lambda _t: ("cs", "关键词 cs=1")
    owner._log = lambda *_a, **_k: None
    resolver = DisciplineResolver(owner)

    d, src = asyncio.run(resolver.kev_discipline("数据结构"))
    assert d == "cs"
    assert src == "关键词回落（关键词 cs=1）"
    assert resolver.last_verdict is not None
    assert resolver.last_verdict.to_wire() == {"main": "other", "source": "none"}


def test_kev_failure_with_keyword_hit_sends_source_keyword() -> None:
    """Kev failure + keyword fallback hit: wire verdict is source=keyword."""
    from tm.services.discipline import DisciplineResolver

    class _Owner:
        DISC_ALIASES: dict = {}
        DISC_SUBS: tuple = ()

    owner = _Owner()
    owner.valves = SimpleNamespace(enable_kev_discipline=True, persona_margin=0.05, runtime_dir="")

    def _fail(*_a, **_k):
        raise RuntimeError("kev unavailable")

    owner._call_sysone = _fail
    owner._select_discipline = lambda _t: ("cs", "关键词 cs=1")
    owner._log = lambda *_a, **_k: None
    resolver = DisciplineResolver(owner)

    d, src = asyncio.run(resolver.kev_discipline("数据结构"))
    assert d == "cs"
    assert src == "关键词回落（关键词 cs=1）"
    assert resolver.last_verdict is not None
    assert resolver.last_verdict.to_wire() == {"main": "cs", "source": "keyword"}


def test_pipe_logs_once_when_verdict_cls_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """When ``tm.services.DisciplineVerdict`` is missing, Pipe logs a warning once and stays explicit."""
    _stub_step1_boundary(monkeypatch)
    logged: list[tuple[str, str]] = []
    pipe = _bare_pipe(port=None, course_src=None)
    pipe._tm = SimpleNamespace(services=SimpleNamespace())
    pipe._log = lambda level, event, **_k: logged.append((level, event))

    async def fake_kev(self, _text: str) -> tuple[str, str]:
        return "math", "关键词 math=1"

    monkeypatch.setattr(teaching_pipe.Pipe, "_kev_discipline", fake_kev)
    _run_flow_step1(pipe)
    _run_flow_step1(pipe)

    assert pipe._discipline_verdict is None
    assert logged.count(("warning", "discipline_verdict_cls_missing")) == 1
