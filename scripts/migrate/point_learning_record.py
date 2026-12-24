"""Migrate verifiable legacy point facts for --user-id USER or --all-users.

--all-users processes owners of paths sequentially and stops at the first failure;
the report lists completed users. Both selectors support --dry-run and --apply.
For --all-users, --backup names one database backup made before the batch.
Single-user backups include the user id. Existing backups are retained on retry.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from deeptutor.access.account import Unauthenticated
from deeptutor.access.account import resolve_user as user_by_id
from deeptutor.learning.application import LearningApplication
from deeptutor.learning.db import LearningDatabase
from deeptutor.multi_user.models import LOCAL_ADMIN_ID, CurrentUser
from deeptutor.multi_user.paths import user_context
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.ports import (
    SessionReadPort,
    session_reader_factory,
    shared_admin_migration_readers,
)
from deeptutor.services.workspace import get_content_workspace_service
from deeptutor.services.workspace.context import workspace_context


class InactiveMigrationUser(ValueError):
    """The path owner has a disabled or deleted account."""


async def migration_readers() -> dict[str, SessionReadPort]:
    factory = session_reader_factory()
    # Built-in "general" and "system" rows follow the account root, which the default
    # workspace "" already reads; the system workspace has no session reader by design.
    workspaces = ["", *(row["workspace_id"] for row in
                       get_content_workspace_service().registered_workspace_rows()
                       if row.get("kind") == "workspace")]
    readers = {}
    for workspace in dict.fromkeys(workspaces):
        try:
            reader = factory.reader(workspace)
            if reader is None:
                raise ValueError("No session reader")
            await reader.list_sessions(limit=1, include_deleted=True, include_imported=True)
        except Exception as exc:
            raise ValueError(f"Workspace {workspace!r} cannot produce a usable reader: {exc}") from exc
        readers[workspace] = reader
    return readers


def migration_user(user_id: str) -> CurrentUser | None:
    if user_id == LOCAL_ADMIN_ID:
        return None
    try:
        return user_by_id(user_id)
    except Unauthenticated as exc:
        raise InactiveMigrationUser(f"User {user_id!r} must identify an active account") from exc


async def migrate_user(database: LearningDatabase, user_id: str, *, apply: bool,
                       backup: Path | None) -> dict[str, Any]:
    user = migration_user(user_id)
    if user is None:
        readers = await shared_admin_migration_readers()
    else:
        with user_context(user):
            try:
                with workspace_context(""):
                    readers = await migration_readers()
            except Exception as exc:
                raise ValueError(f"Workspace enumeration for user {user_id!r} failed "
                                 f"(including default workspace ''): {exc}") from exc
    app = LearningApplication(database, scope=SessionScope(user_id, ""))
    report = await app.migrate_point_learning_records(
        readers, user_id=user_id, apply=apply, backup_path=backup
    )
    if user_id == LOCAL_ADMIN_ID:
        report["owner_kind"] = "shared_admin_workspace"
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    users = parser.add_mutually_exclusive_group(required=True)
    users.add_argument("--user-id", help="Migrate one active user or local-admin shared workspace")
    users.add_argument("--all-users", action="store_true",
                       help="Migrate every owner of paths sequentially; stop on first failure")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Use a new report destination to preserve earlier reports")
    if args.apply and args.backup is None:
        parser.error("--apply requires --backup")
    database = LearningDatabase.for_path(args.database)
    app = LearningApplication(database, scope=SessionScope(args.user_id or "", ""))
    user_ids = app.point_migration_users() if args.all_users else [args.user_id]
    batch = {"completed_users": [], "users": {}, "skipped_inactive": []}
    if args.all_users:
        active_users = []
        for user_id in user_ids:
            try:
                migration_user(user_id)
            except InactiveMigrationUser:
                batch["skipped_inactive"].append(user_id)
            else:
                active_users.append(user_id)
        user_ids = active_users
        if args.apply and any(not app.point_migration_applied(user) for user in user_ids):
            try:
                database.backup_once(args.backup)
            except Exception as exc:
                batch.update(failed_backup=str(args.backup), error=str(exc))
                args.report.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + "\n")
                parser.exit(1, f"Migration backup failed: {exc}\n")
    for user_id in user_ids:
        backup = args.backup
        if backup is not None and not args.all_users:
            backup = backup.with_name(f"{backup.stem}.{user_id}{backup.suffix}")
        try:
            report = asyncio.run(migrate_user(
                database, user_id, apply=args.apply, backup=backup
            ))
        except Exception as exc:
            batch.update(failed_user=user_id, error=str(exc))
            args.report.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + "\n")
            parser.exit(1, f"Migration failed for user {user_id!r}: {exc}; "
                        f"completed users: {batch['completed_users']}\n")
        batch["users"][user_id] = report
        batch["completed_users"].append(user_id)
    report = batch if args.all_users else batch["users"][args.user_id]
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    counts = {user: {key: len(result[key])
                    for key in ("accepted", "preserved", "conflicts", "unowned")}
              for user, result in batch["users"].items()}
    print(json.dumps({"completed_users": batch["completed_users"], "users": counts,
                      "skipped_inactive": batch["skipped_inactive"]}
                     if args.all_users else counts[args.user_id], sort_keys=True))


if __name__ == "__main__":
    main()
