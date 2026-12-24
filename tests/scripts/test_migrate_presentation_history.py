# MIT-licensed project file (not derived from DeepTutor sources).
# Copyright (c) 2026 Gradus contributors
"""Uses only synthetic text and temporary SQLite stores."""

from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from scripts.migrate import presentation_history as migration

pytestmark = pytest.mark.no_account
OLD = "### 合成节\n合成正文[1]。\n\n### 参考与引用\n[1] 合成来源。"
NEW = '# 合成节\n合成正文:cite[1]。\n\n:::references[参考与引用]\n::ref[合成来源。]{n="1"}\n:::'
SUFFIX = "\n\n本地合成提示\r\n  "


def make_database(path: Path, *, wal: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, deleted_at REAL);
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,
            capability TEXT, events_json TEXT, metadata_json TEXT, parent_message_id INTEGER
        );
        CREATE TABLE turns (id TEXT PRIMARY KEY, assistant_message_id INTEGER);
        CREATE TABLE turn_events (
            turn_id TEXT, seq INTEGER, type TEXT, source TEXT, stage TEXT,
            content TEXT, metadata_json TEXT
        );
        INSERT INTO sessions VALUES ('active', NULL), ('recycled', 1);
    """)
    for message_id, role, capability, source, metadata in [
        (1, "user", "tm_mastery", "tm_mastery", "{}"),
        (2, "assistant", "chat", "tm_mastery", "{}"),
        (3, "system", "tm_mastery", "tm_mastery", "{}"),
        (4, "tool", "tm_mastery", "tm_mastery", "{}"),
        (5, "assistant", "tm_mastery", "tm_mastery", "{}"),
        (6, "assistant", "tm_mastery", "tm_mastery", ""),
        (7, "assistant", "", "tm_mastery", "{}"),
        (8, "assistant", "mastery_path", "tm_mastery", "{}"),
        (9, "assistant", "tm_mastery", "tm_mastery", "{}"),
        (10, "assistant", "tm_mastery", "handoff", "{}"),
        (11, "assistant", "tm_mastery", "tm_mastery", '{"replan_required":true}'),
        (12, "assistant", "tm_mastery", "tm_mastery", '{"tm_event":"attachments_unread"}'),
        (13, "assistant", "tm_mastery", "local_notice", "{}"),
    ]:
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                "recycled" if message_id == 9 else "active",
                role,
                OLD,
                capability,
                '[{"opaque":1}]',
                '{"opaque":2}',
                1 if message_id == 9 else None,
            ),
        )
        conn.execute("INSERT INTO turns VALUES (?, ?)", (str(message_id), message_id))
        conn.execute(
            "INSERT INTO turn_events VALUES (?, 1, 'content', ?, 'responding', ?, ?)",
            (str(message_id), source, OLD, metadata),
        )
    conn.commit()
    return conn


def dump(path):
    with closing(sqlite3.connect(path)) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("sessions", "messages", "turns", "turn_events")
        }


def files_under(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    path = tmp_path / "data" / "user" / "chat_history.db"
    make_database(path).close()
    return path


def replace_answer(path, message_id, text):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE messages SET content=? WHERE id=?", (text, message_id))
        conn.execute("UPDATE turn_events SET content=? WHERE turn_id=?", (text, str(message_id)))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("### 节\n#### 子节", "# 节\n## 子节"),
        ("###节\n####子节", "# 节\n## 子节"),
        (
            "正文[1]、[1, 第 23 页]、[1,3]。\n\n### 参考与引用\n[1] 合成来源。\n[3] 合成来源三。",
            '正文:cite[1]、:cite[1]{loc="第 23 页"}、:cite[1,3]。\n\n'
            ':::references[参考与引用]\n::ref[合成来源。]{n="1"}\n'
            '::ref[合成来源三。]{n="3"}\n:::',
        ),
        (
            "### 参考与引用\n[1] 合成作者. 合成书.\n\n[q:3] 合成题库",
            ':::references[参考与引用]\n::ref[合成作者. 合成书.]{n="1"}\n'
            '::ref[合成题库]{kind="exercise_bank"}\n:::',
        ),
        (
            "![图 3 合成图](/api/knowledge-bases/synthetic/visual-assets/a)\n"
            "图 3　合成图\n（资料来源：文献[1]，第 9 页）\n\n### 参考与引用\n[1] 合成来源。",
            '::figure[合成图]{n="3" label="图 3" '
            'src="/api/knowledge-bases/synthetic/visual-assets/a" '
            'source="1" note="（资料来源：文献[1]，第 9 页）"}\n\n'
            ':::references[参考与引用]\n::ref[合成来源。]{n="1"}\n:::',
        ),
        (
            "表 2　合成表\n| a | b |\n|---|---|\n| 1 | 2 |\n资料来源：文献[1]"
            "\n\n### 参考与引用\n[1] 合成来源。",
            ':::table[合成表]{n="2" label="表 2" source="1" note="资料来源：文献[1]"}\n'
            "| a | b |\n|---|---|\n| 1 | 2 |\n:::\n\n"
            ':::references[参考与引用]\n::ref[合成来源。]{n="1"}\n:::',
        ),
        (
            "$$\nx=1\\tag{2}\n$$\n代入 式 (2)，由上式可得。",
            '$$\nx=1\\tag{2}\n$$\n代入 :eqref[式 (2)]{n="2"}，由:eqref[上式]可得。',
        ),
        (
            "请看下图。\n\n![图 1 合成图](/synthetic)",
            '请看下图。\n\n::figure[合成图]{n="1" label="图 1" src="/synthetic"}',
        ),
    ],
)
def test_section_seven_convert_and_idempotence(old, new):
    assert migration.convert(old, "zh") == ("converted", new, "other")
    assert migration.convert(new, "zh") == ("unchanged", None, "other")
    assert migration.convert(old, "zh") == migration.convert(old, "zh")


@pytest.mark.parametrize(
    "text",
    [
        "# 节\n## 子节",
        "$$\nx=1\\tag{1}\n$$",
        "`a[1]`",
        "```python\nprint('[1] 式 (3) ### 标题')\n```",
        "````text\n```\n[1]\n````",
        "~~~pseudocode\n[1]\n~~~",
        r"$\ce{H2O}$",
        r"\(a[1]\) 与 \[b[2]\]",
        "导读合成句。",
        ':exercise[习题 3.2]{id="synthetic-1"}',
        '::viz[合成可视化]{handle="synthetic-1" status="pending"}',
        ':::code[合成代码]{n="1" label="代码 1"}\n```text\n[1]\n```\n:::',
        ':cite[1]{loc="第 23 页"}',
    ],
)
def test_section_seven_already_supported_nodes(text):
    assert migration.convert(text, "zh") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("### 节\n习题 3.2（第2章，p.45）", "unsupported_node"),
        ("```mermaid\nA --> B\n```", "unsupported_node"),
        ("H2O2", "unsupported_node"),
        ("```\noutput\n```", "unsupported_node"),
        ("```python\noutput", "parse_error"),
        ("$unfinished", "parse_error"),
        ("### a\n#### b\n##### c", "unsupported_node"),
        ("![图 1 合成图](/synthetic)\n图 2 不同图", "unsupported_node"),
        ("表 1 合成表\n| a | b |\n|---|\n| 1 | 2 |", "parse_error"),
        ("| a |\n|---|", "unsupported_node"),
        ("### 参考与引用\n[1] 合成\n[1] 重复", "parse_error"),
        ("### 参考与引用\n不是条目", "parse_error"),
        ("式 (99)", "parse_error"),
        ("[1, 未知位置]", "parse_error"),
        ("<div>合成</div>", "unsupported_node"),
        ("[链接](https://example.invalid)", "unsupported_node"),
        ("::unknown[合成]", "unsupported_node"),
        (":::references[参考与引用]", "parse_error"),
        ("::figure[合成]", "parse_error"),
        ("### 节\n[TOC]", "unsupported_node"),
    ],
)
def test_failures_are_atomic(text, reason):
    assert migration.convert(text, "zh") == ("failed", None, reason)


def test_serialization_matches_tutor():
    assert migration.attributes(n=2, note='a" & <b>', empty="", missing=None) == (
        '{n="2" note="a&quot; &amp; &lt;b&gt;"}'
    )
    assert migration.label_text(r"a[b]* $\ce{H2O}$") == r"a\[b\]\* $\ce{H2O}$"
    assert migration.convert(None, "zh") == ("failed", None, "invalid_input")


def test_english_labels_and_formula_code_preservation():
    text = "![图 1 Synthetic](/synthetic)\n\n### Part\n`[2]` $a[1]$"
    status, new, _ = migration.convert(text, "en")
    assert status == "converted"
    assert 'label="Figure 1"' in new
    assert "`[2]` $a[1]$" in new


def test_table_cell_citations_and_math_survive_repeated_conversion():
    text = (
        "表 1 合成\n| a |\n|---|\n| [1] $x[2]$ |\n资料来源：[1]\n\n### 参考与引用\n[1] 合成来源。"
    )
    status, new, _ = migration.convert(text, "zh")
    assert status == "converted"
    assert "| :cite[1] $x[2]$ |" in new
    assert 'note="资料来源：[1]"' in new
    assert '::ref[合成来源。]{n="1"}' in new
    assert migration.convert(new, "zh") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    "text",
    [
        ':cite[1]{loc="unfinished}',
        ':cite[1]{unknown="x"}',
        ':eqref[式 (8)]{n="8"}',
        '::viz[合成]{handle="synthetic" status="unknown"}',
        '::figure[合成]{n="0" label="图 0" src="/synthetic"}',
        "```text\n\\tag{3}\n```\n式 (3)",
        "H2O",
        "NaCl",
    ],
)
def test_additional_ambiguous_nodes_fail(text):
    assert migration.convert(text, "zh")[0] == "failed"


def test_dry_run_selection_counts_no_body_and_no_writes(store, tmp_path, capsys):
    replace_answer(store, 6, NEW)
    replace_answer(store, 9, "### 合成\n习题 3.2")
    before = files_under(tmp_path)
    assert migration.main([]) == 0
    output, errors = capsys.readouterr()
    assert errors == ""
    for expected in [
        "converted: 1",
        "unchanged: 1",
        "failed: 1",
        "skipped: 2",
        "messages_that_would_change: 1",
        "messages_updated: 0",
        "failed_id: 9 reason_code: unsupported_node",
    ]:
        assert expected + "\n" in output
    assert OLD not in output and NEW not in output
    assert files_under(tmp_path) == before


@pytest.mark.parametrize(
    "metadata",
    [
        '{"replan_required":true}',
        '{"tm_event":"attachments_unread"}',
        '{"tm_event":"practice_unavailable"}',
    ],
)
def test_apply_backup_fields_notice_boundary_and_repeat(store, tmp_path, capsys, metadata):
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("UPDATE messages SET content=content || ? WHERE id=5", (SUFFIX,))
        conn.execute(
            "INSERT INTO turn_events VALUES ('5', 2, 'content', 'local_notice', "
            "'responding', ?, ?)",
            (SUFFIX, metadata),
        )
    before = dump(store)
    args = ["--database", str(store), "--apply"]
    assert migration.main(args) == 0
    assert "messages_updated: 3\n" in capsys.readouterr().out
    after = dump(store)
    expected = dict(before)
    expected["messages"] = [
        (*row[:3], NEW + (SUFFIX if row[0] == 5 else ""), *row[4:]) if row[0] in (5, 6, 9) else row
        for row in before["messages"]
    ]
    assert after == expected
    (backup,) = store.parent.glob("*.presentation-history-*.bak")
    assert dump(backup) == before
    assert backup.stat().st_mode & 0o777 == 0o600
    before_repeat = files_under(tmp_path)
    assert migration.main(args) == 0
    output = capsys.readouterr().out
    assert "unchanged: 3\n" in output
    assert "converted: 0\n" in output
    assert "messages_updated: 0\n" in output
    assert files_under(tmp_path) == before_repeat


def test_notice_free_answer_is_tutor_content_even_after_storage_normalised_it(store, capsys):
    """Storage may normalise bytes the stream sent; with no local notice the whole message is the tutor's."""
    with closing(sqlite3.connect(store)) as conn, conn:
        events = conn.execute(
            "SELECT count(*) FROM turn_events WHERE turn_id='5' AND type='content' AND source != 'tm_mastery'"
        ).fetchone()[0]
        assert events == 0
        conn.execute("UPDATE messages SET content=content || ' ' WHERE id=5")
    assert migration.main([]) == 0
    assert "skipped_id: 5" not in capsys.readouterr().out


@pytest.mark.parametrize("damage", ["metadata", "text", "duplicate", "interleaved", "two_turns"])
def test_unrecoverable_boundary_skips(store, capsys, damage):
    with closing(sqlite3.connect(store)) as conn, conn:
        if damage == "metadata":
            conn.execute("UPDATE turn_events SET metadata_json='invalid' WHERE turn_id='5'")
        elif damage == "text":
            # With a local notice after the answer the stored text must replay exactly.
            conn.execute(
                "INSERT INTO turn_events VALUES ('5', 2, 'content', 'local_notice', "
                "'responding', 'notice', '{\"tm_event\":\"synthetic\"}')"
            )
            conn.execute("UPDATE messages SET content='unreplayable' WHERE id=5")
        elif damage == "duplicate":
            conn.execute("INSERT INTO turn_events SELECT * FROM turn_events WHERE turn_id='5'")
        elif damage == "two_turns":
            conn.execute("INSERT INTO turns VALUES ('extra', 5)")
        else:
            conn.execute(
                "INSERT INTO turn_events VALUES ('5', 2, 'content', 'local_notice', "
                "'responding', '', '{\"tm_event\":\"synthetic\"}')"
            )
            conn.execute(
                "INSERT INTO turn_events VALUES ('5', 3, 'content', 'tm_mastery', "
                "'responding', '', '{}')"
            )
    assert migration.main(["--apply"]) == 0
    assert "skipped_id: 5 reason_code: boundary_unrecoverable" in capsys.readouterr().out
    assert dump(store)["messages"][4][3] != NEW


@pytest.mark.parametrize("damage", ["body", "suffix", "eligibility", "events"])
def test_locked_recheck_after_backup(store, monkeypatch, capsys, damage):
    if damage == "suffix":
        with closing(sqlite3.connect(store)) as conn, conn:
            conn.execute("UPDATE messages SET content=content || ? WHERE id=5", (SUFFIX,))
            conn.execute(
                "INSERT INTO turn_events VALUES ('5', 2, 'content', 'local_notice', "
                "'responding', ?, '{\"tm_event\":\"synthetic\"}')",
                (SUFFIX,),
            )
    original = migration.backup_database

    def race(path):
        result = original(path)
        with closing(sqlite3.connect(path)) as conn, conn:
            if damage in {"body", "suffix"}:
                conn.execute("UPDATE messages SET content=content || 'edited' WHERE id=5")
            elif damage == "events":
                conn.execute("UPDATE turn_events SET metadata_json='bad' WHERE turn_id='5'")
            else:
                conn.execute("UPDATE messages SET role='user' WHERE id=5")
        return result

    monkeypatch.setattr(migration, "backup_database", race)
    assert migration.main(["--apply"]) == 0
    output = capsys.readouterr().out
    assert (
        "missing_or_ineligible: 1\n" if damage == "eligibility" else "hash_mismatches: 1\n"
    ) in output
    assert dump(store)["messages"][4][3] != NEW


def test_hash_recheck_runs_under_write_lock(store, monkeypatch, capsys):
    original = migration.replacement_content
    checked = []

    def check(conn, row, content):
        assert conn.in_transaction
        with closing(sqlite3.connect(store, timeout=0)) as competing:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                competing.execute("BEGIN IMMEDIATE")
        checked.append(row.id)
        return original(conn, row, content)

    monkeypatch.setattr(migration, "replacement_content", check)
    assert migration.main(["--apply"]) == 0
    assert checked == [5, 6, 9]
    capsys.readouterr()


def test_prefix_hash_checked_independently(store):
    counts = migration.Counts()
    plans, _ = migration.plan_migration([store], counts)
    row = plans[store][0]
    row.sha256 = "0" * 64
    with closing(sqlite3.connect(store)) as conn:
        assert migration.replacement_content(conn, row, OLD) is None


def test_failed_only_store_has_no_backup_or_writes(store, tmp_path, capsys):
    for message_id in (5, 6, 9):
        replace_answer(store, message_id, "### 合成\n习题 3.2")
    before = files_under(tmp_path)
    assert migration.main(["--apply"]) == 0
    assert "failed: 3\n" in capsys.readouterr().out
    assert files_under(tmp_path) == before


def test_multiple_databases_success_and_database_option_scope(store, tmp_path, capsys):
    other = tmp_path / "data" / "users" / "alice" / "user" / "chat_history.db"
    make_database(other).close()
    assert migration.main(["--database", str(store), "--apply"]) == 0
    assert dump(other)["messages"][4][3] == OLD
    assert migration.main(["--apply"]) == 0
    assert dump(other)["messages"][4][3] == NEW
    assert len(list((tmp_path / "data").rglob("*.presentation-history-*.bak"))) == 2
    capsys.readouterr()


def test_skipped_samples_limit(store, capsys):
    with closing(sqlite3.connect(store)) as conn, conn:
        for n in range(20, 45):
            conn.execute(
                "INSERT INTO messages VALUES (?, 'active', 'assistant', ?, "
                "'tm_mastery', '{}', '{}', NULL)",
                (n, OLD),
            )
            conn.execute("INSERT INTO turns VALUES (?, ?)", (str(n), n))
            conn.execute(
                "INSERT INTO turn_events VALUES (?, 1, 'content', 'tm_mastery', "
                "'responding', ?, 'invalid')",
                (str(n), OLD),
            )
    assert migration.main([]) == 0
    assert capsys.readouterr().out.count("skipped_id:") == 20


def test_wal_snapshot_dry_run_backup(store, tmp_path, monkeypatch, capsys):
    path = tmp_path / "wal" / "chat_history.db"
    with closing(make_database(path, wal=True)) as writer:
        before = files_under(path.parent)
        args = ["--database", str(path)]
        assert migration.main(args) == 0
        assert files_under(path.parent) == before
        assert migration.main([*args, "--apply"]) == 0
        (backup,) = path.parent.glob("*.bak")
        assert dump(backup)["messages"][4][3] == OLD
        assert writer.execute("SELECT content FROM messages WHERE id=5").fetchone() == (NEW,)
    capsys.readouterr()


@pytest.mark.parametrize("failure", ["backup", "write"])
def test_multi_store_failure_preserves_first_commit_and_rolls_back_second(
    store,
    tmp_path,
    monkeypatch,
    capsys,
    failure,
):
    other = tmp_path / "data" / "users" / "alice" / "user" / "chat_history.db"
    make_database(other).close()
    if failure == "write":
        with closing(sqlite3.connect(other)) as conn:
            conn.execute(
                "CREATE TRIGGER refuse_update BEFORE UPDATE ON messages WHEN OLD.id=6 "
                "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
            )
    else:
        original = migration.backup_database

        def fail_second(path):
            if path == other:
                raise OSError("synthetic private text")
            return original(path)

        monkeypatch.setattr(migration, "backup_database", fail_second)
    before = dump(other)
    assert migration.main(["--apply"]) == 1
    output, errors = capsys.readouterr()
    assert errors == "migration_errors: 1\n"
    assert "synthetic private text" not in output
    assert dump(store)["messages"][4][3] == NEW
    assert dump(other) == before


def test_samples_limited_for_every_status(store, monkeypatch, capsys):
    for status in ("converted", "unchanged", "failed"):
        with closing(sqlite3.connect(store)) as conn, conn:
            for n in range(20, 45):
                conn.execute(
                    "INSERT OR IGNORE INTO messages VALUES (?, 'active', 'assistant', ?, "
                    "'tm_mastery', '{}', '{}', NULL)",
                    (n, OLD),
                )
                conn.execute("INSERT OR IGNORE INTO turns VALUES (?, ?)", (str(n), n))
                conn.execute(
                    "INSERT INTO turn_events VALUES (?, 1, 'content', 'tm_mastery', "
                    "'responding', ?, '{}')",
                    (str(n), OLD),
                )
        monkeypatch.setattr(
            migration,
            "convert",
            lambda *args, s=status: (s, NEW if s == "converted" else None, "other"),
        )
        assert migration.main([]) == 0
        output = capsys.readouterr().out
        assert output.count(f"{status}_id:") == 20
        with closing(sqlite3.connect(store)) as conn, conn:
            conn.execute("DELETE FROM turn_events WHERE CAST(turn_id AS INTEGER)>=20")
            conn.execute("DELETE FROM turns WHERE assistant_message_id>=20")
            conn.execute("DELETE FROM messages WHERE id>=20")


def test_nonexistent_database_does_not_create(tmp_path, capsys):
    assert migration.main(["--database", str(tmp_path / "missing.db"), "--apply"]) == 1
    assert capsys.readouterr().err == "migration_errors: 1\n"
    assert not list(tmp_path.iterdir())


def test_review_formula_boundaries_and_fullwidth_parentheses():
    text = "$$\nx=1\\tag{2}\n$$\n由公式 (2) 和以上式子可知，代入 式（2）可得。"
    status, new, reason = migration.convert(text, "zh")
    assert (status, reason) == ("converted", "other")
    assert new == (
        '$$\nx=1\\tag{2}\n$$\n由公式 (2) 和以上式子可知，代入 :eqref[式（2）]{n="2"}可得。'
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "数组第一个元素写成 a[1]，区间为 [1, 2]，不是引用。",
            ("failed", None, "parse_error"),
        ),
        (
            "正文[9]。\n\n### 参考与引用\n[1] 合成文献。",
            ("failed", None, "parse_error"),
        ),
        (
            "正文 a[1] 与 [1]。\n\n### 参考与引用\n[1] 合成文献。",
            ("failed", None, "parse_error"),
        ),
    ],
)
def test_review_citations_require_matching_references(text, expected):
    assert migration.convert(text, "zh") == expected


def test_review_common_abbreviations_are_not_chemical_formulas():
    text = (
        "### 合成节\n线段 AB 与向量 CD 在 AI、API、PDF、DNA、LaTeX、"
        "CO、US、NaN、HeLa 与第 II 章中常见。"
    )
    status, new, reason = migration.convert(text, "zh")
    assert (status, reason) == ("converted", "other")
    assert new == (
        "# 合成节\n线段 AB 与向量 CD 在 AI、API、PDF、DNA、LaTeX、"
        "CO、US、NaN、HeLa 与第 II 章中常见。"
    )


def test_review_figure_keeps_blank_line_without_caption_or_note():
    text = "![图 1 合成图](/api/kb/a)\n\n这是图后的普通段落。"
    assert migration.convert(text, "zh") == (
        "converted",
        '::figure[合成图]{n="1" label="图 1" src="/api/kb/a"}\n\n这是图后的普通段落。',
        "other",
    )


def test_review_figure_and_table_leading_sentences_are_plain_text():
    text = "图 1 展示了样本空间的划分。\n\n表 2 总结了上述结果。"
    assert migration.convert(text, "zh") == ("unchanged", None, "other")


def test_review_citation_locators_and_chinese_comma():
    text = (
        "This is a fact[1, p. 23-25] and [1, pp. 23-25] and "
        "[1, 第 23-25 页] and [1，第 3 页] and [1, Figure 2] and "
        "[1, Fig. 2] and [1, Table 3] and [1, Chapter 4] and [1, 第 2 章]."
        "\n\n### References\n[1] Synthetic source."
    )
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert new is not None
    assert "fact[1, p. 23-25]" not in new
    for locator in (
        'loc="p. 23-25"',
        'loc="pp. 23-25"',
        'loc="p. 23-25"',
        'loc="p. 3"',
        'loc="Figure 2"',
        'loc="Fig. 2"',
        'loc="Table 3"',
        'loc="Chapter 4"',
        'loc="Chapter 2"',
    ):
        assert locator in new


def test_review_english_table_note_prefixes_are_metadata():
    text = (
        "Table 2 Synthetic table\n"
        "| a | b |\n"
        "|---|---|\n"
        "| 1 | 2 |\n"
        "Reprinted from: reference [1], Fig. 2, p. 4.\n\n"
        "### References\n[1] Synthetic source."
    )
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert new is not None
    assert 'source="1"' in new
    assert 'note="Reprinted from: reference [1], Fig. 2, p. 4."' in new
    assert ":cite" not in new.split("\n", 1)[0]


def test_review_auto_language_ignores_chinese_figure_caption():
    text = "See the sample space below.\n\n![图 1 样本空间](/api/kb/a)"
    assert migration.convert(text, "") == (
        "converted",
        'See the sample space below.\n\n::figure[样本空间]{n="1" label="Figure 1" src="/api/kb/a"}',
        "other",
    )


def test_review_inline_formula_tag_is_not_a_valid_eqref_target():
    text = "$x=1\\tag{2}$\n代入 式 (2)。"
    assert migration.convert(text, "zh") == ("failed", None, "parse_error")


def test_review_multicharacter_array_indices_with_references_are_ambiguous():
    text = "数组 arr[1] 与 _index[1]。\n\n### 参考与引用\n[1] 合成文献。"
    assert migration.convert(text, "zh") == (
        "failed",
        None,
        "parse_error",
    )


@pytest.mark.parametrize("word", ["fact", "Python", "arr", "x1", "_index"])
@pytest.mark.parametrize(
    "references", ["", "\n\n### References\n[1] Synthetic A.\n[2] Synthetic B."]
)
def test_round_two_ambiguous_brackets_fail_whole_message(word, references):
    text = f"This is {word}[1] and proved in [2].{references}"
    assert migration.convert(text, "en") == ("failed", None, "parse_error")
    assert migration.convert(f"This is {word}[1].{references}", "en") == (
        "failed",
        None,
        "parse_error",
    )


@pytest.mark.parametrize("citation", ["[1, p. 23-25]", "[1, 2]", "[1，第 3 页]"])
def test_round_two_attached_explicit_citations_convert(citation):
    text = f"fact{citation}.\n\n### References\n[1] Synthetic A.\n[2] Synthetic B."
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert "fact:cite[" in new
    assert citation not in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize("bracket", ["fact[1, somewhere]", "fact[1, p23]", "[1, unknown]"])
def test_round_two_unrecognized_citation_fails_atomically(bracket):
    text = f"See [1] and {bracket}.\n\n### References\n[1] Synthetic A."
    assert migration.convert(text, "en") == ("failed", None, "parse_error")


@pytest.mark.parametrize(
    "asset",
    [
        "![Figure 1 Synthetic figure](/api/kb/a)",
        "Table 1 Synthetic table\n| x | y |\n|---|---|\n| 1 | 2 |",
    ],
)
@pytest.mark.parametrize("gap", ["\n", "\n\n"])
@pytest.mark.parametrize(
    "paragraph",
    [
        "From the figure above, we can see that $P(A) = 0.5$.",
        "From the table above, $y = 2x$.",
        "Source code is shown in the next section.",
        "来源不明的数据会导致偏差。",
        "(From the figure above, $x = 1$.)",
        "Reprinted from synthetic material.",
        "Adapted from synthetic material.",
        "改写自合成材料。",
    ],
)
def test_round_two_unmarked_asset_paragraphs_remain_body(asset, gap, paragraph):
    status, new, reason = migration.convert(asset + gap + paragraph, "en")
    assert (status, reason) == ("converted", "other")
    assert new.endswith(gap + paragraph)
    assert 'note="' not in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize("gap", ["\n", "\n\n"])
@pytest.mark.parametrize("marker", ["来源：", "出处：", "Source:", "From:", "Adapted from:"])
@pytest.mark.parametrize(
    "asset",
    [
        "![Figure 1 Synthetic figure](/api/kb/a)",
        "Table 1 Synthetic table\n| x | y |\n|---|---|\n| 1 | 2 |",
    ],
)
def test_round_two_asset_notes_require_adjacent_explicit_marker(gap, marker, asset):
    text = asset + gap + marker + " Synthetic."
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    if gap == "\n":
        assert f'note="{marker} Synthetic."' in new
    else:
        assert 'note="' not in new
        assert new.endswith(gap + marker + " Synthetic.")


@pytest.mark.parametrize(
    "prefix",
    [
        "不等",
        "恒等",
        "表达",
        "关系",
        "解析",
        "多项",
        "递推",
        "展开",
        "公",
        "算",
        "等",
        "方程",
        "由",
        "代入",
    ],
)
def test_round_two_eqref_never_splits_chinese_words(prefix):
    text = f"$$\nx=1\\tag{{2}}\n$$\n{prefix}式 (2) 和 {prefix}式（2）。"
    assert migration.convert(text, "zh") == ("unchanged", None, "other")


@pytest.mark.parametrize("opening,closing", [("(", ")"), ("（", "）")])
def test_round_two_standalone_eqref(opening, closing):
    text = f"$$\nx=1\\tag{{2}}\n$$\n见 式{opening}2{closing}。"
    status, new, reason = migration.convert(text, "zh")
    assert (status, reason) == ("converted", "other")
    assert f':eqref[式{opening}2{closing}]{{n="2"}}' in new
    assert migration.convert(new, "zh") == ("unchanged", None, "other")


@pytest.mark.parametrize("formula", ["O2", "H2", "N2", "Cl2", "H2O", "CO2", "H2SO4", "NaCl"])
def test_round_two_definite_chemical_formulas_fail(formula):
    assert migration.convert("### Synthetic\n" + formula, "en") == (
        "failed",
        None,
        "unsupported_node",
    )


@pytest.mark.parametrize("word", ["PoC", "CoW", "PoS", "PoW", "HeLa", "NaN", "Co", "FeS"])
def test_round_two_uncertain_chemistry_remains_prose(word):
    assert migration.convert(word, "en") == ("unchanged", None, "other")


def test_review_figure_followed_by_numbered_prose():
    text = "![图 1 合成图](/api/kb/a)\n\n图 1 展示了样本空间的划分。"
    assert migration.convert(text, "zh") == (
        "converted",
        '::figure[合成图]{n="1" label="图 1" src="/api/kb/a"}\n\n图 1 展示了样本空间的划分。',
        "other",
    )


@pytest.mark.parametrize(
    ("text", "status", "reason", "fragments"),
    [
        (
            "### 节\n行内 $a[1] + b[2, 第 3 页]$ 与行间：\n$$\nx[1] = 0\n$$\n"
            "正文有引用[1]。\n\n### 参考与引用\n[1] 合成文献一.",
            "converted",
            "other",
            ("$a[1] + b[2, 第 3 页]$", "$$\nx[1] = 0\n$$", "正文有引用:cite[1]。"),
        ),
        (
            "### 节\n正文[1]。\n\n### 参考与引用\n[1] 合成作者. 合成书名.\n    第 2 版. 第 10 页.",
            "failed",
            "parse_error",
            (),
        ),
        (
            "### 节\n前句[1, 第 3 页]与中句[2]，再引[1, 第 3 页]以及[1, 2]。\n\n"
            "### 参考与引用\n[1] 合成一.\n[2] 合成二.",
            "converted",
            "other",
            (
                '前句:cite[1]{loc="第 3 页"}与中句:cite[2]，'
                '再引:cite[1]{loc="第 3 页"}以及:cite[1,2]。',
            ),
        ),
        (
            "![图 3 样本空间[示意]](/api/knowledge-bases/kb/visual-assets/id1)\n"
            "图 3　样本空间[示意]\n（资料来源：文献[1]，图 2-5，第 43 页）"
            "\n\n### 参考与引用\n[1] 合成来源。",
            "converted",
            "other",
            (
                r"::figure[样本空间\[示意\]]",
                'note="（资料来源：文献[1]，图 2-5，第 43 页）"',
            ),
        ),
        (
            "表 2　合成概率\n| 事件 | 概率 |\n|---|---|\n| $A$ | 0.5 |\n"
            "（资料来源：文献[1]，表 3-1，第 45 页）\n\n### 参考与引用\n[1] 合成来源。",
            "converted",
            "other",
            (
                ":::table[合成概率]",
                'note="（资料来源：文献[1]，表 3-1，第 45 页）"',
                "| $A$ | 0.5 |\n:::",
            ),
        ),
        (
            "$$\ny = x^2 \\tag{3}\n$$\n代码里：`式 (3)` 和\n```python\n"
            'print("式 (3) 与 上式 与 [1]")\n```\n正文代入 式 (3)。',
            "converted",
            "other",
            (
                "`式 (3)`",
                '```python\nprint("式 (3) 与 上式 与 [1]")\n```',
                '正文代入 :eqref[式 (3)]{n="3"}。',
            ),
        ),
        (
            "### 节\n线段 AB 与向量 CD 在 AI、API、PDF、DNA、LaTeX 与第 II 章中常见[1]。",
            "failed",
            "unsupported_node",
            (),
        ),
        (
            "This is a fact[1, p. 23-25] and [1, 第 23-25 页] and [1，第 3 页].",
            "failed",
            "unsupported_node",
            (),
        ),
        (
            "See the sample space below.\n\n![图 1 样本空间](/api/kb/a)\n\n"
            "### References\n[1] Author. Book.",
            "converted",
            "other",
            (
                'label="Figure 1"',
                '\n\n:::references[References]\n::ref[Author. Book.]{n="1"}',
            ),
        ),
    ],
)
def test_review_recorded_synthetic_samples(text, status, reason, fragments):
    actual, new, actual_reason = migration.convert(text, "")
    assert (actual, actual_reason) == (status, reason)
    if actual == "failed":
        assert new is None
    else:
        assert new is not None
        for fragment in fragments:
            assert fragment in new
        assert migration.convert(new, "") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    ("caption", "note", "language", "source"),
    [
        ("图 9　合成图注", "（出处：合成书[9]，第 9-12 页，第 9 章）", "zh", "9"),
        ("图 9　合成图注", "（来源：合成书[9, 第 9-12 页]）", "zh", "9"),
        ("Figure 9　Synthetic caption (Source [9, p. 9].)", "", "en", "9"),
        ("Figure 9　Synthetic caption (From [9, 第 9-12 页].)", "", "en", "9"),
    ],
)
def test_round_three_figure_caption_and_source(caption, note, language, source):
    alt = "图 9 合成图注" if language == "zh" else "Figure 9 Synthetic caption"
    text = f"![{alt}](/synthetic)\n\n{caption}"
    if note:
        text += "\n" + note
    text += "\n\n### References\n[9] Synthetic reference."
    status, new, reason = migration.convert(text, language)
    assert (status, reason) == ("converted", "other")
    assert f'source="{source}"' in new
    assert 'note="' in new
    assert new.count("Synthetic caption") == (0 if language == "zh" else 1)
    assert "\n图 9" not in new and "\nFigure 9" not in new
    assert migration.convert(new, language) == ("unchanged", None, "other")


@pytest.mark.parametrize("citation", [":cite[9]", ":cite[9,9]", ':cite[9]{loc="p. 9"}'])
def test_round_three_mixed_existing_and_legacy_directives(citation):
    text = f"Existing{citation}; legacy [9, p. 12].\n\n### References\n[9] Synthetic."
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert f"Existing{citation}" in new
    assert 'legacy :cite[9]{loc="p. 12"}' in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    "note",
    [
        "（出处：合成书[9]，第 9-12 页，第 9 章）",
        "（来源：合成书[9, 第 9-12 页]）",
    ],
)
def test_round_three_table_parenthesized_source(note):
    text = (
        "表 9　合成表题\n| a | b |\n|---|---|\n| 1 | 2 |\n"
        + note
        + "\n\n### 参考与引用\n[9] 合成来源。"
    )
    status, new, reason = migration.convert(text, "zh")
    assert (status, reason) == ("converted", "other")
    assert ':::table[合成表题]{n="9" label="表 9" source="9"' in new
    assert f'note="{note}"' in new
    assert migration.convert(new, "zh") == ("unchanged", None, "other")


@pytest.mark.parametrize("marker", ["Source", "From"])
def test_round_three_table_inline_source(marker):
    text = (
        f"Table 9 Synthetic table ({marker} [9, 第 9-12 页].)\n"
        "| a |\n|---|\n| 1 |\n\n### References\n[9] Synthetic."
    )
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert ':::table[Synthetic table]{n="9" label="Table 9" source="9"' in new
    assert f'note="({marker} [9, 第 9-12 页].)"' in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    ("note", "references", "reason"),
    [
        ("（出处：合成书[9]）", "", "unsupported_node"),
        ("（来源：合成书[9, 第 9-12 页]）", "[1] 合成来源。", "parse_error"),
        ("（出处：合成书[9, somewhere]）", "[9] 合成来源。", "parse_error"),
        ("（来源：[9] 和 [1]）", "[1] 合成一。\n[9] 合成九。", "unsupported_node"),
    ],
)
def test_round_three_source_failures_are_atomic(note, references, reason):
    text = "### 合成节\n![图 9 合成图注](/synthetic)\n\n图 9　合成图注\n" + note
    if references:
        text += "\n\n### 参考与引用\n" + references
    assert migration.convert(text, "zh") == ("failed", None, reason)


@pytest.mark.parametrize(
    "paragraph",
    ["(a a [9, 第 9-12 页].)", "(Source code is useful.)", "（合成书[9]）"],
)
def test_round_three_unmarked_parentheses_remain_body(paragraph):
    text = (
        "![Figure 9 Synthetic caption](/synthetic)\n\nFigure 9　Synthetic caption\n"
        + paragraph
        + "\n\n### References\n[9] Synthetic."
    )
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert 'note="' not in new
    assert "\n(" in new or "\n（" in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


def test_round_three_mixed_directive_failure_is_atomic():
    text = "Existing:cite[9,9]{bogus=1}; legacy [9].\n\n### References\n[9] Synthetic."
    assert migration.convert(text, "en") == ("failed", None, "parse_error")


def test_round_three_mixed_directives_keep_exact_serialization():
    existing = (
        '$$\nx=1\\tag{9}\n$$\nExisting:cite[9,9]{loc="p. 9"}; '
        ':eqref[Eq. (9)]{n=9}; :exercise[Synthetic exercise]{id="q-9"}.\n'
        '::figure[Synthetic]{n=9 label="Figure 9" src="/synthetic" note="Keep [9]"}\n'
        '::viz[Synthetic]{handle="synthetic" status=ready}\n'
        ':::code[Synthetic]{n=9 label="Code 9"}\n```python\nx = "[9]"\n```\n:::'
    )
    references = "\n\n:::references[References]\n::ref[Synthetic.]{n=9}\n:::"
    text = existing + "\nLegacy [9, p. 12]." + references
    assert migration.convert(text, "en") == (
        "converted",
        existing + '\nLegacy :cite[9]{loc="p. 12"}.' + references,
        "other",
    )


def test_round_three_conflicting_caption_sources_fail_atomically():
    text = (
        "![Figure 9 Synthetic (Source [9].)](/synthetic)\n\n"
        "Figure 9 Synthetic (From [1].)\n\n### References\n[1] Synthetic.\n[9] Synthetic."
    )
    assert migration.convert(text, "en") == ("failed", None, "unsupported_node")


@pytest.mark.parametrize("gap", [" ", "　", " 　 "])
def test_round_four_caption_whitespace(gap):
    text = (
        f"![图 9 a 合成图](/synthetic)\n\n图 9　 a{gap}合成图  \n"
        "（资料来源：合成书[9]，第 9-12 页，第 9 章）"
        "\n\n### 参考与引用\n[9] 合成来源。"
    )
    status, new, reason = migration.convert(text, "zh")
    assert (status, reason) == ("converted", "other")
    assert new.startswith('::figure[a 合成图]{n="9" label="图 9"')
    assert 'source="9"' in new
    assert "（资料来源：合成书[9]，第 9-12 页，第 9 章）" in new
    assert "\n图 9" not in new
    assert migration.convert(new, "zh") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    "marker", ["Source", "From", "Adapted from", "Reprinted from", "Reproduced from", "a a"]
)
@pytest.mark.parametrize("locator", ["p. 9", "pp. 9-12", "第 9-12 页"])
def test_round_four_inline_caption_sources(marker, locator):
    note = f"({marker} [9, {locator}].)"
    text = (
        "![Figure 9 Synthetic caption](/synthetic)\n\n"
        f"Figure 9　Synthetic caption {note}\n\n### References\n[9] Synthetic."
    )
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert f'source="9" note="{note}"' in new
    assert new.count("Synthetic caption") == 1
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    ("caption", "references", "reason"),
    [
        ("Synthetic (Adapted from [9].)", "", "unsupported_node"),
        ("Synthetic (Reprinted from [1].)", "[9] Synthetic.", "parse_error"),
        ("Synthetic (Reproduced from [9, somewhere].)", "[9] Synthetic.", "parse_error"),
        (
            "Synthetic (Adapted from [1] and [9].)",
            "[1] Synthetic.\n[9] Synthetic.",
            "unsupported_node",
        ),
        ("Different (Adapted from [9].)", "[9] Synthetic.", "unsupported_node"),
    ],
)
def test_round_four_ambiguous_sources_fail_whole_message(caption, references, reason):
    text = "### Synthetic\n![Figure 9 Synthetic](/synthetic)\n\nFigure 9　" + caption
    if references:
        text += "\n\n### References\n" + references
    assert migration.convert(text, "en") == ("failed", None, reason)


@pytest.mark.parametrize("formula", [r"$x_{[9]}$", r"\(x_{[9]}\)", r"\[x_{[9]}\]"])
def test_round_four_caption_math_masks_match(formula):
    text = (
        f"![Figure 9 Synthetic {formula}](/synthetic)\n\n"
        f"Figure 9　Synthetic {formula} (Adapted from [9, p. 9].)"
        "\n\n### References\n[9] Synthetic."
    )
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert new.count(formula) == 1
    assert 'source="9"' in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize(
    "formula",
    [r"\(x=[9]\)", "\\(x=[9]\n+y\\)", r"\[x=[9]\]", "\\[\nx=[9]\n\\]"],
)
def test_round_four_backslash_math_is_verbatim(formula):
    text = f"### Synthetic\n{formula}\nOutside [9].\n\n### References\n[9] Synthetic."
    status, new, reason = migration.convert(text, "en")
    assert (status, reason) == ("converted", "other")
    assert formula in new
    assert "Outside :cite[9]." in new
    assert migration.convert(new, "en") == ("unchanged", None, "other")


@pytest.mark.parametrize("formula", [r"\(x", r"\[x", r"x\)", r"x\]", r"\(x\]"])
def test_round_four_unpaired_math_fails_atomically(formula):
    assert migration.convert("### Synthetic\n" + formula, "en") == ("failed", None, "parse_error")


@pytest.mark.parametrize("tail", ["![unrecognized](/synthetic)", "[link](/synthetic)"])
def test_round_four_residual_structures_fail_atomically(tail):
    text = "### Synthetic\n![Figure 9 Synthetic](/synthetic)\n\n" + tail
    assert migration.convert(text, "en") == ("failed", None, "unsupported_node")


@pytest.mark.parametrize("debug", [False, True])
def test_round_four_debug_sites_are_body_free(store, monkeypatch, capsys, debug):
    if debug:
        monkeypatch.setenv("PRESENTATION_HISTORY_DEBUG", "1")
    else:
        monkeypatch.delenv("PRESENTATION_HISTORY_DEBUG", raising=False)
    replace_answer(store, 5, "### PRIVATE_SYNTHETIC\n\\(unclosed")
    replace_answer(store, 6, "### PRIVATE_SYNTHETIC\n| unsupported |")
    assert migration.main(["--database", str(store)]) == 0
    output = capsys.readouterr().out
    assert "PRIVATE_SYNTHETIC" not in output
    if debug:
        import re

        sites = re.findall(r"failed_id: (?:5|6) reason_code: \w+ debug_site: (\w+:\d+)", output)
        assert len(sites) == 2
        assert any(site.startswith("_protected:") for site in sites)
        assert any(site.startswith("_blocks:") for site in sites)
    else:
        assert "debug_site:" not in output
