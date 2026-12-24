"""Rule-check tests use synthetic Markdown and throwaway Git repositories."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts.checks import rules

RULE = """# 示例

**先查课本，没有再联网。**

- 为什么：课本更快。

## 还没做到

- 还没有接上课本。
"""


class RuleChecksTest(unittest.TestCase):
    """Each test owns an isolated repository layout and event payload."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="gradus-rule-tests-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.directory = self.root / rules.RULES
        self.directory.mkdir(parents=True)
        (self.root / "docs/domain").mkdir()
        self.rule = self.directory / "example.md"
        self.rule.write_text(RULE, encoding="utf-8")
        self.readme = self.directory / "README.md"
        self.readme.write_text("# 规则\n\n[示例](example.md)\n", encoding="utf-8")

    def _git(self, *arguments):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        result = subprocess.run(
            ["git", "-C", str(self.root), *identity, *arguments],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.stdout.strip()

    def _commit(self):
        self._git("add", "-A")
        self._git("commit", "-q", "--allow-empty", "-m", "test: change")
        return self._git("rev-parse", "HEAD")

    def _label_errors(self, change, labels=()):
        """Commit the current tree, apply change, and check the resulting PR."""
        self._git("init", "-q")
        base = self._commit()
        change()
        head = self._commit()
        return rules.check_review_label(self.root, self._event(base, head, labels))

    def _event(self, base, head, labels=()):
        event = self.root / ".git/event.json"
        payload = {
            "pull_request": {
                "labels": [{"name": label} for label in labels],
                "base": {"sha": base},
                "head": {"sha": head},
            }
        }
        event.write_text(json.dumps(payload), encoding="utf-8")
        return event

    def test_plain_rule_passes(self):
        self.assertEqual(rules.check_wording(self.root), [])
        self.assertEqual(rules.check_links(self.root), [])

    def test_numbers_dates_and_change_notes_fail_with_location_and_fix(self):
        for text in (
            "见 D-0005。",
            "见D-0005第 1 条",
            "沿用 D161。",
            "见 GR-731。",
            "见 PR 58。",
            "见 PR#58。",
            "见 gradus-app#142。",
            "见 #58。",
            "2026-12-23 定的。",
            "2026 年定的。",
            "12 月 3 日定的。",
            "（修订）",
            "原为两份。",
            "这条已取代。",
            "补记：另有一条。",
        ):
            with self.subTest(text=text):
                self.rule.write_text(f"# 示例\n\n{text}\n", encoding="utf-8")
                errors = rules.check_wording(self.root)
                self.assertTrue(errors)
                self.assertIn("docs/rules/example.md:3", errors[0])
                self.assertIn("请删掉", errors[0])
                self.assertIn("写在 PR 里", errors[0])

    def test_ordinary_numbers_and_link_targets_pass(self):
        self.rule.write_text(
            "# 示例\n\n30 天不用就清掉，最多 80 MB，3D 曲面，`UTF-8`，每行 100 列。\n"
            "[文章](https://example.invalid/2026-01-02/x#12) [节](#3-找材料)\n",
            encoding="utf-8",
        )
        self.assertEqual(rules.check_wording(self.root), [])

    def test_missing_rules_directory_fails(self):
        for path in (self.rule, self.readme):
            path.unlink()
        self.assertIn("没有规则文件", rules.check_wording(self.root)[0])

    def test_broken_links_fail_anywhere_in_the_docs(self):
        for relative in ("AGENTS.md", "app/learning/AGENTS.md", "docs/domain/README.md"):
            with self.subTest(path=relative):
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# x\n\n见 [`旧文件`](missing.md#节)。\n", encoding="utf-8")
                errors = rules.check_links(self.root)
                self.assertEqual(len(errors), 1)
                self.assertIn(f"{relative}:3", errors[0])
                self.assertIn("missing.md", errors[0])
                self.assertIn("请改成", errors[0])
                path.write_text("# x\n", encoding="utf-8")

    def test_private_and_generated_directories_are_not_read(self):
        for directory in ("data", "web/node_modules", ".cache"):
            path = self.root / directory / "AGENTS.md"
            path.parent.mkdir(parents=True)
            path.write_text("[旧文件](missing.md)\n", encoding="utf-8")
        self.assertEqual(rules.check_links(self.root), [])

    def test_links_leaving_the_repository_fail(self):
        self.rule.write_text("[外面](../../../outside.md)\n", encoding="utf-8")
        self.assertEqual(len(rules.check_links(self.root)), 1)

    def test_external_anchor_and_code_links_are_ignored(self):
        self.rule.write_text(
            "[a](https://example.invalid) [b](mailto:a@example.invalid) [c](#节)\n"
            "`[d](missing.md)`\n\n```\n[e](missing.md)\n```\n",
            encoding="utf-8",
        )
        self.assertEqual(rules.check_links(self.root), [])

    def test_rule_glossary_and_map_changes_require_the_label(self):
        for relative in (
            "docs/rules/example.md",
            "docs/rules/new.md",
            "docs/domain/glossary-tools.md",
            "docs/domain/map/contexts.yml",
        ):
            with self.subTest(path=relative):
                self.setUp()

                def change(path=self.root / relative):
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("# 新内容\n", encoding="utf-8")

                errors = self._label_errors(change)
                self.assertEqual(len(errors), 1)
                self.assertIn(relative, errors[0])
                self.assertIn("请为 PR 添加「待用户审阅」标签", errors[0])

    def test_label_satisfies_the_check_and_other_labels_do_not(self):
        def change():
            self.rule.write_text("# 新内容\n", encoding="utf-8")

        self.assertEqual(self._label_errors(change, [rules.REVIEW_LABEL]), [])
        self.setUp()
        self.assertTrue(self._label_errors(change, ["unrelated"]))

    def test_moving_a_rule_out_requires_the_label(self):
        errors = self._label_errors(lambda: self.rule.rename(self.root / "moved.md"))
        self.assertEqual(len(errors), 1)
        self.assertIn("docs/rules/example.md", errors[0])

    def test_pending_section_and_unrelated_edits_need_no_label(self):
        def change():
            self.rule.write_text(RULE.replace("- 还没有接上课本。\n", ""), encoding="utf-8")
            (self.root / "STATUS.md").write_text("# 状态\n", encoding="utf-8")

        self.assertEqual(self._label_errors(change), [])

    def test_pending_section_edit_does_not_hide_a_rule_edit(self):
        def change():
            text = RULE.replace("- 还没有接上课本。\n", "").replace("先查课本", "先联网")
            self.rule.write_text(text, encoding="utf-8")

        self.assertEqual(len(self._label_errors(change)), 1)

    def test_base_branch_progress_is_not_charged_to_the_pr(self):
        self._git("init", "-q", "-b", "dev")
        self._commit()
        self._git("switch", "-q", "-c", "feature")
        (self.root / "STATUS.md").write_text("# 状态\n", encoding="utf-8")
        head = self._commit()
        self._git("switch", "-q", "dev")
        self.rule.write_text("# 别人的改动\n", encoding="utf-8")
        base = self._commit()
        self.assertEqual(rules.check_review_label(self.root, self._event(base, head)), [])

    def test_malformed_event_or_missing_metadata_fails_closed(self):
        event = self.root / "event.json"
        for content in (
            "not json",
            "[]",
            "{}",
            '{"pull_request": {}}',
            '{"pull_request": {"labels": [], "base": {"sha": "--help"}}}',
        ):
            with self.subTest(content=content):
                event.write_text(content, encoding="utf-8")
                with mock.patch.object(rules.subprocess, "run") as run:
                    errors = rules.check_review_label(self.root, event)
                self.assertIn(str(event), errors[0])
                self.assertIn("请", errors[0])
                run.assert_not_called()

    def test_missing_git_history_fails_closed(self):
        self._git("init", "-q")
        head = self._commit()
        errors = rules.check_review_label(self.root, self._event("a" * 40, head))
        self.assertIn("fetch-depth", errors[0])

    def test_cli_without_event_passes_and_reports_skipped_label(self):
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(rules.main(["--root", str(self.root)]), 0)
        self.assertIn("未提供 PR 事件，未检查标签", out.getvalue())

    def test_cli_reads_event_from_environment_and_fails(self):
        with (
            mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": "event.json"}),
            mock.patch.object(rules, "check_review_label", return_value=["missing label"]) as check,
            contextlib.redirect_stderr(io.StringIO()) as out,
        ):
            self.assertEqual(rules.main(["--root", str(self.root)]), 1)
        check.assert_called_once_with(self.root, Path("event.json"))
        self.assertIn("失败：missing label", out.getvalue())


if __name__ == "__main__":
    unittest.main()
