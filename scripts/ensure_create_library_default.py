# MIT-licensed project file (not derived from DeepTutor sources).
"""Check or add the all-users library creation policy.

Uses the application's runtime Casdoor credentials. The default invocation is
read-only; pass --apply to add only the missing policy.
"""

from __future__ import annotations

import argparse
import logging

from deeptutor.access.casdoor_grants import RuntimeGrantWriter
from deeptutor.access.casdoor_translation import Permission


def _present(row, organization, model_id):
    return (
        row.get("owner") == organization
        and row.get("model") == model_id
        and row.get("isEnabled") is True
        and str(row.get("effect") or "").lower() == "allow"
        and row.get("groups") == [organization + "/all-users"]
        and not row.get("users")
        and not row.get("roles")
        and row.get("resources") == ["system:create-knowledge-base"]
        and "use" in (row.get("actions") or [])
    )


def main(argv=None, *, writer_factory=RuntimeGrantWriter):
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="add the missing policy")
    args = parser.parse_args(argv)
    writer = None
    try:
        writer = writer_factory()
        organization = writer.config.organization
        model_id = writer.config.model_id
        if any(
            _present(row, organization, model_id)
            for row in writer.permission_rows()
        ):
            print("Library creation policy already present.")
            return 0
        if not args.apply:
            print("Would add all-users -> system:create-knowledge-base (use) allow policy.")
            return 0
        policy = Permission(
            "group:" + organization + "/all-users",
            "system:create-knowledge-base",
            ("use",),
        ).object(organization, model_id)
        writer.add_permission(policy, actor="ensure_create_library_default")
        print("Added all-users -> system:create-knowledge-base (use) allow policy.")
        return 0
    except Exception as exc:
        # Provider messages can contain URLs or credentials; print only the type.
        print(f"Could not check or add the library creation policy ({type(exc).__name__}).")
        return 2
    finally:
        if writer:
            writer.close()


if __name__ == "__main__":
    raise SystemExit(main())
