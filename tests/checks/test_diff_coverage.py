import json
from pathlib import Path
import subprocess

import pytest

from scripts.checks.diff_coverage import (
    FileCoverage,
    _diff,
    added_lines,
    changed_sources,
    comment_only_lines,
    evaluate_block,
    json_report_files,
    lcov_report_files,
    marker_problems,
    merge_web_reports,
    python_report_files,
    run,
    source_block,
    statement_changed_lines,
)


def _result(executed: int):
    path = "deeptutor/example.py"
    lines = frozenset(range(1, 201))
    return evaluate_block(
        {path: set(lines)}, {path: FileCoverage(lines, frozenset(range(1, executed + 1)))}
    )


def _write_comment_lines(reports: Path, block: str, *paths: str):
    (reports / f"comment-only-lines-{block}.json").write_text(
        json.dumps({path: [] for path in paths}), encoding="utf-8"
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


def test_library_search_contract_sources_use_backend_coverage():
    assert source_block("library_search_service/contracts.py") == "backend"
    assert source_block("library_search_service/export_contracts.py") == "backend"
    assert source_block("tests/contracts/test_library_search_contract.py") is None


def test_run_removes_comment_lines_before_vitest_statement_mapping(tmp_path, capsys):
    root = tmp_path / "repo"
    source = root / "web" / "core.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export function example() {\n  // explanation\n}\n", encoding="utf-8")
    git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run([*git, "init", "-q"], cwd=root, check=True)
    subprocess.run([*git, "add", "."], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=root, check=True)
    source.write_text(
        "export function example() {\n  // updated explanation\n}\n", encoding="utf-8"
    )
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    (report_dir / "web.0.json").write_text(
        json.dumps(
            {
                "web/core.ts": {
                    "path": "web/core.ts",
                    "statementMap": {"0": {"start": {"line": 1}, "end": {"line": 3}}},
                    "s": {"0": 0},
                },
                "web/other.ts": {
                    "path": "web/other.ts",
                    "statementMap": {"0": {"start": {"line": 1}, "end": {"line": 1}}},
                    "s": {"0": 1},
                },
            }
        ),
        encoding="utf-8",
    )
    (report_dir / "web-node.lcov").write_text(
        "SF:web/core.ts\nDA:2,0\nend_of_record\nSF:web/other.ts\nDA:1,1\nend_of_record\n",
        encoding="utf-8",
    )
    comment_report = report_dir / "comment-only-lines-web.json"
    comment_report.write_text(json.dumps({"web/core.ts": [2]}), encoding="utf-8")

    assert run("HEAD", report_dir, root=root) == 0
    assert "改动行中没有可执行行" in capsys.readouterr().out

    comment_report.write_text(json.dumps({"web/core.ts": []}), encoding="utf-8")

    assert run("HEAD", report_dir, root=root) == 1
    assert "`web/core.ts` 未覆盖行：2" in capsys.readouterr().out


@pytest.mark.parametrize("line", [1.5, 1.0, "2", True, None, 0, -1])
def test_comment_line_report_rejects_non_positive_integer_line_numbers(tmp_path, line):
    (tmp_path / "comment-only-lines-web.json").write_text(
        json.dumps({"web/core.ts": [line]}), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="注释行必须是正整数"):
        comment_only_lines(tmp_path, "web", {"web/core.ts": {2}}, tmp_path)


def test_comment_line_report_is_required_and_must_list_each_changed_file(tmp_path):
    changed = {"web/core.ts": {4}}

    with pytest.raises(OSError, match="comment-only-lines-web.json"):
        comment_only_lines(tmp_path, "web", changed, tmp_path)

    (tmp_path / "comment-only-lines-web.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="web/core.ts"):
        comment_only_lines(tmp_path, "web", changed, tmp_path)


def test_run_fails_with_a_read_error_when_comment_report_is_missing(tmp_path, capsys):
    block, path = "web", "web/core.ts"
    root = tmp_path / "repo"
    root.mkdir()
    git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run([*git, "init", "-q"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base", "--allow-empty"], cwd=root, check=True)
    source = root / path
    source.parent.mkdir(parents=True)
    source.write_text("export const value = 1;\n", encoding="utf-8")

    assert run("HEAD", tmp_path, root=root) == 1
    output = capsys.readouterr().out
    assert f"{block}：TypeScript 注释行扫描结果无法读取" in output
    assert f"comment-only-lines-{block}.json" in output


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


@pytest.mark.parametrize("suffix", ["age", "ing", "age_note"])
def test_coverage_prefix_suffixes_require_a_reason(suffix):
    diff = f"""diff --git a/deeptutor/example.py b/deeptutor/example.py
--- a/deeptutor/example.py
+++ b/deeptutor/example.py
@@ -0,0 +1,2 @@
+value = 1  # pragma: no cover{suffix}
+other = 2  # pragma: no cover{suffix} -- interpreter-only fallback
"""
    _, markers = changed_sources(diff)

    assert marker_problems(markers) == [
        "deeptutor/example.py:1：覆盖排除标记必须在同一行用 `--` 写明原因。"
    ]


def test_all_supported_exclusion_markers_require_a_reason():
    diff = """diff --git a/web/core.ts b/web/core.ts
--- a/web/core.ts
+++ b/web/core.ts
@@ -0,0 +1,9 @@
+const a = 1; /* istanbul ignore next */
+const b = 2; /* istanbul ignore next -- generated branch */
+const c = 3; /* istanbul ignore else */
+const d = 4; /* istanbul ignore if -- compatibility path */
+const e = 5; /* istanbul ignore file -- vendored surface */
+const f = 6; /* node:coverage ignore next */
+/** istanbul ignore next */
+  istanbul ignore next */
+/* node:coverage ignore next 3 -- platform fallback */
"""

    _, markers = changed_sources(diff)
    python_diff = """diff --git a/deeptutor/example.py b/deeptutor/example.py
--- a/deeptutor/example.py
+++ b/deeptutor/example.py
@@ -0,0 +1,2 @@
+value = 1  # pragma no cover
+other = 2  # pragma: nocover
"""
    _, python_markers = changed_sources(python_diff)
    markers.extend(python_markers)

    assert marker_problems(markers) == [
        "web/core.ts:1：覆盖排除标记必须在同一行用 `--` 写明原因。",
        "web/core.ts:3：覆盖排除标记必须在同一行用 `--` 写明原因。",
        "web/core.ts:6：覆盖排除标记必须在同一行用 `--` 写明原因。",
        "web/core.ts:7：覆盖排除标记必须在同一行用 `--` 写明原因。",
        "web/core.ts:8：覆盖排除标记必须在同一行用 `--` 写明原因。",
        "deeptutor/example.py:1：覆盖排除标记必须在同一行用 `--` 写明原因。",
        "deeptutor/example.py:2：覆盖排除标记必须在同一行用 `--` 写明原因。",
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


def test_added_line_starting_with_plus_plus_is_not_a_file_header():
    diff = """diff --git a/deeptutor/example.py b/deeptutor/example.py
--- a/deeptutor/example.py
+++ b/deeptutor/example.py
@@ -1,1 +1,1 @@
-old = 1
++value = 2
"""

    assert added_lines(diff) == {"deeptutor/example.py": {1: "+value = 2"}}


def test_added_path_with_spaces_drops_the_diff_header_separator_tab():
    diff = """diff --git a/deeptutor/old file.py b/deeptutor/new file.py
--- a/deeptutor/old file.py
+++ b/deeptutor/new file.py\t
@@ -1,1 +1,1 @@
-old = 1
+new = 1
"""

    assert added_lines(diff) == {"deeptutor/new file.py": {1: "new = 1"}}


def test_python_multiline_changes_map_to_the_innermost_statement_header(tmp_path):
    source = tmp_path / "deeptutor" / "example.py"
    source.parent.mkdir()
    source.write_text(
        "def answer(\n    value,\n):\n    return call(\n        value,\n    )\n",
        encoding="utf-8",
    )

    assert statement_changed_lines(
        "deeptutor/example.py", {2, 5}, source.read_text(encoding="utf-8"), "backend"
    ) == {1, 4}


def test_python_decorators_map_to_the_decorated_definition_and_docstrings_do_not_count(tmp_path):
    source = tmp_path / "deeptutor" / "example.py"
    source.parent.mkdir()
    text = '"""module docs"""\n@decorator\ndef answer():\n    """function docs"""\n    return 1\n'
    source.write_text(text, encoding="utf-8")

    assert statement_changed_lines("deeptutor/example.py", {2, 4}, text, "backend") == {3}


def test_python_mapping_handles_conditional_expressions_inside_a_function():
    source = "def choose(flag):\n    return first if flag else second\n"

    assert statement_changed_lines("deeptutor/example.py", {2}, source, "backend") == {2}


def test_a_changed_case_line_counts_as_the_case():
    source = """def name(value):
    match value:
        case {"kind": "a"} if value:
            return 1
        case (
            1 | 2
        ):
            return 2
"""
    assert statement_changed_lines("deeptutor/example.py", {3}, source, "backend") == {3}
    assert statement_changed_lines("deeptutor/example.py", {6}, source, "backend") == {5}
    assert statement_changed_lines("deeptutor/example.py", {4}, source, "backend") == {4}


def test_unusual_line_separators_inside_a_string_do_not_break_the_python_mapping():
    source = 'marks = "\u2028\x0c"\nif marks:\n    value = 1\n'
    assert statement_changed_lines("deeptutor/example.py", {2, 3}, source, "backend") == {2, 3}


def test_a_changed_web_file_without_statements_is_measured_and_skipped(tmp_path, capsys):
    root, reports = tmp_path / "repo", tmp_path / "reports"
    source = root / "web" / "core.ts"
    source.parent.mkdir(parents=True)
    reports.mkdir()
    git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run([*git, "init", "-q"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base", "--allow-empty"], cwd=root, check=True)
    source.write_text('export type { Kind } from "./kind";\n', encoding="utf-8")
    document = {
        "web/core.ts": {"path": "web/core.ts", "statementMap": {}, "s": {}},
        "web/other.ts": {
            "path": "web/other.ts",
            "statementMap": {"0": {"start": {"line": 1}, "end": {"line": 1}}},
            "s": {"0": 1},
        },
    }
    (reports / "web.0.json").write_text(json.dumps(document), encoding="utf-8")
    (reports / "web-node.lcov").write_text(
        "SF:web/other.ts\nDA:1,1\nend_of_record\n", encoding="utf-8"
    )
    _write_comment_lines(reports, "web", "web/core.ts")

    assert run("HEAD", reports, root=root) == 0
    assert "改动行中没有可执行行" in capsys.readouterr().out


def test_web_statements_map_to_the_smallest_statement_range():
    coverage = {
        "web/core.ts": FileCoverage(
            executable=frozenset({10, 20}),
            executed=frozenset({10}),
            statement_map=((10, 10, 12), (20, 20, 30)),
        )
    }

    assert statement_changed_lines(
        "web/core.ts", {11, 25}, None, "web", coverage["web/core.ts"]
    ) == {10, 20}


def test_json_shards_sum_statement_counts_and_preserve_multiline_ranges(tmp_path):
    first = tmp_path / "web.0.json"
    second = tmp_path / "web.1.json"
    document = {
        "/workspace/web/core.ts": {
            "path": "/workspace/web/core.ts",
            "statementMap": {
                "0": {"start": {"line": 8}, "end": {"line": 12}},
                "1": {"start": {"line": 10}, "end": {"line": 10}},
            },
            "s": {"0": 2, "1": 0},
        }
    }
    first.write_text(json.dumps(document), encoding="utf-8")
    document["/workspace/web/core.ts"]["s"] = {"0": 3, "1": 0}
    second.write_text(json.dumps(document), encoding="utf-8")

    report = json_report_files([first, second], "web", tmp_path)

    assert report["web/core.ts"].executable == frozenset({8, 10})
    assert report["web/core.ts"].executed == frozenset({8})
    assert report["web/core.ts"].statement_map == ((8, 8, 12), (10, 10, 10))
    assert report["web/core.ts"].statement_hits == (((8, 8, 12), 5), ((10, 10, 10), 0))


def test_web_coverage_merges_vitest_statements_and_node_source_lines(tmp_path):
    vitest = tmp_path / "web.0.json"
    node = tmp_path / "web-node.lcov"
    document = {
        "web/core.ts": {
            "path": "web/core.ts",
            "statementMap": {
                "0": {"start": {"line": 4}, "end": {"line": 8}},
                "1": {"start": {"line": 10}, "end": {"line": 12}},
            },
            "s": {"0": 0, "1": 2},
        }
    }
    vitest.write_text(json.dumps(document), encoding="utf-8")
    node.write_text(
        "SF:web/core.ts\nDA:6,3\nDA:11,0\nend_of_record\n",
        encoding="utf-8",
    )

    report = merge_web_reports([vitest], [node], tmp_path)

    assert report["web/core.ts"].executed == frozenset({4, 10})
    assert report["web/core.ts"].statement_hits == (
        ((4, 4, 8), 3),
        ((10, 10, 12), 2),
    )
    assert evaluate_block({"web/core.ts": {7, 11}}, report).passed


def test_node_lines_that_vitest_does_not_list_never_count_against_a_change(tmp_path):
    vitest = tmp_path / "web.0.json"
    node = tmp_path / "web-node.lcov"
    vitest.write_text(
        json.dumps(
            {
                "web/core.ts": {
                    "path": "web/core.ts",
                    "statementMap": {"0": {"start": {"line": 5}, "end": {"line": 5}}},
                    "s": {"0": 1},
                }
            }
        ),
        encoding="utf-8",
    )
    # Line 1 is an import and line 3 has an exclusion comment; the Node tests never load the file.
    node.write_text("SF:web/core.ts\nDA:1,0\nDA:3,0\nDA:5,0\nend_of_record\n", encoding="utf-8")

    report = merge_web_reports([vitest], [node], tmp_path)
    changed = {
        "web/core.ts": statement_changed_lines(
            "web/core.ts", {1, 3, 5}, None, "web", report["web/core.ts"]
        )
    }

    result = evaluate_block(changed, report)
    assert (result.total, result.covered) == (1, 1)


def test_web_coverage_fails_when_either_required_report_is_missing_or_has_no_hits(tmp_path, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Coverage Test",
            "-c",
            "user.email=coverage@example.invalid",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        ],
        cwd=root,
        check=True,
    )
    source = root / "web" / "core.ts"
    source.parent.mkdir()
    source.write_text("export const value = 1;\n", encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    vitest = reports / "web.0.json"
    node = reports / "web-node.lcov"
    document = {
        "web/core.ts": {
            "path": "web/core.ts",
            "statementMap": {
                "0": {"start": {"line": 1}, "end": {"line": 1}},
            },
            "s": {"0": 0},
        }
    }
    vitest.write_text(json.dumps(document), encoding="utf-8")
    node.write_text("SF:web/core.ts\nDA:1,0\nend_of_record\n", encoding="utf-8")
    _write_comment_lines(reports, "web", "web/core.ts")

    assert run("HEAD", reports, root=root) == 1
    output = capsys.readouterr().out
    assert "没有一行被执行过" in output

    node.unlink()
    document["web/core.ts"]["s"]["0"] = 1
    vitest.write_text(json.dumps(document), encoding="utf-8")
    assert run("HEAD", reports, root=root) == 1
    assert "缺少 Node LCOV 覆盖报告" in capsys.readouterr().out

    node.write_text("SF:web/core.ts\nDA:1,0\nend_of_record\n", encoding="utf-8")
    assert run("HEAD", reports, root=root) == 1
    assert "Node LCOV 覆盖报告里没有一行被执行过" in capsys.readouterr().out

    node.write_text("SF:web/core.ts\nDA:1,1\nend_of_record\n", encoding="utf-8")
    assert run("HEAD", reports, root=root) == 0


def test_conversation_line_hit_by_node_passes_and_new_unhit_branch_fails(tmp_path, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    conversation = root / "web" / "core" / "turn" / "conversation.ts"
    conversation.parent.mkdir(parents=True)
    source = "".join(f"export const value{line} = {line};\n" for line in range(1, 151))
    conversation.write_text(source, encoding="utf-8")
    git = [
        "git",
        "-c",
        "user.name=Coverage Test",
        "-c",
        "user.email=coverage@example.invalid",
    ]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", *git[1:], "add", "web/core/turn/conversation.ts"], cwd=root, check=True)
    subprocess.run(["git", *git[1:], "commit", "-qm", "base"], cwd=root, check=True)

    reports = tmp_path / "reports"
    reports.mkdir()
    vitest = reports / "web.0.json"
    node = reports / "web-node.lcov"
    vitest.write_text(
        json.dumps(
            {
                "web/core/turn/conversation.ts": {
                    "path": "web/core/turn/conversation.ts",
                    "statementMap": {
                        "0": {"start": {"line": 140}, "end": {"line": 140}},
                        "1": {"start": {"line": 141}, "end": {"line": 141}},
                    },
                    "s": {"0": 0, "1": 1},
                }
            }
        ),
        encoding="utf-8",
    )
    node.write_text(
        "SF:web/core/turn/conversation.ts\nDA:140,1\nDA:141,1\nend_of_record\n",
        encoding="utf-8",
    )
    _write_comment_lines(reports, "web", "web/core/turn/conversation.ts")

    lines = source.splitlines()
    lines[139] += " // coverage drill"
    conversation.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert run("HEAD", reports, root=root) == 0
    capsys.readouterr()

    branch_line = len(lines) + 1
    conversation.write_text(
        source
        + "if (globalThis.__coverageDrillNever === true) {\n"
        + '  throw new Error("coverage drill");\n}\n',
        encoding="utf-8",
    )
    document = json.loads(vitest.read_text(encoding="utf-8"))
    document["web/core/turn/conversation.ts"]["statementMap"].update(
        {
            "2": {"start": {"line": branch_line}, "end": {"line": branch_line + 2}},
            "3": {"start": {"line": branch_line + 1}, "end": {"line": branch_line + 1}},
        }
    )
    document["web/core/turn/conversation.ts"]["s"].update({"2": 1, "3": 0})
    vitest.write_text(json.dumps(document), encoding="utf-8")
    node.write_text(
        "SF:web/core/turn/conversation.ts\n"
        f"DA:140,0\nDA:141,1\nDA:{branch_line},1\nDA:{branch_line + 1},0\n"
        "end_of_record\n",
        encoding="utf-8",
    )

    assert run("HEAD", reports, root=root) == 1
    output = capsys.readouterr().out
    assert f"未覆盖行：{branch_line + 1}" in output


def test_product_module_whose_name_starts_with_test_is_not_excluded():
    assert source_block("deeptutor/services/config/test_runner.py") == "backend"
    assert source_block("deeptutor/test/support.py") == "backend"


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


def test_worktree_diff_ignores_pure_rename_and_checks_only_edited_rename_lines(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Coverage Test",
            "-c",
            "user.email=coverage@example.invalid",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        ],
        cwd=root,
        check=True,
    )
    source = root / "deeptutor" / "before name.py"
    source.parent.mkdir()
    source.write_text("first = 1\nsecond = 2\nthird = 3\nfourth = 4\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Coverage Test",
            "-c",
            "user.email=coverage@example.invalid",
            "commit",
            "-qm",
            "add source",
        ],
        cwd=root,
        check=True,
    )
    subprocess.run(["git", "branch", "-M", "main"], cwd=root, check=True)
    subprocess.run(["git", "checkout", "-qb", "feature"], cwd=root, check=True)
    renamed = root / "deeptutor" / "after name.py"
    source.rename(renamed)

    assert changed_sources(_diff("main", root))[0]["backend"] == {}

    renamed.write_text("first = 1\nsecond = 3\nthird = 3\nfourth = 4\n", encoding="utf-8")
    assert changed_sources(_diff("main", root))[0]["backend"] == {"deeptutor/after name.py": {2}}
    renamed.write_text("first = 1\nsecond = 2\nthird = 3\nfourth = 4\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)

    assert changed_sources(_diff("main", root))[0]["backend"] == {}

    renamed.write_text("first = 1\nsecond = 4\nthird = 3\nfourth = 4\n", encoding="utf-8")
    assert changed_sources(_diff("main", root))[0]["backend"] == {"deeptutor/after name.py": {2}}


def test_a_report_without_a_single_hit_is_a_broken_measurement(tmp_path, capsys):
    import coverage

    root = tmp_path / "repo"
    package = root / "deeptutor"
    package.mkdir(parents=True)
    git = ["git", "-c", "user.name=Coverage Test", "-c", "user.email=coverage@example.invalid"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "base", "--allow-empty"], cwd=root, check=True)
    source = package / "a.py"
    source.write_text("value = 1\n", encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()

    def measure(*, execute: bool) -> None:
        collector = coverage.Coverage(
            data_file=str(reports / ".coverage.backend.1"), source=[str(package)], config_file=False
        )
        collector.start()
        if execute:
            exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), {})
        collector.stop()
        collector.save()

    measure(execute=False)
    assert run("HEAD", reports, root=root) == 1
    assert "backend：覆盖报告里没有一行被执行过，是测量出了问题。" in capsys.readouterr().out

    measure(execute=True)
    assert run("HEAD", reports, root=root) == 0


def test_a_change_that_deletes_a_file_with_non_utf8_bytes_is_still_measured(tmp_path):
    # Git prints the removed lines of a binary file it takes for text, such as a PDF whose
    # first 8 KB hold no NUL byte. Those bytes must not stop the check from reading the diff.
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
    (root / "old.pdf").write_bytes(b"%PDF-1.4\n\xa1\xb2\xff text-like bytes\n")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=root, check=True)
    subprocess.run(["git", "checkout", "-qb", "feature"], cwd=root, check=True)
    (root / "old.pdf").unlink()
    (package / "existing.py").write_text("value = 1\nother = 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "drop the pdf"], cwd=root, check=True)

    changes, _ = changed_sources(_diff("main", root))

    assert changes["backend"] == {"deeptutor/existing.py": {2}}
