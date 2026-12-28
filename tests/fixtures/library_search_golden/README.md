# Library search golden

This is the retrieval baseline before moving search into a service. The corpus
has two shared libraries (one with a native format-2 dense index), one own
library, five invented documents and 200 passages. Chinese and English passages
include duplicate text in the two own documents.

Run `python -m pytest -q tests/fixtures/library_search_golden`.
To regenerate after an intentional contract change, run
`python -m tests.fixtures.library_search_golden.generate --write` and inspect
every JSON diff. The generator uses a disposable directory under
`~/.cache/lss04/golden/` and cleans it when finished. Ordinary pytest uses its
configured temporary directory; set `TMPDIR` and `--basetemp` when necessary.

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

The index builder reuses the page and figure helpers in
`tests/services/rag/test_fulltext_index_recall.py` and the native build entry
exercised by `tests/services/rag/test_hybrid_native_numpy.py`.
Only model replies and HTTP responses are synthetic. Keyword/fusion observers
call the original implementations without changing inputs, results or failures.
Embeddings come from a text hash; rerank scores are rounded token overlap.
Model replies pass through the real lane writer, parser and language checks.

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

The local live-service parity run is not in CI because the backend CI job does
not provide Python 3.14.

The mutation check changing fusion's default `k` from 60 to 61 fails five cases:
`discipline_backfill`, `hybrid_en`, `figure_locator`, `or_fallback`, and
`exclusions`. Fusion/rerank input ordering changes, and `exclusions` also changes
the returned source order. Removing the final shared-library rerank fails nine
cases, changing source order/scores, rerank inputs and outcome metadata. Both
mutations were restored before the final verification.

Verification:

```bash
python -m pytest -q tests/fixtures/library_search_golden tests/services/rag/test_hybrid_kb.py tests/services/rag/test_hybrid_native_numpy.py tests/adapters/test_tm_search_material_kind.py
python -m ruff check tests/fixtures/library_search_golden
python -m ruff format --check tests/fixtures/library_search_golden
python scripts/checks/plain_comments.py
python scripts/checks/rules.py
```

The combined regression run passed all 114 tests, with no skips. Both Ruff
checks, the comment check and the rules/link check passed.
The focused mutation failures are
`test_library_search_matches_golden[exclusions]` at `sources[8].chunk_id`
for the fusion change, and
`test_library_search_matches_golden[hybrid_zh]` with an empty rerank request list
for the removed final rerank.
