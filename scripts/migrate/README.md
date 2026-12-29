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

Delete it after the vector rollback period has ended and the legacy exports are no longer needed.
