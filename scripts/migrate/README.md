# One-off migrations

## Private conversation-reference inventory

This standalone read-only tool builds a versioned, private input inventory for a
later one-account attachment and reference migration. It does not change session
registrations or perform the document-key mapping performed by the separate
registered-reference migration. Use only synthetic fixtures during development.
The manifest must explicitly name the account root, session database, evidence
attachment catalog, attachment parse database, each legacy attachment root and
each legacy JSON archive:

```bash
python -m scripts.migrate.library_reference_inventory \
  --manifest /absolute/synthetic/account/reference-inventory-input.json
```

The input format is `gradus-reference-inventory-input`, version 1. Paths must
be canonical absolute paths confined to the explicitly selected `account_root`;
each attachment root and archive also names its workspace scope (empty for the
default scope). All listed files are checked for type, symlinks and hard links
before any database or archive metadata is read. SQLite inputs use read-only,
immutable connections. The report includes stored document, passage and
attachment references with their locations, catalog ownership rows,
`attachment_copies(session_id, attachment_id, library_ref)` decisions,
`attachment_parses(session_id, attachment_id, state)` parse state, legacy
attachment passage identities (`attachment:<id>:<page_index>:<ordinal>`),
archive coverage and explicitly scoped original-file candidates. Archive
message `attachments` are inventoried by session, attachment ID, filename and
URL; a recognized URL session is reported separately with whether it matches
the archive session. Message bodies and attachment contents are never emitted.
`attachment_parses` records whether an attachment parse is pending or complete;
this inventory reports the recorded state but does not migrate it, so the
report includes `attachment_parse_state_is_inventoried_not_migrated` as an
explicit blocker. Repeated
stored references remain separate rows. The report is sensitive and may contain
identifiers, paths and content digests; keep it private and out of source control.
The command prints no message text or passage text and always sets
`full_migration_ready=false`.

This inventory is a migration input, not proof that every historical store has
been supplied. The operator must explicitly include retired workspace roots and
all legacy archives; current workspace discovery is not used. Missing original
files, an incomplete legacy-to-service passage map, service-side snapshot
validity, authorization, shared-library history, notebooks, learning/course
stores, reading positions, figure references and other unlisted persistence
remain outside its claims. It never calls the attachment catalog service
entrypoints, OCR, the library search service, a model, or any write/apply/
rollback path. It does not replace or alter registered-document migration
logic. Keep its output private and delete the tool and tests after the approved
reference migration and rollback period have ended.

## Private learning-trait prefill

Use only a separately supplied private JSON file. Keep that file outside the
repository. Its first-line deletion condition is recorded in the importer:
delete it after production prefill is complete and the rollback period has
passed. This importer does not supply, infer or contain any student traits.

The JSON document has an `entries` list. Each entry supplies the target
`user_id`, `requires_external_consent`, `consent`, and one `trait` object using
the `TraitInput` format in `deeptutor/learning/trait_store.py`. Set
`requires_external_consent` when the evidence is mainly from another platform's
export; that entry is refused unless `consent` is explicitly `true`. Entries
that do not require consent may set it to `false`. No contact or consent
inference is performed. Malformed entries are rejected as a whole.

Run with the backend Python environment:

```bash
python scripts/migrate/prefill_learning_traits.py \
  --input /absolute/path/to/private-prefill.json
```

The default is a private-input-only `--dry-run`: it validates and counts entries
without opening any learning database. It does not print the input path, student
IDs, trait text, or evidence. To apply, provide a second private JSON file
mapping only the intended student IDs to their account roots:

```json
{
  "student-id": "/absolute/path/to/account-root"
}
```

The map is explicit and only those roots are opened; it is never printed. Review
dry-run counts and the root map, back up first, and rehearse only on a synthetic
fixture or a separately prepared data copy. Production execution requires
project-owner confirmation. To write:

```bash
python scripts/migrate/prefill_learning_traits.py \
  --input /absolute/path/to/private-prefill.json \
  --root-map /absolute/path/to/private-root-map.json \
  --owner-approved \
  --apply
```

Writes go through `TraitStore.create`; the tool does not write SQL. The store's
student-deletion evidence blacklist is checked atomically, so deleted prefill
evidence is not restored. Exact existing entries are counted and skipped on
repeat runs. No workspace field is read or written. Keep the input private and
remove it only after production prefill and the rollback period are complete.
`--owner-approved` is an explicit operator acknowledgement, not proof of
approval; obtain project-owner confirmation before using `--apply`. The root
map must list exactly the valid input students, and each root must equal the
configured account root for its ID; mismatches and duplicate roots are refused.

## Read-only registered-reference preflight

Run the independent read-only registration preflight with an explicitly supplied JSON
inventory:

```bash
python -m scripts.migrate.library_reference_preflight \
  --inventory /absolute/path/to/reference-inventory.json
```

The inventory is a JSON object with a `sources` list. Each source must supply
unique `source_id`, `kind`, `library_label`, a unique canonical absolute
`metadata_file`, and unique `document_keys` containing registered relative paths
or opaque document ids. Duplicate JSON object keys are rejected at every nesting
level. Each metadata registry must have unique paths and document ids, and ids
must not collide across the listed libraries. For example:

```json
{
  "sources": [
    {
      "source_id": "synthetic-reading-positions",
      "kind": "synthetic-reference-inventory",
      "library_label": "synthetic-library",
      "metadata_file": "/absolute/synthetic/library/metadata.json",
      "document_keys": ["folder/book.pdf"]
    }
  ]
}
```

This only checks supplied references against existing backend metadata via its
read-only registry readers. It rejects absent or ambiguous ids, malformed
registrations, symbolic links, and changes observed during the preflight. It does
not discover data, allocate or infer ids, read service stores, inspect passage ids,
verify permissions or file availability, rewrite data, or provide backup, apply,
rollback, or adapters. Output always includes `full_migration_ready=false`: this
limited inventory check is not evidence that a complete migration is ready.

Delete the preflight script and its dedicated tests when the approved attachment
and reference migration is complete and its rollback period has ended.

## Remove the obsolete point-learning migration registry

Back up first, rehearse on a staging copy of the data, and obtain the project
owner's confirmation before running in production. Stop backend writers for
the cleanup. Use the backend Python environment and the deployment's
`DEEPTUTOR_HOME` to select its runtime home:

```bash
python scripts/migrate/drop_point_learning_legacy_migrations.py
python scripts/migrate/drop_point_learning_legacy_migrations.py --dry-run
python scripts/migrate/drop_point_learning_legacy_migrations.py --apply
```

The default preview opens learning databases read-only. Discovery uses existing
account directories and workspace catalogs, including archived workspaces;
it does not scan the data tree recursively or initialize missing stores.
Each physical database is processed once. Output contains only anonymous
database numbers, table presence, row counts and totals. `--apply` drops only
`point_learning_legacy_migrations`, in one transaction per database; all other
tables and their rows are left untouched. Repeating after removal reports zero
rows. Restore the backup if rollback is needed.

## Remove obsolete learning-path keys

Back up first, rehearse on a staging copy of the data, and obtain the project
owner's confirmation before running in production. Stop backend writers for
the cleanup. Use the backend Python environment and the deployment's
`DEEPTUTOR_HOME` to select its runtime home:

```bash
python scripts/migrate/drop_legacy_learning_path_keys.py
python scripts/migrate/drop_legacy_learning_path_keys.py --dry-run
python scripts/migrate/drop_legacy_learning_path_keys.py --apply
```

The default preview opens learning databases read-only. Discovery uses existing
account directories and workspace catalogs, including archived workspaces;
it does not scan the data tree recursively or initialize missing stores.
Each physical database is processed once. Output contains only anonymous
database numbers, changed-path counts, and counts by removed key name; it never
prints values, path ids or users. The script removes every key not recognized
by the current model at a model level, not only the four previously known
legacy keys. A path is rewritten only when it contains such a key. Rewriting
uses `PathRepository`, increments that path's revision by one and sets
`updated_at` to the migration time. Invalid JSON rows are skipped and counted.

Before running in production, run the preview and report the per-database
statistics to the Lead. `--apply` prints the same statistics and runs one
transaction per database. A second `--apply` reports zero changed paths.
Restore the backup if rollback is needed.

## Import library vectors

### Private, offline ID-map export

After a finished import, stop **all** backend, service and migration writers for the
entire export. Use the service Python environment and explicitly selected offline
inputs; do not run against live stores:

```bash
python scripts/migrate/import_library_vectors.py \
  --version-dir PATH_TO_ORIGINAL_PUBLISHED_VERSION \
  --store-root SERVICE_DATA_DIRECTORY \
  --library-id ORIGINAL_LIBRARY_LABEL \
  --export-id-map PRIVATE_DIRECTORY/new-id-map.json
```

This mode is mutually exclusive with `--dry-run` and rejects
`--refresh-search-terms`. It never invokes import, relocation, initialization,
recovery, ID allocation or backend code. It only reads the three selected input
databases and writes one **new private output file**, outside both input trees.
The output directory must already exist and should be accessible only to the
operator. The file is mode `0600`, fsynced, and atomically hard-linked into place
without replacement. Filesystems without hard-link support fail rather than use
a non-atomic fallback. Errors contain no paths, identifiers or tracebacks.
An I/O failure after publication can leave a complete output even if the command
reports failure; inspect it privately and choose a fresh filename, never overwrite.

The private JSON format is `gradus-private-library-id-map`, `version: 1`:

- `library_label` is the **original import label**, not a current destination label.
- Each `mappings` item has `entity_kind` (`document` or `passage`), `old_id` and
  `new_id`. The lookup key is the triple `(library_label, entity_kind, old_id)`;
  bare old IDs are not globally unique. New IDs are read from the persisted
  service catalog, never calculated from UUIDs, paths or names.
- `source_schema_version` and `target_schema_version` describe verified schemas.
  This limited exporter supports source schema 0 or the current service schema,
  the identical target version, and the existing unversioned catalog
  (`user_version=0`). The importer preserves an existing full-text database's
  version, so a migrated legacy target can still report 0; export never updates
  or invents a schema version.
  Legacy passage keys use the importer's existing legacy-key semantics when the
  source has no passage table; an existing passage table is authoritative.
- `snapshots_sha256` binds the exact bytes of `source`, `target` and `catalog`.
  `verification_sha256` hashes their sorted JSON object (Python `json.dumps`
  defaults, UTF-8). This is a snapshot-set identifier, **not** a fabricated
  publication generation or proof of authenticity. The existing import marker
  has no generation; these digests provide the equivalent exact-snapshot check.
- `full_migration_ready` is always `false`.

The exporter checks database integrity, the completion marker, schema versions,
absence of staged imports/journals/unresolved moves/alternate catalog locations,
mapping uniqueness and exact coverage, original chunk rows, and target document,
passage, ownership and content-fingerprint consistency. Each document mapping
must have at least one passage whose persisted mapping independently confirms
the source-to-target document ownership; documents with no passages are refused
because their mapping cannot be independently established. A truly empty
library with no documents and no passages remains valid. It hashes and compares
input file identities and bytes again immediately before publication. Offline
operation is mandatory: this check does not lock out arbitrary concurrent writers
or protect against a writer starting after the final check.

Missing/stale/ambiguous mappings, deduplicated source rows, deleted or moved
entities, later service additions, unknown schemas and observed input changes
are refused. No partial map or guessed replacement is exported. Even an empty
map requires a completed import and matching empty source and target.
Any subsequent change to any of the three databases invalidates this export,
including catalog changes for other libraries. The output contains sensitive
legacy identifiers (possibly paths); do not log, publish or commit it.

This is service-side migration tooling, **not a registered cross-program
contract**. There is no HTTP interface or backend consumer, and it does not check
backend registrations, attachments, permissions or reference completeness.
Before backend consumption, the owners must register and approve the shared
format, original-label lookup scope, exact snapshot validation, missing/ambiguous
reference handling and invalidation rules. Do not treat this file alone as
authorization to rewrite references. Delete this export mode and its tests when
the approved reference migration and rollback period have ended.

### Vector import

Run the format-2 dense vector import with the service Python environment:

```bash
python scripts/migrate/import_library_vectors.py \
  --version-dir PATH_TO_PUBLISHED_VERSION \
  --store-root SERVICE_DATA_DIRECTORY \
  --library-id OPAQUE_LIBRARY_LABEL \
  --dry-run
```

Remove `--dry-run` only after reviewing the matched-row count. The export manifest must match the current full-text snapshot: legacy exports do not carry individual passage fingerprints. The importer first copies the version's `fulltext_index.sqlite3` into the service data directory as `LABEL.sqlite3` and imports into that copy; the backend's version directory, its full-text database and the export files are never written. The service container mounts only its own data directory, so it could not open a path inside the backend's library tree. The whole import runs on a staged copy, `LABEL.sqlite3.partial`, which the service never loads; only the finished copy is renamed to `LABEL.sqlite3`, so a run killed half way leaves nothing for the service to serve, and the next run discards the staged copy, reports `interrupted_copy`, and starts the copy again. The record that an import of a label finished is written only after the rename, so documents the version gained after an interrupted run are converted like the others. The importer compares the database and its `-wal`/`-journal` before and after reading them and refuses a library that changed meanwhile; the backend must stay stopped for the whole migration. A location an earlier in-place import recorded for the label is removed after the rename. If the import is rejected, the staged copy is deleted, so a fixed version is copied afresh.

The copy takes the database and any non-empty `-wal` or `-journal` beside it byte for byte, checks that none of them changed meanwhile, and lets SQLite apply the log to the copy, which ends in rollback-journal mode. The backend's files are only read, so a read-only mount is enough, and a log that was never merged is not lost. A dry run reads a rollback-journal database without logs in place; any other is snapshotted the same way into a temporary directory outside both data directories, which needs room for it.

The import can be rerun safely. Once a label was imported, a document or passage id that is not in its old-to-new map is one the service gave a later upload; it keeps its id. Use the same service data directory when starting the service.

Identical passages (same document key, locator kind, page index, section and content)
are merged on the staged copy before the service opens it. The lowest `chunks.id` is kept;
the other chunk rows and their associated indexes are removed. Each library's
`duplicates_removed` reports only the removed count, and dry-run passage and vector counts
use the same retained rows without writing anything. The full original snapshot is still
checked against the dense export fingerprint before merging.

If an older importer already published a store whose duplicates brought legacy ids back,
both a dry run and a real rerun refuse it with an instruction to restore the service data
directory from the backup and rerun. This also applies when the backend registry was
already backfilled. The script does not attempt to distinguish migration debris from
later service writes or repair the published store.

A version without `bge_m3.numpy.manifest.json` imports keyword-only, as an empty export does.

`--refresh-search-terms` also re-tokenizes every passage's full-text terms in the copy. Earlier releases stored each term once per passage, so BM25 ranked them without term frequency; only the rows whose terms change are rewritten, and repeating is a no-op. A dry run counts the rows it would change.

For each legacy document and passage id, the importer derives a UUIDv5 from a fixed namespace and the library label, id kind, and old id. The service catalog stores the old-to-new mapping per library for migration scripts that update references; this mapping is not part of the HTTP API. Re-running the import produces the same ids. A dry run reports planned renumbering and writes neither the service tables nor the mapping.

When no legacy vector matches a current passage, the import writes no vector
parameters, so the library stays keyword-only and reports a missing dense index.

A legacy database without per-document settings turns vectors on only for the
documents that have legacy vector rows; the others stay keyword-only.

Backfill the matching backend registry only after importing a library:

```bash
python scripts/migrate/backfill_library_registry.py \
  --store-root SERVICE_DATA_DIRECTORY \
  --library-id OPAQUE_LIBRARY_LABEL \
  --metadata BACKEND_LIBRARY_DIRECTORY/metadata.json \
  --dry-run
```

The metadata path is the backend library that owns the imported service label.
The script reads document ids from the importer's old-to-new map and uses each
old document key as the backend-relative path. Review the printed JSON, then
repeat without `--dry-run`. A byte-for-byte sidecar backup is kept beside the
metadata file; `--restore --metadata BACKEND_LIBRARY_DIRECTORY/metadata.json`
restores it. Repeating the write is safe, and a failed metadata publication can
be retried without changing the backup.

Copy the parse artefacts only after the registry backfill:

```bash
python scripts/migrate/copy_parse_artifacts.py \
  --version-dir BACKEND_LIBRARY_DIRECTORY/version-IMPORTED \
  --dry-run
```

Review both planned files, their entry counts, unmapped paths, and the version
directory checksums. Repeat without `--dry-run` to copy the legacy files into
`BACKEND_LIBRARY_DIRECTORY/parse_artifacts/`; the script never edits the
published version. Run `--verify` afterwards to compare both target files
without writing.

## Every library at once

`migrate_all_libraries.py` runs the three steps above for every library under a backend data
directory: the public libraries in `knowledge_bases/` and each account's own in
`users/*/knowledge_bases/`. A library takes part when it has a `version-*` directory; its newest
published version is used. A library without a stored label gets one derived from its place
under the data directory, so every pass agrees on it.

```bash
python scripts/migrate/migrate_all_libraries.py \
  --data-dir BACKEND_DATA_DIRECTORY \
  --store-root SERVICE_DATA_DIRECTORY \
  --steps vectors [--refresh-search-terms] [--dry-run]
python scripts/migrate/migrate_all_libraries.py \
  --data-dir BACKEND_DATA_DIRECTORY \
  --store-root SERVICE_DATA_DIRECTORY \
  --steps registry,parse [--dry-run]
```

The `vectors` step needs the search service's Python environment and the other two the
backend's, so on a deployment the run is two passes, one in each image; where one environment
has both, `--steps` can be left out. A dry run writes nothing. In a dry run the registry and
parse steps of a library whose copy does not exist yet report `waits_for_vectors`; preview them
after the vectors pass.

Only a version whose `meta.json` reads `"state": "published"`, with no `.building.json`, is
used; a missing or unreadable publish record is refused, since it may be an interrupted build.

A library whose `metadata.json` already has its label and document registry is not imported
again, so a repeated run changes nothing and never renumbers documents added after the
migration. If its store is still where an earlier in-place import left it, the vectors step
copies that store into the service data directory as it is and drops the catalog location;
when the service has neither a copy nor a location for it, the library fails. A library or
account directory that cannot be read is reported as its own failed entry. A
library that fails is reported and the others go on. Each library prints one JSON line with its
opaque label, `public` or `user`, the counts of each step and, on failure, the step and the
error kind; file names, passage text and paths are never printed. The last line is a summary.
The exit code is 1 when any library failed. Operating steps, backup and rollback are in
[docs/deployment.md](../../docs/deployment.md#迁入资料库检索服务).

Delete the vector importer after the vector rollback period has ended and the legacy exports are no longer needed.
