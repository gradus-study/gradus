# Library search golden

This is the retrieval baseline before moving search into a service. The corpus
has two shared libraries (one with a native format-2 dense index), one own
library, five invented documents and 200 passages. Chinese and English passages
include duplicate text in the two own documents.

Install the service requirements into a separate CPython 3.14 environment and set
`LIBRARY_SEARCH_TEST_PYTHON` to that environment's Python executable, then run
`python -m pytest -q tests/fixtures/library_search_golden`. See
[local development](../../../docs/development.md#测试).
Missing service setup fails explicitly rather than skipping.
The JSON files remain the pre-migration reference and ordinary tests never rewrite
them. `generate.py` retains the original capture implementation and synthetic lane
model; its local retrieval path requires the pre-migration implementation.

Each scenario JSON stores ordered source passage IDs and scores, the original
dense question, every observed keyword query with language lane, document
weights, document scope, limit and AND/OR hits, locator reservations,
discipline/backfill traces, fusion inputs/results and the exact rerank
query/documents. `corpus.json` stores the synthetic SQLite rows and original
SQ8 data used to seed the service tests. Keyword and fusion traces use database
row IDs, as production does; returned sources use stable public passage IDs.
Independent concurrent keyword/rerank calls are sorted for serialization;
order inside each call is preserved. Score comparisons allow an absolute
difference of at most `1e-6`; IDs and ordering are exact.

The backend tests restore the frozen legacy full-text rows and SQ8 arrays,
then invoke `scripts/migrate/import_library_vectors.py` with the service
interpreter. Keyword-only libraries use a zero-row vector export, which imports
their text and identities without creating dense parameters.
Each assertion has its own opaque library label. All imports finish before the
single session service process starts, because vectors are preloaded at startup.
Startup polls `/healthz` and the authenticated status endpoint until preload is
ready, with a bounded timeout and captured stderr on failure.

Only the external model boundaries are synthetic: local HTTP servers produce
the original text-hash embeddings and rounded token-overlap rerank scores.
Lane replies still pass through the real writer, parser and language checks.
The HTTP client's request method is observed by a pass-through wrapper; it still
validates requests, sends HTTP and validates real service responses.

`test_backend_sends_recorded_plan` translates the frozen trace into the HTTP
plan, including ordered queries, document weights, recall limits, reservations
and discipline backfill. It also compares model requests with the recorded ones.
`test_backend_output_matches_golden` independently compares the final backend
output. Migration-assigned passage UUIDs are mapped bijectively back to the
frozen legacy IDs using the documented label-scoped UUIDv5 rule; unknown IDs,
order changes and other output changes still fail. The own library's fresh
label is represented by the frozen `own` label.

Shared fixture API, available to backend test directories through the root plugin:

- `library_search_service`: session process, URL, token, interpreter and library map.
- `pytest_library_search_seed(service)`: collection-time-registered hook called
  before startup; prepare legacy exports and call `service.seed(version, label=...)`.
- `service.fresh_label()`: allocate an isolated opaque library label.
- `library_search`: function fixture setting backend URL/token and resetting models.
- `library_search.models`: configurable `failure`, `embedding(text)`,
  `score(query, text)` and `requests` containing operation names and JSON bodies.

Each pytest worker owns its process and temporary directory. The service,
model server, request state, environment overrides and imported files are
cleaned up on teardown, including startup failure.

The 13 scenario JSON files total 258,387 bytes. The additional synthetic
`corpus.json` is 303,190 bytes.

| JSON stem | Bytes | Behaviour fixed by the fixture |
| --- | ---: | --- |
| `hybrid_zh` | 24,758 | Chinese question, both language lanes, weighted BM25, dense recall, fusion and rerank |
| `hybrid_en` | 24,888 | English question through both lanes and the hybrid path |
| `keyword_library` | 10,480 | Shared library without a dense index |
| `own_grouping` | 21,041 | Own-library keyword recall, copies grouped before rerank, copies expanded after ranking |
| `document_scope` | 16,173 | Only the selected document survives keyword and dense recall |
| `page_scope` | 16,133 | Only physical page indexes 8–14 of the selected document survive |
| `exclusions` | 20,694 | Held passage, excluded document and excluded page range stay out |
| `discipline_backfill` | 30,963 | In-discipline search followed by marked out-of-discipline backfill |
| `figure_locator` | 25,009 | Figure label resolves to its page and enters the reserved recall list |
| `or_fallback` | 21,402 | No AND match; keyword hits all come from OR fallback |
| `rerank_failure` | 24,794 | Fake HTTP 503 restores keyword order and null scores |
| `vector_failure` | 16,858 | Fake embedding HTTP 503 preserves current keyword-only degradation |
| `attachment_candidates` | 5,194 | Real session attachment lookup and candidate selection followed by rerank |

Shared-library cases use `LibrarySearchPipeline.search`, the real public
retrieval entry below the tutor adapter. Own-library search uses
`LibrarySearchPipeline.search_own_libraries`; the fixture preserves its complete
copy-expanded output, before the adapter's final grouping and top-k selection.
Attachment search uses `search_student_content`, which returns the v5 response.
The shared and own cases do not run `handle_search_v5`: wiring its account grants,
routing, bibliography, course ordering and web policy would exceed the scope of
this retrieval baseline. Those adapter behaviours remain covered by existing
adapter tests. No concept decomposition is requested, and optional image
selection is disabled; the figure case covers locator recall, not image judgment.

On the captured implementation, a missing dense index or failed embedding
request skips shared-library reranking and returns null scores. The fixture
deliberately preserves that current behaviour. Keyword-plus-rerank degradation is
a planned behaviour change and needs an explicit baseline review when introduced.
The own and attachment paths already rerank without dense recall.

The service suite replays the 12 search scenarios through `/internal/lib/search`
with synthetic embedding and rerank HTTP replies, and replays
`attachment_candidates` through `/internal/lib/rerank`. It compares ordered
passage IDs exactly and scores within `1e-6`.

The backend CI job installs the service separately under Python 3.14, caches
pip by its requirements file and exports the interpreter path before restoring
the backend Python setup.
