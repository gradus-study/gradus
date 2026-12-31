"""Import privately supplied learning traits through TraitStore.

Delete when: production prefill is complete and the rollback period has passed.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from typing import Any

from pydantic import ValidationError

from deeptutor.services.path_service import PathService

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.learning.db import LearningDatabase  # noqa: E402
from deeptutor.learning.migration import mastery_v2_root  # noqa: E402
from deeptutor.learning.trait_store import TraitInput, TraitStore  # noqa: E402
from deeptutor.services.session.events import SessionScope  # noqa: E402


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _same_trait(existing: dict[str, Any], draft: TraitInput) -> bool:
    fields = (
        "kind",
        "statement",
        "situation",
        "failure_boundary",
        "approach",
        "tutor_use",
        "alternatives",
        "next_check",
        "counterexample_searched",
    )
    if any(existing[key] != getattr(draft, key) for key in fields):
        return False
    expected_evidence = sorted(
        repr(
            (
                item.role,
                item.source,
                item.session_id,
                tuple(sorted(set(item.turn_ids))),
                item.hint_level,
                item.paths_offered,
                item.same_problem,
                item.occurred_at,
                item.learner_quote,
                item.quote_turn_id,
                item.note,
            )
        )
        for item in draft.evidence
    )
    actual_evidence = sorted(
        repr(
            (
                item["role"],
                item["source"],
                item["session_id"],
                tuple(sorted(item["turn_ids"])),
                item["hint_level"],
                item["paths_offered"],
                item["same_problem"],
                item["occurred_at"],
                item["learner_quote"],
                item["quote_turn_id"],
                item["note"],
            )
        )
        for item in existing["evidence"]
    )
    return expected_evidence == actual_evidence


def _reason(entry: Any) -> tuple[str, str | None, TraitInput | None]:
    if not isinstance(entry, dict) or set(entry) != {
        "user_id",
        "requires_external_consent",
        "consent",
        "trait",
    }:
        return "malformed", None, None
    user_id = entry.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        return "malformed", None, None
    requires_consent = entry.get("requires_external_consent")
    consent = entry.get("consent")
    if type(requires_consent) is not bool or type(consent) is not bool:
        return "malformed", user_id, None
    if requires_consent and not consent:
        return "consent_missing", user_id, None
    try:
        draft = TraitInput.model_validate(entry.get("trait"))
    except ValidationError:
        return "malformed", user_id, None
    return "valid", user_id, draft


def import_entries(
    entries: list[Any], stores: dict[str, TraitStore], *, apply: bool
) -> Counter[str]:
    """Process supplied entries; only TraitStore owns persisted writes."""
    counts: Counter[str] = Counter()
    for entry in entries:
        status, user_id, draft = _reason(entry)
        if status != "valid" or user_id is None or draft is None:
            counts[status] += 1
            continue
        store = stores.get(user_id)
        if store is None:
            counts["unknown_student" if apply else "would_import"] += 1
            continue
        if any(_same_trait(item, draft) for item in store.list_traits()):
            counts["already_present"] += 1
            continue
        if not apply:
            counts["would_import"] += 1
            continue
        try:
            store.create(draft, now=max(item.occurred_at for item in draft.evidence))
        except ValueError:
            # TraitStore rejects evidence retained in its student-deletion blacklist.
            counts["rejected_by_store"] += 1
        else:
            counts["imported"] += 1
    return counts


def _load(path: Path) -> list[Any]:
    with path.open("r", encoding="utf-8") as source:
        payload = json.load(source, object_pairs_hook=_object_without_duplicate_keys)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"entries"}
        or not isinstance(payload.get("entries"), list)
    ):
        raise ValueError("invalid_document")
    return payload["entries"]


def _stores(root_map: dict[str, Path]) -> dict[str, TraitStore]:
    result = {}
    for user_id, account_root in root_map.items():
        paths = PathService(workspace_root=account_root)
        root = mastery_v2_root(paths.get_workspace_dir() / "learning")
        database = LearningDatabase(root, initialize=False)
        if database.db_path.is_file():
            result[user_id] = TraitStore(database, scope=SessionScope(user_id, ""))
    return result


def _load_root_map(path: Path) -> dict[str, Path]:
    with path.open("r", encoding="utf-8") as source:
        payload = json.load(source, object_pairs_hook=_object_without_duplicate_keys)
    if not isinstance(payload, dict) or not payload:
        raise ValueError("invalid_root_map")
    result = {}
    for user_id, root in payload.items():
        if (
            not isinstance(user_id, str)
            or not user_id.strip()
            or not isinstance(root, str)
            or not root
            or not Path(root).is_absolute()
        ):
            raise ValueError("invalid_root_map")
        result[user_id] = Path(root)
    return result


def _validate_root_map(root_map: dict[str, Path], entries: list[Any]) -> None:
    from deeptutor.multi_user.models import LOCAL_ADMIN_ID
    from deeptutor.multi_user.paths import USERS_ROOT, admin_scope, scope_for_user

    expected_ids = {
        user_id
        for entry in entries
        if isinstance(entry, dict)
        and (user_id := entry.get("user_id")) is not None
        and isinstance(user_id, str)
        and user_id.strip()
        and _reason(entry)[0] == "valid"
    }
    if set(root_map) != expected_ids:
        raise ValueError("root_map_scope_mismatch")
    resolved_roots: set[Path] = set()
    for user_id, root in root_map.items():
        scope = (
            admin_scope() if user_id == LOCAL_ADMIN_ID else scope_for_user(user_id, is_admin=False)
        )
        expected_root = scope.root.resolve()
        if user_id != LOCAL_ADMIN_ID and (
            expected_root.parent != USERS_ROOT.resolve() or expected_root.name != user_id
        ):
            raise ValueError("root_map_scope_mismatch")
        try:
            root_resolved = root.resolve(strict=True)
        except OSError as exc:
            raise ValueError("root_map_unavailable") from exc
        if root_resolved != expected_root or root_resolved in resolved_roots:
            raise ValueError("root_map_scope_mismatch")
        resolved_roots.add(root_resolved)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Private JSON input file.")
    parser.add_argument(
        "--root-map",
        type=Path,
        help="Private JSON map of explicitly selected student IDs to account roots.",
    )
    parser.add_argument("--apply", action="store_true", help="Write accepted entries.")
    parser.add_argument(
        "--owner-approved",
        action="store_true",
        help="Acknowledge that required project-owner confirmation was obtained.",
    )
    args = parser.parse_args(argv)
    try:
        entries = _load(args.input)
        if args.apply:
            if args.root_map is None or not args.owner_approved:
                raise ValueError("apply_confirmation_required")
            root_map = _load_root_map(args.root_map)
            _validate_root_map(root_map, entries)
            counts = import_entries(entries, _stores(root_map), apply=True)
        elif args.owner_approved:
            raise ValueError("confirmation_only_valid_with_apply")
        else:
            counts = import_entries(entries, {}, apply=False)
    except Exception:
        print(json.dumps({"error": "input_or_store_unavailable"}), file=sys.stderr)
        return 1
    print(json.dumps({"mode": "apply" if args.apply else "dry-run", "counts": dict(counts)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
