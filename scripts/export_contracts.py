#!/usr/bin/env python3
"""Write (or with --check, verify) the schemas and examples the backend owns under ``contracts/``.

The files are generated from the pydantic models in ``deeptutor.adapters.tm_service.contracts`` and
``retrieval_service``. Run this after changing a model, then commit the result.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deeptutor.adapters.tm_service.contracts import (  # noqa: E402
    build_schema_documents,
    canonical_schema,
    render_schema,
)
from deeptutor.adapters.tm_service.session_source_v2_contract import (  # noqa: E402
    build_draft_schema_documents,
)
from tests.contracts.examples_builder import (  # noqa: E402
    build_examples,
    example_files,
    render_example,
)


def _same(path: Path, text: str, *, canonical: bool) -> bool:
    """Whether ``path`` holds ``text``; a schema is compared canonically (pydantic title cosmetics ignored)."""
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
    parser.add_argument(
        "--check", action="store_true", help="fail when a file differs from its model"
    )
    parser.add_argument(
        "--contracts-dir",
        type=Path,
        default=ROOT / "contracts",
        help="directory containing the generated contract files",
    )
    args = parser.parse_args()
    if args.contracts_dir != ROOT / "contracts" and not args.check:
        # Writing also removes example files it does not know.
        parser.error("--contracts-dir only works with --check")
    target = args.contracts_dir.resolve()
    documents = {**build_schema_documents(), **build_draft_schema_documents()}
    files = {name: (render_schema(doc), True) for name, doc in documents.items()}
    files.update(
        {f"examples/{name}": (render_example(v), False) for name, v in build_examples().items()}
    )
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
        path for name, path in example_files(target).items() if f"examples/{name}" not in files
    ]
    stale.extend(
        path for path in target.glob("dt.source_text.*.json") if path.name not in documents
    )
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
