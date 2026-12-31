"""Delete when: production migration is complete and the rollback period has ended."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from deeptutor.access.account import Unauthenticated
from deeptutor.core.errors import AccessError
from deeptutor.utils.filenames import safe_filename
from library_search_service.contracts import ReadRequest
from library_search_service.storage.library import (
    LABEL,
    LibraryRegistry,
    LibraryStore,
    OperationConflict,
    add_document,
)
from library_search_service.storage.read import ReadFailure, read
from scripts.migrate.library_reference_migration import (
    MigrationError,
    _canonical,
    _json,
    _require,
    attachment_progress_event,
)


def _db(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)


def _rows(path: Path, table: str) -> list[dict]:
    if not path.exists():
        return []
    with closing(_db(path)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            return []
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f"SELECT * FROM {table}")]


def _safe_tree(root: Path) -> None:
    _canonical(root)
    _require(root.is_dir(), "input directory is absent")
    for path in root.rglob("*"):
        _require(not path.is_symlink(), "symbolic input paths are unsupported")
        _require(path.is_dir() or path.is_file(), "special input files are unsupported")
        if path.is_file():
            _require(path.stat().st_nlink == 1, "hard-linked inputs are unsupported")
            _require(
                not (path.name.endswith(("-wal", "-journal")) and path.stat().st_size > 0),
                "stop writers and checkpoint SQLite first",
            )


class ReadOnlyRegistry(LibraryRegistry):
    """Use the service's read operations without schema repair or move recovery."""

    def open(self, label: str, *, create: bool = True, read_only: bool = False) -> LibraryStore:
        return super().open(label, create=False, read_only=True)

    def labels(self) -> list[str]:
        return sorted(
            {
                path.stem
                for path in self.root.glob("*.sqlite3")
                if path.name != "service-row-ids.sqlite3" and LABEL.fullmatch(path.stem)
            }
            | {
                row["label"]
                for row in _rows(self.root / "service-row-ids.sqlite3", "library_locations")
            }
        )

    def document_labels(self, identity: str) -> set[str]:
        """Find global identity collisions, including registered documents without passages."""
        labels = set()
        for label in self.labels():
            store = self.open(label)
            try:
                if store.connection.execute(
                    "SELECT 1 FROM library_documents WHERE document_key=?", (identity,)
                ).fetchone():
                    labels.add(label)
            finally:
                store.close()
        return labels


@dataclass
class Material:
    session: str
    identity: str
    filename: str
    mime: str
    source: Path
    destination: Path
    label: str
    digest: str
    saved: str | None = None
    registered: bool = False
    passages: list[dict] = field(default_factory=list)
    products: list[tuple[Path, Path]] = field(default_factory=list)


@dataclass
class Plan:
    account: Path
    database: Path
    parse: Path
    catalog: Path
    materials: dict[tuple[str, str], Material] = field(default_factory=dict)
    documents: dict[str, tuple[str, Path]] = field(default_factory=dict)
    maps: dict[str, set[str]] = field(default_factory=dict)
    updates: list[tuple[str, str, Any, str]] = field(default_factory=list)
    archives: dict[Path, dict] = field(default_factory=dict)
    counts: Counter = field(
        default_factory=lambda: Counter(
            message_attachments=0,
            attachment_rewrites=0,
            source_references=0,
            source_rewrites=0,
            passage_references=0,
            passage_rewrites=0,
            turn_point_passages=0,
            stale_turn_point_passages=0,
            turn_point_web_items=0,
            stale_passages_messages=0,
            stale_passages_turn_events=0,
            mapped_passages_messages=0,
            mapped_passages_turn_events=0,
            stale_passage_references_messages=0,
            stale_passage_references_turn_events=0,
            unregistered_attachment_events=0,
        )
    )
    registry: ReadOnlyRegistry | None = None
    passage_documents: dict[str, str] = field(default_factory=dict)
    library_documents: dict[str, dict[str, str]] = field(default_factory=dict)
    library_maps: dict[str, dict[str, set[str]]] = field(default_factory=dict)

    def _library_registration(self, kb_name: str | None) -> dict[str, str]:
        if kb_name in self.library_documents:
            return self.library_documents[kb_name]
        if isinstance(kb_name, str) and not kb_name.startswith(("user:kb:", "admin:kb:")):
            return self.library_documents.get("admin:kb:" + kb_name, {})
        return {}

    def mapped(
        self, identity: str, location: str, *, passage: bool = False, label: str | None = None
    ) -> str:
        candidates = (
            self.library_maps.get(label, {}).get(identity, set())
            if label
            else self.maps.get(identity, set())
        )
        if not candidates and passage:
            return identity
        _require(
            len(candidates) == 1,
            f"{location}: missing or ambiguous mapping (count={len(candidates)})",
        )
        return next(iter(candidates))

    def passage_document(self, identity: str, location: str, *, planned: bool = True) -> str:
        if planned and identity in self.passage_documents:
            return self.passage_documents[identity]
        try:
            response = read(
                self.registry,
                ReadRequest.model_validate(
                    {
                        "schema_version": "lib.read.v1",
                        "kind": "passages",
                        "chunk_ids": [identity],
                        "limit": 1,
                    }
                ),
            )
        except (ReadFailure, OSError, sqlite3.Error):
            raise MigrationError(f"{location}: passage cannot open (count=1)") from None
        _require(
            len(response.passages) == 1 and not response.missing_chunk_ids,
            f"{location}: passage cannot open (count=1)",
        )
        return response.passages[0].document_key

    def turn_points(self, value: Any, location: str, *, verify: bool = False) -> dict:
        """Map planner passage identities without adding source-reference fields."""
        _require(isinstance(value, dict), f"{location}: invalid turn points")
        materials = value.get("materials", [])
        _require(isinstance(materials, list), f"{location}: invalid turn point materials")
        output = []
        for index, item in enumerate(materials):
            slot = f"{location}/materials/{index}"
            _require(isinstance(item, dict), f"{slot}: invalid turn point material")
            if item.get("source_identity") == "web":
                if not verify:
                    self.counts["turn_point_web_items"] += 1
                output.append(item)
                continue
            passages = item.get("chunk_ids")
            _require(isinstance(passages, list), f"{slot}: invalid passage list")
            mapped = []
            for number, passage in enumerate(passages):
                passage_slot = f"{slot}/chunk_ids/{number}"
                _require(
                    isinstance(passage, str) and bool(passage),
                    f"{passage_slot}: invalid passage identity (count=1)",
                )
                target = passage if verify else self.mapped(passage, passage_slot, passage=True)
                try:
                    self.passage_document(target, passage_slot, planned=not verify)
                except MigrationError:
                    if verify or target != passage or passage.startswith("attachment:"):
                        raise
                    if not verify:
                        self.counts["stale_turn_point_passages"] += 1
                    continue
                mapped.append(target)
                if not verify:
                    self.counts["turn_point_passages"] += 1
            output.append({**item, "chunk_ids": mapped})
        return {**value, "materials": output} if "materials" in value else dict(value)

    def rewrite(
        self,
        value: Any,
        session: str,
        location: str,
        *,
        verify: bool = False,
        turn_event: bool = False,
    ) -> Any:
        """Rewrite structured identities, never free text or tool argument strings."""
        if isinstance(value, list):
            return [
                self.rewrite(item, session, f"{location}/{i}", verify=verify)
                for i, item in enumerate(value)
            ]
        if not isinstance(value, dict):
            return value
        if (
            turn_event
            and attachment_progress_event(value)
            and (session, value["attachment_id"]) not in self.materials
        ):
            if not verify:
                self.counts["unregistered_attachment_events"] += 1
            return value
        result = dict(value)
        _require(
            not ({"document_key", "document_id"} <= value.keys()),
            f"{location}: conflicting document fields",
        )
        for key in ("document_id", "document_key"):
            if key in value:
                _require(
                    isinstance(value[key], str) and bool(value[key]),
                    f"{location}: invalid document identity",
                )
        attachment = value.get("attachment_id")
        if isinstance(value.get("attachment"), dict):
            attachment = value["attachment"].get("id") or value["attachment"].get("attachment_id")
        elif "attachment" in value:
            _require(
                isinstance(value["attachment"], str), f"{location}: invalid attachment identity"
            )
            attachment = value["attachment"]
        if "attachment" in value or "attachment_id" in value or value.get("type") == "attachment":
            _require(
                isinstance(attachment, str) and bool(attachment),
                f"{location}: attachment registration missing (count=1)",
            )
        identity = value.get("document_id") or value.get("document_key")
        scoped_label = None
        if isinstance(identity, str) and identity.startswith("attachment:"):
            attachment = identity.removeprefix("attachment:")
            if identity in self.maps and next(iter(self.maps[identity])) in self.passage_documents:
                attachment = attachment.rsplit(":", 2)[0]
                _require(
                    not ({"chunk_id", "chunk_ids"} & value.keys()),
                    f"{location}: conflicting attachment passage",
                )
                result["chunk_id"] = self.mapped(identity, location)
                if not verify:
                    self.counts["passage_references"] += 1
                    self.counts["passage_rewrites"] += 1
                    category = "turn_events" if location.startswith("turn_event:") else "messages"
                    self.counts[f"mapped_passages_{category}"] += 1
        material = self.materials.get((session, attachment)) if attachment else None
        if attachment:
            _require(material is not None, f"{location}: attachment registration missing (count=1)")
            result.pop("attachment", None)
            result.pop("attachment_id", None)
            result.pop("document_key", None)
            result["document_id"] = material.identity
            result["type"] = "rag"
        elif identity is not None:
            _require(isinstance(identity, str), f"{location}: invalid document identity")
            has_passages = bool(
                {"chunk_id", "chunkId", "chunk_ids", "passage_id", "passage_ids"} & value.keys()
            )
            _require(
                "document_key" not in value or has_passages,
                f"{location}: run library_reference_migration first for registered document references",
            )
            scoped = self._library_registration(value.get("kb_name"))
            if scoped:
                scoped_label = next(
                    (
                        self.documents[document][0]
                        for document in scoped.values()
                        if document in self.documents
                    ),
                    None,
                )
            if identity not in self.documents and has_passages:
                scoped = self._library_registration(value.get("kb_name"))
                identity = scoped.get(identity, identity)
            if identity not in self.documents:
                identity = self.mapped(identity, location, label=scoped_label)
            _require(
                identity in self.documents, f"{location}: document registration missing (count=1)"
            )
            result.pop("document_key", None)
            result["document_id"] = identity
        passage_fields = {
            "chunkId": "chunk_id",
            "chunk_id": "chunk_id",
            "passage_id": "chunk_id",
            "chunk_ids": "chunk_ids",
            "passage_ids": "chunk_ids",
        }
        targets = set()
        for old, new in passage_fields.items():
            if old not in value:
                continue
            _require(new not in targets, f"{location}: conflicting passage fields")
            targets.add(new)
            sequence = value[old] if old.endswith("ids") else [value[old]]
            _require(isinstance(sequence, list), f"{location}: invalid passage list")
            mapped = []
            stale = 0
            for passage in sequence:
                _require(
                    isinstance(passage, str) and bool(passage),
                    f"{location}: invalid passage identity",
                )
                target = (
                    passage
                    if verify
                    else self.mapped(passage, location, passage=True, label=scoped_label)
                )
                try:
                    self.passage_document(target, location, planned=not verify)
                except MigrationError:
                    if verify or target != passage or passage.startswith("attachment:"):
                        raise
                    stale += 1
                    continue
                mapped.append(target)
                if not verify:
                    self.counts["passage_references"] += 1
                    self.counts["passage_rewrites"] += int(passage != target or old != new)
                    if passage != target:
                        category = (
                            "turn_events" if location.startswith("turn_event:") else "messages"
                        )
                        self.counts[f"mapped_passages_{category}"] += 1
            result.pop(old, None)
            if stale:
                if not (result.get("document_id") or result.get("document_key")):
                    raise MigrationError(f"{location}: passage cannot open (count={stale})")
                if not verify:
                    category = "turn_events" if location.startswith("turn_event:") else "messages"
                    self.counts[f"stale_passages_{category}"] += stale
                    self.counts[f"stale_passage_references_{category}"] += 1
            if mapped:
                result[new] = mapped if old.endswith("ids") else mapped[0]
            elif not old.endswith("ids"):
                result.pop(new, None)
        passages = result.get("chunk_ids", []) + (
            [result["chunk_id"]] if "chunk_id" in result else []
        )
        for passage in passages:
            document = self.passage_document(passage, location, planned=not verify)
            if "document_id" not in result:
                result["document_id"] = document
            _require(
                document == result["document_id"],
                f"{location}: passage belongs to another document",
            )
        if value.get("type") == "rag" or attachment or identity is not None or passages:
            document = result.get("document_id")
            _require(
                document in self.documents, f"{location}: document registration missing (count=1)"
            )
            label, original = self.documents[document]
            if not verify:
                material = next(
                    (m for m in self.materials.values() if m.identity == document), None
                )
                original = material.source if material else original
            _require(original.is_file(), f"{location}: original cannot open (count=1)")
            if not verify:
                self.counts["source_references"] += 1
                self.counts["source_rewrites"] += int(result != value)
            if verify:
                _require(result == value, f"{location}: unmigrated reference remains (count=1)")
                with original.open("rb") as stream:
                    stream.read(1)
        for key, child in value.items():
            if key == "tm_turn_points":
                result[key] = self.turn_points(child, f"{location}/{key}", verify=verify)
            elif key not in {
                *passage_fields,
                "document_key",
                "document_id",
                "attachment",
                "attachment_id",
            } and not (attachment and key == "type"):
                result[key] = self.rewrite(child, session, f"{location}/{key}", verify=verify)
        return result

    def attachments(
        self, value: list, session: str, location: str, *, verify: bool = False
    ) -> list:
        from deeptutor.services.rag.attachment_catalog import resolve_attachment_original
        from deeptutor.services.rag.attachment_store import attachment_url_ids

        output = []
        for index, item in enumerate(value):
            if item.get("type") == "quote":
                output.append(item)
                continue
            identity = item.get("id") or item.get("attachment_id")
            material = self.materials.get((session, identity))
            _require(
                material is not None,
                f"{location}/{index}: attachment registration missing (count=1)",
            )
            _require(
                item["filename"] == material.filename,
                f"{location}/{index}: conflicting attachment registration",
            )
            named = attachment_url_ids(item.get("url", ""))
            _require(
                named is None or named == (session, identity),
                f"{location}/{index}: URL ownership mismatch",
            )
            updated = {key: child for key, child in item.items() if key != "attachment_id"}
            updated["id"] = material.identity
            updated["url"] = "/files/attachments/" + "/".join(
                quote(part, safe="") for part in (session, material.identity, material.filename)
            )
            if verify:
                _require(updated == item, f"{location}/{index}: unmigrated attachment remains")
                path = resolve_attachment_original(session, updated["id"], material.filename)
                _require(path is not None, f"{location}/{index}: attachment cannot open (count=1)")
                _require(
                    hashlib.sha256(path.read_bytes()).hexdigest() == material.digest,
                    f"{location}/{index}: original bytes changed (count=1)",
                )
            else:
                self.counts["message_attachments"] += 1
                self.counts["attachment_rewrites"] += int(updated != item)
            output.append(updated)
        return output


def _mapping(plan: Plan, exports: list[Path]) -> None:
    for number, path in enumerate(exports):
        _canonical(path)
        value = _json(path.read_bytes())
        _require(
            value.get("format") == "gradus-private-library-id-map" and value.get("version") == 1,
            f"map:{number}: unsupported export",
        )
        for row in value["mappings"]:
            _require(row["entity_kind"] in {"document", "passage"}, f"map:{number}: invalid entity")
            old, new = row["old_id"], row["new_id"]
            _require(
                isinstance(old, str) and isinstance(new, str) and old and new,
                f"map:{number}: invalid identity",
            )
            plan.maps.setdefault(old, set()).add(new)
            plan.maps.setdefault(new, set()).add(new)
            label = value.get("library_label")
            if isinstance(label, str) and label:
                plan.library_maps.setdefault(label, {}).setdefault(old, set()).add(new)
                plan.library_maps[label].setdefault(new, set()).add(new)


def _prepare(
    root: Path,
    owner: str,
    service: Path,
    exports: list[Path],
    legacy_roots: list[Path],
    archives: list[Path],
) -> Plan:
    _require(
        owner not in {"", ".", ".."} and not any(c in owner for c in "/\\:"), "invalid account ID"
    )
    account = root if owner == "local-admin" else root / "users" / owner
    catalog = account / "evidence" / f"account-{quote(owner, safe='')}" / "attachments.sqlite"
    plan = Plan(
        account,
        account / "user/chat_history.db",
        account / "parse_cache/chat_attachments.sqlite",
        catalog,
    )
    plan.registry = ReadOnlyRegistry(service)
    for row in _rows(service / "service-row-ids.sqlite3", "library_locations"):
        path = Path(row["path"])
        _canonical(path)
        _require(path.is_relative_to(service), "service library outside the backed-up tree")
    _require(
        not _rows(service / "service-row-ids.sqlite3", "move_targets"), "unfinished service move"
    )
    _require(not _rows(catalog, "move_intents"), "unfinished attachment move")
    _require(plan.database.is_file(), "session database is absent")
    _mapping(plan, exports)
    metadata_files = set((account / "knowledge_bases").glob("*/metadata.json"))
    metadata_files.update((root / "knowledge_bases").glob("*/metadata.json"))
    for metadata in sorted(metadata_files):
        value = _json(metadata.read_bytes())
        prefix = "admin:kb:" if metadata.parent.parent == root / "knowledge_bases" else "user:kb:"
        registrations = {}
        for relative, entry in value.get("library_search_documents", {}).items():
            identity = entry["document_id"]
            _require(identity not in plan.documents, "duplicate document registration")
            original = metadata.parent / "raw" / entry["path"]
            _require(
                original.is_relative_to(metadata.parent / "raw") and ".." not in original.parts,
                "unsafe registered path",
            )
            plan.documents[identity] = (value["library_search_label"], original)
            registrations[relative] = identity
        plan.library_documents[prefix + metadata.parent.name] = registrations
        if metadata.parent.parent == account / "knowledge_bases":
            plan.library_documents[metadata.parent.name] = registrations
    registered_rows = _rows(catalog, "documents")
    registered = {(r["session_id"], r["document_id"]): r for r in registered_rows}
    _require(len(registered) == len(registered_rows), "ambiguous attachment catalog registration")
    libraries = {r["library_id"]: r for r in _rows(catalog, "libraries")}
    jobs = {(r["session_id"], r["attachment_id"]): r for r in _rows(plan.parse, "attachment_jobs")}
    states = {
        (r["session_id"], r["attachment_id"]): r["state"]
        for r in _rows(plan.parse, "attachment_parses")
    }
    chunks: dict[tuple[str, str], list[dict]] = {}
    for row in _rows(plan.parse, "attachment_chunks"):
        chunks.setdefault((row["session_id"], row["attachment_id"]), []).append(row)
    messages = _rows(plan.database, "messages")
    sessions = {r["id"] for r in _rows(plan.database, "sessions")}
    requests: dict[tuple[str, str], dict] = {}
    for row in messages:
        for item in _json(row.get("attachments_json") or "[]"):
            if item.get("type") != "quote":
                key = (row["session_id"], item.get("id") or item.get("attachment_id"))
                if key in requests:
                    _require(
                        requests[key]["filename"] == item["filename"],
                        f"message:{row['id']}: conflicting attachment",
                    )
                requests[key] = item
    for index, archive in enumerate(archives):
        _canonical(archive)
        _require(archive.is_relative_to(account), f"archive:{index}: outside selected account")
        value = _json(archive.read_bytes())
        for session in value["sessions"]:
            sid = session["session_id"]
            sessions.add(sid)
            for message in session.get("messages", []):
                for item in message.get("attachments", []):
                    if item.get("type") != "quote":
                        requests[(sid, item.get("id") or item.get("attachment_id"))] = item
        plan.archives[archive] = value
    for key, record in registered.items():
        requests.setdefault(
            key,
            {
                "id": record["document_id"],
                "filename": record["filename"],
                "mime_type": record["mime_type"],
            },
        )
    for key, job in jobs.items():
        _require(key[0] in sessions and key in requests, "parse job has no message registration")
    for key in set(chunks) | set(states):
        _require(key in requests, "parse registration has no message attachment")
    roots = [
        account / "user/workspace/chat/attachments",
        account / "user/workspace/chat/chat/attachments",
        *legacy_roots,
    ]
    for directory in roots:
        _canonical(directory)
        _require(directory.is_relative_to(account), "legacy root outside selected account")
    labels = {
        row["session_id"]: row["library_id"]
        for row in libraries.values()
        if row["owner_id"] == owner and row["workspace_id"] == ""
    }
    for key, item in requests.items():
        sid, identity = key
        _require(
            sid in sessions and isinstance(identity, str) and bool(identity),
            "attachment identity missing",
        )
        filename = item["filename"]
        _require(
            safe_filename(filename) == filename and bool(filename),
            "unsafe attachment filename",
        )
        _require(
            safe_filename(identity) == identity,
            "unsafe attachment identity",
        )
        _require(Path(sid).name == sid and sid not in {"", ".", ".."}, "unsafe session identity")
        from deeptutor.services.rag.attachment_store import attachment_url_ids

        named = attachment_url_ids(item.get("url", ""))
        _require(
            named is None or named == (sid, identity),
            f"attachment:{sid}:{identity}: URL ownership mismatch",
        )
        _require(
            not (item.get("id") and item.get("attachment_id"))
            or item["id"] == item["attachment_id"],
            f"attachment:{sid}:{identity}: conflicting message identities",
        )
        record = registered.get(key)
        if record:
            _require(
                record["owner_id"] == owner
                and record["workspace_id"] == ""
                and record["filename"] == filename,
                "attachment catalog ownership mismatch",
            )
            if not record["saved_reference"]:
                library = libraries.get(record["library_id"], {})
                _require(
                    library.get("owner_id") == owner
                    and library.get("session_id") == sid
                    and library.get("workspace_id") == ""
                    and _json(library.get("access_list", "null")) == [owner],
                    f"attachment:{sid}:{identity}: library registration mismatch",
                )
        saved = record["saved_reference"] if record else None
        if saved:
            _require(
                identity in plan.documents and plan.documents[identity][0] == record["library_id"],
                f"attachment:{sid}:{identity}: saved registration missing",
            )
        existing_labels = plan.registry.document_labels(identity)
        _require(
            not existing_labels or (record and existing_labels == {record["library_id"]}),
            f"attachment:{sid}:{identity}: service document identity collision (count={len(existing_labels)})",
        )
        candidates = {directory / sid / f"{identity}_{filename}" for directory in roots}
        if record:
            original = plan.documents[identity][1] if saved else Path(record["original_path"])
            _canonical(original)
            _require(
                original.is_relative_to(account),
                f"attachment:{sid}:{identity}: original outside account",
            )
            candidates.add(original)
        candidates = {p for p in candidates if p.is_file()}
        _require(
            len(candidates) == 1,
            f"attachment:{sid}:{identity}: original absent or ambiguous (count={len(candidates)})",
        )
        source = next(iter(candidates))
        _canonical(source)
        _require(
            source.is_relative_to(account), f"attachment:{sid}:{identity}: original outside account"
        )
        if not saved and identity in plan.documents:
            raise MigrationError(f"attachment:{sid}:{identity}: conflicting library registration")
        label = record["library_id"] if record else labels.setdefault(sid, str(uuid4()))
        destination = source if saved else catalog.parent / "originals" / identity / filename
        _require(
            destination == source or not destination.exists(),
            f"attachment:{sid}:{identity}: destination exists",
        )
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if record:
            _require(record["sha256"] == digest, f"attachment:{sid}:{identity}: digest mismatch")
        material = Material(
            sid,
            identity,
            filename,
            item.get("mime_type", ""),
            source,
            destination,
            label,
            digest,
            saved,
            bool(record),
        )
        _require(
            identity not in {m.identity for m in plan.materials.values()},
            "attachment ID belongs to multiple conversations",
        )
        plan.materials[key] = material
        plan.documents[identity] = (label, destination)
        plan.maps.setdefault(f"attachment:{identity}", set()).add(identity)
        _require(
            plan.maps[f"attachment:{identity}"] == {identity},
            f"attachment:{sid}:{identity}: ambiguous document mapping",
        )
        if not saved:
            product_names = set()
            for directory in {source.parent, *(root / sid for root in roots)}:
                if directory.is_dir():
                    for product in directory.iterdir():
                        if product.name.startswith(f"{identity}_parsed-"):
                            target = destination.parent / product.name.removeprefix(f"{identity}_")
                            _require(
                                not target.exists() and target.name not in product_names,
                                f"attachment:{sid}:{identity}: duplicate parse product",
                            )
                            product_names.add(target.name)
                            material.products.append((product, target))
        rows = sorted(chunks.get(key, []), key=lambda r: (r["page_index"], r["ordinal"]))
        for row in rows:
            old = f"attachment:{identity}:{row['page_index']}:{row['ordinal']}"
            if saved:
                target = plan.mapped(old, f"attachment:{sid}:{identity}")
                _require(
                    plan.passage_document(target, "saved-passage") == identity,
                    f"attachment:{sid}:{identity}: saved passage ownership mismatch",
                )
                continue
            new = str(uuid4())
            _require(old not in plan.maps, f"attachment:{sid}:{identity}: ambiguous passage")
            plan.maps[old] = {new}
            plan.maps[new] = {new}
            plan.passage_documents[new] = identity
            material.passages.append(
                {
                    "chunk_id": new,
                    "text": row["text"],
                    "search_view": row["text"],
                    "source_digest": digest,
                    "file_name": filename,
                    "page_index": row["page_index"],
                    "page": row["page_index"] + 1,
                    "page_label": str(row["page_index"] + 1),
                    "section": None,
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": None,
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                }
            )
        _require(not rows or key in states, f"attachment:{sid}:{identity}: parse state missing")
    for row in messages:
        for column in ("attachments_json", "metadata_json", "events_json"):
            raw = _json(row.get(column) or ("{}" if column == "metadata_json" else "[]"))
            location = f"message:{row['id']}:{column}"
            updated = (
                plan.attachments(raw, row["session_id"], location)
                if column == "attachments_json"
                else plan.rewrite(raw, row["session_id"], location)
            )
            if updated != raw:
                plan.updates.append(("messages", column, row["id"], json.dumps(updated)))
    turns = {r["id"]: r["session_id"] for r in _rows(plan.database, "turns")}
    for row in _rows(plan.database, "turn_events"):
        raw = _json(row.get("metadata_json") or "{}")
        updated = plan.rewrite(
            raw, turns[row["turn_id"]], f"turn_event:{row['id']}", turn_event=True
        )
        if updated != raw:
            plan.updates.append(("turn_events", "metadata_json", row["id"], json.dumps(updated)))
    for archive, value in plan.archives.items():
        for session in value["sessions"]:
            for index, message in enumerate(session.get("messages", [])):
                location = f"archive:{archives.index(archive)}:message:{index}"
                for key in ("sources", "metadata"):
                    if key in message:
                        message[key] = plan.rewrite(message[key], session["session_id"], location)
                if "attachments" in message:
                    message["attachments"] = plan.attachments(
                        message["attachments"], session["session_id"], location
                    )
    plan.counts.update(
        {
            "conversations": len({m.session for m in plan.materials.values()}),
            "attachments": len(plan.materials),
            "cells_changed": len(plan.updates),
            "original_files": sum(m.source != m.destination for m in plan.materials.values()),
            "parse_products": sum(len(m.products) for m in plan.materials.values()),
            "original_bytes": sum(
                m.source.stat().st_size
                for m in plan.materials.values()
                if m.source != m.destination
            ),
            "indexed_passages": sum(len(m.passages) for m in plan.materials.values()),
            "parse_states": len(states),
        }
    )
    return plan


def verify(plan: Plan, service: Path) -> None:
    """Open every persisted attachment and source through current public readers."""
    plan.registry = ReadOnlyRegistry(service)
    before = Counter(plan.counts)
    counts = Counter()
    for row in _rows(plan.database, "messages"):
        attachments = _json(row.get("attachments_json") or "[]")
        counts["message_attachments"] += sum(item.get("type") != "quote" for item in attachments)
        plan.attachments(attachments, row["session_id"], f"message:{row['id']}", verify=True)
        for column in ("metadata_json", "events_json"):
            value = _json(row.get(column) or ("{}" if column == "metadata_json" else "[]"))
            _verify_value(plan, value, row["session_id"], f"message:{row['id']}:{column}", counts)
    turns = {r["id"]: r["session_id"] for r in _rows(plan.database, "turns")}
    for row in _rows(plan.database, "turn_events"):
        _verify_value(
            plan,
            _json(row["metadata_json"] or "{}"),
            turns[row["turn_id"]],
            f"turn_event:{row['id']}",
            counts,
            turn_event=True,
        )
    for index, archive in enumerate(plan.archives):
        for session in _json(archive.read_bytes())["sessions"]:
            for message in session.get("messages", []):
                values = message.get("attachments", [])
                counts["message_attachments"] += sum(item.get("type") != "quote" for item in values)
                plan.attachments(values, session["session_id"], f"archive:{index}", verify=True)
                for key in ("sources", "metadata"):
                    _verify_value(
                        plan,
                        message.get(key, {}),
                        session["session_id"],
                        f"archive:{index}",
                        counts,
                    )
    for kind in (
        "message_attachments",
        "source_references",
        "passage_references",
        "turn_point_passages",
        "turn_point_web_items",
        "unregistered_attachment_events",
    ):
        _require(counts[kind] == before[kind], f"{kind}: reference counts changed")
    for kind in (
        "stale_passages_messages",
        "stale_passages_turn_events",
        "stale_passage_references_messages",
        "stale_passage_references_turn_events",
        "stale_turn_point_passages",
    ):
        _require(before[kind] >= 0, f"{kind}: invalid stale passage count")
    from deeptutor.services.rag.attachment_catalog import resolve_attachment_original

    for material in plan.materials.values():
        path = resolve_attachment_original(material.session, material.identity, material.filename)
        _require(
            path is not None and hashlib.sha256(path.read_bytes()).hexdigest() == material.digest,
            "attachment original cannot open or bytes changed (count=1)",
        )
        for passage in material.passages:
            _require(
                plan.passage_document(passage["chunk_id"], "imported-passage", planned=False)
                == material.identity,
                "imported passage ownership changed",
            )


def _verify_value(
    plan: Plan,
    value: Any,
    session: str,
    location: str,
    counts: Counter,
    *,
    turn_event: bool = False,
) -> None:
    plan.rewrite(value, session, location, verify=True, turn_event=turn_event)
    if turn_event and attachment_progress_event(value):
        counts["unregistered_attachment_events"] += 1
        return

    def count(item):
        if isinstance(item, dict):
            if item.get("type") == "rag" or "document_id" in item:
                counts["source_references"] += 1
            counts["passage_references"] += int("chunk_id" in item) + len(item.get("chunk_ids", []))
            for key, child in item.items():
                if key == "tm_turn_points":
                    for material in child.get("materials", []):
                        if material.get("source_identity") == "web":
                            counts["turn_point_web_items"] += 1
                        else:
                            counts["turn_point_passages"] += len(material["chunk_ids"])
                else:
                    count(child)
        elif isinstance(item, list):
            for child in item:
                count(child)

    count(value)


def _backup_scope(plans: list[Plan], service: Path) -> set[Path]:
    """Describe persistent writes and moved source directories, not read-only libraries."""
    from deeptutor.services.path_service import PathService

    targets = set()
    locations = {
        row["label"]: Path(row["path"])
        for row in _rows(service / "service-row-ids.sqlite3", "library_locations")
    }
    for plan in plans:
        # Account-scoped public readers also ensure the standard workspace directories.
        paths = PathService(workspace_root=plan.account)
        directories = (
            paths.get_user_root(),
            paths.get_settings_dir(),
            paths.get_runtime_state_dir(),
            paths.get_workspace_dir(),
            paths.get_notebook_dir(),
            paths.get_logs_dir(),
            paths.get_workspace_feature_dir("co-writer"),
            paths.get_chat_feature_dir("chat"),
            paths.get_chat_feature_dir("deep_research"),
            paths.get_chat_feature_dir("_detached_exec"),
            paths.get_research_reports_dir(),
            paths.get_knowledge_bases_root(),
        )
        targets.update(path for path in directories if not path.exists())
        targets.update((plan.database, *plan.archives))
        if plan.parse.exists():
            targets.add(plan.parse)
        # Public verification opens the catalog even for already registered originals.
        if plan.materials:
            targets.add(plan.catalog)
            lock = plan.catalog.parent / "catalog.lock"
            if not lock.exists():
                targets.add(lock)
        for material in plan.materials.values():
            if material.source != material.destination:
                targets.update((material.source.parent, material.destination))
            for source, destination in material.products:
                targets.update((source, destination))
            if not material.saved and (not material.registered or material.passages):
                targets.add(locations.get(material.label, service / f"{material.label}.sqlite3"))
                if material.passages or material.label in locations:
                    targets.add(service / "service-row-ids.sqlite3")
    return targets


def _apply_plan(plan: Plan, account_id: str, service_data_root: Path) -> None:
    from deeptutor.access.account import account_context
    from deeptutor.services.rag.attachment_catalog import catalog, register_original

    try:
        with account_context(account_id):
            from deeptutor.multi_user.paths import get_account_path_service

            _require(
                get_account_path_service().workspace_root == plan.account,
                "account scope does not match selected data root",
            )
            registry = LibraryRegistry(service_data_root)
            for material in plan.materials.values():
                if material.source != material.destination:
                    material.destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(material.source), material.destination)
                for source, destination in material.products:
                    shutil.move(str(source), destination)
                with catalog() as db:
                    if material.registered:
                        db.execute(
                            "UPDATE documents SET original_path=? WHERE document_id=?",
                            (str(material.destination), material.identity),
                        )
                    else:
                        # Fix the planned library identity before the public writer uses it.
                        db.execute(
                            "INSERT OR IGNORE INTO libraries VALUES (?, ?, ?, '', ?)",
                            (
                                material.label,
                                account_id,
                                material.session,
                                json.dumps([account_id]),
                            ),
                        )
                        register_original(
                            db,
                            material.session,
                            material.identity,
                            material.filename,
                            material.mime,
                            material.destination.stat().st_size,
                            material.digest,
                            material.destination,
                        )
                    material.label = db.execute(
                        "SELECT library_id FROM documents WHERE document_id=?", (material.identity,)
                    ).fetchone()[0]
                    plan.documents[material.identity] = (material.label, material.destination)
                if not material.saved and (not material.registered or material.passages):
                    add_document(
                        registry, material.label, material.identity, False, material.passages, []
                    )
            if plan.parse.exists():
                with closing(sqlite3.connect(plan.parse)) as db, db:
                    for material in plan.materials.values():
                        if not material.passages:
                            continue
                        db.execute(
                            "UPDATE attachment_jobs SET snapshot=json_set(snapshot, '$.passage_count', ?) "
                            "WHERE session_id=? AND attachment_id=?",
                            (len(material.passages), material.session, material.identity),
                        )
                    db.execute("DROP TABLE IF EXISTS attachment_chunks")
            with closing(sqlite3.connect(plan.database)) as db, db:
                for table, column, identity, encoded in plan.updates:
                    db.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (encoded, identity))
            for archive, value in plan.archives.items():
                archive.write_text(json.dumps(value), encoding="utf-8")
            verify(plan, service_data_root)
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        ReadFailure,
        KeyError,
        TypeError,
        Unauthenticated,
        AccessError,
        OperationConflict,
    ) as error:
        raise MigrationError(
            "apply failed; restore backed-up files and delete manifest paths before restarting or retrying"
        ) from error


def migrate(
    data_root: Path,
    service_data_root: Path,
    backup_dir: Path,
    account_ids: Sequence[str],
    *,
    apply: bool = False,
    id_maps: Sequence[Path] = (),
    legacy_roots: Sequence[Path] = (),
    archives: Sequence[Path] = (),
) -> dict[str, int]:
    """Preflight all selected accounts, then back up only the planned write scope.

    All writers must stay stopped until verification ends. After any apply failure,
    restore backup files and remove manifest paths; do not retry partial migration.
    """
    roots = {"backend": data_root, "service": service_data_root}
    for root in roots.values():
        _safe_tree(root)
    _require(
        not data_root.is_relative_to(service_data_root)
        and not service_data_root.is_relative_to(data_root),
        "input trees must be separate",
    )
    _canonical(backup_dir)
    _require(
        all(
            not backup_dir.is_relative_to(root) and not root.is_relative_to(backup_dir)
            for root in roots.values()
        ),
        "backup must be outside input trees",
    )
    _require(
        not backup_dir.exists() or (backup_dir.is_dir() and not any(backup_dir.iterdir())),
        "backup must be a new empty directory",
    )
    _require(
        bool(account_ids) and len(set(account_ids)) == len(account_ids),
        "supply distinct account IDs",
    )
    accounts = {
        owner: data_root if owner == "local-admin" else data_root / "users" / owner
        for owner in account_ids
    }
    supplied = {owner: {"legacy": [], "archives": []} for owner in account_ids}
    for kind, paths in (("legacy", legacy_roots), ("archives", archives)):
        for path in paths:
            _canonical(path)
            owners = [owner for owner, account in accounts.items() if path.is_relative_to(account)]
            _require(bool(owners), "explicit input outside selected accounts")
            owner = max(owners, key=lambda owner: len(accounts[owner].parts))
            supplied[owner][kind].append(path)
    plans = [
        _prepare(
            data_root,
            owner,
            service_data_root,
            list(id_maps),
            supplied[owner]["legacy"],
            supplied[owner]["archives"],
        )
        for owner in account_ids
    ]
    identities = [m.identity for plan in plans for m in plan.materials.values()]
    _require(len(identities) == len(set(identities)), "attachment ID belongs to multiple accounts")
    # Account readers may upgrade old records. Never call them before the backup.
    account_registry = data_root / "system/auth/users.json"
    account_rows = _json(account_registry.read_bytes())
    for owner, plan in zip(account_ids, plans, strict=True):
        records = [
            row for row in account_rows.values() if isinstance(row, dict) and row.get("id") == owner
        ]
        _require(
            len(records) == 1 and not records[0].get("disabled"),
            "selected account is missing, disabled or ambiguous",
        )
        expected = data_root if records[0].get("role") == "admin" else data_root / "users" / owner
        _require(expected == plan.account, "account scope does not match selected data root")
    files: set[Path] = set()
    created: set[Path] = set()
    targets = _backup_scope(plans, service_data_root)
    targets.add(account_registry)
    if not account_registry.with_suffix(".json.lock").exists():
        targets.add(account_registry.with_suffix(".json.lock"))
    for target in targets:
        if target.exists():
            if target.is_dir():
                files.update(p for p in target.rglob("*") if p.is_file())
            else:
                files.add(target)
        else:
            while not target.parent.exists():
                target = target.parent
            created.add(target)
    created = {p for p in created if not any(a in created for a in p.parents)}
    manifest = {
        name: sorted(str(p.relative_to(root)) for p in created if p.is_relative_to(root))
        for name, root in roots.items()
    }
    encoded_manifest = json.dumps(manifest, indent=2) + "\n"
    counts = Counter()
    for plan in plans:
        counts.update(plan.counts)
    result = dict(counts)
    result.update(
        accounts=len(plans),
        backup_files=len(files),
        backup_bytes=sum(p.stat().st_size for p in files),
        new_paths=len(created),
    )
    if not apply:
        return result
    from deeptutor.multi_user import paths

    _require(
        paths.ADMIN_WORKSPACE_ROOT == data_root,
        "set DEEPTUTOR_HOME to the parent of data-root before starting Python",
    )
    ancestor = backup_dir
    while not ancestor.exists():
        ancestor = ancestor.parent
    required = result["backup_bytes"] + len(encoded_manifest.encode("utf-8"))
    _require(
        shutil.disk_usage(ancestor).free * 10 >= required * 11,
        "insufficient backup space (requires backup bytes plus 10% headroom)",
    )
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    for name in roots:
        (backup_dir / name).mkdir()
    (backup_dir / "new-paths.json").write_text(encoded_manifest, encoding="utf-8")
    for source in sorted(files):
        name = "backend" if source.is_relative_to(data_root) else "service"
        destination = backup_dir / name / source.relative_to(roots[name])
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    for owner, plan in zip(account_ids, plans, strict=True):
        _apply_plan(plan, owner, service_data_root)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Offline selected-account attachment and passage migration. Default: read-only counts. "
            "--apply requires ALL backend and search-service writers STOPPED until verification ends. "
            "Any apply failure requires restoring backup files and deleting new-paths.json paths."
        )
    )
    for name in ("data-root", "service-data-root", "backup-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--account-id", required=True, action="append")
    parser.add_argument("--id-map", type=Path, action="append", default=[])
    parser.add_argument("--legacy-attachment-root", type=Path, action="append", default=[])
    parser.add_argument("--archive", type=Path, action="append", default=[])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = migrate(
            args.data_root,
            args.service_data_root,
            args.backup_dir,
            args.account_id,
            apply=args.apply,
            id_maps=args.id_map,
            legacy_roots=args.legacy_attachment_root,
            archives=args.archive,
        )
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        KeyError,
        TypeError,
        IndexError,
        ReadFailure,
    ) as error:
        message = str(error) if isinstance(error, MigrationError) else "unsafe or unsupported input"
        print(f"attachment migration refused: {message}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
