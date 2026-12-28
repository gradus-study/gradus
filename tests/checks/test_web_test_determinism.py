"""Exercise the CI gate with real Git changes and synthetic ESLint diagnostics."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.checks import web_test_determinism as gate


class WebDeterminismTest(unittest.TestCase):
    def setUp(self):
        cache = Path.home() / ".cache/fl-web-determinism"
        cache.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="test-", dir=cache)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "web/tests/probe.spec.ts"
        self.file.parent.mkdir(parents=True)
        self.file.write_text("Date.now();\nconst stable = 1;\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "initial",
        )
        self.base = self.git("rev-parse", "HEAD").strip()
        self.json = self.root / "eslint.json"

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True)

    def result(self, line=1, **kwargs):
        return {
            "filePath": str(self.file),
            "messages": [
                {
                    "line": line,
                    "ruleId": "no-restricted-properties",
                    "message": "Use a fixed timestamp.",
                    **kwargs,
                }
            ],
        }

    def run_gate(self, results, *args, base_ref="__fixture_base__"):
        self.json.write_text(json.dumps(results))
        output = io.StringIO()
        argv = ["--eslint-json", str(self.json)]
        if base_ref == "__fixture_base__":
            base_ref = self.base
        if base_ref is not None:
            argv += ["--base-ref", base_ref]
        argv += list(args)
        with (
            patch.object(gate, "ROOT", self.root),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            code = gate.main(argv)
        return code, output.getvalue()

    def test_untouched_debt_passes_but_new_clock_fails_with_location(self):
        self.file.write_text("Date.now();\nDate.now();\n")
        code, message = self.run_gate([self.result()])
        self.assertEqual(code, 0, message)
        code, message = self.run_gate([self.result(2)])
        self.assertEqual(code, 1)
        self.assertIn("失败：web/tests/probe.spec.ts:2：Use a fixed timestamp.", message)

    def test_untracked_test_is_checked_and_deleted_test_does_not_fail(self):
        self.file = self.root / "web/tests/new.spec.ts"
        self.file.write_text("Date.now();\n")
        self.assertEqual(self.run_gate([self.result()])[0], 1)
        self.file.unlink()
        self.assertEqual(self.run_gate([])[0], 0)

    def test_production_and_playwright_findings_are_excluded(self):
        for name in ("web/core/probe.ts", "web/tests/browser.test.ts"):
            result = self.result()
            result["filePath"] = str(self.root / name)
            self.assertEqual(gate.findings(self.root, [result]), [])

    def test_only_determinism_rules_are_filtered(self):
        self.assertEqual(
            gate.findings(self.root, [self.result(ruleId="testing-library/prefer-find-by")]), []
        )

    def test_reasonless_disable_fails_and_reasoned_disable_passes(self):
        self.file.write_text("// eslint-disable-next-line no-restricted-properties\nDate.now();\n")
        result = self.result(
            1,
            ruleId="test-determinism/require-disable-reason",
            message="Use // eslint-disable-next-line <rule> -- <reason>.",
        )
        code, message = self.run_gate([result])
        self.assertEqual(code, 1)
        self.assertIn("web/tests/probe.spec.ts:1", message)
        self.assertIn("-- <reason>", message)
        result["suppressedMessages"] = result["messages"]
        result["messages"] = []
        self.assertEqual(self.run_gate([result])[0], 1)
        result["suppressedMessages"] = []
        self.assertEqual(self.run_gate([result])[0], 0)

    def test_parse_failure_and_missing_history_fail_closed(self):
        code, message = self.run_gate([self.result(fatal=True, ruleId=None)])
        self.assertEqual(code, 2)
        self.assertIn("无法完成", message)
        code, message = self.run_gate([], "--base-ref", "missing-branch")
        self.assertEqual(code, 2)
        self.assertIn("merge-base", message)

    def test_push_uses_before_and_reports_only_lines_added_after_it(self):
        self.file.write_text("Date.now();\nDate.now();\n")
        with patch.dict(
            os.environ,
            {"GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_BEFORE": self.base},
            clear=False,
        ):
            code, message = self.run_gate([self.result(), self.result(2)], base_ref=None)
        self.assertEqual(code, 1)
        self.assertIn("probe.spec.ts:2", message)
        self.assertNotIn("probe.spec.ts:1", message)

    def test_push_without_usable_before_skips_incremental_comparison(self):
        for before in ("", "0" * 40, "not-in-history"):
            with patch.dict(
                os.environ,
                {"GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_BEFORE": before},
                clear=False,
            ):
                code, message = self.run_gate([self.result()], base_ref=None)
            self.assertEqual(code, 0)
            self.assertIn("跳过比较", message)

    def test_report_counts_files_by_declared_context(self):
        (self.root / "contexts.yml").write_text("contexts:\n  用户界面:\n    paths: ['web/**']\n")
        code, message = self.run_gate([self.result(), self.result(2)], "--report")
        self.assertEqual(code, 0)
        self.assertIn("| 用户界面 | 1 | 2 |", message)
        self.assertIn("web/tests/probe.spec.ts:2", message)

    def test_default_invocation_runs_eslint_and_rejects_tool_failure(self):
        for status, expected in ((0, 0), (1, 0), (2, 2)):
            with (
                patch.object(gate, "ROOT", self.root),
                patch.object(gate.subprocess, "run") as run,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                run.return_value = subprocess.CompletedProcess([], status, "[]", "tool broken")
                with (
                    patch.object(gate, "incremental_base", return_value=(self.base, None)),
                    patch.object(gate, "added_lines", return_value=set()),
                ):
                    self.assertEqual(gate.main([]), expected)
                self.assertEqual(run.call_args.kwargs["env"]["GRADUS_TEST_DETERMINISM"], "1")


if __name__ == "__main__":
    unittest.main()
