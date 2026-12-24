#!/bin/sh
# Start tm-service in the shared image.
#
# The image is set up for the backend, so this script puts back what the tutor needs. Threads
# inherit context variables here (the free-threaded default), and memory allocation keeps the
# system defaults. uvloop and httptools are installed for the backend; the tutor stays on
# asyncio and h11.
set -eu

cd "$(dirname "$0")/.."
unset PYTHON_THREAD_INHERIT_CONTEXT MALLOC_ARENA_MAX MALLOC_TRIM_THRESHOLD_
export PYTHONPATH="$PWD:$PWD/plugin"

exec python -m uvicorn service.tm_service.app:app --factory \
    --host "${TM_HOST:-0.0.0.0}" --port "${TM_PORT:-8000}" --loop asyncio --http h11
