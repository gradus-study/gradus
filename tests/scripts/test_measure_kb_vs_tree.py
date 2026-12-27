"""Offline measurement checks; runnable with unittest without app dependencies."""

from __future__ import annotations

import asyncio
from contextlib import redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_kb_vs_tree.py"
SPEC = importlib.util.spec_from_file_location("measure_kb_vs_tree_under_test", SCRIPT)
m = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = m
SPEC.loader.exec_module(m)


def section(book="book-a", start=0, discipline="math", heading="1.2 Conservation of Energy"):
    return m.Section(book, "digest", discipline, start, start + 2, heading)


def source(book="book-a", page=0, **kwargs):
    return {"document_key": book, "page_index": page, **kwargs}


def observation(sources=(), seconds=1.0, error=None, final="kb", **kwargs):
    return {
        "sources": list(sources),
        "seconds": seconds,
        "error": error,
        "final": final,
        "levels": [],
        "jev_usage": {
            "input_tokens": 10,
            "cost": 0.01,
            "output_tokens": None,
            "requests": 2,
        },
        "writer_usage": m.usage_sum([{"input_tokens": 20, "output_tokens": 5, "cost": None}]),
        **kwargs,
    }


def record(kb=(), chain=(), **kwargs):
    return {
        "gold": section().gold(),
        "runs": {
            "kb": observation(kb),
            "chain": observation(chain, seconds=3, final="none", **kwargs),
        },
    }


class SamplingTests(unittest.TestCase):
    def test_spreads_over_disciplines_and_books(self):
        sections = [
            section(book, start, discipline)
            for discipline in ("math", "medicine")
            for book in (f"{discipline}-a", f"{discipline}-b")
            for start in range(0, 30, 3)
        ]
        chosen = m.sample_sections(sections, 8, 526)
        self.assertEqual(len({row.id for row in chosen}), 8)
        self.assertEqual(m.Counter(row.discipline for row in chosen), {"math": 4, "medicine": 4})
        self.assertEqual(set(m.Counter(row.document_key for row in chosen).values()), {2})

    def test_seeded_and_input_order_independent(self):
        sections = [section(start=start) for start in range(30)]
        self.assertEqual(
            m.sample_sections(sections, 10, 1), m.sample_sections(list(reversed(sections)), 10, 1)
        )
        self.assertNotEqual(m.sample_sections(sections, 10, 1), m.sample_sections(sections, 10, 2))

    def test_exhausted_strata_continue_without_duplicates(self):
        sections = [section("short", 0, "medicine"), *[section(start=i) for i in range(9)]]
        chosen = m.sample_sections(sections + sections, 10, 3)
        self.assertEqual(len(chosen), len({row.id for row in chosen}))
        self.assertEqual(set(chosen), set(sections))

    def test_invalid_or_insufficient_sample_fails(self):
        for n in (0, -1, 2):
            with self.subTest(n=n), self.assertRaises(m.MeasurementError):
                m.sample_sections([section()], n, 1)

    def test_section_identity_tracks_catalog_and_digest(self):
        self.assertNotEqual(section().id, section(start=1).id)
        self.assertNotEqual(section().id, section(heading="Different heading").id)
        other = m.Section("book-a", "new-digest", "math", 0, 2, section().heading)
        self.assertNotEqual(section().id, other.id)


class GoldTests(unittest.TestCase):
    def test_range_is_inclusive_and_zero_based(self):
        gold = section().gold()
        self.assertTrue(m.gold_match(source(page=0), gold))
        self.assertTrue(m.gold_match(source(page=2), gold))
        self.assertFalse(m.gold_match(source(page=3), gold))
        self.assertFalse(m.gold_match(source(page=-1), gold))

    def test_wrong_book_web_and_wrong_digest_never_hit(self):
        for row in (
            source(book="other"),
            source(origin="web"),
            source(source_type="web"),
            source(source_digest="other-digest"),
        ):
            with self.subTest(row=row):
                self.assertFalse(m.gold_match(row, section().gold()))

    def test_display_page_and_coercions_do_not_count(self):
        for row in (
            {"document_key": "book-a", "page": 1},
            source(page=None),
            source(page=True),
            source(page="0"),
            source(page=0.0),
        ):
            with self.subTest(row=row):
                self.assertFalse(m.gold_match(row, section().gold()))

    def test_ranks_preserve_misses_and_duplicates(self):
        rows = [source(book="other"), source(book="other"), source(page=1)]
        self.assertEqual(m.first_rank(rows, section().gold()), 3)
        self.assertIsNone(m.first_rank([], section().gold()))


class MetricTests(unittest.TestCase):
    def test_recall_mrr_percentiles_and_rescue(self):
        miss = source(book="other")
        rows = [
            record([source()], [source()], kb_sources=[source()]),
            record(
                [miss] * 5 + [source()],
                [source()],
                kb_sources=[miss],
                levels=[
                    {
                        "level": "web",
                        "status": "accepted",
                        "seconds": 2,
                    }
                ],
            ),
            record([], [], kb_sources=[]),
        ]
        rows[1]["runs"]["chain"]["final"] = "kb_degraded"
        rows[2]["runs"]["kb"]["seconds"] = 5
        summary = m.summarize(rows, [5, 10])
        kb = summary["layers"]["kb"]
        self.assertAlmostEqual(kb["recall"]["5"], 1 / 3)
        self.assertAlmostEqual(kb["recall"]["10"], 2 / 3)
        self.assertAlmostEqual(kb["mrr"], (1 + 1 / 6) / 3)
        self.assertEqual(kb["p50_seconds"], 1)
        self.assertAlmostEqual(kb["p90_seconds"], 4.2)
        self.assertEqual(kb["jev_usage"]["input_tokens"], 30)
        self.assertEqual(kb["jev_usage"]["requests"], 6)
        self.assertEqual(kb["writer_usage"]["calls"], 3)
        self.assertIsNone(kb["writer_usage"]["cost"])
        rescue = summary["chain_on_kb_miss"]["5"]
        self.assertEqual((rescue["kb_misses"], rescue["chain_hits"], rescue["rate"]), (2, 1, 0.5))
        self.assertEqual(rescue["actual_chain_kb_misses"], 2)
        self.assertEqual(rescue["actual_chain_hits"], 1)
        self.assertEqual(summary["chain_on_kb_miss"]["10"]["chain_hits"], 0)

    def test_no_kb_misses_has_undefined_rescue_rate(self):
        summary = m.summarize([record([source()], [])], [5])
        self.assertIsNone(summary["chain_on_kb_miss"]["5"]["rate"])

    def test_chain_failure_remains_a_failed_rescue_on_a_valid_kb_miss(self):
        row = record([], [source()])
        row["runs"]["chain"]["error"] = "deadline"
        rescue = m.summarize([row], [5])["chain_on_kb_miss"]["5"]
        self.assertEqual(rescue["kb_misses"], 1)
        self.assertEqual(rescue["chain_hits"], 0)
        self.assertEqual(rescue["chain_errors_on_kb_miss"], 1)
        self.assertEqual(rescue["rate"], 0)

    def test_errors_count_as_misses_but_not_rescue_opportunities(self):
        row = record([], [source()], kb_sources=[], kb_error="fts_index_missing")
        row["runs"]["kb"]["error"] = "TimeoutError"
        metrics = m.summarize([row], [5])
        self.assertEqual(metrics["layers"]["kb"]["recall"]["5"], 0)
        self.assertEqual(metrics["layers"]["kb"]["errors"], 1)
        rescue = metrics["chain_on_kb_miss"]["5"]
        self.assertEqual(rescue["kb_errors_excluded"], 1)
        self.assertEqual(rescue["kb_misses"], 0)
        self.assertEqual(rescue["actual_chain_kb_misses"], 0)

    def test_empty_run_is_not_perfect_or_zero_latency(self):
        metrics = m.summarize([], [5, 10])
        self.assertIsNone(metrics["layers"]["kb"]["recall"]["5"])
        self.assertIsNone(metrics["layers"]["kb"]["mrr"])
        self.assertIsNone(metrics["layers"]["kb"]["p50_seconds"])

    def test_unknown_cost_and_partial_usage_are_preserved(self):
        result = m.usage_sum(
            [
                {"input_tokens": 10, "cost": 0.1},
                {"input_tokens": None, "cost": None},
                {"input_tokens": True, "cost": float("nan")},
            ]
        )
        self.assertIsNone(result["input_tokens"])
        self.assertIsNone(result["cost"])
        self.assertEqual(result["input_tokens_known_sum"], 10)
        self.assertEqual(result["cost_known_sum"], 0.1)
        self.assertEqual(result["cost_known_calls"], 1)
        self.assertEqual(m.usage_sum([])["cost"], 0)

    def test_partial_usage_survives_aggregation_across_questions(self):
        partial = m.usage_sum([{"input_tokens": 10, "cost": 0.1}, {}])
        total = m.usage_sum([partial, {"input_tokens": 20, "cost": 0.2}])
        self.assertIsNone(total["cost"])
        self.assertIsNone(total["input_tokens"])
        self.assertAlmostEqual(total["cost_known_sum"], 0.3)
        self.assertEqual(total["input_tokens_known_sum"], 30)
        self.assertEqual(total["input_tokens_known_calls"], 2)

    def test_sources_on_an_error_envelope_do_not_count_as_hits(self):
        row = record([source()])
        row["runs"]["kb"]["error"] = "bad_result"
        metrics = m.summarize([row], [5])
        self.assertEqual(metrics["layers"]["kb"]["recall"]["5"], 0)
        self.assertEqual(metrics["layers"]["kb"]["mrr"], 0)

    def test_percentile_small_samples(self):
        self.assertIsNone(m.percentile([], 0.9))
        self.assertEqual(m.percentile([4], 0.9), 4)
        self.assertEqual(m.percentile([9, 1], 0.5), 5)


class CacheAndPrivacyTests(unittest.TestCase):
    def test_excerpts_have_no_heading_and_are_bounded(self):
        heading = "1.2 Conservation of Energy"
        excerpt = m.body_excerpt([f"# {heading}\n" + "Body mechanism. " * 40], heading)
        self.assertNotIn(heading, excerpt)
        self.assertEqual(len(excerpt), 200)

    def test_heading_words_and_quotes_rejected(self):
        self.assertEqual(
            m.validate_question("How does energy change when a ball falls?", section().heading, ""),
            "heading_words_copied",
        )
        self.assertEqual(
            m.validate_question("为什么物体的动能会随速度增加？", "第二节 动能定理", ""),
            "heading_words_copied",
        )
        body = "A blue widget changes its shape whenever pressure is applied."
        self.assertEqual(m.validate_question(body, "Elasticity", body), "body_quoted")
        self.assertIsNone(
            m.validate_question(
                "Why does a falling ball speed up as it approaches the ground?",
                section().heading,
                "",
            )
        )

    def test_cache_uses_one_call_and_rerun_uses_none(self):
        chosen = section()
        calls = []

        async def fake_generator(sec, excerpt):
            calls.append((sec.id, excerpt))
            return "Why does a falling ball speed up as it approaches the ground?", {
                "input_tokens": 25,
                "output_tokens": 12,
                "cost": None,
            }

        with tempfile.TemporaryDirectory(prefix="kb-vs-tree-test-") as directory:
            path = Path(directory) / "questions.json"
            settings = {"kb": "synthetic", "seed": 1}
            cache = m.load_cache(path, settings)
            with redirect_stderr(io.StringIO()):
                ready = asyncio.run(
                    m.prepare_questions(
                        [chosen], {chosen.id: "Synthetic body. " * 40}, cache, path, fake_generator
                    )
                )
                cached = m.load_cache(path, settings)
                again = asyncio.run(m.prepare_questions([chosen], {}, cached, path, fake_generator))
            self.assertEqual(len(calls), 1)
            self.assertEqual(ready, again)
            self.assertLessEqual(len(ready[0]["excerpt"]), 200)
            self.assertNotIn(chosen.heading, path.read_text())
            with self.assertRaises(m.MeasurementError):
                m.load_cache(path, {"kb": "different"})

    def test_failed_or_rejected_generation_does_not_leak_or_retry(self):
        for failure in (False, True):
            with (
                self.subTest(failure=failure),
                tempfile.TemporaryDirectory(prefix="kb-vs-tree-test-") as directory,
            ):
                calls = []

                async def fake_generator(sec, excerpt):
                    calls.append(1)
                    if failure:
                        raise RuntimeError("secret-key and full provider payload")
                    return "How is energy conserved in this falling ball?", {}

                path = Path(directory) / "questions.json"
                chosen = section()
                cache = m.load_cache(path, {})
                with redirect_stderr(io.StringIO()):
                    ready = asyncio.run(
                        m.prepare_questions(
                            [chosen],
                            {chosen.id: "A synthetic body excerpt."},
                            cache,
                            path,
                            fake_generator,
                        )
                    )
                    asyncio.run(m.prepare_questions([chosen], {}, cache, path, fake_generator))
                self.assertEqual(ready, [])
                self.assertEqual(len(calls), 1)
                self.assertNotIn("secret-key", path.read_text())
                self.assertNotIn("How is energy", path.read_text())

    def test_output_inside_repo_and_symlink_to_repo_are_rejected(self):
        with self.assertRaises(m.MeasurementError):
            m.external_path(m.ROOT / "results")
        with tempfile.TemporaryDirectory(prefix="kb-vs-tree-test-") as directory:
            link = Path(directory) / "link"
            link.symlink_to(m.ROOT, target_is_directory=True)
            with self.assertRaises(m.MeasurementError):
                m.external_path(link / "results")
            destination = Path(directory) / "results.json"
            destination.symlink_to(m.ROOT / "unwritten-results.json")
            with self.assertRaises(m.MeasurementError):
                m.write_json(destination, {"text": "must not write"})

    def test_only_source_locators_and_level_counters_are_exported(self):
        raw = {
            **source(),
            "text": "BOOK TEXT",
            "content": "BOOK TEXT",
            "snippet": "BOOK TEXT",
            "title": "HEADING",
            "api_key": "SECRET",
        }
        self.assertNotIn("BOOK TEXT", json.dumps(m.locator(raw)))
        level = {"level": "web", "books": [raw], "sections": [raw], "queries": ["HEADING"]}
        self.assertNotIn("HEADING", json.dumps(m.level_metadata(level)))

    def test_markdown_contains_metrics_and_unknown_cost(self):
        report = {
            "settings": {"ks": [5, 10]},
            "summary": m.summarize([record()], [5, 10]),
            "question_statuses": {"ready": 1},
            "limits": ["Synthetic data."],
        }
        text = m.markdown_report(report)
        self.assertIn("Recall@5", text)
        self.assertIn("p90 s", text)
        self.assertIn("Actual chain hits", text)
        self.assertIn("unknown", text)


class FakeRuntimeTests(unittest.TestCase):
    def test_generation_uses_one_env_authenticated_request_with_thinking_disabled(self):
        calls = []

        class FakeClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def post(self, url, **kwargs):
                calls.append((url, kwargs))
                return SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {
                        "choices": [{"message": {"content": "A synthetic question?"}}],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "cost": "provider metadata must not leak",
                        },
                    },
                )

        fake_httpx = ModuleType("httpx")
        fake_httpx.AsyncClient = FakeClient
        with (
            patch.dict(sys.modules, {"httpx": fake_httpx}),
            patch.dict("os.environ", {"DEEPSEEK_API_KEY": "fake-env-key"}),
        ):
            question, usage = asyncio.run(m.generate_question(section(), "Synthetic body."))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["headers"]["Authorization"], "Bearer fake-env-key")
        self.assertEqual(calls[0][1]["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(question, "A synthetic question?")
        self.assertEqual(usage, {"input_tokens": 10, "output_tokens": 5, "cost": None})
        self.assertNotIn("fake-env-key", json.dumps(usage))

    def test_all_paths_make_independent_calls_and_export_no_text(self):
        kb_calls = []
        chain_calls = []
        full_source = {**source(), "text": "DO NOT EXPORT THIS BODY"}

        class FakeWriter:
            async def complete_with_usage(self, prompt):
                return "writer response", {"input_tokens": 3, "output_tokens": 2, "cost": None}

        class FakeService:
            _searcher = SimpleNamespace(results=[])

            def _fallback_deadlines(self):
                return 140, 30

            async def _search_selected(self, request, kb, top_k, intent, row_scope):
                kb_calls.append((request.query, kb, top_k, intent, row_scope))
                await FakeWriter().complete_with_usage("internal prompt")
                return {
                    "sources": [full_source],
                    "retrieval": {
                        "qgate": {"status": "passed"},
                        "jev_usage": {"input_tokens": 20, "cost": 0.01},
                        "judge_requests": 2,
                    },
                }

            async def handle(self, request):
                chain_calls.append(request)
                await self._search_selected(request, "synthetic", request.top_k, None, scope)
                self._searcher.results.append({"sources": [full_source]})
                payload = {
                    "kb_name": "synthetic",
                    "sources": [full_source],
                    "outcome": "results",
                    "reason_code": "retrieved",
                    "notes": [],
                }
                return SimpleNamespace(model_dump=lambda **kwargs: payload)

        modules = {}
        for name, fields in {
            "deeptutor.adapters.tm_service.retrieval_grant": {
                "RetrievalGrantSigner": lambda *args: SimpleNamespace(
                    issue=lambda *args: "synthetic-grant"
                ),
            },
            "deeptutor.adapters.tm_service.retrieval_search_v5_contract": {
                "RetrievalSearchV5Request": SimpleNamespace,
            },
            "deeptutor.services.rag.pipelines.library_search.writer_llm": {
                "DeepSeekResponsesClient": FakeWriter,
            },
        }.items():
            module = ModuleType(name)
            module.__dict__.update(fields)
            modules[name] = module
        scope = SimpleNamespace(keep=lambda rows: list(rows))
        original_writer = FakeWriter.complete_with_usage
        service = FakeService()
        with patch.dict(sys.modules, modules):
            results = {
                layer: asyncio.run(
                    m.measure_one(
                        layer,
                        {"question": "A synthetic question?"},
                        service,
                        SimpleNamespace(name="synthetic"),
                        scope,
                        10,
                    )
                )
                for layer in m.LAYERS
            }
        self.assertEqual(len(kb_calls), 2)
        self.assertEqual(len(chain_calls), 1)
        self.assertEqual(chain_calls[0].schema_version, "dt.retrieval_search.v5")
        self.assertEqual(m.LAYERS, ("kb", "chain"))
        self.assertEqual(results["chain"]["final"], "results")
        self.assertEqual(results["chain"]["reason_code"], "retrieved")
        self.assertEqual(results["chain"]["kb_sources"], [m.locator(full_source)])
        self.assertEqual(results["kb"]["writer_usage"]["input_tokens"], 3)
        self.assertEqual(results["kb"]["status"], "passed")
        self.assertEqual(results["kb"]["jev_usage"]["input_tokens"], 20)
        self.assertEqual(results["kb"]["jev_usage"]["cost"], 0.01)
        self.assertEqual(results["kb"]["jev_usage"]["requests"], 2)
        self.assertIsNone(results["chain"]["jev_usage"]["input_tokens"])
        self.assertTrue(all(result["error"] is None for result in results.values()))
        self.assertNotIn("DO NOT EXPORT", json.dumps(results))
        self.assertIs(FakeWriter.complete_with_usage, original_writer)


if __name__ == "__main__":
    unittest.main()
