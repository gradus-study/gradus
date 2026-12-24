"""One-off move of academic data out of the session database.

Per user data directory (the account root and every registered content workspace) the
session database ``chat_history.db`` and the academic database ``mastery.sqlite3`` form
one pair. For each pair the migration:

* drops the drained coordination tables ``turn_change_intents`` (session, only when no
  unfinished row is left for the startup conversion) and ``turn_admissions`` (academic);
* turns each owned course's stored ``current_module_id`` / ``current_kp_index`` into one
  ``jump`` navigation fact on a reserved migration turn and strips the keys, so
  the course keeps its position. If the code that records cursor facts already ran on the database, the fact is
  ordered before the first navigation fact or complete main-explanation turn so it never
  overrides them; otherwise it goes at migration time. Legacy plan paths keep their keys;
* runs the one-time book-reference pin (``tm_course_bookref_pin_v1_pass``) that opening
  the academic store used to run against the session database.

Only the ``deeptutor`` session and academic owners touch their own databases; this script
orchestrates them. Accounts are the admin data root plus ``data/users/*``; content
workspaces come from each account's ``user/.runtime/workspaces.sqlite3``. Missing
databases are skipped. A path that exists but is a symlink, sits below a symlinked directory or
escapes its data root is never treated as missing: its whole account is refused with no
writes, and the run exits 3 after printing counts. Dry-run (the default) plans from private copies and prints counts only.
``--apply`` creates a verified, timestamped backup of every database it will change in an
account before writing any of them, applies each database in one transaction, and on any
failure restores every database of that account and stops. A journal
``academic-tables-<stamp>.journal.json`` in the data root lists the
databases, their backups and post-apply checksums. A second apply changes nothing.
Output never contains student text, answer keys or exception details.

Rollback, with the backend still stopped:

* ``--rollback JOURNAL`` restores every database of that run that has backups, whatever
  state the journal recorded (an interrupted or failed apply included). For a completed account it refuses when any
  database changed after the apply (the backend ran): restoring would lose new answers.

Production (from ``deploy/prod`` on the host, ``$DC`` = the usual compose command). The
release image must be built or pulled first, but the new code must not serve before the
apply: it reads the cursor from facts. The
running (old) image does not contain this script, so every step uses a one-off container::

    $DC stop app
    $DC run --rm --no-deps -T --entrypoint python app \
        -m scripts.migrate.academic_tables                             # dry-run
    $DC run --rm --no-deps -T --entrypoint python app \
        -m scripts.migrate.academic_tables --apply
    $DC run --rm --no-deps -T --entrypoint python app \
        -m scripts.migrate.academic_tables                             # expect 0 changes
    $DC up -d --no-build --no-deps app

If ``turn_change_intents_unfinished`` was not 0, the started app converts those rows; a
later dry-run (``$DC exec -T app python -m scripts.migrate.academic_tables``) shows
the table as droppable and the next maintenance window's apply drops it.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import Any, Iterator

from deeptutor.learning.application import LearningApplication
from deeptutor.learning.course_upgrade import bookref_pin_path
from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.migration import mastery_v2_root
from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.session import legacy_academic_tables as session_tables
from deeptutor.services.session.events import SessionScope

TAG = "academic-tables"
_SIDECARS = ("", "-wal", "-shm")


@dataclass
class Counts:
    accounts_scanned: int = 0
    session_databases: int = 0
    academic_databases: int = 0
    turn_admissions_to_drop: int = 0
    turn_change_intents_to_drop: int = 0
    turn_change_intents_unfinished: int = 0
    cursor_facts_to_add: int = 0
    cursor_facts_before_newer_facts: int = 0
    cursors_to_strip: int = 0
    cursors_unowned_kept: int = 0
    bookref_passes_to_record: int = 0
    bookref_pins_to_apply: int = 0
    databases_to_change: int = 0
    accounts_refused: int = 0
    accounts_applied: int = 0


@dataclass
class Pair:
    workspace_id: str
    session_db: Path | None
    academic_db: Path
    boundary: Path
    #: A path exists but cannot be used safely; the account is refused.
    rejected: bool = False


@dataclass
class PairPlan:
    pair: Pair
    academic_exists: bool
    academic: Any = field(default=None, repr=False)
    intents_droppable: bool = False
    intents_unfinished: int = 0
    pins: list[tuple[str, str]] = field(default_factory=list, repr=False)
    @property
    def academic_changes(self) -> bool:
        if self.academic is None:
            return False
        return self.academic.changes(bookref_pinned=self.academic.bookref_pin_due)

    @property
    def session_changes(self) -> bool:
        return bool(self.pins or self.intents_droppable)


# ---- discovery ---------------------------------------------------------------------------


def confined_file(path: Path, root: Path) -> Path | None:
    """The resolved file when neither it nor a parent below ``root`` is a symlink."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return None
    current = root
    if current.is_symlink():
        return None
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            return None
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
        return None
    return resolved


def classify(path: Path, root: Path) -> tuple[Path | None, bool]:
    """``(resolved, rejected)``: a usable file, a missing one ``(None, False)``, or rejected.

    Rejected means the path cannot be used safely and must never be treated as missing:
    it escapes ``root``, a component below ``root`` is a symlink, or it exists but is not a
    regular file.
    """
    resolved = confined_file(path, root)
    if resolved is not None:
        return resolved, False
    try:
        relative = path.relative_to(root)
    except ValueError:
        return None, True
    current = root
    if current.is_symlink():
        return None, True
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            return None, True
    return None, os.path.lexists(path)


def academic_path(user_dir: Path) -> Path:
    root = mastery_v2_root(user_dir / "workspace" / "learning")
    return LearningDatabase(root, initialize=False).db_path


def discover(data_root: Path) -> list[list[Pair]]:
    """One list of pairs per account: the account root first, then its content workspaces."""
    data_root = data_root.absolute()
    if data_root.is_symlink():
        return []
    roots = [data_root]
    users = data_root / "users"
    if users.is_dir() and not users.is_symlink():
        roots.extend(path for path in sorted(users.iterdir()) if path.is_dir())
    accounts = []
    for account in roots:
        user_dir = account / "user"
        pairs = [Pair("", user_dir / "chat_history.db", academic_path(user_dir), data_root)]
        catalog = confined_file(user_dir / ".runtime" / "workspaces.sqlite3", data_root)
        if catalog is not None:
            with private_copy(catalog) as copy, closing(_read_only(copy)) as conn:
                rows = [
                    json.loads(row[0]) for row in conn.execute("SELECT payload FROM workspaces")
                ]
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("Invalid workspace record")
                if row.get("kind") != "workspace":
                    continue
                root = Path(row["path"]).expanduser()
                if not root.is_absolute() or not root.is_dir():
                    raise ValueError("Registered workspace is unavailable")
                boundary = data_root if root.is_relative_to(data_root) else root
                ws_user = root / ".deeptutor" / "data" / "user"
                pairs.append(
                    Pair(
                        str(row["workspace_id"]),
                        ws_user / "chat_history.db",
                        academic_path(ws_user),
                        boundary,
                    )
                )
        for pair in pairs:
            pair.session_db, session_rejected = classify(pair.session_db, pair.boundary)
            academic, academic_rejected = classify(pair.academic_db, pair.boundary)
            pair.rejected = session_rejected or academic_rejected
            if academic is not None:
                pair.academic_db = academic
        if any(
            pair.rejected or pair.session_db is not None or pair.academic_db.is_file()
            for pair in pairs
        ):
            accounts.append(pairs)
    return accounts


# ---- snapshots, backups, checksums --------------------------------------------------------


@contextmanager
def private_copy(path: Path) -> Iterator[Path]:
    """A private copy with WAL sidecars, so reading never writes into the data tree."""
    with TemporaryDirectory(prefix=f"{TAG}-") as directory:
        copy = Path(directory) / path.name
        for suffix in _SIDECARS:
            source = path.with_name(path.name + suffix)
            if source.exists():
                shutil.copyfile(source, copy.with_name(copy.name + suffix))
        yield copy


def _read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


def backup_session(path: Path, stamp: str) -> Path:
    backup = path.with_name(f"{path.name}.{TAG}-{stamp}.bak")
    descriptor = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with private_copy(path) as copy, closing(_read_only(copy)) as source:
            with closing(sqlite3.connect(backup)) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Backup verification failed")
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    return backup


def backup_academic(path: Path, stamp: str) -> Path:
    backup = path.with_name(f"{path.name}.{TAG}-{stamp}.bak")
    if backup.exists():
        raise FileExistsError("Backup destination exists")
    LearningDatabase.for_path(path).backup_to(backup)
    os.chmod(backup, 0o600)
    return backup


def restore_session(path: Path, backup: Path) -> None:
    with (
        closing(_read_only(backup)) as source,
        closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as target,
    ):
        source.backup(target)
        if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Restore verification failed")


def restore_academic(path: Path, backup: Path) -> None:
    LearningDatabase.for_path(path).restore_from(backup)


def remove_created(path: Path) -> None:
    for suffix in _SIDECARS:
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def checksum(path: Path, kind: str) -> str:
    """SHA-256 of the main file after folding the WAL into it."""
    if kind == "academic":
        LearningDatabase.for_path(path).checkpoint()
    else:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---- planning ----------------------------------------------------------------------------


def _application(path: Path, workspace_id: str) -> LearningApplication:
    return LearningApplication(
        LearningDatabase.for_path(path), scope=SessionScope("", workspace_id)
    )


def plan_pair(pair: Pair) -> PairPlan:
    if pair.rejected:
        return PairPlan(pair, academic_exists=False)
    academic_live, rejected = classify(pair.academic_db, pair.boundary)
    if rejected:
        pair.rejected = True
        return PairPlan(pair, academic_exists=False)
    plan = PairPlan(pair, academic_exists=academic_live is not None)
    session_conn = None
    with TemporaryDirectory(prefix=f"{TAG}-") as directory:
        if pair.session_db is not None:
            session_copy = Path(directory) / "session" / pair.session_db.name
            session_copy.parent.mkdir()
            for suffix in _SIDECARS:
                source = pair.session_db.with_name(pair.session_db.name + suffix)
                if source.exists():
                    shutil.copyfile(source, session_copy.with_name(session_copy.name + suffix))
            session_conn = _read_only(session_copy)
        try:
            if session_conn is not None:
                exists, unfinished = session_tables.turn_intent_status(session_conn)
                plan.intents_droppable = exists and not unfinished
                plan.intents_unfinished = unfinished
            if academic_live is not None:
                academic_copy = Path(directory) / "academic" / academic_live.name
                academic_copy.parent.mkdir()
                for suffix in _SIDECARS:
                    source = academic_live.with_name(academic_live.name + suffix)
                    if source.exists():
                        shutil.copyfile(
                            source, academic_copy.with_name(academic_copy.name + suffix)
                        )
                application = _application(academic_copy, pair.workspace_id)
                plan.academic = application.plan_legacy_session_tables(
                    workspace_id=pair.workspace_id
                )
                if session_conn is not None:
                    if plan.academic.bookref_pin_due:
                        paths = plan.academic.path_ids
                        for candidate in session_tables.bookref_candidates(session_conn):
                            path_id = bookref_pin_path(
                                candidate.preferences,
                                candidate.snapshot_references,
                                paths.__contains__,
                            )
                            if path_id:
                                plan.pins.append((candidate.session_id, path_id))
        finally:
            if session_conn is not None:
                session_conn.close()
    return plan


def tally(plan: PairPlan, counts: Counts) -> None:
    if plan.pair.session_db is not None:
        counts.session_databases += 1
    if plan.academic_exists:
        counts.academic_databases += 1
    counts.turn_change_intents_unfinished += plan.intents_unfinished
    counts.turn_change_intents_to_drop += int(plan.intents_droppable)
    counts.bookref_pins_to_apply += len(plan.pins)
    academic = plan.academic
    if academic is not None:
        counts.turn_admissions_to_drop += len(academic.retired_tables)
        counts.cursor_facts_to_add += academic.cursor_facts
        counts.cursor_facts_before_newer_facts += sum(
            1
            for cursor in academic.cursors
            if cursor.kp_id
            for first in cursor.first_cursor_fact
            if first is not None
        )
        counts.cursors_to_strip += academic.cursors_stripped
        counts.cursors_unowned_kept += academic.cursors_unowned
        counts.bookref_passes_to_record += int(academic.bookref_pin_due)
    counts.databases_to_change += int(plan.academic_changes) + int(plan.session_changes)


# ---- apply -------------------------------------------------------------------------------


def apply_pair(plan: PairPlan) -> None:
    """Apply one pair: the session transaction brackets the academic one."""
    pair = plan.pair
    session_conn = (
        sqlite3.connect(f"{pair.session_db.as_uri()}?mode=rw", uri=True, isolation_level=None)
        if pair.session_db is not None
        else None
    )
    try:
        if session_conn is not None:
            session_conn.execute("BEGIN IMMEDIATE")
        academic_db = pair.academic_db
        if plan.academic_changes:
            _application(academic_db, pair.workspace_id).apply_legacy_session_tables(
                plan.academic,
                workspace_id=pair.workspace_id,
                bookref_pinned=plan.academic.bookref_pin_due,
            )
        if session_conn is not None:
            for session_id, path_id in plan.pins:
                session_tables.pin_session_path(session_conn, session_id, path_id)
            if plan.intents_droppable:
                session_tables.drop_turn_change_intents(session_conn)
            session_conn.execute("COMMIT")
    except BaseException:
        if session_conn is not None and session_conn.in_transaction:
            session_conn.execute("ROLLBACK")
        raise
    finally:
        if session_conn is not None:
            session_conn.close()


def apply_account(plans: list[PairPlan], stamp: str, journal: dict[str, Any]) -> None:
    entries: list[dict[str, Any]] = []
    for plan in plans:
        if plan.session_changes:
            entries.append({"kind": "session", "path": plan.pair.session_db, "plan": plan})
        if plan.academic_changes:
            entries.append({"kind": "academic", "path": plan.pair.academic_db, "plan": plan})
    if not entries:
        return
    try:
        for entry in entries:
            if entry.get("created"):
                continue
            backup = (backup_session if entry["kind"] == "session" else backup_academic)(
                entry["path"], stamp
            )
            entry["backup"] = backup
    except BaseException:
        for entry in entries:
            if "backup" in entry:
                entry["backup"].unlink(missing_ok=True)
        raise
    record = {
        "status": "applying",
        "databases": [
            {
                "kind": e["kind"],
                "path": str(e["path"]),
                "backup": str(e["backup"]) if "backup" in e else None,
                "created": bool(e.get("created")),
            }
            for e in entries
        ],
    }
    journal["accounts"].append(record)
    write_journal(journal)
    try:
        for plan in plans:
            if plan.session_changes or plan.academic_changes:
                apply_pair(plan)
        for database in record["databases"]:
            database["post_sha256"] = checksum(Path(database["path"]), database["kind"])
    except BaseException:
        fail_and_restore(record, journal)
        raise
    record["status"] = "applied"
    write_journal(journal)


def fail_and_restore(record: dict[str, Any], journal: dict[str, Any]) -> None:
    """Restore an account after any failure; the journal shows if the restore itself failed."""
    record["status"] = "restoring"
    write_journal(journal)
    try:
        restore_entries(record["databases"])
    except BaseException:
        record["status"] = "restore_failed"
        write_journal(journal)
        raise
    record["status"] = "restored"
    write_journal(journal)


def restore_entries(databases: list[dict[str, Any]]) -> None:
    failed = False
    for database in reversed(databases):
        path = Path(database["path"])
        try:
            if database["created"]:
                remove_created(path)
            elif database["kind"] == "session":
                restore_session(path, Path(database["backup"]))
            else:
                restore_academic(path, Path(database["backup"]))
        except BaseException:
            # Keep restoring the remaining databases even if one restore fails.
            failed = True
    if failed:
        raise RuntimeError("Restore failed")


def write_journal(journal: dict[str, Any]) -> None:
    path = Path(journal["path"])
    partial = path.with_name(path.name + ".partial")
    descriptor = os.open(partial, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({k: v for k, v in journal.items() if k != "path"}, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


# ---- entry points ------------------------------------------------------------------------


def migrate(data_root: Path | None = None, *, apply: bool = False) -> Counts:
    root = (data_root or get_runtime_data_root()).absolute()
    counts = Counts()
    accounts = discover(root)
    stamp = _stamp()
    journal: dict[str, Any] = {
        "path": str(root / f"{TAG}-{stamp}.journal.json"),
        "stamp": stamp,
        "accounts": [],
    }
    planned = []
    for pairs in accounts:
        counts.accounts_scanned += 1
        plans = [plan_pair(pair) for pair in pairs]
        if any(plan.pair.rejected for plan in plans):
            # Never treat an unsafe path as missing: the whole account is left alone.
            counts.accounts_refused += 1
            continue
        for plan in plans:
            tally(plan, counts)
        planned.append(plans)
    if apply:
        for plans in planned:
            before = len(journal["accounts"])
            apply_account(plans, stamp, journal)
            counts.accounts_applied += len(journal["accounts"]) - before
    return counts


#: Journal states whose databases may differ from their backups.
_RESTORABLE = ("applying", "applied", "restoring", "restore_failed")


def rollback(journal_path: Path) -> int:
    """Restore every account of a run that has backups, whatever its journal state.

    A completed account (``applied``) is refused when a database changed after its
    checksum was taken. An interrupted or failed account has no reliable checksum and is
    restored from its backups as is.
    """
    data = json.loads(journal_path.read_text(encoding="utf-8"))
    accounts = [a for a in data.get("accounts", []) if a.get("status") in _RESTORABLE]
    for account in accounts:
        if account["status"] != "applied":
            continue
        for database in account["databases"]:
            path = Path(database["path"])
            expected = database.get("post_sha256")
            if expected and path.exists() and checksum(path, database["kind"]) != expected:
                raise PermissionError("Database changed after apply")
    journal = {**data, "path": str(journal_path)}
    for account in accounts:
        # Persisted before any database is touched, so a killed rollback resumes as a
        # restore instead of mistaking a half-restored account for a post-apply change.
        account["status"] = "restoring"
        write_journal(journal)
        try:
            restore_entries(account["databases"])
        except BaseException:
            account["status"] = "restore_failed"
            write_journal(journal)
            raise
        account["status"] = "rolled_back"
        write_journal(journal)
    return len(accounts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="count changes only (default)")
    mode.add_argument("--apply", action="store_true", help="back up and apply")
    mode.add_argument("--rollback", type=Path, metavar="JOURNAL", help="restore a run's backups")
    args = parser.parse_args(argv)
    phase = "plan"
    try:
        if args.rollback is not None:
            phase = "rollback"
            print(f"accounts_rolled_back: {rollback(args.rollback)}")
            return 0
        phase = "apply" if args.apply else "plan"
        counts = migrate(apply=args.apply)
    except PermissionError:
        print("migration_errors: 1", file=sys.stderr)
        print(f"failed_phase: {phase}", file=sys.stderr)
        print("reason: changed_after_apply", file=sys.stderr)
        return 2
    except (Exception, KeyboardInterrupt):
        print("migration_errors: 1", file=sys.stderr)
        print(f"failed_phase: {phase}", file=sys.stderr)
        return 1
    for name, value in vars(counts).items():
        print(f"{name}: {value}")
    # Refused accounts were left untouched; a non-zero exit keeps them from going unnoticed.
    return 3 if counts.accounts_refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
