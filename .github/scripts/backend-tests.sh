#!/usr/bin/env bash
# The backend's offline suite, or one part of it.
#
# Usage: backend-tests.sh SHARD PYTEST_ARG...   (SHARD is INDEX/TOTAL; 1/1 is the whole suite)
# ci.yml runs the tests through this script and scripts/checks/shards.py lists them through it, so what is
# checked is what runs.
#
# Left out:
#   tests/integration/test_prompt_cache.py: paid provider calls with local model settings.
set -euo pipefail

shard="$1"
shift
exec python -m pytest -q -rs -p no:cacheprovider -p tests._support.shard --shard "$shard" "$@" \
  tests/ deeptutor/learning/tests \
  --ignore tests/integration/test_prompt_cache.py
