# Modified by the Gradus project, 2026.
"""Source visual provenance, KB scope, and model pixel delivery."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

from PIL import Image
import pytest

from deeptutor.services.rag.tm_blocks.visuals import TmVisualAssetCandidateFactory
from deeptutor.services.rag.visual_assets import (
    VisualAssetStore,
)
from tests._support.visuals import visual_block


def _fixture(tmp_path: Path, *, suffix: str = ".pdf", engine: str = "mineru"):
    kb_dir = tmp_path / "kb"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    source = raw / f"lesson{suffix}"
    source.write_bytes(b"source document with a figure")
    assets = tmp_path / "parse-cache" / "images"
    assets.mkdir(parents=True)
    image = assets / "figure.png"
    Image.new("RGB", (3, 2), color=(17, 99, 211)).save(image)
    block = visual_block(
        source,
        image,
        caption="Learning curve",
        page_index=2 if engine == "mineru" else 0,
        bbox=(10, 20, 100, 200) if engine == "mineru" else None,
        parser_signature=f"{engine}-signature",
        parser_engine=engine,
    )
    return kb_dir, source, image, block


@pytest.mark.parametrize(
    ("suffix", "engine"),
    [(".pdf", "mineru"), (".epub", "text_only")],
)
def test_verified_source_visual_contract_and_lifecycle(tmp_path: Path, suffix: str, engine: str):
    kb_dir, source, image, block = _fixture(tmp_path, suffix=suffix, engine=engine)
    candidate = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert candidate is not None
    candidates = [candidate]
    record = candidates[0].record
    repeated = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert repeated is not None
    assert record["asset_id"] == repeated.record["asset_id"]
    assert record["source_path"] == source.name
    assert record["source_document_id"]
    assert record["parser_engine"] == engine
    assert record["caption"] == "Learning curve"
    if engine == "mineru":
        assert record["page_index"] == 2
        assert record["page_number"] == 3
        assert record["bbox"] == [10, 20, 100, 200]
        assert record["source_locator"] == "tm_blocks:figure-0"
    else:
        assert record["page_index"] == 0
        assert record["source_locator"] == "tm_blocks:figure-0"

    store = VisualAssetStore(kb_dir)
    store.publish(candidates, replace=True)
    stored = store.read(record["asset_id"])
    assert stored is not None and stored[0] == record
    assert stored[1] == candidates[0].data
    assert store.read("../manifest.json") is None
    persisted = store._path(record["asset_id"], record["mime_type"])
    persisted.write_bytes(b"\x89PNG\r\n\x1a\ncorrupted")
    assert store.read(record["asset_id"]) is None
    store.publish(candidates, replace=True)
    newer = visual_block(
        source,
        image,
        caption=block.caption,
        page_index=block.page_index,
        bbox=block.bbox,
        source_hash=block.source_hash,
        parser_signature="new-parser-signature",
        parser_engine=block.parser_engine,
    )
    newer_candidate = TmVisualAssetCandidateFactory().candidate(newer, kb_dir=kb_dir)
    assert newer_candidate is not None
    store.publish([newer_candidate])
    assert store.read(record["asset_id"]) is not None  # older index version remains valid
    assert store.read(newer_candidate.record["asset_id"]) is not None
    moved = kb_dir / "raw" / "folder" / source.name
    moved.parent.mkdir()
    source.rename(moved)
    store.move_source(source.name, f"folder/{source.name}")
    assert store.records()[record["asset_id"]]["source_path"] == f"folder/{source.name}"
    store.remove_source(f"folder/{source.name}")
    assert store.read(record["asset_id"]) is None
    assert store.read(newer_candidate.record["asset_id"]) is None
    assert not persisted.exists()


def test_large_existing_manifest_remains_readable_and_accepts_more_figures(tmp_path: Path):
    """#1802: a corpus beyond the old 16 MiB limit must retain every reference."""
    import deeptutor.services.rag.visual_assets as assets_module

    kb_dir, source, image, block = _fixture(tmp_path)
    original = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert original is not None
    store = VisualAssetStore(kb_dir)
    store.publish([original])
    # Model a legacy manifest from a figure-heavy KB without 15,000 image copies.
    records = {
        f"{index:064x}": {**original.record, "asset_id": f"{index:064x}", "context": "x" * 1000}
        for index in range(11000)
    }
    records[original.record["asset_id"]] = original.record
    store.manifest_path.write_text(json.dumps({"version": 1, "assets": records}), encoding="utf-8")
    assert store.manifest_path.stat().st_size > 16 * 1024 * 1024
    assert store.read(original.record["asset_id"]) is not None
    second = assets_module.VisualAssetCandidate(
        path=image,
        record={**original.record, "asset_id": "a" * 64},
        data=original.data,
        input_sha256=original.input_sha256,
    )
    store.publish([second])
    assert len(store.records()) == len(records) + 1
    assert store.read(original.record["asset_id"]) is not None
    assert store.read(second.record["asset_id"]) is not None


@pytest.mark.parametrize("operation", ["publish", "remove_source", "move_source"])
def test_unreadable_manifest_is_reported_and_never_overwritten(tmp_path: Path, caplog, operation):
    kb_dir, source, _image, block = _fixture(tmp_path)
    candidate = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert candidate is not None
    store = VisualAssetStore(kb_dir)
    store.publish([candidate])
    store.manifest_path.write_bytes(b"{broken manifest")
    before = store.manifest_path.read_bytes()
    assert store.read(candidate.record["asset_id"]) is None
    assert "Cannot read source figures for KB 'kb'" in caplog.text
    with pytest.raises(OSError, match="Cannot read visual asset manifest"):
        if operation == "publish":
            store.publish([candidate])
        elif operation == "remove_source":
            store.remove_source(source.name)
        else:
            store.move_source(source.name, "moved.pdf")
    assert store.manifest_path.read_bytes() == before


def test_changed_image_does_not_replace_existing_manifest(tmp_path: Path):
    kb_dir, source, image, block = _fixture(tmp_path)
    candidate = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert candidate is not None
    store = VisualAssetStore(kb_dir)
    store.publish([candidate])
    before = store.manifest_path.read_bytes()
    image.write_bytes(b"not an image anymore")
    with pytest.raises(OSError, match="Source image changed"):
        store.publish([candidate])
    assert store.manifest_path.read_bytes() == before
    assert store.read(candidate.record["asset_id"]) is not None


def test_size_count_and_rebuild_cleanup(tmp_path: Path, monkeypatch):
    import deeptutor.services.rag.visual_assets as assets_module

    kb_dir, source, image, block = _fixture(tmp_path)
    store = VisualAssetStore(kb_dir)
    first = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert first is not None
    store.publish([first])
    source.unlink()
    store.publish([], prune_missing=True)
    assert store.read(first.record["asset_id"]) is None

    source.write_bytes(b"source document with a figure")
    monkeypatch.setattr(assets_module, "MAX_IMAGE_BYTES", 10)
    assert TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir) is None
    monkeypatch.setattr(assets_module, "MAX_IMAGE_BYTES", 5 * 1024 * 1024)
    extra_blocks = [block]
    for index in range(2):
        extra = image.parent / f"extra-{index}.png"
        Image.new("RGB", (3, 2), color=(index * 60, 0, 0)).save(extra)
        extra_blocks.append(
            visual_block(
                source,
                extra,
                block_id=f"extra-{index}",
                block_order=index + 1,
                caption=f"Extra {index}",
                source_hash=block.source_hash,
            )
        )
    factory = TmVisualAssetCandidateFactory()
    candidates = [
        candidate
        for item in extra_blocks
        if (candidate := factory.candidate(item, kb_dir=kb_dir)) is not None
    ]
    assert len(candidates) == 3


def test_visual_preview_enforces_kb_scope_and_verified_bytes(tmp_path: Path, monkeypatch):
    import importlib

    from fastapi import HTTPException

    import deeptutor.services.config as config_module

    monkeypatch.setattr(config_module, "load_config_with_main", lambda *_args: {})
    knowledge = importlib.import_module("deeptutor.api.routers.knowledge")

    kb_dir, source, image, block = _fixture(tmp_path)
    candidate = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert candidate is not None
    VisualAssetStore(kb_dir).publish([candidate])
    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", lambda _kb_name: kb_dir / "raw")
    response = asyncio.run(knowledge.serve_kb_visual_asset("kb", candidate.record["asset_id"]))
    assert response.body == candidate.data
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"

    def denied(_kb_name):
        raise HTTPException(status_code=403, detail="Knowledge base is not assigned to you")

    monkeypatch.setattr(knowledge, "_resolve_kb_raw_dir", denied)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(knowledge.serve_kb_visual_asset("kb", candidate.record["asset_id"]))
    assert exc.value.status_code == 403


def test_hundred_figure_fulltext_index_index_delivers_late_pixels_through_access(
    tmp_path, monkeypatch
):
    from deeptutor.access import knowledge as knowledge_access
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
    from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import (
        FulltextIndex,
    )
    from deeptutor.services.rag.source_pages import source_digest
    from deeptutor.services.rag.tm_blocks.page_text import PageText
    from deeptutor.services.rag.tm_blocks.visuals import TmVisualBlock
    from deeptutor.tools import rag_tool
    from deeptutor.tools.builtin import RAGTool

    kb_dir, source, image, _parsed = _fixture(tmp_path)
    digest = source_digest(source)
    pages = []
    for number in range(100):
        caption = f"latefigure{number + 1}"
        visual = TmVisualBlock(
            source_path=source,
            document_key=source.name,
            source_hash=digest,
            parser_signature="fixture",
            parser_engine="mineru",
            file_name=source.name,
            block_id=f"figure-{number}",
            block_order=0,
            kind="image",
            page_index=number,
            caption=caption,
            page_context=caption,
            bbox=None,
            image_path=image,
            table_html="",
            references=(),
        )
        pages.append(
            PageText(
                page_index=number,
                text=caption,
                block_spans=[],
                metadata={
                    "document_key": source.name,
                    "source_digest": digest,
                    "file_name": source.name,
                    "page_index": number,
                    "page": number + 1,
                    "page_status": "searchable",
                },
                visual_blocks=(visual,),
            )
        )
    pipeline = FulltextIndex(str(tmp_path), cache_root=tmp_path / "cache")
    monkeypatch.setattr(pipeline, "_load_source_documents", lambda *_args, **_kwargs: pages)
    assert pipeline._initialize_sync("kb", [str(source)])
    version = next(kb_dir.glob("version-*"))
    with storage.VisualBlockReader(storage.database_path(version)) as reader:
        records = reader.block_ids(source.name, digest, ["figure-99"])
    assert len(records) == 1 and records[0]["page_index"] == 99
    record = records[0]
    retrieved = pipeline._search_sync("latefigure100", "kb", top_k=1, document_keys=[source.name])
    assert retrieved["sources"][0]["page_index"] == 99
    assert "latefigure100" in retrieved["content"]
    asset_id = record["asset_id"]
    expected_pixels = VisualAssetStore(kb_dir).read(asset_id)[1]
    image.unlink()
    assert VisualAssetStore(kb_dir).read(asset_id)[1] == expected_pixels
    monkeypatch.setattr(
        knowledge_access,
        "resolve_for_rag",
        lambda _name: SimpleNamespace(name="kb", base_dir=tmp_path),
    )

    async def search(**_kwargs):
        return {
            **retrieved,
            "sources": [{**retrieved["sources"][0], "visual_asset_id": asset_id}],
        }

    monkeypatch.setattr(rag_tool, "rag_search", search)
    result = asyncio.run(
        RAGTool().execute(query="latefigure100", kb_name="kb", _vision_supported=True)
    )
    assert result.sources[0]["page_index"] == 99
    uri = result.model_message["content"][1]["image_url"]["url"]
    assert base64.b64decode(uri.split(",", 1)[1]) == expected_pixels


def test_rag_tool_sends_exact_retrieved_pixels_to_vision_model(tmp_path: Path, monkeypatch):
    from deeptutor.access import knowledge as knowledge_access
    from deeptutor.services.workspace import context as workspace_context
    from deeptutor.tools import rag_tool
    from deeptutor.tools.builtin import RAGTool

    kb_dir, source, image, block = _fixture(tmp_path)
    record = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert record is not None
    VisualAssetStore(kb_dir).publish([record], replace=True)
    monkeypatch.setattr(
        knowledge_access,
        "resolve_for_rag",
        lambda kb_name: SimpleNamespace(name="kb", base_dir=tmp_path) if kb_name == "kb" else None,
    )
    monkeypatch.setattr(workspace_context, "current_workspace_id", lambda: "study")

    async def search(**_kwargs):
        return {
            "answer": "A learning curve is cited.",
            "sources": [
                {
                    "title": "lesson.pdf",
                    "visual_asset_id": record.record["asset_id"],
                    "caption": "Learning curve",
                    "source": "/etc/passwd",
                }
            ],
        }

    monkeypatch.setattr(rag_tool, "rag_search", search)
    result = asyncio.run(
        RAGTool().execute(query="learning curve", kb_name="kb", _vision_supported=True)
    )
    assert result.model_message is not None
    parts = result.model_message["content"]
    assert parts[0]["type"] == "text"
    assert record.record["asset_id"] in parts[0]["text"]
    assert "Learning curve" not in parts[0]["text"]
    assert parts[1]["type"] == "image_url"
    data_uri = parts[1]["image_url"]["url"]
    assert data_uri.startswith(f"data:{record.record['mime_type']};base64,")
    assert base64.b64decode(data_uri.split(",", 1)[1]) == record.data
    assert result.sources[0]["visual_asset_url"].endswith(
        f"{record.record['asset_id']}?dt_workspace=study"
    )
    assert "base64" not in str(result.metadata)

    text_only = asyncio.run(
        RAGTool().execute(query="learning curve", kb_name="kb", _vision_supported=False)
    )
    assert text_only.model_message is None
    assert "cannot inspect source image pixels" in text_only.content

    monkeypatch.setattr(knowledge_access, "resolve_for_rag", lambda _kb_name: None)
    inaccessible = asyncio.run(
        RAGTool().execute(query="learning curve", kb_name="kb", _vision_supported=True)
    )
    assert inaccessible.model_message is None

    monkeypatch.setattr(
        knowledge_access,
        "resolve_for_rag",
        lambda _kb_name: SimpleNamespace(name="different-kb", base_dir=tmp_path),
    )
    cross_kb = asyncio.run(
        RAGTool().execute(query="learning curve", kb_name="kb", _vision_supported=True)
    )
    assert cross_kb.model_message is None


def test_rag_model_payload_is_bounded_to_two_images(tmp_path: Path, monkeypatch):
    from deeptutor.access import knowledge as knowledge_access
    from deeptutor.tools import rag_tool
    from deeptutor.tools.builtin import RAGTool

    kb_dir, source, image, block = _fixture(tmp_path)
    blocks = [block]
    for index in range(2):
        extra = image.parent / f"extra-{index}.png"
        Image.new("RGB", (3, 2), color=(0, index * 60, 10)).save(extra)
        blocks.append(
            visual_block(
                source,
                extra,
                block_id=f"extra-{index}",
                block_order=index + 1,
                page_index=block.page_index,
                caption=f"Extra figure {index}",
                source_hash=block.source_hash,
            )
        )
    factory = TmVisualAssetCandidateFactory()
    candidates = [
        candidate
        for item in blocks
        if (candidate := factory.candidate(item, kb_dir=kb_dir)) is not None
    ]
    assert len(candidates) == 3
    VisualAssetStore(kb_dir).publish(candidates)
    monkeypatch.setattr(
        knowledge_access,
        "resolve_for_rag",
        lambda _kb_name: SimpleNamespace(name="kb", base_dir=tmp_path),
    )

    async def search(**_kwargs):
        return {
            "answer": "Three figures found.",
            "sources": [{"visual_asset_id": item.record["asset_id"]} for item in candidates],
        }

    monkeypatch.setattr(rag_tool, "rag_search", search)
    result = asyncio.run(RAGTool().execute(query="figures", kb_name="kb", _vision_supported=True))
    assert sum(part["type"] == "image_url" for part in result.model_message["content"]) == 2


@pytest.fixture
def visual_model_message(tmp_path: Path) -> tuple[dict, bytes]:
    kb_dir, source, image, block = _fixture(tmp_path)
    candidate = TmVisualAssetCandidateFactory().candidate(block, kb_dir=kb_dir)
    assert candidate is not None
    VisualAssetStore(kb_dir).publish([candidate], replace=True)
    record, pixels = VisualAssetStore(kb_dir).read(candidate.record["asset_id"])
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": f"Inspect {record['asset_id']}"},
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{record['mime_type']};base64,{base64.b64encode(pixels).decode()}"
                },
            },
        ],
    }, pixels


class _VisualStream:
    def __init__(self):
        self.events = []

    async def tool_result(self, **kwargs):
        self.events.append(kwargs)


def _collect_visual_outcome(message: dict, stream: _VisualStream, count: int = 1):
    from deeptutor.runtime.agentic.tool_dispatch import _collect_outcome

    return asyncio.run(
        _collect_outcome(
            prepared=[(f"tool-{index}", "rag", {}) for index in range(count)],
            results=[
                {
                    "result_text": "Source visual found",
                    "sources": [],
                    "metadata": {},
                    "model_message": message,
                }
                for _ in range(count)
            ],
            per_tool_trace_meta=[{} for _ in range(count)],
            stream=stream,
            source="chat",
            stage="exploring",
        )
    )


def test_one_visual_result_reaches_model_without_streaming_base64(visual_model_message) -> None:
    message, _pixels = visual_model_message
    stream = _VisualStream()
    outcome = _collect_visual_outcome(message, stream)

    assert outcome.model_messages == [{**message, "_after_tool_call_id": "tool-0"}]
    assert "base64" not in str(stream.events)


def test_visual_model_messages_are_capped_at_two_images(visual_model_message) -> None:
    message, _pixels = visual_model_message
    outcome = _collect_visual_outcome(message, _VisualStream(), count=3)

    assert len(outcome.model_messages) == 2


@pytest.fixture
def visual_loop_request(visual_model_message, monkeypatch):
    from deeptutor.runtime.agentic import loop as agent_loop
    from deeptutor.runtime.agentic.labeled_step import LabeledStepResult

    message, pixels = visual_model_message
    stream = _VisualStream()
    outcome = _collect_visual_outcome(message, stream)
    captured = []

    async def fake_step(**kwargs):
        captured.append(list(kwargs["messages"]))
        return (
            LabeledStepResult(
                label="CALL_TOOLS",
                text="",
                tool_calls=[{"id": "tool-0", "name": "rag", "arguments": "{}"}],
            )
            if len(captured) == 1
            else LabeledStepResult(label="FINISH", text="Done")
        )

    monkeypatch.setattr(agent_loop, "run_labeled_step", fake_step)

    class Host:
        async def guard_context_window(self, _messages):
            pass

        def build_iteration_trace_meta(self, _iteration):
            return {}, {}

        async def dispatch_tools(self, **_kwargs):
            return outcome

    protocol = agent_loop.LabelProtocol(
        allowed=("CALL_TOOLS", "FINISH"),
        terminal=frozenset({"FINISH"}),
        intermediate=frozenset(),
        final=frozenset(),
        tool_label="CALL_TOOLS",
    )
    loop_result = asyncio.run(
        agent_loop.run_agentic_loop(
            initial_messages=[{"role": "user", "content": "What does the figure show?"}],
            protocol=protocol,
            client=object(),
            model="gpt-4o",
            completion_kwargs={},
            binding="custom",
            tool_schemas=[],
            stream=stream,
            source="chat",
            stage="exploring",
            max_iterations=2,
            host=Host(),
        )
    )
    next_request = captured[1]
    return loop_result, next_request, message, pixels


def test_visual_message_survives_loop_without_stream_or_history_leak(visual_loop_request) -> None:
    loop_result, next_request, message, pixels = visual_loop_request

    assert loop_result.completed
    assert "base64" not in str(loop_result.messages)
    assert all(message.get("role") != "user" for message in loop_result.messages[1:])
    assert next_request[-2]["role"] == "tool"
    assert next_request[-1] == message
    assert (
        base64.b64decode(next_request[-1]["content"][1]["image_url"]["url"].split(",", 1)[1])
        == pixels
    )


def test_visual_message_converts_for_openai_and_anthropic(visual_loop_request) -> None:
    _loop_result, next_request, _message, pixels = visual_loop_request

    from deeptutor.services.llm.provider_core.anthropic_provider import AnthropicProvider
    from deeptutor.services.llm.provider_core.openai_responses.converters import convert_messages

    _system, responses_input = convert_messages(next_request)
    assert responses_input[-1]["content"][1]["type"] == "input_image"
    assert (
        base64.b64decode(responses_input[-1]["content"][1]["image_url"].split(",", 1)[1]) == pixels
    )
    anthropic_image = AnthropicProvider._convert_image_block(next_request[-1]["content"][1])
    assert anthropic_image["type"] == "image"
    assert base64.b64decode(anthropic_image["source"]["data"]) == pixels
    _system, anthropic_messages = AnthropicProvider.__new__(AnthropicProvider)._convert_messages(
        next_request
    )
    assert anthropic_messages[-1]["role"] == "user"
    assert anthropic_messages[-1]["content"][0]["type"] == "tool_result"
    assert anthropic_messages[-1]["content"][-1]["type"] == "image"


def test_visual_messages_follow_complete_tool_reply_batch():
    from deeptutor.runtime.agentic.messages import with_transient_model_messages

    messages = [
        {"role": "assistant", "tool_calls": [{"id": "rag"}, {"id": "other"}]},
        {"role": "tool", "tool_call_id": "rag", "content": "Figure found"},
        {"role": "tool", "tool_call_id": "other", "content": "Other result"},
    ]
    transient = [
        {
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}],
            "_after_tool_call_id": "rag",
        }
    ]
    request = with_transient_model_messages(messages, transient)
    assert [item["role"] for item in request] == ["assistant", "tool", "tool", "user"]
    assert request[-1]["content"] == transient[0]["content"]
    assert messages[-1]["role"] == "tool"  # canonical history was not changed


def test_visual_images_are_bounded_across_tool_rounds(monkeypatch):
    from deeptutor.agents.loop.pipeline import IMAGE_TOKEN_GUARD_RESERVE, AgenticLoopPipeline
    from deeptutor.runtime.agentic import loop as agent_loop
    from deeptutor.runtime.agentic.labeled_step import LabeledStepResult
    from deeptutor.runtime.agentic.tool_dispatch import DispatchOutcome

    requests = []
    guard_estimates = []

    async def fake_step(**kwargs):
        requests.append(kwargs["messages"])
        if len(requests) <= 2:
            tool_id = f"tool-{len(requests)}"
            return LabeledStepResult(
                label="CALL_TOOLS",
                text="",
                tool_calls=[{"id": tool_id, "name": "rag", "arguments": "{}"}],
            )
        return LabeledStepResult(label="FINISH", text="Done")

    monkeypatch.setattr(agent_loop, "run_labeled_step", fake_step)

    class Host:
        async def guard_context_window(self, messages):
            guard_estimates.append(
                sum(AgenticLoopPipeline._request_message_tokens(msg) for msg in messages)
            )

        def build_iteration_trace_meta(self, _iteration):
            return {}, {}

        async def dispatch_tools(self, *, iteration, **_kwargs):
            tool_id = f"tool-{iteration + 1}"
            return DispatchOutcome(
                tool_messages=[
                    {"role": "tool", "tool_call_id": tool_id, "content": "Figure found"}
                ],
                model_messages=[
                    {
                        "role": "user",
                        "_after_tool_call_id": tool_id,
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{iteration}{image}"},
                            }
                            for image in range(2)
                        ],
                    }
                ],
            )

    protocol = agent_loop.LabelProtocol(
        allowed=("CALL_TOOLS", "FINISH"),
        terminal=frozenset({"FINISH"}),
        intermediate=frozenset(),
        final=frozenset(),
        tool_label="CALL_TOOLS",
    )
    result = asyncio.run(
        agent_loop.run_agentic_loop(
            initial_messages=[{"role": "user", "content": "Explain the figures"}],
            protocol=protocol,
            client=object(),
            model="vision-model",
            completion_kwargs={},
            binding="custom",
            tool_schemas=[],
            stream=object(),
            source="chat",
            stage="exploring",
            max_iterations=3,
            host=Host(),
        )
    )
    assert result.completed
    images = [
        part["image_url"]["url"]
        for message in requests[2]
        for part in (message.get("content") or [])
        if isinstance(part, dict) and part.get("type") == "image_url"
    ]
    assert images == ["data:image/png;base64,10", "data:image/png;base64,11"]
    assert guard_estimates[2] >= 2 * IMAGE_TOKEN_GUARD_RESERVE
    assert "base64" not in str(result.messages)
