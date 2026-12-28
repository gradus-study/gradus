# Modified by the Gradus project, 2026.
"""Pictures in the agent loop: what the model gets, what is counted, and what is kept."""

from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from deeptutor.access.account import account_context
from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.agents.loop import agent_loop as agent_loop_mod
from deeptutor.agents.loop.pipeline import CONTEXT_WINDOW_GUARD_RATIO
from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline
from deeptutor.core.context import Attachment, TurnRuntimeContext, UnifiedContext
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.services.llm.config import clear_llm_config_cache
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.visual_assets import VisualAssetStore
from deeptutor.tools.builtin import RAGTool
from tests._support.agent_loop import (  # noqa: F401 - fixtures
    _answer_text,
    _isolated_runtime,
    _llm_chunk,
    _LoopTestTool,
    _Registry,
    _result,
    _run,
    _ScriptedChatClient,
    loop_catalog,
    loop_libraries,
    no_sandbox,
    registered_test_tools,
)

pytestmark = pytest.mark.real_llm_resolver


class _SourceEvidenceRegistry(_Registry):
    def build_openai_schemas(self, _enabled):
        schemas = super().build_openai_schemas(_enabled)
        return [
            *schemas,
            {
                "type": "function",
                "function": {
                    "name": "rag",
                    "description": "Search selected sources",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "kb_name": {"type": "string"},
                        },
                        "required": ["query", "kb_name"],
                    },
                },
            },
        ]

    async def execute(self, name, **kwargs):
        if name == "rag":
            return await RAGTool().execute(**kwargs)
        return await super().execute(name, **kwargs)


def _source_evidence_scenario(monkeypatch, libraries, casdoor_models, evidence, fields):
    library = libraries.site("kb", {"lesson.pdf": b"source document with a figure"}, **fields)
    picture = BytesIO()
    Image.new("RGB", (3, 2), color=(17, 99, 211)).save(picture, "PNG")
    asset_id = library.add_figure(
        "lesson.pdf",
        picture.getvalue(),
        page_idx=2,
        image_caption=["Figure 1.1 Learning curve"],
    )
    record, data = VisualAssetStore(library.folder).read(asset_id)
    if evidence == "missing":
        [picture_file] = library.folder.rglob(f"{asset_id}*")
        picture_file.unlink()
    casdoor_models(loop_catalog("gpt-3.5-turbo" if evidence == "text_only" else "gpt-4o"))
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "figure",
                            "name": "rag",
                            "arguments": '{"query":"Figure 1.1 curve","kb_name":"admin:kb:kb"}',
                        },
                        {"id": "other", "name": "web_search", "arguments": '{"query":"context"}'},
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Source-backed explanation.", finish_reason="stop")],
        ]
    )
    pipeline = MasteryLoopPipeline(language="en")
    pipeline.registry = _SourceEvidenceRegistry()
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s",
        user_message="Explain the original figure.",
        knowledge_bases=["admin:kb:kb"],
    )
    return SimpleNamespace(record=record, data=data), pipeline, client, context


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", ["available", "text_only", "missing", "inaccessible"])
async def test_active_mastery_retrieves_verified_pixels_without_persisting_them(
    monkeypatch, libraries, make_user, casdoor_models, evidence
):
    """#1611: exercise the active Mastery loop, real RAG tool and verified store."""
    import base64

    student = make_user("student-1")
    fields = {"visible_to_students": evidence != "inaccessible"}
    with account_context(student.id):
        candidate, pipeline, client, context = _source_evidence_scenario(
            monkeypatch, libraries, casdoor_models, evidence, fields
        )
        events = await _run(pipeline, context)

    request = client.calls[1]["messages"]
    images = [
        part
        for msg in request
        if isinstance(msg.get("content"), list)
        for part in msg["content"]
        if part.get("type") == "image_url"
    ]
    if evidence == "available":
        assert len(images) == 1
        assert context.extension("source_visual_evidence")["image_hashes"] == [
            candidate.record["image_sha256"]
        ]
        header, payload = images[0]["image_url"]["url"].split(",", 1)
        data = base64.b64decode(payload)
        assert data == candidate.data
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            actual_mime = "image/webp"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            actual_mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            actual_mime = "image/jpeg"
        else:
            actual_mime = "application/octet-stream"
        assert header == f"data:{actual_mime};base64"
        assert actual_mime == candidate.record["mime_type"]
        tool_positions = [i for i, msg in enumerate(request) if msg.get("role") == "tool"]
        image_position = next(
            i
            for i, msg in enumerate(request)
            if msg.get("content") and isinstance(msg["content"], list)
        )
        assert image_position > max(tool_positions)
        assert candidate.record["asset_id"] in str(request[image_position])
    else:
        assert images == []
        assert context.extension("source_visual_evidence")["image_hashes"] == []
        tool_text = next(msg["content"] for msg in request if msg.get("tool_call_id") == "figure")
        said = {
            "text_only": "The selected model cannot inspect pixels",
            "missing": "Original figure bytes are unavailable or invalid.",
            "inaccessible": "Knowledge base access denied",
        }
        assert said[evidence] in tool_text
    assert "base64" not in json.dumps(context.runtime.model_turn)
    assert "data:image" not in str(events)


@pytest.mark.asyncio
async def test_active_loop_bounds_source_images_across_rounds_and_retains_fallback(monkeypatch):
    """Private source evidence is bounded and rejected pixels are not retried each round."""
    from copy import deepcopy

    from deeptutor.services.llm.multimodal import has_image_parts

    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {"id": "one", "name": "web_search", "arguments": '{"query":"one"}'}
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [
                _llm_chunk(
                    tool_calls=[
                        {"id": "two", "name": "web_search", "arguments": '{"query":"two"}'}
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Continue.", finish_reason="length")],
            [_llm_chunk(content="Done.", finish_reason="stop")],
        ]
    )
    create = client.chat.completions.create
    attempts = []

    async def reject_latest_images(**kwargs):
        attempts.append(deepcopy(kwargs["messages"]))
        if client.call_count == 2 and has_image_parts(kwargs["messages"]):
            raise RuntimeError("image input is not supported")
        return await create(**kwargs)

    client.chat.completions.create = reject_latest_images
    pipeline = AgenticChatPipeline(language="en")
    pipeline.model = "gpt-3.5-turbo"
    registry = get_tool_registry()
    registry.register(_LoopTestTool("web_search", registry=registry, add_images=True))
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(session_id="s", user_message="Explain source figures.")
    await _run(pipeline, context)
    images = [
        part["image_url"]["url"]
        for msg in attempts[2]
        if isinstance(msg.get("content"), list)
        for part in msg["content"]
        if part.get("type") == "image_url"
    ]
    assert images == ["data:image/png;base64,20", "data:image/png;base64,21"]
    assert not has_image_parts(attempts[3])
    assert not has_image_parts(attempts[4])
    assert "base64" not in json.dumps(context.runtime.model_turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("room_for_schemas", [False, True])
async def test_context_guard_counts_the_tool_schemas_each_request_carries(
    monkeypatch, casdoor_models, room_for_schemas
):
    call = {"id": "a", "name": "web_search", "arguments": '{"query":"test"}'}
    earlier = {"name": "web_search", "arguments": '{"query":"source"}'}
    history = [
        {"role": "user", "content": "Before"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": f"old-{i}", "type": "function", "function": earlier} for i in range(9)
            ],
        },
        # The guard never drops the newest eight results of a turn that has called tools.
        *(
            {"role": "tool", "tool_call_id": f"old-{i}", "content": f"evidence {i}"}
            for i in range(9)
        ),
        {"role": "assistant", "content": "Noted."},
    ]

    async def requests():
        client = _ScriptedChatClient(
            [
                [_llm_chunk(tool_calls=[call], finish_reason="tool_calls")],
                [_llm_chunk(content="Answer", finish_reason="stop")],
            ]
        )
        pipeline = AgenticChatPipeline(language="en", initial_tool_choice="web_search")
        monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
        context = UnifiedContext(
            session_id="s",
            user_message="Search",
            enabled_tools=["web_search"],
            runtime=TurnRuntimeContext(model_history=history),
        )
        assert _answer_text(await _run(pipeline, context)) == "Answer"
        return pipeline, client.calls

    pipeline, [_first, last] = await requests()
    messages = sum(pipeline._request_message_tokens(msg) for msg in last["messages"])
    schemas = pipeline._tool_schema_tokens(last["tools"])
    assert schemas > 500
    # The messages alone always fit into the window; with the schemas only one of the two does.
    needed = messages + (schemas + 50 if room_for_schemas else schemas // 2)
    window = int(needed / CONTEXT_WINDOW_GUARD_RATIO)
    casdoor_models(loop_catalog(context_window=window, max_tokens=16))
    clear_llm_config_cache()  # As when the administrator saves the settings.

    pipeline, sent = await requests()

    assert [bool(request["tools"]) for request in sent] == [True, True]
    kept = "evidence 0" if room_for_schemas else pipeline._tool_result_snip_marker()
    assert [request["messages"][3]["content"] for request in sent] == [kept, kept]


USER_IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}}


@pytest.mark.asyncio
async def test_empty_round_nudge_keeps_multimodal_user_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A nudge must extend a multimodal user message, never stringify it.

    A chat PDF's embedded images ride in the trailing user message's content
    parts. A round that finishes with nothing to replay leaves that message
    trailing, so the recovery directive is appended to it; rebuilding the
    message as a string folds every ``data:...;base64,`` payload into prompt
    text and the next round bills image bytes as language tokens.
    """
    client = _ScriptedChatClient(
        [
            # Round 1: an empty finish — no text, no reasoning, no tool call.
            [_llm_chunk(finish_reason="stop")],
            # Round 2 (after the nudge): a real answer.
            [_llm_chunk(content="Here is the real answer.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s1",
        user_message="[Attached Documents]\nQuestion sheet",
        attachments=[Attachment(type="image", base64="YWJj", mime_type="image/png")],
    )

    events = await _run(pipeline, context)

    assert client.call_count == 2
    # The round the provider receives still carries the image as an image.
    wire = client.calls[1]["messages"][-1]
    durable = context.runtime.model_turn["messages"][-2]
    assert wire["role"] == durable["role"] == "user"
    assert [part["type"] for part in durable["content"]] == ["text", "image_url"]
    for content in (wire["content"], durable["content"]):
        assert content[0]["text"].startswith("[Attached Documents]\nQuestion sheet")
        assert "internal reasoning" in content[0]["text"]
        assert content[-1] == USER_IMAGE
    result = _result(events)
    assert result.metadata["response"] == "Here is the real answer."
    assert result.metadata["completed"] is True


@pytest.mark.asyncio
async def test_pure_image_message_gets_its_own_directive_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A picture sent without a word stays a picture beside the directive."""
    client = _ScriptedChatClient(
        [
            [_llm_chunk(finish_reason="stop")],
            [_llm_chunk(content="Answered from the image.")],
        ]
    )
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s1",
        user_message="",
        attachments=[Attachment(type="image", base64="YWJj", mime_type="image/png")],
    )

    events = await _run(pipeline, context)

    [text, _label, image] = client.calls[1]["messages"][-1]["content"]
    assert text["text"].startswith("Your previous round produced only internal reasoning")
    assert image == USER_IMAGE
    assert _answer_text(events) == "Answered from the image."
    # A message without any text part, as other clients store it.
    messages = [{"role": "user", "content": [USER_IMAGE]}]
    agent_loop_mod.AgentLoop._append_loop_instruction(messages, "Answer now.")
    assert messages[0]["content"] == [USER_IMAGE, {"type": "text", "text": "Answer now."}]


@pytest.mark.asyncio
async def test_wire_deduplicates_user_images_without_mutating_model_history(monkeypatch):
    history = [
        {"role": "user", "content": [USER_IMAGE]},
        {"role": "assistant", "content": "answer"},
    ]
    original = deepcopy(history)
    client = _ScriptedChatClient([[_llm_chunk(content="answer")]])
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s",
        user_message="again",
        attachments=[Attachment(type="image", base64="YWJj", mime_type="image/png")],
        runtime=TurnRuntimeContext(model_history=history),
    )

    await _run(pipeline, context)

    [_system, first, _answer, *_snapshots, last] = client.calls[0]["messages"]
    assert first["content"][-1] == USER_IMAGE
    assert USER_IMAGE not in last["content"]
    assert last["content"][0]["text"] == "again"
    assert "Repeated image" in last["content"][1]["text"]
    assert history == original
    [*_, asked, _reply] = context.runtime.model_turn["messages"]
    assert asked["content"] == [{"type": "text", "text": "again"}, USER_IMAGE]


@pytest.mark.asyncio
@pytest.mark.parametrize("distinct", [False, True])
async def test_request_guard_budgets_projected_images_and_preserves_tool_history(
    monkeypatch, casdoor_models, distinct
):
    messages = []
    for turn in range(4):
        images = [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,image-{4 * turn + i if distinct else i}"
                },
            }
            for i in range(4)
        ]
        messages.extend(
            [
                {"role": "user", "content": images},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call-{turn}",
                            "type": "function",
                            "function": {"name": "web_search", "arguments": '{"query":"source"}'},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": f"call-{turn}", "content": f"evidence {turn}"},
                {"role": "assistant", "content": "answer"},
            ]
        )
    original = deepcopy(messages)
    client = _ScriptedChatClient([[_llm_chunk(content="answer")]])
    casdoor_models(loop_catalog(context_window=60000, max_tokens=4096))
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s",
        user_message="again",
        runtime=TurnRuntimeContext(model_history=messages),
    )

    await _run(pipeline, context)

    wire_tools = [
        message["content"] for message in client.calls[0]["messages"] if message["role"] == "tool"
    ]
    expected = (
        [pipeline._tool_result_snip_marker()] * 4
        if distinct
        else [f"evidence {turn}" for turn in range(4)]
    )
    assert wire_tools == expected
    assert messages == original


@pytest.mark.asyncio
async def test_image_fallback_strips_all_canonical_copies_after_wire_deduplication(
    monkeypatch, casdoor_models
):
    from deeptutor.services.llm.multimodal import has_image_parts

    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {"id": "search-1", "name": "web_search", "arguments": '{"query":"text"}'}
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Text answer.")],
        ]
    )
    create = client.chat.completions.create
    attempted = []

    async def reject_images(**kwargs):
        attempted.append(deepcopy(kwargs["messages"]))
        if has_image_parts(kwargs["messages"]):
            raise RuntimeError("image input is not supported")
        return await create(**kwargs)

    client.chat.completions.create = reject_images
    casdoor_models(loop_catalog("gpt-3.5-turbo"))
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s",
        user_message="again",
        attachments=[Attachment(type="image", base64="YWJj", mime_type="image/png")],
        runtime=TurnRuntimeContext(model_history=[{"role": "user", "content": [USER_IMAGE]}]),
    )
    await _run(pipeline, context)
    messages = context.runtime.model_turn["messages"]
    assert len(attempted) == 3
    assert has_image_parts(attempted[0])
    assert not has_image_parts(attempted[1])
    assert not has_image_parts(attempted[2])
    assert not has_image_parts(messages)
    assert context.extension("source_visual_evidence")["image_hashes"] == []
    assert "Repeated image" not in str(messages)


@pytest.mark.asyncio
async def test_a_found_picture_that_cannot_be_opened_is_named(monkeypatch, libraries):
    """The picture's file disappears between the search and the reading of its pixels."""
    library = libraries.site("kb", {"lesson.pdf": b"source document with a figure"})
    picture = BytesIO()
    Image.new("RGB", (3, 2)).save(picture, "PNG")
    asset_id = library.add_figure("lesson.pdf", picture.getvalue(), page_idx=2)

    async def search(self, query, **_kwargs):
        [file] = library.folder.rglob(f"{asset_id}*")
        file.unlink()
        return {
            "content": "The source contains a learning curve.",
            "sources": [{"visual_asset_id": asset_id}],
        }

    # No engine of today names a picture in an ordinary search, so the result is made up.
    monkeypatch.setattr(LibrarySearchPipeline, "search", search)

    result = await RAGTool().execute(query="curve", kb_name=library.ref, _vision_supported=True)

    assert result.content == (
        "The source contains a learning curve."
        "\nRetrieved source visuals were unavailable for pixel inspection."
    )
    assert result.model_message is None
