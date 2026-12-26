#!/usr/bin/env bash
# The backend's offline suite, or one part of it.
#
# Usage: backend-tests.sh SHARD PYTEST_ARG...   (SHARD is INDEX/TOTAL; 1/1 is the whole suite)
# ci.yml runs the tests through this script and scripts/checks/shards.py lists them through it, so what is
# checked is what runs.
#
# Left out:
#   tests/integration/test_prompt_cache.py: paid provider calls with local model settings.
#   test_api_lists_and_reads_per_file_status_with_kb_scope: needs local settings and data.
#   test_review_api_lists_and_applies_the_three_actions: needs local settings and data.
set -euo pipefail

shard="$1"
shift
exec python -m pytest -q -rs -p no:cacheprovider -p tests._support.shard --shard "$shard" "$@" \
  tests/ deeptutor/learning/tests \
  --ignore tests/integration/test_prompt_cache.py \
  --deselect tests/acceptance/ocr_batch_queue/test_ocr_batch_queue.py::test_api_lists_and_reads_per_file_status_with_kb_scope \
  --deselect tests/acceptance/ocr_engine_chain/test_ocr_engine_chain.py::test_review_api_lists_and_applies_the_three_actions
