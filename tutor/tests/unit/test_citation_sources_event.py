"""The ``sources`` event names the same numbers as the answer's ``[N]`` and its 参考与引用 list.

Fakes only (no network, no model). The rows are built from the real renderer's numbering.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "plugin"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import jsonschema  # noqa: E402

from service.tm_service.schemas import SourcesEventData  # noqa: E402
from service.tm_service.sources import CitationSourcesRelay  # noqa: E402
from tm.services import citation_sources  # noqa: E402

MARK = re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]")
OUT_MARK = re.compile(r"\[(\d+(?:,\d+)*)(?:, [^\]]*)?\]")


def _kb(cid: str, dk: str, page: Any, title: str = "合成教材", library: Any = "kb-x") -> dict[str, Any]:
    return {"src": f"{title}, p.{page}", "chunk_id": cid, "document_key": dk, "page": page,
            "library_ref": library, "title": title, "book_title": title, "bib": None}


def _web(cid: str, url: str) -> dict[str, Any]:
    return {"src": "web|" + url, "chunk_id": cid, "document_key": None, "page": None, "title": "网页"}


def _render(metas: dict[int, dict[str, Any]], text: str) -> tuple[str, Any]:
    owner = SimpleNamespace(_loc_cleanup=lambda loc: (loc or "").strip(" ,;"), CIT_MARK_RE=MARK,
                            _bundle_meta=dict(metas))
    return citation_sources.render_citations(owner, text, "math"), owner


def _body_numbers(out: str) -> list[int]:
    body = out.split(":::references[")[0]
    seen: list[int] = []
    for m in OUT_MARK.finditer(body):
        for n in m.group(1).split(","):
            if int(n) not in seen:
                seen.append(int(n))
    return seen


def _reference_numbers(out: str) -> list[int]:
    tail = out.split("参考与引用", 1)[1]
    return [int(n) for n in re.findall(r'(?m)^::ref\[.*\]\{n="(\d+)"\}', tail)]


class RowsMatchTheRenderedNumbers(unittest.TestCase):
    def test_numbers_follow_first_mention_and_merge_one_page(self) -> None:
        metas = {1: _kb("c-1", "dk-A", 3), 2: _kb("c-2", "dk-B", 9, "第二本"), 3: _kb("c-3", "dk-A", 3),
                 4: _kb("c-4", "dk-A", 5)}
        out, owner = _render(metas, "甲 [c:2]。乙 [c:3]。丙 [c:1,4]。丁 [c:2]。")
        rows = citation_sources.rows(owner)
        self.assertEqual([r["n"] for r in rows], _body_numbers(out))
        self.assertEqual([r["n"] for r in rows], _reference_numbers(out))
        by_n = {r["n"]: r for r in rows}
        self.assertEqual(by_n[1], {"n": 1, "type": "rag", "title": "第二本", "kb_name": "kb-x",
                                   "document_key": "dk-B", "page": 9, "chunk_id": "c-2", "chunk_ids": ["c-2"]})
        # [c:3] and [c:1] are the same book page: one number, both chunks.
        self.assertEqual(by_n[2]["page"], 3)
        self.assertEqual(by_n[2]["chunk_ids"], ["c-3", "c-1"])
        self.assertEqual((by_n[3]["document_key"], by_n[3]["page"]), ("dk-A", 5))
        SourcesEventData(sources=rows)       # the wire model accepts what the builder makes

    def test_web_row_carries_the_url_and_no_book_fields(self) -> None:
        _, owner = _render({1: _web("w-1", "https://example.com/a"), 2: _kb("c-2", "dk", "12")},
                             "甲 [c:1]。乙 [c:2]。")
        rows = citation_sources.rows(owner)
        self.assertEqual(rows[0], {"n": 1, "type": "web", "title": "网页", "url": "https://example.com/a"})
        self.assertEqual(rows[1]["page"], 12)          # a numeric string page becomes an int
        SourcesEventData(sources=rows)

    def test_no_text_is_copied_and_no_citation_means_no_rows(self) -> None:
        metas = {1: dict(_kb("c-1", "dk", 3), text="不应出现的原文")}
        _, owner = _render(metas, "甲 [c:1]。")
        self.assertNotIn("不应出现的原文", json.dumps(citation_sources.rows(owner), ensure_ascii=False))
        _, empty = _render(metas, "没有引用。")
        self.assertEqual(citation_sources.rows(empty), [])

    def test_one_file_name_in_two_libraries_is_two_sources(self) -> None:
        metas = {1: _kb("c-1", "dk", 3, library="one"), 2: _kb("c-1", "dk", 3, library="two")}
        _, owner = _render(metas, "甲 [c:1]。乙 [c:2]。")
        rows = citation_sources.rows(owner)
        self.assertEqual([(r["n"], r["kb_name"]) for r in rows], [(1, "one"), (2, "two")])

    def test_missing_library_or_page_still_claims_the_number(self) -> None:
        _, owner = _render({1: _kb("c-1", "dk", None, library=None), 2: _kb("c-2", "dk2", 0, library="")}, "甲 [c:1]。乙 [c:2]。")
        rows = citation_sources.rows(owner)
        self.assertEqual([r["n"] for r in rows], [1, 2])
        self.assertTrue(all("page" not in r and "kb_name" not in r for r in rows))


class EmitAndRelay(unittest.IsolatedAsyncioTestCase):
    async def test_emit_hands_one_event_to_the_emitter(self) -> None:
        _, owner = _render({1: _kb("c-1", "dk", 3)}, "甲 [c:1]。")
        seen: list[dict[str, Any]] = []

        async def emitter(event: dict[str, Any]) -> None:
            seen.append(event)

        self.assertTrue(await citation_sources.emit(emitter, owner))
        self.assertEqual(seen, [{"type": "sources", "data": {"sources": citation_sources.rows(owner)}}])

    async def test_emit_never_raises(self) -> None:
        async def broken(event: dict[str, Any]) -> None:
            raise RuntimeError("emitter down")

        _, owner = _render({1: _kb("c-1", "dk", 3)}, "甲 [c:1]。")
        self.assertFalse(await citation_sources.emit(broken, owner))
        self.assertFalse(await citation_sources.emit(None, owner))

    def _turn(self, declared: Any) -> Any:
        deeptutor = {} if declared is None else {"citation_sources": declared}
        return SimpleNamespace(session_id="s", turn_id="t", metadata={"deeptutor": deeptutor})

    def test_relay_forwards_only_when_declared(self) -> None:
        event = {"type": "sources", "data": {"sources": [{"n": 1, "type": "rag", "kb_name": "kb", "page": 3,
                                                          "document_key": "dk"}]}}
        for declared in (None, False, "true", 1):
            relay = CitationSourcesRelay(self._turn(declared))
            self.assertTrue(relay.handles(event))
            self.assertFalse(relay.add(event))
            self.assertEqual(relay.flush(), [])
        relay = CitationSourcesRelay(self._turn(True))
        self.assertTrue(relay.add(event))
        self.assertFalse(relay.add(event))              # one per turn
        (out,) = relay.flush()
        self.assertEqual(out.type, "sources")
        self.assertEqual(out.data["sources"][0]["n"], 1)
        self.assertEqual(relay.flush(), [])

    def test_relay_drops_malformed_rows(self) -> None:
        relay = CitationSourcesRelay(self._turn(True))
        bad = [
            {"sources": []},
            {"sources": [{"n": 0, "type": "rag"}]},
            {"sources": [{"n": 2, "type": "rag"}, {"n": 1, "type": "rag"}]},     # not ascending
            {"sources": [{"n": 1, "type": "rag", "text": "原文"}]},             # no passage text on the wire
            {"sources": [{"n": 1, "type": "web", "url": "javascript:alert(1)"}]},
            {"sources": [{"n": True, "type": "rag"}]},
        ]
        for data in bad:
            self.assertFalse(relay.add({"type": "sources", "data": data}), data)
        self.assertEqual(relay.flush(), [])

    async def test_service_streams_sources_before_done_only_when_declared(self) -> None:
        from service.tm_service.app import _iter_pipe_events

        row = {"n": 1, "type": "rag", "kb_name": "kb", "document_key": "dk", "page": 3}

        class CitingPipe:
            async def pipe(self, *args: Any, __event_emitter__: Any = None, **kwargs: Any) -> AsyncIterator[str]:
                yield "正文 [1]。"
                await __event_emitter__({"type": "sources", "data": {"sources": [row]}})

        async def run(declared: Any) -> list[Any]:
            return [e async for e in _iter_pipe_events(
                CitingPipe(), {"messages": []}, user={"id": "u1"}, metadata={}, request=None,
                config=SimpleNamespace(secret_values=lambda: ()), turn=self._turn(declared))]

        declared = await run(True)
        self.assertEqual([e.type for e in declared], ["content", "sources", "done"])
        self.assertEqual(declared[1].data, {"sources": [dict(row, title="", chunk_ids=[])]})
        self.assertEqual([e.type for e in await run(None)], ["content", "done"])

    def test_example_matches_the_published_schema(self) -> None:
        schema = json.loads((ROOT.parent / "contracts" / "tm.stream_event.v6.json").read_text(encoding="utf-8"))
        example = json.loads((ROOT.parent / "contracts" / "examples" / "tm.stream_event.v6" / "event.sources.json")
                             .read_text(encoding="utf-8"))
        envelope = dict(schema, **schema["$defs"]["StreamEventEnvelope"])
        jsonschema.Draft202012Validator(envelope).validate(example)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.Draft202012Validator(envelope).validate(
                {"type": "sources", "data": {"sources": [{"n": 1, "type": "rag", "text": "x"}]}})


if __name__ == "__main__":
    unittest.main()
