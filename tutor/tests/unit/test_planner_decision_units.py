"""Planner decision table, planned-blueprint length lines. Fakes only, no network."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace

from virtual_time import run_virtual

_ROOT = Path(__file__).resolve().parents[2]
PLUGIN = _ROOT / "plugin"
for _p in (str(_ROOT), str(PLUGIN)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _pipe():
    tp = importlib.import_module("teaching_pipe")
    p = tp.Pipe()
    p.valves.runtime_dir = str(PLUGIN / "runtime")
    logs: list = []
    p._log = lambda level, event, **kw: logs.append((event, kw))

    async def _noop(*a, **k):
        return None

    p._emit = _noop
    return tp, p, logs


# ---------------------------------------------------------------- bridge bound to the request user

def test_retrieval_bridge_used_only_for_the_bound_user(caplog):
    from service.tm_service.host import RequestBoundRetrieval

    bridge = SimpleNamespace(user_id="u1")
    delegate = SimpleNamespace(bridge=bridge)
    assert RequestBoundRetrieval(delegate, [], None, user_id="u1").bridge is bridge
    with caplog.at_level(logging.WARNING, logger="tm_service"):
        other = RequestBoundRetrieval(delegate, [], None, user_id="u2")
    assert other.bridge is None
    assert any("bridge_fallback_refused" in r.getMessage() for r in caplog.records)
    unbound = RequestBoundRetrieval(SimpleNamespace(bridge=SimpleNamespace()), [], None, user_id="u1")
    assert unbound.bridge is None
    explicit = SimpleNamespace()
    assert RequestBoundRetrieval(delegate, [], explicit, user_id="u2").bridge is explicit


# ---------------------------------------------------------------- heartbeat while the planner runs

def test_heartbeat_status_while_waiting():
    _tp, p, _logs = _pipe()
    seen: list = []

    async def emit(emitter, text, **kwargs):
        seen.append(text)

    p._emit = emit
    p.PLANNER_HEARTBEAT_S = 0.05

    async def slow():
        await asyncio.sleep(0.18)  # noqa: TID251 -- run_virtual advances through multiple heartbeat intervals.
        return ("bp", None)

    assert run_virtual(p._await_with_heartbeat(slow(), None, "⑤ 规划器仍在生成蓝图")) == ("bp", None)
    assert len(seen) == 3 and all(s.startswith("⑤ 规划器仍在生成蓝图") for s in seen)
    assert type(p).PLANNER_HEARTBEAT_S < 20
    json.dumps(seen, ensure_ascii=False)


def test_keepalive_emits_status_with_debug_false_and_stops_on_completion():
    _tp, p, _logs = _pipe()
    p.valves.debug = False
    p.valves.status_feedback = False
    p.PLANNER_HEARTBEAT_S = 0.02
    events: list = []

    async def emitter(ev):
        events.append(ev)

    async def slow_planner():
        await asyncio.sleep(0.09)  # noqa: TID251 -- run_virtual reaches completion after several heartbeats.
        return ("bp", None)

    async def scenario():
        res = await p._await_with_heartbeat(slow_planner(), emitter, "⑤ 规划器仍在生成蓝图")
        count_at_end = len(events)
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        await asyncio.sleep(0.06)  # noqa: TID251 -- advance virtual time beyond completion to detect leaked heartbeats.
        return res, count_at_end, others

    res, count_at_end, others = run_virtual(scenario())
    assert res == ("bp", None)
    assert others == []
    assert count_at_end == 4
    assert len(events) == count_at_end
    for ev in events:
        assert ev["type"] == "status"
        assert ev["data"]["done"] is False
        assert ev["data"]["stage"] == "planning"
        assert ev["data"]["description"].startswith("⑤ 规划器仍在生成蓝图")
        assert "content" not in ev["data"] and "text" not in ev["data"]


def test_keepalive_stops_on_external_cancellation_without_leaked_tasks():
    _tp, p, _logs = _pipe()
    p.valves.debug = False
    p.valves.status_feedback = False
    p.PLANNER_HEARTBEAT_S = 0.02
    events: list = []
    state = {"cancelled": False}

    async def emitter(ev):
        events.append(ev)

    async def slow_planner():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    async def scenario():
        outer = asyncio.create_task(
            p._await_with_heartbeat(slow_planner(), emitter, "⑤ 补检索后的规划仍在进行")
        )
        await asyncio.sleep(0.07)  # noqa: TID251 -- run_virtual cancels after exactly three heartbeat intervals.
        outer.cancel()
        try:
            await outer
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("expected CancelledError")
        count_at_cancel = len(events)
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        await asyncio.sleep(0.06)  # noqa: TID251 -- advance virtual time after cancellation to detect leaked heartbeats.
        return count_at_cancel, others

    count_at_cancel, others = run_virtual(scenario())
    assert state["cancelled"] is True
    assert others == []
    assert count_at_cancel == 3
    assert len(events) == count_at_cancel
    for ev in events:
        assert ev["type"] == "status"
        assert ev["data"]["done"] is False
        assert ev["data"]["description"].startswith("⑤ 补检索后的规划仍在进行")


def test_keepalive_maps_through_tm_service_status_event():
    from service.tm_service.app import _status_event

    _tp, p, _logs = _pipe()
    p.valves.debug = False
    p.valves.status_feedback = False
    p.PLANNER_HEARTBEAT_S = 0.02
    mapped_events: list = []
    cfg = SimpleNamespace(secret_values=lambda: ())

    async def emitter(ev):
        mapped = _status_event(ev, cfg)
        if mapped is not None:
            mapped_events.append(mapped)

    async def slow_need_more_replan():
        await asyncio.sleep(0.07)  # noqa: TID251 -- run_virtual exercises heartbeat emitter failure before completion.
        return ([], "bp2", "note")

    res = run_virtual(
        p._await_with_heartbeat(slow_need_more_replan(), emitter, "⑤ 补检索后的规划仍在进行")
    )
    assert res == ([], "bp2", "note")
    assert len(mapped_events) == 3
    for ev in mapped_events:
        assert ev.type == "status"
        assert ev.data["done"] is False
        assert ev.data["stage"] == "planning"
        assert ev.data["description"].startswith("⑤ 补检索后的规划仍在进行")
