#!/usr/bin/env python3
"""Write (or with --check, verify) the ``tm.*`` schemas and examples in the repository's ``contracts/``.

Schemas are generated from the pydantic models in ``service/tm_service/contracts.py`` and ``schemas.py``;
examples from the real service and relay (``tests/support/contracts_examples.py``). Run this after changing a model,
then commit the result. ``--check`` compares schemas canonically (pydantic ``title`` cosmetics ignored).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "support"))
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "stubs"))
sys.path.insert(0, str(ROOT / "plugin"))

from contracts_examples import build_examples, example_files, render_example  # noqa: E402

from service.tm_service.contracts import build_schema_documents, canonical_schema, render_schema  # noqa: E402


def _same(path: Path, text: str, *, canonical: bool) -> bool:
    if not path.is_file():
        return False
    current = path.read_text(encoding="utf-8")
    if not canonical:
        return current == text
    try:
        return canonical_schema(json.loads(current)) == canonical_schema(json.loads(text))
    except ValueError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when a file differs from its model")
    parser.add_argument("--schemas-only", action="store_true",
                        help="export/check schemas without starting the local example service")
    parser.add_argument("--contract", action="append", default=[],
                        help="export/check only this contract family, e.g. tm.learning_event.v6")
    args = parser.parse_args()
    target = ROOT.parent / "contracts"
    documents = build_schema_documents()
    current_families = {Path(name).stem for name in documents}
    selected = set(args.contract)
    if selected - {Path(name).stem for name in documents}:
        parser.error("--contract must name a current tutor contract")
    documents = {
        name: document for name, document in documents.items()
        if not selected or Path(name).stem in selected
    }
    # A nested breaking change needs a new outer contract too. Check the
    # complete batch before writing so a failed export cannot leave half a batch.
    for name, document in documents.items():
        path = target / name
        if name.startswith("tm.stream_event.") and path.is_file():
            published = json.loads(path.read_text(encoding="utf-8"))
            previous = published["$defs"]["LearningEvent"]["properties"]["schema"]
            current = document["$defs"]["LearningEvent"]["properties"]["schema"]
            if canonical_schema(previous) != canonical_schema(current):
                print(
                    f"{name} changes its embedded learning-event schema; "
                    "upgrade the stream contract before exporting its nested breaking change",
                    file=sys.stderr,
                )
                return 1
    files = {
        name: (render_schema(doc), True)
        for name, doc in documents.items()
    }
    files.update({} if args.schemas_only else {
        f"examples/{name}": (render_example(v), False)
        for name, v in build_examples().items()
        if not selected or name.partition("/")[0] in selected
    })
    drift: list[str] = []
    for name, (text, canonical) in files.items():
        path = target / name
        if args.check:
            if not _same(path, text, canonical=canonical):
                drift.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    stale = [
        path for name, path in example_files(target).items()
        if not args.schemas_only and f"examples/{name}" not in files
        and name.partition("/")[0] in current_families
        and (not selected or name.partition("/")[0] in selected)
    ]
    if args.check:
        drift.extend(p.relative_to(target).as_posix() for p in stale)
    else:
        for path in stale:
            path.unlink()
    if drift:
        print("contract drift: " + ", ".join(sorted(set(drift))), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
