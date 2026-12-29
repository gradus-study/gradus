"""Pictures in the planner's and the writer's requests, turned, refused and hidden."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from test_dialogue_attachments import Port, file, pages, photo, returned
from test_dialogue_planner import (
    GOOD,
    HISTORY,
    PROMPTS,
    FakeGateway,
    arm,
    chat_call,
    plan,
    responses_call,
    run_async,
)
from test_dialogue_writer import FakeGateway as WriterGateway
from test_dialogue_writer import build

from tm.services import dialogue_attachments as da
from tm.services import dialogue_planner as dp
from tm.services import dialogue_writer as dw
from tm.services.dialogue_arms import EffectiveArm
from tm.services.plan_drafting import OUTLINE, SUBMIT

REQUEST = {"content": "The reaction of a beam under one load.",
           "material": "reference", "criteria": {"content_types": ["例题"], "discipline": None}}


@pytest.fixture(autouse=True)
def _nothing_remembered():
    da._remembered.clear()
    yield
    da._remembered.clear()


def loaded(*refs, port=None):
    attachments = da.AttachmentSet(refs or (photo(),), port or Port())
    asyncio.run(attachments.load())
    return attachments


def reply(model, *calls):
    """One model reply with a reasoning item and the given ``(name, arguments)`` calls."""
    encoded = [(name, args if isinstance(args, str) else json.dumps(args), f"call_{name}_{i}")
               for i, (name, args) in enumerate(calls)]
    tool_calls = [{"id": ident, "type": "function", "function": {"name": name, "arguments": args}}
                  for name, args, ident in encoded]
    if model == "chat":
        return {"role": "assistant", "content": None, "reasoning_content": "SIDEWAYS THOUGHT",
                "tool_calls": tool_calls}, None
    return {"output": [{"type": "reasoning", "id": "rs", "summary": ["SIDEWAYS THOUGHT"]}] + [
        {"type": "function_call", "id": f"fc_{ident}", "call_id": ident, "name": name, "arguments": args}
        for name, args, ident in encoded], "tool_calls": tool_calls}, None


def turn_call(side="left", picture="picture 1"):
    return dp.PICTURE_TOOL_NAME, {"picture": picture, "top_is_at": side}


def submit(model):
    return chat_call(GOOD) if model == "chat" else responses_call(GOOD)


def search_first(model="resp"):
    return reply(model, (dp.SEARCH_TOOL_NAME, REQUEST))


def plan_with(replies, attachments, model="resp", **context):
    async def search(_request):
        return {"sources": "[1] FOUND PASSAGE"}
    gateway = FakeGateway(replies)
    context = {"search": search, **context}
    result = run_async(dp.run_planner(arm(model), HISTORY, "这题怎么做", dp.PlannerContext(
        gateway=gateway, prompts=PROMPTS, attachments=attachments, **context)))
    return result, gateway


def sent(gateway, index):
    """Messages after the system prompt in one call."""
    items = gateway.calls[index][1][3]
    return [item for item in items if item.get("role") != "system"]


def tool_names(gateway, index):
    return [tool.get("name") or tool["function"]["name"] for tool in gateway.calls[index][2]["tools"]]


def images(items):
    return [part["image_url"] if isinstance(part["image_url"], str) else part["image_url"]["url"]
            for item in items if isinstance(item.get("content"), list)
            for part in item["content"] if "image_url" in part]


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_after_a_turn_the_planner_starts_again_from_the_upright_picture(model):
    attachments = loaded(photo("a"), photo("b"))
    replies = [reply(model, (dp.SEARCH_TOOL_NAME, REQUEST)), reply(model, turn_call("left")), submit(model)]
    replies[1][0]["marker"] = "TURN REPLY"
    result, gateway = plan_with(replies, attachments, model)
    assert isinstance(result, dp.PlannerResult)
    assert images(sent(gateway, 1)) == ["data:image/jpeg;base64,a@0", "data:image/jpeg;base64,b@0"]
    last = sent(gateway, 2)
    assert images(last) == ["data:image/jpeg;base64,a@90", "data:image/jpeg;base64,b@0"]
    # Apart from the replaced picture the request is the one the turning call was made with.
    assert last[1:] == sent(gateway, 1)[1:]
    assert "FOUND PASSAGE" in json.dumps(last) and dp.PICTURE_TOOL_NAME not in json.dumps(last)
    messages = build_writer(attachments).messages
    assert images(messages) == images(last)


def build_writer(attachments, protocol="chat", **kwargs):
    return build(attachments=attachments, picture_protocol=protocol, **kwargs)


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_other_calls_in_the_turning_reply_keep_their_results(model):
    replies = [reply(model, (dp.SEARCH_TOOL_NAME, REQUEST), turn_call()), submit(model)]
    result, gateway = plan_with(replies, loaded(), model)
    assert isinstance(result, dp.PlannerResult)
    text = json.dumps(sent(gateway, 1), ensure_ascii=False)
    assert "FOUND PASSAGE" in text and "a@90" in text
    assert "SIDEWAYS THOUGHT" not in text and dp.PICTURE_TOOL_NAME not in text
    calls = [item.get("call_id") or item.get("tool_call_id") for item in sent(gateway, 1)
             if item.get("type") == "function_call_output" or item.get("role") == "tool"]
    assert calls == ["call_search_material_0"]


def test_a_plan_sent_together_with_a_turn_is_not_used():
    replies = [search_first(), reply("resp", turn_call(), (OUTLINE, plan("misread")), (SUBMIT, {})),
               submit("resp")]
    result, gateway = plan_with(replies, loaded())
    assert result.plan.said() == GOOD["points"][0]["notes"][0]["note"] and len(gateway.calls) == 3


@pytest.mark.parametrize("arguments", ["{", "[]", {"picture": "picture 7", "top_is_at": "left"},
                                       {"picture": "picture 1", "top_is_at": "top"}, {"picture": "picture 1"},
                                       {"picture": ["picture 1"], "top_is_at": ["left"]}])
def test_bad_arguments_are_answered_and_the_model_can_try_again(arguments):
    replies = [search_first(), reply("resp", (dp.PICTURE_TOOL_NAME, arguments)),
               reply("resp", turn_call()), submit("resp")]
    result, gateway = plan_with(replies, loaded())
    assert isinstance(result, dp.PlannerResult)
    assert "Nothing was turned" in json.dumps(sent(gateway, 2))
    # The refused call was made about the picture as it lay, so it goes with it.
    assert images(sent(gateway, 3)) == ["data:image/jpeg;base64,a@90"]
    assert dp.PICTURE_TOOL_NAME not in json.dumps(sent(gateway, 3))


def test_a_picture_that_cannot_be_fetched_again_stays_and_planning_goes_on():
    port = Port()
    attachments = loaded(photo(), port=port)
    port.answers["a"] = {"reason_code": "dependency_unavailable"}
    result, gateway = plan_with([search_first(), reply("resp", turn_call()), submit("resp")], attachments)
    assert isinstance(result, dp.PlannerResult)
    assert "shown as before" in json.dumps(sent(gateway, 2))
    assert images(sent(gateway, 2)) == ["data:image/jpeg;base64,a@0"]


def test_turning_is_bounded_and_the_plan_still_comes():
    count = dp.MAX_PICTURE_TURNS
    result, gateway = plan_with([search_first()] + [reply("resp", turn_call()) for _ in range(count + 1)]
                                + [submit("resp")],
                                loaded())
    assert isinstance(result, dp.PlannerResult)
    assert dp.PICTURE_TOOL_NAME in tool_names(gateway, count)
    assert dp.PICTURE_TOOL_NAME not in tool_names(gateway, count + 1)
    assert OUTLINE in tool_names(gateway, count + 2)


@pytest.mark.parametrize("error", ["JSONDecodeError: Expecting value", "tool_response_incomplete"])
def test_an_unparseable_response_is_asked_for_again(error, monkeypatch):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    result, gateway = plan_with([({}, error), submit("resp")], loaded())
    assert isinstance(result, dp.PlannerResult) and len(images(sent(gateway, 1))) == 1


@pytest.mark.parametrize("error", ["HTTP 400: image input", "HTTP 413: too large", "vision_unsupported"])
def test_refused_pictures_are_left_out_for_both_models(error):
    attachments = loaded()
    result, gateway = plan_with([({}, error), submit("resp")], attachments)
    assert isinstance(result, dp.PlannerResult) and len(gateway.calls) == 3
    assert not images(sent(gateway, 2)) and isinstance(sent(gateway, 2)[0]["content"], str)
    assert dp.PICTURE_TOOL_NAME not in tool_names(gateway, 2)
    assert not images(build_writer(attachments).messages)
    assert "没能看" in attachments.student_notes(english=False)[0]


def test_a_request_error_without_pictures_is_not_repeated():
    result, gateway = plan_with([({}, "HTTP 400: bad"), submit("resp")], None)
    assert isinstance(result, dp.PlannerFailure) and len(gateway.calls) == 1


def test_a_model_without_tools_sees_the_pictures_but_cannot_turn_them():
    result, gateway = plan_with([(json.dumps(GOOD), None)], loaded(), "json-resp")
    assert isinstance(result, dp.PlannerResult)
    assert "tools" not in gateway.calls[0][2]
    assert "a@0" in json.dumps(gateway.calls[0][1], default=str)


@pytest.mark.parametrize("model", ["resp", "chat"])
def test_no_attachments_leave_the_planner_request_unchanged(model):
    requests = [plan_with([submit(model)], attachments, model)[1].calls
                for attachments in (None, da.AttachmentSet())]
    def key(calls):
        return json.dumps([(name, args[3], {key: value for key, value in kwargs.items()
                                             if key not in ("on_output", "on_cancelled")})
                           for name, args, kwargs in calls], default=str)
    assert key(requests[0]) == key(requests[1])
    assert isinstance(sent(SimpleNamespace(calls=requests[0]), 0)[0]["content"], str)


# ── writer ──


@pytest.mark.parametrize("protocol, kind", [("chat", "image_url"), ("responses", "input_image")])
def test_about_me_and_pictures_together(protocol, kind):
    for history in ((), HISTORY):
        messages = build_writer(loaded(), protocol, history=history, student_information="<about_me>X</about_me>",
                                user_text="这题怎么做").messages
        first, last = messages[1], messages[-1]
        assert last["role"] == "user" and [part["type"] for part in last["content"]][-1] == kind
        head = first["content"] if history else first["content"][0]["text"]
        assert head.startswith("<about_me>X</about_me>")
        assert last["content"][0]["text"].endswith("这题怎么做")
        assert all(isinstance(message["content"], str) for message in messages[:-1])


def test_file_text_reaches_the_writer_without_a_word_about_searching():
    attachments = loaded(file("f"), file("g", name="long.pdf"), port=Port({
        "f": returned(pages("PAGE TEXT")), "g": {"reason_code": "too_long", "page_count": 40}}))
    system = build_writer(attachments).messages[0]["content"]
    block = system[system.rindex("<attachments>"):]
    assert "PAGE TEXT" in block and "long.pdf" in block and "search_material" not in block


def test_a_writer_that_takes_no_pictures_gets_plain_text():
    assert isinstance(build_writer(loaded(), "").messages[-1]["content"], str)
    assert build(attachments=da.AttachmentSet(), picture_protocol="chat") == build()


def write(gateway, attachments):
    return asyncio.run(dw.write_turn(EffectiveArm(arm="a", writer_model="chat-writer"),
                                     build_writer(attachments), dw.WriterContext(gateway=gateway)))


def test_a_writer_that_refuses_the_pictures_is_asked_without_them():
    gateway = WriterGateway([("", "HTTP 400: image"), ("  ", None), ("好。", None)])
    result = write(gateway, loaded())
    assert result.text == "好。" and result.pictures_refused and result.attempts == 3
    assert [len(images(call[1][3])) for call in gateway.calls] == [1, 0, 0]
    assert gateway.calls[1][1][3][-1] == build_writer(loaded(), "").messages[-1]
    # The call without pictures is a first attempt like any other; only the one after it is a retry.
    assert [call[2]["stream"] for call in gateway.calls] == [True, True, False]


def test_a_request_error_is_not_repeated_a_second_time():
    result = write(WriterGateway([("", "HTTP 400: image"), ("", "HTTP 400: other")]), loaded())
    # It fails without the pictures too, so they are not blamed.
    assert isinstance(result, dw.WriterFailure) and result.attempts == 2 and not result.pictures_refused


@pytest.mark.parametrize("error, tries", [("HTTP 404: no endpoint", 1), ("HTTP 500: image", 2)])
def test_the_writer_tries_without_pictures_when_calls_with_them_keep_failing(error, tries):
    gateway = WriterGateway([("", error)] * tries + [("好的，答案是 3。", None)])
    result = write(gateway, loaded())
    assert isinstance(result, dw.WriterResult) and result.pictures_refused
    assert result.attempts == tries + 1
    refused = write(WriterGateway([("", error)] * 9), loaded())
    assert isinstance(refused, dw.WriterFailure) and not refused.pictures_refused


@pytest.mark.parametrize("model", ["resp", "chat"])
@pytest.mark.parametrize("error, tries", [
    ("HTTP 404: no endpoint takes images", 1), ("HTTP 500: image", 3), ("tool_response_incomplete", 3)])
def test_the_planner_tries_without_pictures_when_calls_with_them_keep_failing(model, error, tries, monkeypatch):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    attachments = loaded()
    result, gateway = plan_with([({}, error)] * tries + [submit(model)], attachments, model)
    assert isinstance(result, dp.PlannerResult) and len(gateway.calls) == tries + 2
    assert not images(sent(gateway, tries + 1))
    if model == "chat":  # the Responses fake records the live list, so only its last state is seen
        assert images(sent(gateway, tries - 1))
    assert "没能看" in attachments.student_notes(english=False)[0]


@pytest.mark.parametrize("error", ["HTTP 400: x", "HTTP 404: x", "HTTP 500: x"])
def test_pictures_are_not_blamed_when_the_call_fails_without_them_too(error, monkeypatch):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    attachments = loaded()
    result, gateway = plan_with([({}, error)] * 9, attachments)
    assert isinstance(result, dp.PlannerFailure) and not images(sent(gateway, -1))
    assert attachments.pictures and attachments.student_notes(english=False) == ()


def test_a_rate_limit_is_no_reason_to_leave_pictures_out(monkeypatch):
    monkeypatch.setattr(dp, "TRANSIENT_RETRY_DELAY_SECONDS", 0)
    _result, gateway = plan_with([({}, "HTTP 429: slow down")] * 9, loaded())
    assert all(images(sent(gateway, i)) for i in range(len(gateway.calls)))


def test_a_plan_from_before_a_turn_is_the_last_resort():
    early = plan("from the picture as it lay")
    failing = [({}, "content_filtered")] * 2  # with the pictures and without
    first = [reply("resp", (OUTLINE, early)), reply("resp", turn_call())]
    failed, _ = plan_with([*first, *failing], loaded())
    kept, _ = plan_with([reply("resp", (OUTLINE, early)), *failing], loaded())
    assert type(failed) is type(kept) is dp.PlannerResult and failed.plan.said() == "from the picture as it lay"
    result, _ = plan_with([*first, submit("resp")], loaded())
    assert result.plan.said() == GOOD["points"][0]["notes"][0]["note"]
