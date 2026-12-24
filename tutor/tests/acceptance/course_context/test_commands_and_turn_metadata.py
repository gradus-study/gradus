"""`/tm-*` commands and turn metadata that is accepted and only logged."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import course_harness as H


def _bound_block(canonical: str = "数学", course_id: str = H.CID_LINEAR):
    return H.deeptutor_block(H.course_block("bound", canonical_name=canonical, course_id=course_id,
                                            discipline="math"), snapshot=True)


def test_tm_course_replies_deeptutor_managed(make_rig):
    rig = make_rig()
    replies = []
    with H.ServiceClient(rig) as client:
        for text in ("/tm-course", "/tm-course set 数学 cs", "/tm-course clear 数学"):
            events = client.turn(content=text, tm_params=None, deeptutor=_bound_block())
            replies.append(H.content_text(events))
    for reply in replies:
        assert "课程由 DeepTutor 管理" in reply, reply


def test_removed_tm_commands_reply_fixed_text_without_any_model_call(make_rig):
    rig = make_rig()
    model_before = len(rig.backend.model_requests())
    judge_before = len(rig.backend.judge_requests())
    for role in ("admin", "user"):
        for text in ("/tm-debug 讲讲二次函数", "/tm-fix reindex abc", "/tm-kbcat status", "/tm-unknown"):
            pipe = H.service_pipe(rig)

            async def run():
                out = []
                async for chunk in pipe.pipe(
                    {"model": "auto", "messages": [{"role": "user", "content": text}]},
                    __user__={"id": H.UID, "role": role},
                    __metadata__={"chat_id": "tm-cmd", "turn_id": "tm-cmd"},
                    __request__=SimpleNamespace(state=SimpleNamespace()),
                    __event_emitter__=None,
                ):
                    out.append(chunk)
                return "".join(out)

            assert asyncio.run(run()) == "该命令已移除", (role, text)
    assert len(rig.backend.model_requests()) == model_before
    assert len(rig.backend.judge_requests()) == judge_before



def test_superseded_and_workspace_are_accepted_and_logged_only(make_rig, caplog):
    caplog.set_level(logging.DEBUG)
    rig = make_rig()
    with H.ServiceClient(rig) as client:
        events = client.turn(
            content=H.UNBOUND_TEXT, tm_params=None,
            deeptutor=H.deeptutor_block(
                H.course_block("bound", course_id="crs-p302-g17", canonical_name="线性代数", discipline="math"),
                snapshot=True, superseded="turn-old-9", workspace="ws-p302-g17"))
    assert H.event_types(events)[-1] == "done"
    assert "error" not in H.event_types(events)
    assert H.content_text(events), "no content for a turn carrying superseded_turn_id"
    assert H.course_line(events).startswith("② 课程=线性代数"), H.course_line(events)
    text = caplog.text + "\n" + H.read_runtime_text(rig)
    assert "turn-old-9" in text, "superseded_turn_id was not logged"
    assert "ws-p302-g17" in text, "workspace_id was not logged"
