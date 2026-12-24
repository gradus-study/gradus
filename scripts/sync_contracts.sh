#!/usr/bin/env bash
# Copy gradus-ocr's contract schemas and examples into contracts/vendor/gradus-ocr/ (offline: no network, no tokens).
#
# Usage: scripts/sync_contracts.sh [--provider <name>] [--dir <path>] [--branch <name>] [--check] [<ref>]
#        scripts/sync_contracts.sh --self-test
#   --provider  gradus-ocr, the only one and the default; picks the destination contracts/vendor/<name>/,
#               the default local checkout and the default branch (below)
#   --dir       local checkout of the provider (overrides the env variable and the default)
#   --branch    branch used by --check when no <ref> is given (overrides the default list)
#   --self-test runs the pinned-commit verdict against throwaway local repositories and exits
#
#   provider      env variable      default checkout       default branches for --check (first that exists)
#   gradus-ocr    GRADUS_OCR_DIR    ../ocr_serving         origin/main, main, HEAD
#                 (fetch it before checking)
#
# Write mode (default): copies contracts/*.json and contracts/examples/**/*.json of the sibling at <ref>
#   (via `git show`; without <ref> from its working tree, which must have no uncommitted change under
#   contracts/), writes SHA256SUMS and SOURCE_COMMIT, and swaps the result in only after every file was
#   fetched (a failed run leaves the previous copy untouched).
# --check: writes nothing; exits 1 if the vendored copy differs from the sibling's contracts/ at <ref>
#   (default: the provider's default branch above). SOURCE_COMMIT itself is not compared.
#   Run it before merging any PR that touches gradus-ocr's contracts/ or the copy.
#   Pinned commits: on a bare --check (no <ref>, no --branch), when contracts/vendor/<provider>/SOURCE_COMMIT
#   names a commit that contains the provider's main tip (origin/main, else main), the vendored copy is
#   compared with the provider's contracts at that commit, so a paired consumer PR can pin the provider
#   PR's head instead of failing against main. The commit is fetched by SHA when the checkout does not have
#   it yet (GRADUS_SYNC_FETCH=0 disables fetching; a failed fetch falls back). A missing pin, a commit behind
#   main or a copy that differs from the pin falls back to the plain branch comparison. An explicit <ref> or
#   --branch always wins, and every run logs which verdict was taken.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
self="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
provider="gradus-ocr"
dir_arg=""
branch_arg=""
check=0
run_selftest=0
ref=""
fallback_ref=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check) check=1 ;;
    --self-test) run_selftest=1 ;;
    --provider) [ $# -ge 2 ] || { echo "--provider needs a value" >&2; exit 2; }; provider="$2"; shift ;;
    --dir) [ $# -ge 2 ] || { echo "--dir needs a value" >&2; exit 2; }; dir_arg="$2"; shift ;;
    --branch) [ $# -ge 2 ] || { echo "--branch needs a value" >&2; exit 2; }; branch_arg="$2"; shift ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) ref="$1" ;;
  esac
  shift
done

case "$provider" in
  gradus-ocr) env_dir="${GRADUS_OCR_DIR:-}"; default_dir="$here/../ocr_serving"; branches="origin/main main HEAD"; env_name=GRADUS_OCR_DIR ;;
  *) echo "unknown provider: $provider (gradus-ocr)" >&2; exit 2 ;;
esac
sibling="${dir_arg:-${env_dir:-$default_dir}}"
[ -z "$branch_arg" ] || branches="$branch_arg"
dest="$here/contracts/vendor/$provider"


# --- pinned-commit verdict -------------------------------------------------------------

# The commit recorded by the vendored copy, if any ("commit: <sha>" in SOURCE_COMMIT).
pinned_commit() {
  local file="$dest/SOURCE_COMMIT" sha
  [ -f "$file" ] || return 1
  sha="$(sed -n 's/^commit:[[:space:]]*//p' "$file" | head -n 1)"
  [ -n "$sha" ] || return 1
  printf '%s\n' "$sha"
}

# The provider branch the pinned commit must contain: the remote-tracking main first, then a local main.
main_ref() {
  local candidate
  for candidate in origin/main main; do
    if git -C "$sibling" rev-parse --verify --quiet "$candidate^{commit}" >/dev/null; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

# Make the pinned commit available locally (a sibling checkout of main does not contain PR heads).
ensure_commit() {
  local pin="$1"
  git -C "$sibling" cat-file -e "$pin^{commit}" 2>/dev/null && return 0
  if [ "${GRADUS_SYNC_FETCH:-1}" = "0" ]; then
    echo "drift: pinned commit $pin is not in $sibling and GRADUS_SYNC_FETCH=0" >&2
    return 1
  fi
  echo "drift: fetching pinned commit $pin into $sibling"
  if ! git -C "$sibling" fetch --no-tags --quiet origin "$pin" >/dev/null 2>&1; then
    # Servers without SHA-in-want support: the commit is still reachable from its pull ref.
    echo "drift: direct fetch of $pin failed; fetching provider pull refs" >&2
    git -C "$sibling" fetch --no-tags --quiet origin '+refs/pull/*/head:refs/remotes/origin/pr/*' >/dev/null 2>&1 || true
  fi
  git -C "$sibling" cat-file -e "$pin^{commit}" 2>/dev/null
}

# Byte-compare the provider's contracts at <commit> with the vendored copy (same extraction as write mode).
# <quiet> = 1 skips the diff on a mismatch, for callers that print their own diagnostic.
contracts_at_commit_match() {
  local commit="$1" quiet="${2:-0}" names name tmp status=0
  names="$(git -C "$sibling" ls-tree -r --name-only "$commit" contracts/ | grep -v '^contracts/vendor/' | grep '\.json$' | sed 's#^contracts/##' || true)"
  if [ -z "$names" ]; then
    echo "drift: $sibling has no contracts/*.json at $commit" >&2
    return 1
  fi
  tmp="$(mktemp -d)"
  for name in $names; do
    mkdir -p "$tmp/$(dirname "$name")"
    git -C "$sibling" show "$commit:contracts/$name" > "$tmp/$name"
  done
  (cd "$tmp" && find . -name '*.json' -type f | sed 's#^\./##' | LC_ALL=C sort | xargs sha256sum > SHA256SUMS)
  printf 'repo: %s\ncommit: %s\n' "$provider" "$commit" > "$tmp/SOURCE_COMMIT"
  if [ "$quiet" = "1" ]; then
    diff -r -x SOURCE_COMMIT "$tmp" "$dest" >/dev/null 2>&1 || status=1
  else
    diff -r -x SOURCE_COMMIT "$tmp" "$dest" >&2 || status=1
  fi
  rm -rf "$tmp"
  return "$status"
}

# Exit 0 when the vendored copy is a faithful copy of the pinned commit and that commit contains main.
# Prints the verdict (pinned or fallback and why) and returns 1 when the caller must fall back.
pinned_check() {
  local pin dref dsha
  pin="$(pinned_commit)" || {
    echo "drift: no $dest/SOURCE_COMMIT; comparing the vendored copy with the provider branch"
    return 1
  }
  if ! ensure_commit "$pin"; then
    echo "drift: SOURCE_COMMIT pins $pin, which is not available in $sibling; falling back to the provider branch" >&2
    return 1
  fi
  if ! dref="$(main_ref)"; then
    echo "drift: no origin/main or main in $sibling; cannot tell whether $pin contains main; falling back" >&2
    return 1
  fi
  dsha="$(git -C "$sibling" rev-parse "$dref^{commit}")"
  fallback_ref="$dref"
  if ! git -C "$sibling" merge-base --is-ancestor "$dsha" "$pin"; then
    echo "drift: SOURCE_COMMIT pins $pin, which is behind $dref ($dsha); falling back to $dref" >&2
    return 1
  fi
  echo "drift: SOURCE_COMMIT pins $pin, which contains $dref ($dsha); comparing the vendored copy with the pinned commit"
  if contracts_at_commit_match "$pin" 1; then
    echo "vendored $provider contracts match pinned commit $pin (contains $dref)"
    return 0
  fi
  echo "drift: vendored copy differs from the pinned commit $pin; falling back to $dref" >&2
  return 1
}


# --- self-test -------------------------------------------------------------------------

# Builds three throwaway provider states and asserts the verdict of --check:
#   1. no SOURCE_COMMIT             -> plain comparison with main (pass when the copy equals main)
#   2. pin contains main, copy = pin -> pass on the pinned commit
#   3. pin behind main               -> fallback to main, the pinned copy differs -> fail
selftest() {
  local work source app sandbox base tip pin side out rc failed=0 result
  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT
  source="$work/source"
  app="$work/app"

  git init -q "$source"
  git -C "$source" config user.email "selftest@example.invalid"
  git -C "$source" config user.name "sync-contracts self-test"
  mkdir -p "$source/contracts/examples/tm.x.v1"
  printf '{\n  "a": 1\n}\n' > "$source/contracts/tm.x.v1.json"
  printf '{\n  "case": "base"\n}\n' > "$source/contracts/examples/tm.x.v1/event.base.json"
  git -C "$source" add -A
  git -C "$source" commit -qm "base"
  git -C "$source" branch -M main
  base="$(git -C "$source" rev-parse HEAD)"

  printf '{\n  "case": "main"\n}\n' > "$source/contracts/examples/tm.x.v1/event.main.json"
  git -C "$source" add -A
  git -C "$source" commit -qm "main tip"
  tip="$(git -C "$source" rev-parse HEAD)"
  git -C "$source" update-ref refs/remotes/origin/main "$tip"

  git -C "$source" checkout -qb feat
  printf '{\n  "a": 2\n}\n' > "$source/contracts/tm.x.v1.json"
  git -C "$source" add -A
  git -C "$source" commit -qm "provider pr"
  pin="$(git -C "$source" rev-parse HEAD)"

  git -C "$source" checkout -qB side "$base"
  printf '{\n  "a": 3\n}\n' > "$source/contracts/tm.x.v1.json"
  git -C "$source" add -A
  git -C "$source" commit -qm "side branch"
  side="$(git -C "$source" rev-parse HEAD)"
  git -C "$source" checkout -q main

  # Sandbox app: the script under test plus an empty vendored directory, so the real copy is never touched.
  mkdir -p "$app/scripts" "$app/contracts/vendor"
  cp "$self" "$app/scripts/sync_contracts.sh"
  sandbox="$app/scripts/sync_contracts.sh"

  vendor_at() { bash "$sandbox" --dir "$source" "$1" >/dev/null; }
  check_now() {
    rc=0
    out="$(bash "$sandbox" --dir "$source" --check 2>&1)" || rc=$?
  }
  report() {  # <case> <ok:0|1> <detail>
    if [ "$2" = "0" ]; then
      result="ok"
    else
      result="FAILED"
      failed=1
    fi
    printf 'self-test: case %s: %s%s\n' "$1" "$result" "${3:+ ($3)}"
  }

  echo "self-test: main=$tip pin=$pin side=$side"

  # 1. No SOURCE_COMMIT: the plain branch comparison decides.
  vendor_at "$tip"
  rm -f "$app/contracts/vendor/$provider/SOURCE_COMMIT"
  check_now
  report "1 no SOURCE_COMMIT, copy=main" "$([ "$rc" = 0 ] && echo 0 || echo 1)" "exit $rc"
  printf '%s\n' "$out" | sed 's/^/    /'
  grep -q "match $tip" <<<"$out" || { echo "    expected the main comparison to pass" >&2; failed=1; }

  # 2. SOURCE_COMMIT contains main and the copy equals the pin: the pinned verdict passes.
  vendor_at "$pin"
  check_now
  report "2 pin contains main, copy=pin" "$([ "$rc" = 0 ] && echo 0 || echo 1)" "exit $rc"
  printf '%s\n' "$out" | sed 's/^/    /'
  grep -q "match pinned commit $pin" <<<"$out" || { echo "    expected the pinned verdict" >&2; failed=1; }

  # 3. SOURCE_COMMIT is behind main: fall back to main, where the pinned copy differs.
  vendor_at "$side"
  check_now
  report "3 pin behind main, copy=pin" "$([ "$rc" = 1 ] && echo 0 || echo 1)" "exit $rc"
  printf '%s\n' "$out" | sed 's/^/    /'
  grep -q "is behind origin/main" <<<"$out" || { echo "    expected the behind-main diagnostic" >&2; failed=1; }
  grep -q "differ from $tip" <<<"$out" || { echo "    expected the main comparison to fail" >&2; failed=1; }

  trap - EXIT
  rm -rf "$work"
  if [ "$failed" = 0 ]; then echo "self-test: all cases passed"; else echo "self-test: failures above" >&2; fi
  return "$failed"
}

if [ "$run_selftest" = 1 ]; then
  if selftest; then exit 0; else exit 1; fi
fi


# --- check / write ------------------------------------------------------------------------------

[ -e "$sibling/.git" ] || { echo "not a git checkout: $sibling (set $env_name or pass --dir)" >&2; exit 1; }

if [ "$check" = 1 ] && [ -z "$ref" ] && [ -z "$branch_arg" ] && pinned_check; then
  exit 0
fi

if [ -z "$ref" ] && [ "$check" = 1 ]; then
  if [ -n "$fallback_ref" ]; then
    ref="$fallback_ref"
  else
    for candidate in $branches; do
      if git -C "$sibling" rev-parse --verify --quiet "$candidate^{commit}" >/dev/null; then ref="$candidate"; break; fi
    done
  fi
fi

if [ -n "$ref" ]; then
  commit="$(git -C "$sibling" rev-parse --verify "$ref^{commit}")"
  names="$(git -C "$sibling" ls-tree -r --name-only "$commit" contracts/ | grep -v '^contracts/vendor/' | grep '\.json$' | sed 's#^contracts/##' || true)"
else
  commit="$(git -C "$sibling" rev-parse HEAD)"
  if [ -n "$(git -C "$sibling" status --porcelain -- contracts)" ]; then
    echo "uncommitted changes under $sibling/contracts; pass a ref instead" >&2
    exit 1
  fi
  names="$(cd "$sibling/contracts" && find . -name '*.json' -type f -not -path './vendor/*' | sed 's#^\./##' | LC_ALL=C sort)"
fi
[ -n "$names" ] || { echo "no contracts/**/*.json at ${ref:-the working tree} in $sibling" >&2; exit 1; }

if [ "$check" = 1 ]; then
  echo "drift: comparing the vendored copy with ${ref:-the working tree} ($commit)"
  tmp="$(mktemp -d)"
else
  mkdir -p "$here/contracts/vendor"
  tmp="$(mktemp -d "$here/contracts/vendor/.sync.XXXXXX")"
fi
trap 'rm -rf "$tmp"' EXIT

for name in $names; do
  mkdir -p "$tmp/$(dirname "$name")"
  if [ -n "$ref" ]; then
    git -C "$sibling" show "$commit:contracts/$name" > "$tmp/$name"
  else
    cp "$sibling/contracts/$name" "$tmp/$name"
  fi
done
(cd "$tmp" && find . -name '*.json' -type f | sed 's#^\./##' | LC_ALL=C sort | xargs sha256sum > SHA256SUMS)
printf 'repo: %s\ncommit: %s\n' "$provider" "$commit" > "$tmp/SOURCE_COMMIT"

if [ "$check" = 1 ]; then
  if diff -r -x SOURCE_COMMIT "$tmp" "$dest" >/dev/null 2>&1; then
    echo "vendored $provider contracts match $commit"
    exit 0
  fi
  echo "vendored $provider contracts differ from $commit; run scripts/sync_contracts.sh --provider $provider $commit" >&2
  diff -r -x SOURCE_COMMIT "$tmp" "$dest" >&2 || true
  exit 1
fi

rm -rf "$dest"
mv "$tmp" "$dest"
trap - EXIT
echo "vendored $(echo "$names" | wc -w) file(s) from $provider@$commit into ${dest#$here/}"
