"""Prompt version lock: goldens and versions move together.

``collect()`` returns ``{name: {"version": N, "sha256": hash-of-get(name)}}`` for every logical
asset. ``python tests/support/prompt_versions.py --write`` writes
``tests/fixtures/prompt_golden/VERSIONS.lock.json`` and refuses to write when an asset's
model-visible hash changed while its version did not (prints the names).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "plugin"), str(_ROOT / "tests" / "support")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from prompt_layout import PromptLayout  # noqa: E402

from tm.infra.prompt_registry import PromptRegistry  # noqa: E402

LOCK_PATH = _ROOT / "tests" / "fixtures" / "prompt_golden" / "VERSIONS.lock.json"


def collect() -> dict:
    registry = PromptRegistry()
    out = {}
    for name in sorted(PromptLayout.logical_names(registry.prompts_dir)):
        out[name] = {
            "version": registry.version(name),
            "sha256": hashlib.sha256(registry.get(name).encode("utf-8")).hexdigest(),
        }
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write VERSIONS.lock.json")
    args = parser.parse_args()
    current = collect()
    if not args.write:
        print(json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8")) if LOCK_PATH.is_file() else {}
    stale = [name for name, entry in current.items()
             if name in lock and entry["sha256"] != lock[name]["sha256"]
             and entry["version"] <= lock[name]["version"]]
    if stale:
        print("model-visible text changed without a version bump:")
        for name in sorted(stale):
            print(" ", name)
        return 1
    LOCK_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
    print(f"wrote {LOCK_PATH} ({len(current)} assets)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
