# MIT-licensed project file (not derived from DeepTutor sources).
"""The academic affairs agent hands a text over as a real Word or PDF file.

Real session store, attachment store, workspace and document process; the model is scripted.
"""

from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path

from docx import Document
from PIL import Image
import pytest

from deeptutor.capabilities.academic.export import tool as export
from deeptutor.capabilities.academic.pipeline import AcademicLoopPipeline
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.session import get_session_store
from deeptutor.services.workspace import get_content_workspace_service
from tests.adapters.test_tm_mastery_adapter import (
    _patch_event_bus,  # noqa: F401 - the real bus stays bound to the loop of one test
)
from tests.adapters.test_tm_source_attachment import world  # noqa: F401 - a fixture
from tests.agents.chat.test_agent_loop import _collect_bus_events, _ScriptedChatClient
from tests.capabilities.test_academic_agent import _call, _model, _say  # noqa: F401 - a fixture

NOTES = "# 期末/复习 笔记\n\n- 一\n- 二 $x^2$\n"


def _png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (40, 30), "white").save(output, "PNG")
    return output.getvalue()


def _ask(world, *calls, turn="t"):  # noqa: F811
    """Run the scripted calls ``c0``, ``c1`` … for one saved turn; return their results and files."""
    script = [_call(name, f"c{i}", **arguments) for i, (name, arguments) in enumerate(calls)]
    client = _ScriptedChatClient([*script, _say("ok")])

    async def act():
        context = UnifiedContext(
            session_id="s", user_message="转成 Word", runtime=TurnRuntimeContext(turn_id=turn)
        )
        context.runtime.workspace = get_content_workspace_service().create_runtime_context(
            capability="academic_affairs", session_id="s", turn_id=turn
        )
        pipeline = AcademicLoopPipeline(language="en")
        pipeline._build_openai_client = lambda: client
        bus = StreamBus()
        _events, consumer = await _collect_bus_events(bus)
        try:
            await pipeline.run(context, bus)
        finally:
            await bus.close()
            await consumer
        folder = Path(context.runtime.workspace.output_dir)
        return {p.name: p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    files = world.run(act)
    results = {
        m["tool_call_id"]: m["content"] for m in client.calls[-1]["messages"] if m["role"] == "tool"
    }
    return [results[f"c{i}"] for i in range(len(calls))], files


def _words(data: bytes) -> str:
    return "\n".join(p.text for p in Document(BytesIO(data)).paragraphs)


def test_a_sent_note_becomes_a_word_file_named_by_its_title(world):  # noqa: F811
    world.turn("s", "t", [("a", "note.md", "text/markdown", NOTES.encode())])
    path = "期末_复习 笔记.docx"
    [first, second], files = _ask(
        world, ("export_document", {"file_id": "a"}), ("export_document", {"file_id": "a"})
    )
    assert path in first and "Everything in the text was taken over" in first
    assert "note.md" in first and "二" not in first
    assert "笔记 (2).docx" in second
    assert _words(files[path]).startswith("期末/复习 笔记\n一\n二")


def test_what_was_written_is_exported_with_its_picture_and_presented(world):  # noqa: F811
    world.turn("s", "t", [("p", "pulse.png", "image/png", _png())])
    text = "没有标题的一段。\n\n![波形](pulse.png)\n\n![远处](https://example.com/a.png)\n"

    def run(source):
        return _ask(
            world,
            ("write_file", {"path": "summary.md", "content": text}),
            ("export_document", source),
        )

    [_, made], files = run({"path": "summary.md"})
    # The picture was sent, not written: a workspace file finds only what lies beside it.
    assert "2 picture(s)" in made and "summary.docx" in files

    world.turn("s", "u", [("m", "n.md", "text/markdown", text.encode())])
    [made, shown], files = _ask(
        world,
        ("export_document", {"file_id": "m", "title": "波形说明"}),
        ("workspace_present", {"items": [{"path": "outputs/波形说明.docx"}]}),
        turn="u",
    )
    assert "1 picture(s)" in made and "远处" in made
    assert len(Document(BytesIO(files["波形说明.docx"])).inline_shapes) == 1


def _reply(world, text, **message):  # noqa: F811
    async def act():
        return await get_session_store().add_message("s", "assistant", text, **message)

    return world.run(act)


def test_an_earlier_answer_is_taken_from_this_version_of_the_conversation(world):  # noqa: F811
    first, _ = world.turn("s", "t1", parent_message_id=None)
    answer = _reply(
        world, "## 讲解\n\n见:cite[1]。", capability="tm_mastery", parent_message_id=first
    )
    world.turn("s", "other", parent_message_id=answer)
    _reply(world, "另一支的回答")
    middle, _ = world.turn("s", "t2", parent_message_id=answer)
    own = _reply(
        world,
        "学务写的 :cite[1]",
        capability="tm_mastery",
        metadata={"answered_by": "academic"},
        parent_message_id=middle,
    )
    world.turn("s", "t", parent_message_id=own)
    [one, two, three], files = _ask(
        world, *(("export_document", {"answer": back}) for back in (1, 2, 3))
    )
    assert "begins “学务写的" in one and "begins “讲解" in two and "there is 1 to 2" in three
    assert _words(files["讲解.docx"]) == "讲解\n见[1]。"
    # Only teaching marks citations that way; elsewhere the same characters are text.
    [own_file] = [name for name in files if name != "讲解.docx"]
    assert ":cite[1]" in _words(files[own_file])


def test_figures_of_books_come_through_evidence_only(world, monkeypatch):  # noqa: F811
    from deeptutor.evidence import catalog

    asked = []

    def visual_source(kb, **selectors):
        asked.append((kb, selectors))
        if kb != "库:1":
            raise catalog.SourceUnavailable("not visible")
        return type("Visual", (), {"image": _png()})

    monkeypatch.setattr(catalog, "visual_source", visual_source)
    base = "/api/knowledge-bases"
    text = (
        f"![a]({base}/%E5%BA%93%3A1/visual-assets/f1?dt_workspace=w)\n\n"
        f"![b]({base}/%E5%BA%93%3A1/source-page?source_path=a.pdf&page=3&source_hash=h&region=0,0,1,.5)"
        f"\n\n![别人的]({base}/other/visual-assets/f1)"
    )
    world.turn("s", "t", [("a", "n.md", "text/markdown", text.encode())])
    [made], files = _ask(world, ("export_document", {"file_id": "a"}))
    assert "1 picture(s)" in made and "别人的" in made
    assert asked[0] == ("库:1", {"asset_id": "f1"})
    assert asked[1][1] == {
        "source_path": "a.pdf",
        "page": 3,
        "region": [0.0, 0.0, 1.0, 0.5],
        "source_hash": "h",
    }
    assert len(Document(BytesIO(files["n.docx"])).inline_shapes) == 2


@pytest.mark.parametrize(
    "arguments, said",
    [
        ({}, "exactly one"),
        ({"file_id": "a", "answer": 1}, "exactly one"),
        ({"file_id": "x"}, "No sent file"),
        ({"file_id": "b"}, "Only Markdown and plain text"),
        ({"file_id": "e"}, "empty"),
        ({"file_id": "big"}, "too long"),
        ({"path": "gone.md"}, "No such file"),
        ({"path": "../../../../secret.md"}, "No such file"),
        ({"path": "a.html"}, "Only Markdown"),
        ({"file_id": "a", "format": "xlsx"}, "docx or pdf"),
    ],
)
def test_what_cannot_be_exported_is_said_and_leaves_nothing(world, arguments, said):  # noqa: F811
    limit = export.MAX_TEXT_BYTES
    world.turn(
        "s",
        "t",
        [
            ("a", "n.md", "text/markdown", b"text"),
            ("b", "n.docx", "", b"PK\x03\x04"),
            ("e", "e.md", "text/markdown", b" \n"),
            ("big", "big.md", "text/markdown", b"a" * (limit + 1)),
        ],
    )
    [result], files = _ask(world, ("export_document", arguments))
    assert said in result and files == {}


def test_a_pdf_on_request_says_that_formulas_are_source(world, monkeypatch):  # noqa: F811
    rendered = []

    async def render(data, filename, cache_dir, **_kwargs):
        rendered.append(data)
        return b"%PDF-1.7 made"

    monkeypatch.setattr(export, "render_office_pdf", render)
    monkeypatch.setattr(export, "draws_formulas", lambda: False)
    world.turn("s", "t", [("a", "note.md", "text/markdown", NOTES.encode())])
    [made], files = _ask(world, ("export_document", {"file_id": "a", "format": "pdf"}))
    assert files == {"期末_复习 笔记.pdf": b"%PDF-1.7 made"}
    assert "LaTeX source" in made and "Word file has them as real equations" in made
    assert "$x^2$" in _words(rendered[0])


def test_a_pdf_that_cannot_be_made_points_to_word(world, monkeypatch):  # noqa: F811
    async def render(*_args, **_kwargs):
        raise export.OfficePreviewConversionFailed("no memory")

    monkeypatch.setattr(export, "render_office_pdf", render)
    world.turn("s", "t", [("a", "note.md", "text/markdown", NOTES.encode())])
    [made], files = _ask(world, ("export_document", {"file_id": "a", "format": "pdf"}))
    assert "Export it as docx instead" in made and files == {}


@pytest.mark.parametrize("name", ["a.doc", "a.DOCX", "b/a.pdf", "a.xlsx", "a.pptx"])
def test_text_is_never_saved_under_the_name_of_an_office_format(world, name):  # noqa: F811
    world.turn("s", "t")
    [wrote, edited], files = _ask(
        world,
        ("write_file", {"path": name, "content": "<html></html>"}),
        ("edit_file", {"path": name, "old_text": "a", "new_text": "b"}),
    )
    assert "export_document" in wrote and "export_document" in edited
    assert files == {}


def test_other_agents_keep_the_file_tools_they_had(tmp_path):
    import asyncio

    from deeptutor.tools.file_tools import WriteFileTool

    result = asyncio.run(
        WriteFileTool().execute(
            path="a.doc", content="x", _workspace_dir=str(tmp_path), _allowed_dir=str(tmp_path)
        )
    )
    assert result.success and (tmp_path / "a.doc").read_text() == "x"


def test_the_result_is_short_enough_to_stay_in_the_conversation(world):  # noqa: F811
    text = "\n\n".join(f"$\\foo{{{'x' * 300}{i}}}$ ![{'y' * 300}{i}](n{i}.png)" for i in range(50))
    world.turn("s", "t", [("a", "n.md", "text/markdown", text.encode())])
    [made], _ = _ask(world, ("export_document", {"file_id": "a"}))
    assert "50 formula(s)" in made and "and 45 more" in made
    assert len(json.dumps(made)) < 1800


def test_a_text_too_long_to_finish_is_refused_at_once(world, monkeypatch):  # noqa: F811
    async def never(*_args, **_kwargs):
        raise AssertionError("the document process was started")

    monkeypatch.setattr(export, "run_in_isolated_process", never)
    long = "字" * (110 * 1024)
    first, _ = world.turn("s", "t1", [("a", "a.md", "text/markdown", long.encode())])
    answer = _reply(world, long, parent_message_id=first)
    world.turn("s", "t2", parent_message_id=answer)
    results, files = _ask(
        world, ("export_document", {"file_id": "a"}), ("export_document", {"answer": 1}), turn="t2"
    )
    assert all("at most 300 KB" in result for result in results) and not files


def test_the_inner_folder_of_the_workspace_is_out_of_reach(world):  # noqa: F811
    world.turn("s", "t")

    async def root():
        return (
            get_content_workspace_service()
            .create_runtime_context(capability="academic_affairs", session_id="s", turn_id="t")
            .root
        )

    inner = Path(world.run(root)) / ".deeptutor"
    inner.mkdir(exist_ok=True)
    (inner / "secret.md").write_text("内部")
    (inner / "secret.png").write_bytes(_png())
    text = "正文\n\n![图](../../../../.deeptutor/secret.png)\n\n![图](.deeptutor/secret.png)\n"
    [direct, _, made], files = _ask(
        world,
        ("export_document", {"path": ".deeptutor/secret.md"}),
        ("write_file", {"path": "a.md", "content": text}),
        ("export_document", {"path": "a.md"}),
    )
    assert "No such file" in direct
    assert "2 picture(s) could not be put in" in made
    assert not Document(BytesIO(files["a.docx"])).inline_shapes


def test_missing_text_is_never_called_complete(world, monkeypatch):  # noqa: F811
    async def short(name, *_args, **_kwargs):
        output = BytesIO()
        Document().save(output)
        return dict.fromkeys(
            (
                "formulas_as_source",
                "missing_pictures",
                "interactive",
                "diagrams_as_source",
                "tables_as_text",
                "header_fields",
            ),
            (),
        ) | {
            "data": output.getvalue(),
            "title": "",
            "tables": 0,
            "formulas": 0,
            "pictures": 0,
            "lost_characters": 40,
        }

    monkeypatch.setattr(export, "run_in_isolated_process", short)
    world.turn("s", "t", [("a", "note.md", "text/markdown", NOTES.encode())])
    [made], _ = _ask(world, ("export_document", {"file_id": "a"}))
    assert "Everything" not in made and "about 40 characters" in made


def test_a_picture_written_into_the_text_does_not_count_as_text(world):  # noqa: F811
    data = base64.b64encode(_png() + bytes(400 * 1024)).decode()
    text = f"正文\n\n![图](data:image/png;base64,{data})\n"
    world.turn("s", "t", [("a", "a.md", "text/markdown", text.encode())])
    [made], files = _ask(world, ("export_document", {"file_id": "a"}))
    assert "Everything in the text was taken over" in made
    assert len(Document(BytesIO(files["a.docx"])).inline_shapes) == 1


def test_a_text_that_takes_too_long_can_be_exported_in_parts(world, monkeypatch):  # noqa: F811
    async def slow(*_args, **_kwargs):
        raise export.IsolatedWorkerTimeout("too slow")

    monkeypatch.setattr(export, "run_in_isolated_process", slow)
    world.turn("s", "t", [("a", "note.md", "text/markdown", NOTES.encode())])
    [said], files = _ask(world, ("export_document", {"file_id": "a"}))
    assert "several files" in said and "Nothing was written" in said and not files


def test_tables_and_fields_left_out_are_said(world):  # noqa: F811
    text = "---\nauthor: 乙\n---\n<table><tr><td colspan=2>1</td></tr></table>\n"
    world.turn("s", "t", [("a", "note.md", "text/markdown", text.encode())])
    [made], _ = _ask(world, ("export_document", {"file_id": "a"}))
    assert (
        "1 table(s)" in made
        and "merged" not in made
        and "author" in made
        and "Everything" not in made
    )


HTML_TABLE = (
    "# 笔记\n\n<table><tr><td>窗</td><td>2</td></tr></table>\n\n$x^2$ 与 $$\\frac{1}{T}$$\n\n"
    "| a | b |\n|---|---|\n| $y$ | 2 |\n"
)


def test_the_result_says_what_the_file_holds(world, monkeypatch):  # noqa: F811
    async def pdf(data, *_args, **_kwargs):
        return b"%PDF-"

    monkeypatch.setattr(export, "render_office_pdf", pdf)
    monkeypatch.setattr(export, "draws_formulas", lambda: True)
    world.turn(
        "s",
        "t",
        [
            ("a", "a.md", "text/markdown", HTML_TABLE.encode()),
            ("b", "b.md", "text/markdown", "只有字".encode()),
        ],
    )
    [word, printed, plain], _ = _ask(
        world,
        ("export_document", {"file_id": "a"}),
        ("export_document", {"file_id": "a", "format": "pdf"}),
        ("export_document", {"file_id": "b"}),
    )
    assert "2 real Word table(s), 3 formula(s) as Word equations" in word
    assert "2 table(s) with lines, 3 typeset formula(s)" in printed and "edited" not in printed
    assert "text only" in plain
    for result in (word, printed, plain):
        assert "Say about the file only what stands here" in result
        assert "nothing to warn the student about" in result


def test_an_answer_without_a_title_gets_a_short_name(world):  # noqa: F811
    first, _ = world.turn("s", "t1", parent_message_id=None)
    answer = _reply(
        world,
        "矩形窗的频谱就是它的 Fourier 变换，所以问题归结为一个指数函数的定积分。把窗关于 t=0 对称放置。",
        parent_message_id=first,
    )
    world.turn("s", "t2", parent_message_id=answer)
    _, files = _ask(
        world,
        ("export_document", {"answer": 1}),
        ("export_document", {"answer": 1, "title": "矩形窗的频谱.docx"}),
        turn="t2",
    )
    assert set(files) == {"矩形窗的频谱就是它的 Fourier 变换.docx", "矩形窗的频谱.docx"}
    for name, data in files.items():
        assert Document(BytesIO(data)).core_properties.title == name.removesuffix(".docx")
