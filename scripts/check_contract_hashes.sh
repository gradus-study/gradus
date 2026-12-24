#!/usr/bin/env bash
# CI check: every vendored provider directory under contracts/vendor/ (gradus-ocr) still matches
# its SHA256SUMS (and nothing else is there). A directory without SHA256SUMS or SOURCE_COMMIT fails.
set -euo pipefail
vendor="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/contracts/vendor"
found=0
for dir in "$vendor"/*/; do
  [ -d "$dir" ] || continue
  found=1
  name="$(basename "$dir")"
  cd "$dir"
  [ -f SOURCE_COMMIT ] || { echo "missing SOURCE_COMMIT in $dir" >&2; exit 1; }
  [ -f SHA256SUMS ] || { echo "missing SHA256SUMS in $dir" >&2; exit 1; }
  sha256sum --check --strict SHA256SUMS
  if ! diff <(find . -name '*.json' -type f | sed 's#^\./##' | LC_ALL=C sort) <(awk '{print $2}' SHA256SUMS | LC_ALL=C sort) >/dev/null; then
    echo "vendored files and SHA256SUMS disagree in $name (extra or missing file)" >&2
    exit 1
  fi
  echo "vendored $name contracts OK ($(sed -n 's/^commit: //p' SOURCE_COMMIT))"
done
[ "$found" = 1 ] || { echo "no vendored provider directory under $vendor" >&2; exit 1; }
