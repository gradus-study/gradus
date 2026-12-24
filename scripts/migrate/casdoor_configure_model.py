"""Compare the accepted model text, or update and read it back with --apply.

Credentials and namespace use the Casdoor provisioning environment.
Exit 0 means comparison/verification succeeded; exit 2 means validation, provider
or read-back failure. Dry-run (the default) prints only current/expected SHA-256.
"""

from __future__ import annotations

import argparse
import json
import logging
import os

from deeptutor.access.provisioning import MigrationWriter, ProvisioningError, migration_config


def main(argv=None, *, writer_factory=MigrationWriter):
    # httpx logs request URLs at INFO, and Casdoor URLs carry account names.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default=os.environ.get("CASDOOR_INTERNAL_URL", ""))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    writer = None
    try:
        writer = writer_factory(migration_config(args.target))
        print(json.dumps(writer.configure_model(apply=args.apply)))
        return 0
    except Exception as exc:
        report = {"error": str(exc) if isinstance(exc, ProvisioningError) else "model setup failed"}
        if isinstance(exc, ProvisioningError):
            report["failure_category"] = exc.category
        print(json.dumps(report))
        return 2
    finally:
        if writer:
            writer.close()


if __name__ == "__main__":
    raise SystemExit(main())
