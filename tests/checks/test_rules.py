"""Rule-check tests use synthetic Markdown in throwaway directories."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from scripts.checks import rules

RULE = """# 示例

**先查课本，没有再联网。**

- 为什么：课本更快。

## 还没做到

- 还没有接上课本。
"""


class RuleChecksTest(unittest.TestCase):
    """Each test owns an isolated repository layout."""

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

    def test_cli_reports_success_and_failure(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rules.main(["--root", str(self.root)]), 0)
        self.assertIn("通过", out.getvalue())
        self.readme.write_text("[旧文件](missing.md)\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as out:
            self.assertEqual(rules.main(["--root", str(self.root)]), 1)
        self.assertIn("失败：docs/rules/README.md:1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
