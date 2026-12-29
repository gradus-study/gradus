# One-off migrations

Run the format-2 dense vector import with the service Python environment:

```bash
python scripts/migrate/import_library_vectors.py \
  --version-dir PATH_TO_PUBLISHED_VERSION \
  --store-root SERVICE_DATA_DIRECTORY \
  --library-id OPAQUE_LIBRARY_LABEL \
  --dry-run
```

Remove `--dry-run` only after reviewing the matched-row count. The export manifest must match the current full-text snapshot: legacy exports do not carry individual passage fingerprints. The importer preserves the full-text tables, keeps the export files, and can be rerun safely. It records the label's database location in the service catalog so startup can discover the imported library. Use the same service data directory when starting the service.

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

Delete the vector importer after the vector rollback period has ended and the legacy exports are no longer needed.
