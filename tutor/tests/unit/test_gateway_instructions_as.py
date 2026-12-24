"""Where the gateway puts the system prompt, per the model's `instructions_as` option."""

import asyncio
import json

import httpx2
import pytest

from tm.infra.model_gateway import ModelGateway
from tm.infra.registry import ModelRegistry

SYSTEM = "SYNTHETIC-SYSTEM"
USER = {"role": "user", "content": "question"}
CALL = {"type": "function_call", "id": "fc0", "call_id": "call0", "name": "add_step",
        "arguments": '{"goal":"one"}', "status": "completed"}
CALL_OUTPUT = {"type": "function_call_output", "call_id": "call0", "output": '{"ok":true}'}


def _registry(option=None):
    model = {"id": "m", "provider": "synthetic", "model": "m"}
    if option is not None:
        model["instructions_as"] = option
    return ModelRegistry({"providers": {"synthetic": {"base_url": "http://stub/v1", "api_key_fallback": "k"}},
                          "models": [model]})


def _sse(event):
    return ("data: " + json.dumps(event) + "\n\n").encode()


def _respond(request):
    path = request.url.path
    if path.endswith("/chat/completions"):
        return httpx2.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": "ok"}}]})
    if json.loads(request.content).get("stream"):
        body = _sse({"type": "response.completed", "response": {"status": "completed", "output": [CALL]}})
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)
    return httpx2.Response(200, json={"status": "completed", "output_text": "ok"})


def _gateway(option, sent):
    def handle(request):
        sent.append(request.content)
        return _respond(request)
    registry = _registry(option) if option != "unregistered" else None
    return ModelGateway(registry=registry, transport=httpx2.MockTransport(handle))


def _call(path, option, input_items=None):
    """Run one gateway call path and return (raw request bodies, error)."""
    sent = []
    gateway = _gateway(option, sent)
    messages = [{"role": "system", "content": SYSTEM}, USER]
    args = ("http://stub/v1", "k", "m")

    async def run():
        if path == "responses":
            return await gateway.responses(*args, messages, 100, 0.2, 5)
        if path == "chat":
            return await gateway.chat(*args, messages, 100, 0.2, 5)
        if path == "chat_tools":
            return await gateway.chat_tools(*args, messages, 100, 0.2, 5, tools=[])
        return await gateway.responses_tools(*args, input_items or [USER], 100, 0.2, 5,
                                             instructions=SYSTEM, tools=[])

    _reply, error = asyncio.run(run())
    return sent, error


PATHS = ("responses", "chat", "chat_tools", "responses_tools")


@pytest.mark.parametrize("path", PATHS)
def test_default_mode_keeps_the_request_bytes_of_existing_models(path):
    baseline, error = _call(path, "unregistered")
    assert error is None and len(baseline) == 1
    for option in (None, "instructions"):
        sent, error = _call(path, option)
        assert error is None and sent == baseline
    body = json.loads(baseline[0])
    if path == "responses_tools":
        assert body["instructions"] == SYSTEM and body["input"] == [USER]
    else:
        key = "input" if path == "responses" else "messages"
        assert body[key] == [{"role": "system", "content": SYSTEM}, USER]
        assert "instructions" not in body


@pytest.mark.parametrize("path", PATHS)
def test_developer_mode_sends_the_system_prompt_as_a_leading_developer_item(path):
    sent, error = _call(path, "developer")
    assert error is None and len(sent) == 1
    body = json.loads(sent[0])
    key = "messages" if path.startswith("chat") else "input"
    assert body[key] == [{"role": "developer", "content": SYSTEM}, USER]
    assert "instructions" not in body
    assert "system" not in json.dumps(body[key])


def test_developer_item_stays_ahead_of_replayed_tool_items_across_rounds():
    """Each round resends the replay; the developer item leads and tool items keep their order."""
    rounds = [[USER], [USER, CALL, CALL_OUTPUT], [USER, CALL, CALL_OUTPUT, {**CALL, "call_id": "call1"},
                                                  {**CALL_OUTPUT, "call_id": "call1"}]]
    for replay in rounds:
        sent, error = _call("responses_tools", "developer", replay)
        assert error is None
        body = json.loads(sent[0])
        assert "instructions" not in body
        assert body["input"] == [{"role": "developer", "content": SYSTEM}, *replay]


def test_developer_mode_omits_an_empty_developer_item():
    sent = []
    gateway = _gateway("developer", sent)
    asyncio.run(gateway.responses_tools("http://stub/v1", "k", "m", [USER], 100, 0.2, 5,
                                        instructions="", tools=[]))
    body = json.loads(sent[0])
    assert body["input"] == [USER] and "instructions" not in body


@pytest.mark.parametrize("path", PATHS)
def test_invalid_option_fails_the_call_without_sending(path):
    sent, error = _call(path, "system")
    assert sent == [] and error and "instructions_as" in error


def test_registry_option_defaults_and_validation():
    assert ModelRegistry().instructions_as("m") == "instructions"
    assert _registry().instructions_as("m") == "instructions"
    assert _registry("developer").instructions_as("m") == "developer"
    with pytest.raises(ValueError):
        _registry("system").instructions_as("m")
