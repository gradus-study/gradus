"""Delete when: production migration is complete and the rollback period has ended.

Stop the backend and all services before preview or apply. No network calls are made.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any
from urllib.parse import quote

from deeptutor.multi_user.models import LOCAL_ADMIN_ID
from deeptutor.services.path_service import PathService
from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount
from deeptutor.services.rag.source_pages import source_digest


class MigrationError(ValueError):
    """The selected stores cannot all be migrated without guessing."""


def encoded(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def candidate(kb: str, identity: str = "", *, old: bool = False) -> str:
    material = f"{kb}\0{identity}" if old or not identity else f"document\0{identity}"
    return "cand_" + hashlib.sha256(material.encode()).hexdigest()[:16]


@dataclass
class Library:
    directory: Path
    owner: str
    aliases: set[str]
    paths: dict[str, set[str]]
    ids: set[str]


@dataclass
class Change:
    path: Path
    before: bytes
    after: bytes
    destination: Path


class Migration:
    """Audit all selected stores before backing up or publishing any of them."""

    def __init__(self, data_root: Path, accounts: list[str], admin_accounts: list[str]) -> None:
        self.root = data_root.resolve(strict=True)
        self.accounts = set(accounts) | set(admin_accounts)
        self.admins = set(admin_accounts) | {LOCAL_ADMIN_ID}
        self.libraries: list[Library] = []
        self.changes: list[Change] = []
        self.stats: list[dict[str, Any]] = []
        self.errors: Counter[tuple[str, str]] = Counter()
        self.store = ""
        self.owner = ""
        for account in self.accounts:
            if not account or Path(account).name != account or account in {".", ".."}:
                raise MigrationError("Invalid account scope.")

    def checked(self, path: Path) -> Path:
        if not path.resolve().is_relative_to(self.root):
            raise MigrationError("A selected store leaves the data root.")
        for part in (path, *path.parents):
            if part == self.root.parent:
                break
            if part.is_symlink():
                raise MigrationError("Symbolic links are not supported.")
        return path

    def discover(self) -> None:
        roots = [(LOCAL_ADMIN_ID, self.root)]
        roots += [
            (owner, self.root / "users" / owner) for owner in sorted(self.accounts - self.admins)
        ]
        for owner, account_root in roots:
            base = PathService(account_root).get_knowledge_bases_root()
            self.checked(base)
            if not base.exists():
                continue
            for directory in sorted(base.iterdir()):
                if directory.name.startswith((".", "__")) or not directory.is_dir():
                    continue
                self.checked(directory)
                metadata = json.loads(self.checked(directory / "metadata.json").read_bytes())
                entries = metadata.get("library_search_documents", {})
                if not isinstance(entries, dict):
                    raise MigrationError("Invalid document registry.")
                paths: dict[str, set[str]] = defaultdict(set)
                ids: set[str] = set()
                for entry in entries.values():
                    identity, path = entry["document_id"], entry["path"]
                    if (
                        not isinstance(identity, str)
                        or not identity
                        or not isinstance(path, str)
                        or not path
                        or Path(path).is_absolute()
                        or ".." in Path(path).parts
                    ):
                        raise MigrationError("Invalid document registry entry.")
                    ids.add(identity)
                    paths[path].add(identity)
                name = directory.name
                aliases = {name, f"account:{owner}:kb:{name}"}
                aliases.add(f"admin:kb:{name}" if owner == LOCAL_ADMIN_ID else f"user:kb:{name}")
                self.libraries.append(Library(directory, owner, aliases, dict(paths), ids))

    def resolve(self, value: str, kb: str = "", library: Library | None = None) -> str:
        if library is None and any(value in item.ids for item in self.libraries):
            return value
        libraries = (
            [library]
            if library
            else [
                item
                for item in self.libraries
                if (item.owner in {LOCAL_ADMIN_ID, self.owner} or kb.startswith("account:"))
                and (not kb or kb in item.aliases)
            ]
        )
        if any(value in item.ids for item in libraries):
            return value
        matches = {identity for item in libraries for identity in item.paths.get(value, ())}
        if len(matches) != 1:
            self.errors[
                (self.store, kb or (library.directory.name if library else "<unscoped>"))
            ] += 1
            return value
        return next(iter(matches))

    def record(self, path: Path, before: bytes, after: bytes, destination: Path | None = None):
        destination = destination or path
        if before != after or path != destination:
            self.changes.append(Change(path, before, after, destination))

    def report(self, kind: str, before: int, after: int, changed: int) -> None:
        self.stats.append(
            {
                "storage": self.store,
                "kind": kind,
                "before": before,
                "after": after,
                "changed": changed,
            }
        )
        if before != after:
            raise MigrationError(f"Count mismatch: storage={self.store} kind={kind}")

    def mapping(self, value: dict, library: Library) -> dict:
        result = {}
        for key, entry in value.items():
            identity = self.resolve(key, library=library)
            if identity in result:
                raise MigrationError(
                    f"Key collision: storage={self.store} library={library.directory.name}"
                )
            result[identity] = entry
        return result

    def artifacts(self, value: Any, library: Library) -> Any:
        if isinstance(value, list):
            return [self.artifacts(item, library) for item in value]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, item in value.items():
            if key in {"document_key", "source_document_key"} and item:
                result[key] = self.resolve(item, library=library)
            elif key in {"signatures", "parser_signatures", "parse_states"}:
                result[key] = self.mapping(item, library)
            else:
                result[key] = self.artifacts(item, library)
        return result

    def library_files(self, library: Library) -> None:
        directory = library.directory
        counts: dict[str, list[tuple[str, int]]] = defaultdict(list)
        signatures: dict[str, Any] = {}
        files = [
            directory / "parse_artifacts" / "source_pages.json",
            directory / "parse_artifacts" / "parse_signatures.json",
            directory / ".library_search_service" / "p1b11d_tree_catalog.json",
        ]
        cache = directory / ".library_search_service"
        if cache.exists():
            files += sorted(cache.glob("p1b11d_document_catalog_*.json"))
        for path in files:
            self.checked(path)
            if not path.exists():
                continue
            self.store = str(path.relative_to(self.root))
            before = path.read_bytes()
            value = json.loads(before)
            if path.name == "parse_signatures.json":
                old = value["documents"]
                value["documents"] = self.mapping(old, library)
                signatures = value["documents"]
                n = len(old)
                after_n = len(value["documents"])
                changed = sum(key not in value["documents"] for key in old)
            else:
                old = json.loads(before)
                value = self.artifacts(value, library)
                rows = old.get("pages", old.get("documents", [old]))
                new_rows = value.get("pages", value.get("documents", [value]))
                n = len(rows)
                after_n = len(new_rows)
                changed = sum(left != right for left, right in zip(rows, new_rows, strict=True))
                if path.name == "source_pages.json":
                    for page in value["pages"]:
                        count = DocMetaPageCount.positive(page.get("page_count"))
                        if count:
                            key = page["document_key"]
                            counts[key].append((page.get("source_digest", ""), count))
            destination = path
            if path.name.startswith("p1b11d_document_catalog_"):
                digest = hashlib.sha256(value["document_key"].encode()).hexdigest()
                destination = path.with_name(f"p1b11d_document_catalog_{digest}.json")
            self.report(path.name, n, after_n, changed)
            if destination != path:
                self.stats[-1]["destination"] = str(destination.relative_to(self.root))
            self.record(
                path, before, encoded(value) if value != json.loads(before) else before, destination
            )

        path = directory / "doc_meta.json"
        self.checked(path)
        if not path.exists():
            return
        self.store = str(path.relative_to(self.root))
        before = path.read_bytes()
        old = json.loads(before)
        value = self.mapping(json.loads(before), library)
        for identity, entry in value.items():
            if identity not in library.ids:
                continue
            if DocMetaPageCount.page_count_of(entry) is not None:
                continue
            paths = [key for key, ids in library.paths.items() if identity in ids]
            if len(paths) != 1:
                self.errors[(self.store, directory.name)] += 1
                continue
            raw = self.checked(directory / "raw" / paths[0])
            facts = DocMetaPageCount.pdf_facts(raw)
            record = signatures.get(identity, {})
            digest = source_digest(raw) if raw.is_file() else None
            expected_digest = digest or DocMetaPageCount.source_digest_of(entry)
            measured = [
                (recorded_digest, count)
                for recorded_digest, count in counts.get(identity, [])
                if not expected_digest or recorded_digest == expected_digest
            ]
            count = facts.page_count or max((count for _, count in measured), default=None)
            if not digest and count is not None:
                measured_digests = {sha for sha, length in measured if length == count}
                if len(measured_digests) == 1:
                    digest = next(iter(measured_digests)) or None
            # A signature selects a content-addressed cache; it never starts a parser.
            if (
                count is None
                and record.get("source_digest")
                and record.get("parser_signature")
                and (not expected_digest or record["source_digest"] == expected_digest)
            ):
                from deeptutor.services.rag.tm_blocks.cache import TmBlocksCache
                from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry

                cache = TmBlocksCache(directory.parent.parent / "parse_cache")
                for adapter in OcrAdapterRegistry.classes().values():
                    self.checked(
                        cache.path(
                            record["source_digest"],
                            record["parser_signature"],
                            adapter.name,
                            adapter.version,
                        )
                    )
                    parsed = cache.lookup(
                        record["source_digest"],
                        record["parser_signature"],
                        adapter.name,
                        adapter.version,
                    )
                    if parsed:
                        count = DocMetaPageCount.positive(parsed.page_count)
                        if count is not None:
                            digest = digest or record["source_digest"]
                            break
            DocMetaPageCount.apply(
                entry, count, text_layer=facts.has_text_layer, source_digest=digest
            )
        self.report(
            "doc_meta",
            len(old),
            len(value),
            sum(entry != value.get(key) for key, entry in old.items()),
        )
        self.record(path, before, encoded(value) if old != value else before)

    def candidate_map(self) -> dict[str, set[str]]:
        result: dict[str, set[str]] = defaultdict(set)
        for library in self.libraries:
            for alias in library.aliases:
                if library.owner not in {LOCAL_ADMIN_ID, self.owner} and not alias.startswith(
                    "account:"
                ):
                    continue
                result[candidate(alias)].add(candidate(alias))
                for path, identities in library.paths.items():
                    for identity in identities:
                        result[candidate(alias, path, old=True)].add(candidate(alias, identity))
                        result[candidate(alias, identity)].add(candidate(alias, identity))
        result["__pending_first_build_attach__"].add("__pending_first_build_attach__")
        return result

    def candidate_ref(self, key: str, candidates: dict[str, set[str]]) -> str:
        matches = candidates.get(key, set())
        if len(matches) != 1:
            self.errors[(self.store, "<candidate>")] += 1
            return key
        return next(iter(matches))

    def learning_json(self, value: Any, candidates: dict[str, set[str]], kb: str = "") -> Any:
        if isinstance(value, list):
            return [self.learning_json(item, candidates, kb) for item in value]
        if not isinstance(value, dict):
            return value
        metadata = value.get("metadata") or {}
        kb = value.get("kb_name") or value.get("knowledge_base") or metadata.get("kb_name") or kb
        if value.get("kind") == "knowledge_base":
            kb = value["source_id"]
        result = {}
        for key, item in value.items():
            if key == "document_key":
                if "document_id" in value:
                    raise MigrationError(f"Conflicting identity fields: storage={self.store}")
                result["document_id"] = self.resolve(item, kb) if item else item
            elif key == "document_id" and item:
                result[key] = self.resolve(item, kb)
            elif key == "source_id" and value.get("kind", value.get("source_kind")) == "file":
                result[key] = self.resolve(item, kb)
            elif key in {"candidate_id", "course_draft_candidate"} and item:
                result[key] = self.candidate_ref(item, candidates)
            elif key == "affected_candidates":
                result[key] = [self.candidate_ref(identity, candidates) for identity in item]
            elif key == "documents" and isinstance(item, list):
                result[key] = [self.resolve(document, kb) for document in item]
            elif key == "books":
                result[key] = [
                    {"kb_name": None, "document_id": self.resolve(book), "unresolved": True}
                    if isinstance(book, str)
                    else self.learning_json(book, candidates, kb)
                    for book in item
                ]
            else:
                result[key] = self.learning_json(item, candidates, kb)
        return result

    def database(self, path: Path, *, reading: bool = False) -> None:
        self.checked(path)
        if not path.exists():
            return
        for suffix in ("-wal", "-journal"):
            sidecar = self.checked(Path(str(path) + suffix))
            if sidecar.exists() and sidecar.stat().st_size:
                raise MigrationError("Non-empty SQLite log: stop all writers and checkpoint first.")
        self.store = str(path.relative_to(self.root))
        before = path.read_bytes()
        uri = f"file:{quote(str(path), safe='/')}?mode=ro&immutable=1"
        with (
            closing(sqlite3.connect(uri, uri=True)) as source,
            closing(sqlite3.connect(":memory:")) as db,
        ):
            source.backup(db)
            db.row_factory = sqlite3.Row
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            counts = {
                table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                for table in tables
            }
            changed = False
            candidates = self.candidate_map()
            for table in sorted(tables - {"sqlite_sequence"}):
                relevant = {
                    "reading_positions",
                    "tm_answer_exposures",
                    "tm_courses",
                    "mastery_paths",
                    "tm_course_draft_versions",
                    "tm_events",
                    "tm_course_draft_choices",
                    "mastery_topic_sources",
                    "mastery_events",
                    "tm_course_proposals",
                }
                if table not in relevant:
                    continue
                rows = db.execute(f'SELECT rowid AS _migration_rowid, * FROM "{table}"').fetchall()
                columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
                rename = (
                    table in {"reading_positions", "tm_answer_exposures"}
                    and "document_key" in columns
                )
                updates = []
                for row in rows:
                    values = {}
                    if table == "mastery_topic_sources":
                        metadata = json.loads(row["metadata_json"])
                        source = {
                            "kind": row["kind"],
                            "source_id": row["external_id"],
                            "metadata": metadata,
                        }
                        converted = self.learning_json(source, candidates)
                        if converted["source_id"] != row["external_id"]:
                            values["external_id"] = converted["source_id"]
                        if converted["metadata"] != metadata:
                            values["metadata_json"] = encoded(converted["metadata"]).decode()
                    if reading:
                        if table != "reading_positions":
                            continue
                        if row["user_id"] not in self.accounts:
                            raise MigrationError(
                                "Reading store contains an account outside the explicit scope."
                            )
                        self.owner = (
                            LOCAL_ADMIN_ID if row["user_id"] in self.admins else row["user_id"]
                        )
                    for column in columns:
                        value = row[column]
                        new = value
                        if (
                            table in {"reading_positions", "tm_answer_exposures"}
                            and column in {"document_key", "document_id"}
                            and value
                        ):
                            new = self.resolve(value, row["kb_id"] if reading else "")
                        elif (table, column) in {
                            ("tm_courses", "books_json"),
                            ("mastery_paths", "state_json"),
                            ("tm_course_draft_versions", "snapshot_json"),
                            ("tm_events", "payload_json"),
                            ("mastery_events", "payload_json"),
                            ("tm_course_proposals", "payload_json"),
                        } and value:
                            original = json.loads(value)
                            wrapped = {"books": original} if column == "books_json" else original
                            converted = self.learning_json(wrapped, candidates)
                            converted = converted["books"] if column == "books_json" else converted
                            if converted != original:
                                new = encoded(converted).decode()
                        elif table == "tm_course_draft_choices" and column == "candidate_id":
                            new = self.candidate_ref(value, candidates)
                        elif (
                            table == "tm_events"
                            and column == "schema"
                            and value == "tm.learning_event.v5"
                        ):
                            new = "tm.learning_event.v6"
                        if new != value:
                            values[column] = new
                    if values:
                        updates.append((row["_migration_rowid"], values))
                for rowid, values in updates:
                    assignments = ", ".join(f'"{column}"=?' for column in values)
                    db.execute(
                        f'UPDATE "{table}" SET {assignments} WHERE rowid=?',
                        [*values.values(), rowid],
                    )
                if rename:
                    db.execute(f'ALTER TABLE "{table}" RENAME COLUMN document_key TO document_id')
                after = db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                self.report(table, counts[table], after, len(updates))
                changed |= bool(updates) or rename
            for table, count in counts.items():
                if db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] != count:
                    raise MigrationError(f"Count mismatch: storage={self.store} kind={table}")
            db.commit()
            if changed:
                self.record(path, before, db.serialize())

    def audit(self) -> None:
        self.discover()
        for library in self.libraries:
            self.owner = library.owner
            self.library_files(library)
        visited: set[Path] = set()
        for owner in sorted(self.accounts):
            self.owner = LOCAL_ADMIN_ID if owner in self.admins else owner
            root = self.root if owner in self.admins else self.root / "users" / owner
            learning = PathService(root).get_workspace_dir() / "learning"
            for path in (
                learning / "mastery" / "mastery.sqlite3",
                learning / "mastery.sqlite3",
                learning / "archive" / ".v1-migration-in-progress" / "mastery.sqlite3",
            ):
                if path not in visited:
                    visited.add(path)
                    self.database(path)
        self.database(self.root / "system" / "reading" / "positions.sqlite3", reading=True)
        if self.errors:
            raise MigrationError(
                "; ".join(
                    f"storage={store} library={kb} unresolved_or_ambiguous={count}"
                    for (store, kb), count in sorted(self.errors.items())
                )
            )
        destinations = [change.destination for change in self.changes]
        if len(set(destinations)) != len(destinations):
            raise MigrationError("Multiple stores would overwrite the same destination.")
        for change in self.changes:
            if change.path != change.destination and change.destination.exists():
                raise MigrationError("A renamed cache destination already exists.")

    def apply(self, backup_dir: Path) -> None:
        backup_dir = backup_dir.absolute()
        if backup_dir.resolve().is_relative_to(self.root) or self.root.is_relative_to(
            backup_dir.resolve()
        ):
            raise MigrationError("Backup directory must be outside the data directory.")
        if backup_dir.exists():
            raise MigrationError("Backup directory must be new.")
        backup_dir.mkdir(mode=0o700, parents=False)
        for change in self.changes:
            target = backup_dir / change.path.relative_to(self.root)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".document-identity-", dir=target.parent)
            os.close(fd)
            try:
                shutil.copy2(change.path, temporary)
                if Path(temporary).read_bytes() != change.before:
                    raise MigrationError("A source changed before backup.")
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)
        for change in self.changes:
            fd, temporary = tempfile.mkstemp(prefix=".document-identity-", dir=change.path.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(change.after)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temporary, change.path.stat().st_mode & 0o777)
                os.replace(temporary, change.destination)
                if change.path != change.destination:
                    change.path.unlink()
            finally:
                Path(temporary).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--account-id", action="append", default=[])
    parser.add_argument("--admin-account-id", action="append", default=[])
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args(argv)
    if not (args.account_id or args.admin_account_id):
        parser.error("Explicit account scope is required.")
    if args.apply and args.backup_dir is None:
        parser.error("--apply requires --backup-dir.")
    try:
        migration = Migration(args.data_root, args.account_id, args.admin_account_id)
        migration.audit()
        for row in migration.stats:
            print(json.dumps(row))
        if args.apply:
            migration.apply(args.backup_dir)
        print(
            json.dumps(
                {
                    "mode": "apply" if args.apply else "preview",
                    "files_changed": len(migration.changes),
                }
            )
        )
        return 0
    except (MigrationError, OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        message = str(error) if isinstance(error, MigrationError) else type(error).__name__
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
