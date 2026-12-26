import subprocess

from scripts.checks.diff_coverage import (
    FileCoverage,
    _diff,
    added_lines,
    changed_sources,
    evaluate_block,
    lcov_report_files,
    marker_problems,
    python_report_files,
    run,
    source_block,
)


def _result(executed: int):
    path = "deeptutor/example.py"
    lines = frozenset(range(1, 201))
    return evaluate_block(
        {path: set(lines)}, {path: FileCoverage(lines, frozenset(range(1, executed + 1)))}
    )


def test_exactly_ninety_five_percent_of_changed_executable_lines_passes():
    result = _result(190)

    assert (result.covered, result.total) == (190, 200)
    assert result.passed


def test_one_line_below_ninety_five_percent_fails_and_names_the_lines():
    result = _result(189)

    assert result.missing == {"deeptutor/example.py": tuple(range(190, 201))}
    assert not result.passed


def test_changed_file_without_executable_lines_is_a_skip():
    result = evaluate_block(
        {"deeptutor/comments.py": {1, 2}},
        {"deeptutor/comments.py": FileCoverage(frozenset(), frozenset())},
    )

    assert result.total == 0
    assert result.covered == 0
    assert result.passed


def test_missing_report_file_is_not_treated_as_covered_or_skipped():
    result = evaluate_block({"deeptutor/example.py": {12}}, {})

    assert result.report_missing == ("deeptutor/example.py",)
    assert not result.passed


def test_renamed_source_is_checked_at_its_new_path_and_deletion_is_ignored():
    diff = """diff --git a/deeptutor/old.py b/deeptutor/old.py
deleted file mode 100644
--- a/deeptutor/old.py
+++ /dev/null
@@ -1,2 +0,0 @@
-first = 1
-second = 2
diff --git a/deeptutor/new.py b/deeptutor/new.py
new file mode 100644
--- /dev/null
+++ b/deeptutor/new.py
@@ -0,0 +1,2 @@
+first = 1
+second = 2
"""

    changes, _ = changed_sources(diff)

    assert changes["backend"] == {"deeptutor/new.py": {1, 2}}
    assert "deeptutor/old.py" not in changes["backend"]


def test_new_source_file_not_imported_is_counted_as_zero_percent():
    diff = """diff --git a/deeptutor/new_module.py b/deeptutor/new_module.py
new file mode 100644
--- /dev/null
+++ b/deeptutor/new_module.py
@@ -0,0 +1,2 @@
+def entry():
+    return 7
"""
    changes, _ = changed_sources(diff)
    report = {
        "deeptutor/new_module.py": FileCoverage(
            executable=frozenset({1, 2}),
            executed=frozenset(),
        )
    }

    result = evaluate_block(changes["backend"], report)

    assert result.total == 2
    assert result.covered == 0
    assert result.missing == {"deeptutor/new_module.py": (1, 2)}
    assert not result.passed


def test_lcov_shards_merge_hits_for_the_same_file_and_line(tmp_path):
    first = tmp_path / "web.0.lcov"
    second = tmp_path / "web.1.lcov"
    first.write_text("SF:core/answer.ts\nDA:4,0\nDA:8,1\nend_of_record\n", encoding="utf-8")
    second.write_text("SF:core/answer.ts\nDA:4,1\nDA:8,0\nend_of_record\n", encoding="utf-8")

    report = lcov_report_files([first, second], "web", tmp_path)

    assert report["web/core/answer.ts"].executable == frozenset({4, 8})
    assert report["web/core/answer.ts"].executed == frozenset({4, 8})


def test_python_shards_merge_and_unimported_new_modules_are_uncovered(tmp_path):
    import coverage

    root = tmp_path / "repo"
    package = root / "deeptutor"
    reports = tmp_path / "reports"
    package.mkdir(parents=True)
    reports.mkdir()
    used = package / "used.py"
    unused = package / "new_module.py"
    used.write_text("def left():\n    return 2\n\ndef right():\n    return 3\n", encoding="utf-8")
    unused.write_text("def entry():\n    return 7\n", encoding="utf-8")

    data_paths = []
    for shard, function in ((1, "left"), (2, "right")):
        data_path = reports / f".coverage.backend.{shard}"
        collector = coverage.Coverage(
            data_file=str(data_path), source=[str(package)], config_file=False
        )
        collector.start()
        namespace = {}
        exec(compile(used.read_text(encoding="utf-8"), str(used), "exec"), namespace)
        namespace[function]()
        collector.stop()
        collector.save()
        data_paths.append(data_path)

    report = python_report_files(data_paths, reports, root)

    assert report["deeptutor/used.py"].executed == frozenset({1, 2, 4, 5})
    assert report["deeptutor/new_module.py"].executable == frozenset({1, 2})
    assert report["deeptutor/new_module.py"].executed == frozenset()


def test_added_exclusion_marker_requires_a_same_line_reason():
    diff = """diff --git a/deeptutor/example.py b/deeptutor/example.py
--- a/deeptutor/example.py
+++ b/deeptutor/example.py
@@ -0,0 +1,2 @@
+value = 1  # pragma: no cover
+other = 2  # pragma: no cover -- interpreter-only fallback
"""
    _, markers = changed_sources(diff)

    assert marker_problems(markers) == [
        "deeptutor/example.py:1：覆盖排除标记必须在同一行用 `--` 写明原因。"
    ]


def test_added_lines_are_taken_from_the_new_side_of_each_hunk():
    diff = """diff --git a/deeptutor/example.py b/deeptutor/example.py
--- a/deeptutor/example.py
+++ b/deeptutor/example.py
@@ -7,2 +7,2 @@
-old = 1
+new = 1
 unchanged = 2
"""

    assert added_lines(diff) == {"deeptutor/example.py": {7: "new = 1"}}


def test_web_lint_and_probe_tools_are_not_product_sources():
    assert source_block("web/eslint/i18n-plugin.mjs") is None
    assert source_block("web/probe/coverage-check.ts") is None
    assert source_block("web/lib/brand-icons.generated.ts") is None
    assert source_block("deeptutor/runtime.config.py") is None
    assert source_block("tutor/plugin/settings.config.py") is None
    assert source_block("web/shared/ui/button.tsx") == "web"


def test_worktree_diff_uses_merge_base_and_includes_untracked_product_sources(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Coverage Test"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "coverage-test@example.invalid"], cwd=root, check=True
    )
    package = root / "deeptutor"
    package.mkdir()
    (package / "existing.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "deeptutor/existing.py"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=root, check=True)
    subprocess.run(["git", "checkout", "-qb", "feature"], cwd=root, check=True)
    (package / "new_module.py").write_text("def entry():\n    return 7\n", encoding="utf-8")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=root, check=True)
    (package / "from_main.py").write_text("value = 9\n", encoding="utf-8")
    subprocess.run(["git", "add", "deeptutor/from_main.py"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "advance target"], cwd=root, check=True)
    subprocess.run(["git", "checkout", "-q", "feature"], cwd=root, check=True)

    changes, _ = changed_sources(_diff("main", root))

    assert changes["backend"] == {"deeptutor/new_module.py": {1, 2}}


def test_a_report_without_a_single_hit_is_a_broken_measurement(tmp_path, capsys):
    root = tmp_path / "repo"
    source = root / "packages/chat-engine/src/a.ts"
    source.parent.mkdir(parents=True)
    git = ["git", "-c", "user.name=Coverage Test", "-c", "user.email=coverage@example.invalid"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base", "--allow-empty"], cwd=root, check=True)
    source.write_text("export const a = 1;\n", encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    lcov = reports / "chat-engine.lcov"

    lcov.write_text("SF:src/a.ts\nDA:1,0\nend_of_record\n", encoding="utf-8")
    assert run("HEAD", reports, root=root) == 1
    assert "测量出了问题" in capsys.readouterr().out

    lcov.write_text("SF:src/a.ts\nDA:1,1\nend_of_record\n", encoding="utf-8")
    assert run("HEAD", reports, root=root) == 0
