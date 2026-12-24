# Dialogue retrieval fixtures

Fixture sets are synthetic JSON inputs for controlled dialogue experiments. Configure an
arm with `"retrieval": "fixture"` and a simple `"fixture_set"` name; the service reads
`<TM_DIALOGUE_FIXTURE_DIR>/<fixture_set>.json`. If the environment variable is unset, the
runtime default is `plugin/runtime/fixtures/dialogue` (inside the application package).

Each file contains ordered scenarios. The first scenario whose `match` list contains a
case-insensitive substring of the session's first student message supplies its `sources`
for every turn. A miss supplies no sources. Keep all text synthetic; do not copy textbook
material into this directory.
