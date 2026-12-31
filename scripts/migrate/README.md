# One-off migrations

## Offline conversation attachments and passage references

`conversation_attachment_migration.py` migrates all explicitly named accounts
in one run. Repeat `--account-id` for every account; any account's preflight
failure stops the whole run before backup or migration writes.
It uses the current evidence catalog writer to create conversation libraries,
retains attachment document IDs, moves originals and recognized-page products,
and imports existing `attachment_chunks` through the service storage writer with
vectors disabled. It does not run OCR, models, embeddings, HTTP requests, account
discovery, or a resumable migration framework. The backend parse database stays
in place: recorded parse states and job snapshots are preserved; imported jobs
receive their service passage count. Short documents without stored chunks keep
their recognized-page files without being newly split.

The default is a read-only preview. `--apply` requires **the backend, search
service, and every other data writer stopped**, with SQLite WALs checkpointed
and removed by the operator beforehand. Keep them stopped until all checks pass.
Obtain project-owner approval before production changes and rehearse separately
on a staging data copy. Development tests use only synthetic data.

Preparation and order:

1. Use `library_reference_inventory.py` below to inventory all supplied historical
   attachment locations, parse records, archives, copies, and stored references.
   Inspect its private report before choosing inputs. Supply additional retired
   attachment directories with repeated `--legacy-attachment-root` and JSON
   archives with repeated `--archive`; both must be inside a selected account
   and are assigned to the most specific selected account root.
   This is not automatic discovery of retired workspaces.
2. Complete the registered-library/service import and export each required
   private ID map with `import_library_vectors.py --export-id-map` (see its help).
   Supply each export with `--id-map`. Keep exports private and outside the
   backend and service trees. A missing or ambiguous identity stops the entire
   preflight; no matching by title, filename, or similar content is performed.
3. Run `library_reference_migration.py` as documented below, first previewing,
   then applying with its separate backup. It handles registered `type="rag"`
   sources without passage fields and removes retired fields. It leaves
   attachment and passage source rows unchanged. Do not repeat that cleanup in
   this script. This prerequisite has its own rollback baseline; the complete
   attachment backup below represents the state **after** that prerequisite.
   Complete this prerequisite for every selected account.
4. Preview and apply `conversation_attachment_migration.py` using a fresh
   backup directory. Each script also accepts the current references produced
   by the other: the registered migration leaves migrated passage rows intact.

Example, with synthetic absolute paths (use the backend Python environment):

```bash
DEEPTUTOR_HOME=/absolute/synthetic/runtime \
python -m scripts.migrate.conversation_attachment_migration \
  --data-root /absolute/synthetic/runtime/data \
  --account-id synthetic-owner \
  --account-id synthetic-second-owner \
  --account-id synthetic-third-owner \
  --account-id synthetic-fourth-owner \
  --service-data-root /absolute/synthetic/search \
  --id-map /absolute/synthetic/private-map.json \
  --backup-dir /absolute/synthetic/attachment-backup
```

Add `--apply` to the same command after reviewing the preview. `DEEPTUTOR_HOME`
must be set before Python starts and must agree with `--data-root`; account
validation uses the backend's local account reader, not a network identity
service. `local-admin` selects the data root itself; other IDs select
`data/users/ACCOUNT`. The two built-in old locations are
`ACCOUNT/user/workspace/chat/attachments` and
`ACCOUNT/user/workspace/chat/chat/attachments`; explicit additional locations
use the same `SESSION/ATTACHMENT_FILENAME` layout. Archives use the inventoried
`{"sessions":[{"session_id":"…","messages":[…]}]}` layout. Message quote attachments
are unchanged. Sources in message metadata, message events, turn events, archive
sources and archive metadata are migrated; JSON encoded inside free text is not.
Nonempty retired workspace scopes must be resolved before the registered-reference
prerequisite; this command does not combine private workspace databases.

Preview output contains only integer counts, never filenames or text:
`conversations`, `attachments`, `message_attachments`, `source_references`,
`passage_references` count stored occurrences (including repeated event copies);
the corresponding `*_rewrites` count changed identities/rows.
`turn_point_passages` separately counts non-web
`tm_turn_points.materials[].chunk_ids` occurrences. These IDs use the supplied
passage maps or the attachment-passage mapping; already current IDs remain
unchanged. Each passage must resolve before any files are written.
Historical passage IDs that are neither mapped nor present in the service are
removed from references while document and page metadata are retained.
`stale_passages_messages` and `stale_passages_turn_events` count removed IDs by
location; `stale_passage_references_messages` and
`stale_passage_references_turn_events` count affected reference objects.
`mapped_passages_messages` and `mapped_passages_turn_events` count passage
identities changed through an ID map by location. These location-specific
counts are included in the rollout checklist.
`stale_turn_point_passages` counts removed IDs from turn-point materials.
Materials retain an empty `chunk_ids` list when all their passage IDs are stale.
An all-stale reference without a registered document identity still stops the
run. Maps are scoped by their exported library label when `kb_name` identifies
the library; unscoped references must resolve uniquely across supplied maps.
Only referenced ambiguous IDs stop the migration.
`source_identity` is a source category, not a document identity; it and the
material's `n`, `page`, and `title` stay unchanged. Materials whose
`source_identity` is `web` pass through untouched and count as
`turn_point_web_items`, not passage references.
`unregistered_attachment_events` counts unchanged attachment progress events
at the top level of `turn_events.metadata_json` without an attachment
registration, with or without `failure`. These events contain `attachment_id`,
`filename`, and `phase`, optionally `failure`, `request_id`, `session_id`, and
`unread_pages`. Registered events are migrated normally. Missing registrations
in `sources`, nested objects, or other locations still refuse the run.
These counters appear in both preview and apply output. `original_files`
and `original_bytes` describe originals to move, `parse_products` describes
recognized-page files, `indexed_passages` counts existing chunks to import, and
`backup_files` / `backup_bytes` estimate the actual existing files to copy,
deduplicated across accounts; `new_paths` counts entries in the new-path
manifest (a new directory covers its descendants). `accounts` counts selected
accounts. `cells_changed`
counts database JSON cells. Errors identify a table/row/JSON slot or opaque
attachment ID with a count, not document text or filenames.

Apply first copies each selected account's conversation database, existing parse
database, explicit JSON archives, attachment catalog and affected old attachment
directories to `BACKUP/backend`, preserving paths relative to `--data-root`.
The small shared `system/auth/users.json` is also backed up because the current
account reader may normalize older records during apply; preflight reads it
without invoking that writer.
Existing destination service libraries and the global row-ID database are copied
to `BACKUP/service` only when they will be written. Existing attachment catalogs
are included even when opened only by final verification, since their writer may
repair schema. Read-only service libraries, `knowledge_bases`, library originals,
other accounts and unrelated backend files are not copied. Saved library
originals are not moved or backed up.

`BACKUP/new-paths.json` lists paths absent before migration, grouped by
`backend` / `service` and relative to those roots: new attachment originals,
catalogs, locks and service attachment libraries. A listed new directory covers
everything created below it. Keep this private manifest with the backup.
Before creating the backup or copying anything, apply checks free space on the
backup partition for the estimated bytes plus the manifest and 10% headroom.
This is a backup-space check, not an estimate of space needed for new indexes
on the data partitions.

`--backup-dir` must be absent or a newly
created empty directory, outside both non-overlapping input trees. Symlinks,
hard links, nonempty SQLite `-wal` or `-journal` files, unfinished moves, and service libraries located
outside the backed-up service directory are refused. Originals are moved only
after every account's backup finishes.
The script does not write reverse commands, receipts, hard links, checkpoints,
or retry state. On any apply failure, **do not retry on partially migrated
data**: restore the backup files and delete the manifest's new paths first.

After writing, it rereads persisted data, checks the counts of message
attachments, sources, passage references, turn-point passages, web materials,
and unregistered progress events, and opens every attachment through
`resolve_attachment_original` and every passage through the same storage read
operation used by `lib.read.v1`. Original SHA-256 values must be unchanged; every
source passage must belong to its referenced document. Turn-point passages are
also opened individually, without adding document fields to planner materials.
One unresolved reference fails
the command and instructs the operator to restore. This is offline data
verification, not a substitute for online authorization checks or staging
rehearsal. Already saved library originals, metadata, and service contents are
not reimported or moved; historical `attachment_copies` decisions stay unchanged.
If a saved attachment still has old attachment chunk rows, its passage references
must have an explicit export mapping to the already indexed saved document.
The old chunk table is removed only after its rows have been accounted for.

Rollback, with **all writers still stopped**, copies backed-up files to their
original locations, then deletes new paths from the manifest. Use exactly the
same roots as apply and the corresponding private backup:

```bash
BACKUP=/absolute/synthetic/attachment-backup
DATA_ROOT=/absolute/synthetic/runtime/data
SERVICE_ROOT=/absolute/synthetic/search
cp -a "$BACKUP/backend/." "$DATA_ROOT/"
cp -a "$BACKUP/service/." "$SERVICE_ROOT/"
python3 - "$BACKUP" "$DATA_ROOT" "$SERVICE_ROOT" <<'PY'
import json
from pathlib import Path
import shutil
import sys

backup, backend, service = map(Path, sys.argv[1:])
manifest = json.loads((backup / "new-paths.json").read_text())
for name, root in (("backend", backend), ("service", service)):
    for relative in manifest[name]:
        path = root / relative
        if Path(relative).is_absolute() or ".." in Path(relative).parts or path == root:
            raise ValueError("Unsafe new-path manifest")
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
PY
```

Do not omit deletion: restoring only existing files leaves new catalogs and
indexes behind. Keep the backup until rollback is no longer needed.
Reverting the earlier registered-reference prerequisite is a separate
operation using its documented backup, while writers remain stopped.

Delete this script, its dedicated tests, its import-boundary exemption and
entrypoint registration when production migration is complete and the rollback
period has ended.

## Reading, metadata and academic document identities

**Stop the backend and all services before either preview or apply, and keep them
stopped until verification or rollback is finished.** Do not run against live
stores. `document_identity.py` is an offline, one-off migration; it never starts
OCR, parsing, models, or the search service. Delete it and its synthetic tests
after production migration is complete and the rollback period has ended.

The data root and every account in scope must be supplied explicitly. Shared
libraries are always included. Use repeated `--account-id` for ordinary accounts,
and `--admin-account-id` for administrators who use the shared data root.
The reading database is shared: if it contains an account not explicitly supplied,
the entire run refuses to proceed. Supply all its accounts together.

```bash
# Read-only preview; use the backend Python environment, from the repository root.
python -m scripts.migrate.document_identity \
  --data-root /absolute/synthetic/data --account-id synthetic-student \
  --admin-account-id synthetic-admin

# The backup directory must not exist, its parent must exist, and it must be
# outside (and not an ancestor of) the data root.
python -m scripts.migrate.document_identity \
  --data-root /absolute/synthetic/data --account-id synthetic-student \
  --admin-account-id synthetic-admin \
  --apply --backup-dir /absolute/synthetic/new-private-backup
```

The authoritative mapping is only each selected library's
`metadata.json.library_search_documents` (`document_id` and `path`), the registry
defined in `deeptutor/knowledge/document_registry.py`. No IDs are allocated.
Missing/ambiguous references abort the whole audit before any backup or data
write; errors identify the storage, library scope and number of unresolved
references, never text content. An unscoped historical reference must match exactly
one ID across the account's libraries and shared libraries. An opaque candidate
hash without a registry match is reported with library scope `<candidate>`, since
the old record contains no recoverable library/path.

The persistence inventory, checked against the parents of `5fcaeb59` and
`5a4e5b3b`, is:

| Store | Transformation |
|---|---|
| `system/reading/positions.sqlite3`, `reading_positions` | Map the document values and rename `document_key` to `document_id`; SQLite updates the composite primary key. Page, timestamp, size and digest stay unchanged. |
| Each library's `doc_meta.json` | Map object keys to IDs, retaining tags, weights' inputs and bibliographic/custom fields. Fill missing page measurements through `DocMetaPageCount.apply`. |
| `parse_artifacts/source_pages.json` | Map each page's `document_key` value, retaining the field name and physical-page metadata expected by today's reader. |
| `parse_artifacts/parse_signatures.json` | Map `documents` keys; digest, engine and parser signature stay unchanged. |
| `.library_search_service/p1b11d_tree_catalog.json` | Map document identity fields and identity-keyed metadata maps. |
| `.library_search_service/p1b11d_document_catalog_*.json` | Map outer/nested document identities and change the hashed filename to the ID-based filename. Existing destination files are refused. |
| Learning SQLite `tm_courses.books_json` | Replace `document_key` with `document_id`; old string-only entries become unresolved, ID-bearing bibliography entries. |
| Learning SQLite `mastery_paths.state_json` | Map file sources' `source_id`, bibliographies, selected sources' `metadata.documents`, and candidate references, including `metadata.course_draft_candidate`. Display `metadata.path` and labels stay unchanged. |
| Learning SQLite `mastery_topic_sources` | Map file rows' `external_id` and identity/candidate references in `metadata_json`. The row's `source_id` is a topic-source record ID, not a document ID, and stays unchanged. |
| Learning SQLite `mastery_events.payload_json` | Map sources and candidate references in saved material-change previews/history, including `affected_candidates`, so pending previews retain their checked/unchecked decisions. |
| Learning SQLite `tm_course_proposals.payload_json` | Map embedded bibliographies/source references without changing proposal state or ranking results. |
| Learning SQLite `tm_course_draft_versions.snapshot_json` | Apply the same source/reference conversion to every historical snapshot; do not change version numbers or revisions. |
| Learning SQLite `tm_course_draft_choices.candidate_id` | Replace the former library/path hash with the current document-ID hash, retaining checked state and timestamp. Whole-library candidate hashes and the first-build marker stay unchanged. |
| Learning SQLite `tm_answer_exposures` | Map nonempty document values and rename the column/unique constraint to `document_id`. Exercise-only rows with an empty document stay empty. |
| Learning SQLite `tm_events` | Rename/map payload `document_key`; upgrade `tm.learning_event.v5` to `tm.learning_event.v6`, whose material field is `document_id`. Other payloads and event fields stay unchanged. |

Learning files are located with `PathService`: beneath each selected account's
`user/workspace/learning/`, inspect `mastery/mastery.sqlite3`, the former
`mastery.sqlite3`, and `archive/.v1-migration-in-progress/mastery.sqlite3`.
The same shared administrator file is visited only once. No unknown directories,
session stores, attachment originals, retired question-bank tables or external
service databases are searched or changed. This is not the remaining attachment
and conversation migration.

Existing content-addressed parse caches and OCR work caches do not change names.
JEV question keys are hashes of question text, not candidate IDs, so
`tm_course_draft_jev` stays untouched. File-hash bookkeeping in `metadata.json`
and indexing-run records still describes raw-relative file paths and is not
converted. Process-local page, metadata and weight caches disappear when the
stopped processes restart.

Page measurements use existing physical-page records, exact signature-selected
`tm_blocks` parse-cache records, or the existing cheap PDF inspection. No
`doc_meta` entries are added or dropped; an unmeasurable missing count stays absent.
When the current source digest is known, stale parse records do not supply its count.
Valid existing counts remain unchanged. `DocMetaPageCount` owns digest and
text-layer lifecycle rules, including retaining user-set bibliography on a proven
source change.

Preview prints JSON lines with `storage`, `kind`, `before`, `after`, and `changed`.
`before` and `after` count stored entries/rows and must agree; `changed` counts
entries/rows with rewritten identities or measurements. The final line reports
the mode and number of files to replace. Schema-only column renames can change a
file even when `changed` is zero. Review every line and resolve every failure
before applying. Nonempty SQLite WAL/journal files are refused: stop all writers
and checkpoint the database with the deployment's normal offline procedure first.

Run it as the application user (uid/gid 1000 in the deployment images, for example
`docker run -u 1000:1000 ...`): replaced files keep their permission bits but are
owned by whoever runs the script.

Apply audits everything in memory, copies **all** files to be changed into the new
private backup directory with their data-root-relative layout, then publishes
temporary files by atomic replacement. It checks all SQLite table row counts;
collisions or count changes abort before publication. Publication is per file,
not a cross-file transaction. On any apply error, keep services stopped and
restore the backups; there is no reverse mode or interrupted-run recovery.
Already registered IDs are retained. After migration, run a fresh preview and
verify representative reads before restarting.

Rollback is a plain copy, with services still stopped:

```bash
cp -a /absolute/synthetic/new-private-backup/. /absolute/synthetic/data/
```

This restores original files byte-for-byte. ID-named per-document catalog caches
created by the migration may remain alongside the restored path-named caches;
remove just those new cache files (the names appear in the migration's reviewed
plan), or leave them unused by the old reader. Never remove source/parse files.
Backups may contain private academic data: do not publish or commit them.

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

## Offline registered-document references and retired fields

This is a **partial, one-account-at-a-time migration**, not authorization to run
on production or a claim that the full migration is ready. Use only synthetic
fixtures for local development. Deployment requires a separately approved
whole-data backup, staging-copy rehearsal and owner authorization.

```bash
python -m scripts.migrate.library_reference_migration \
  --data-root /absolute/synthetic/data \
  --account-id synthetic-owner \
  --inventory /absolute/synthetic/inventory.json \
  --backup-dir /absolute/synthetic/private-backup \
  --dry-run
```

Default mode is read-only. It does not initialize runtime homes, resolve an
ambient login, discover accounts recursively, read a search-service database,
allocate IDs or invoke a model. The explicitly selected account is read at
`data/users/ACCOUNT/user/chat_history.db`; `local-admin` explicitly selects
`data/user/chat_history.db`. These are the current `PathService` locations.
Deleted/archived session rows in that database are included; this is not
discovery of retired workspace directories or archive files.

Use the existing preflight inventory format, with `kind="library"` and
`source_id="ACCOUNT/LIBRARY_DIRECTORY_NAME"`. Each metadata path must be exactly
under the selected account's `knowledge_bases/LIBRARY/metadata.json`, its stored
label must match, and each old reference must be listed in `document_keys`.
The full registry must pass the existing uniqueness and ambiguity preflight.
The inventory and all stored JSON reject duplicate keys at every nesting level
and non-finite constants. Empty inventories are allowed for retired-field-only
cleanup, but do not exempt any reference encountered from validation.

Generate one `<account>-inventory.json` per account with
`python -m scripts.migrate.registered_reference_inventory --data-root /absolute/synthetic/data --account-id synthetic-owner --output-dir /absolute/synthetic/inventories`
(repeat `--account-id` as needed): the output directory must already exist outside
the data tree, existing files are refused, and only counts are printed in account
argument order; all registered paths are included, unregistered libraries are
skipped and counted, and metadata is never written or conversation databases read.

Supported changes, all in the same account database publication:

- In `messages.metadata_json.sources`, `messages.events_json[*].metadata.sources`
  and `turn_events.metadata_json.sources`, convert `type="rag"` rows from
  `document_key` to `document_id` using the already persisted backend registration.
  Both fields together, missing/unlisted/ambiguous identities or a mismatched
  library refuse the entire run. Existing `document_id` rows are checked against
  their own library registration. Filenames, titles, pages and citation numbers
  remain display/location metadata and are not used to invent an ID.
- Remove `preferences_json.partner_group_references` only for JSON `null`, `""`,
  `[]` or `{}`. Non-empty values, `false` and `0` refuse the entire run.
- Remove independent `role="user"` packets marked `_lesson_packet=true` from
  `metadata_json.model_turn.messages` (version 1). **Do not delete the containing
  SQL message or its displayed answer.** Other marker values/locations, packets
  participating in a tool exchange, unsupported references inside removed packets
  or turn-level fields, or an invalid original or resulting model protocol refuse
  the run. Original-protocol validation removes only the retired marker, not its
  message, so strict replay validation can still check the complete exchange.

An unqualified library name means the selected account's library only; a user's
`user:kb:NAME` and the explicit admin store's `admin:kb:NAME` have the same
respective scope. Foreign-account, shared/admin-library references in a student
database and retired workspace scopes are refused, never resolved by basename.
No grant is inferred from an inventory. This local ownership check is not an
offline substitute for Casdoor shared-access authorization.

The preview validates SQLite integrity and foreign keys and builds the result
in memory. It opens the input with `mode=ro&immutable=1`; any `-wal`, `-shm` or
`-journal` requires a separate, operator-controlled shutdown/checkpoint first.
It does not checkpoint or repair inputs. It counts actual target reference rows
again after rewriting, separately from the source count. Counts are **stored
occurrences**, including separate preview/full-trace copies, not unique documents.
Unsupported references in the scanned JSON abort rather than being silently
passed through, except that message `attachments_json` and entire source rows
carrying attachment identities or passage fields (`chunk_id`, `chunkId`,
`chunk_ids`, `passage_id`, `passage_ids`) pass through unchanged. Those rows belong
to `conversation_attachment_migration`, not this registered-document migration.
The same delegation preserves `tm_turn_points` metadata and top-level attachment
progress metadata in `turn_events` (`attachment_id`, `filename`, `phase`, with
optional `failure`, `request_id`, `session_id`, and `unread_pages`).
`type="workspace_item"` source rows are generated workspace files; both
migrations preserve them unchanged and exclude them from reference counts.
Workspace items and attachment progress events are excluded from this script's
registered-reference counters; passage and attachment validity is not claimed
for delegated attachment rows. Other unsupported reference locations still
refuse the run. The complete inventory's account, library kind and path ownership
are checked before reading any metadata. Preflight also checks that every listed
metadata path is a regular, single-link file before reading the first one, and
rechecks these constraints at each read. Non-finite numbers, including exponent
overflow, are refused on input and cannot be serialized. String contents,
including model tool arguments, are not parsed as additional JSON or rewritten as
free text.

After reviewing a preview, `--apply --offline` acknowledges that **all** backend,
service and migration writers remain stopped. Before publishing, a new private
directory receives mode-0600 `before.sqlite3`, `after.sqlite3` and `receipt.json`.
The mode-0700 directory must be outside the backend input tree. The receipt
binds the explicit account/database path, inventory and metadata digests, both
database digests and counts. Complete backup files are fsynced and hard-linked
without replacement; filesystems without hard links fail closed.
The receipt uses version 2: version-1 receipts are refused for both continuation
and reversal because they do not attest to the current reference audit. They
must not be upgraded by editing their version; keep them for operator review.
The backup directory's parent is fsynced before publishing backup files.
The target database is staged in its own directory, fsynced, atomically replaced
and its directory fsynced; permission bits and ownership are preserved. Original
files, metadata, service stores, other accounts and unrelated SQL rows are not
modified. This requires memory for database snapshots and disk for both backups
and the staged output.

Repeat the same command and backup directory to resume an interrupted run.
Existing backup files must match byte-for-byte and are never overwritten.
An interruption after writing a temporary file but before its hard link leaves
a private, single-link staging file. Preview compares its complete bytes with
the newly audited before/after snapshots or expected receipt without modifying
it. Apply removes such files only after every staging file has been verified,
fsyncs the directory, and republishes the verified data.
An interrupted hard-link publication may leave one private temporary alias
of a backup file. Preview verifies its inode/link relationship without changing
it; apply removes that alias only after verifying the expected snapshot bytes
or the complete receipt and its bound snapshots, then fsyncs the directory.
Unexplained links, unrelated temporary files and damaged snapshots refuse recovery.
An interruption before a complete receipt leaves the original DB untouched;
after a receipt, the current DB must exactly equal its before or after state.
Repeating at the target state does nothing. Reuse neither this directory for
another migration nor any partial backup belonging to different inputs.

```bash
# Preview restoration, then restore the exact original bytes:
python -m scripts.migrate.library_reference_migration \
  --data-root /absolute/synthetic/data --account-id synthetic-owner \
  --inventory /absolute/synthetic/inventory.json \
  --backup-dir /absolute/synthetic/private-backup --reverse --dry-run
python -m scripts.migrate.library_reference_migration \
  --data-root /absolute/synthetic/data --account-id synthetic-owner \
  --inventory /absolute/synthetic/inventory.json \
  --backup-dir /absolute/synthetic/private-backup --reverse --offline
```

Reverse uses the same receipt and refuses any later database edits, damaged
backups, changed registry/inventory or account mismatch; it does not merge new
messages or guess an inverse mapping. Failure after atomic publication can mean
the complete target is already present; rerun to verify the receipt. The
byte/digest checks detect observed changes, not an arbitrary writer starting
after the last check. **Offline operation is mandatory.** Backups contain private
conversation content; never publish, log or commit them. CLI output contains
only modes, counts and booleans; errors contain neither identifiers nor paths.
Output always retains `full_migration_ready=false`.

### Remaining migration boundaries

- The service-side private ID-map export below is **not yet a registered backend
  consumption contract**. This script deliberately does not consume it. Backend
  registration backfill must already have persisted authoritative document IDs.
  Passage/chunk fields are refused, including on otherwise valid book rows.
  Before adding passage migration, the owners must approve original-label and
  entity-kind lookup scope, a read-only exact-snapshot/current-generation
  verification mechanism, and a trusted passage-to-document correspondence.
  The export's self-contained digest is not proof of current service state or
  authorization; the backend must not verify it by opening the service catalog.
- Attachment originals, parsed texts, attachment-library registration and
  ownership conflicts need a coordinated evidence-owned migration and inverse.
  Any non-empty `attachments_json` or known attachment citation aborts this
  limited script. It neither creates libraries nor moves originals nor writes
  parsed passages to the service.
- Retired workspace storage, v1 JSON archives/grouped-source shapes, raw-log
  archives, notebooks, learning/course stores, reading positions, figure metadata
  and other persisted reference formats are not covered here. They need explicit
  enumeration, account binding, format-specific readers and coordinated backup
  before complete reference-count/openability claims can be made. Unsupported
  shapes encountered in the selected session JSON are refused.
- This implementation is **not** a full-data migration or a staging-copy
  rehearsal. Current library membership does not independently establish
  historical foreign-account/shared authorization.

Delete this script and its synthetic tests only after the approved complete
reference migration and rollback period have ended.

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
absence of staged imports/pending journals/unresolved moves/alternate catalog locations,
mapping uniqueness and exact coverage, original chunk rows, and target document,
passage, ownership and content-fingerprint consistency. The source may use WAL
mode and have shared-memory files or empty WAL/rollback journals, just as for
import; non-empty WAL or rollback journals are refused. Target and catalog
databases must remain in rollback mode without any journal or shared-memory files.
All databases are opened read-only with `immutable=1`, without creating sidecars.
Source chunks are compared after the importer's exact-duplicate reduction:
only the minimum `id` for each identical `(document_key, locator_kind,
page_index, section, content)` is retained. Repeated legacy passage IDs from
those duplicates appear only once in the map. Existing passage metadata is
checked for the retained rows; unrelated passage metadata is still refused.
Each document mapping must have at least one passage whose persisted mapping independently confirms
the source-to-target document ownership; documents with no passages are refused
because their mapping cannot be independently established. A truly empty
library with no documents and no passages remains valid. It hashes and compares
input file identities and bytes again immediately before publication. Offline
operation is mandatory: this check does not lock out arbitrary concurrent writers
or protect against a writer starting after the final check.

Missing/stale/ambiguous mappings, differences beyond exact-duplicate reduction,
deleted or moved entities, later service additions, unknown schemas and observed input changes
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
