"""Build derived dense artifacts for a published fulltext_index KB version, without reparsing."""

import argparse
import asyncio
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services.rag.hybrid.client import SiliconFlow  # noqa: E402
from deeptutor.services.rag.hybrid.config import HybridConfig, endpoint_url  # noqa: E402
from deeptutor.services.rag.hybrid.index import build_index  # noqa: E402
from deeptutor.services.rag.index_probe import latest_published_fulltext_index_version  # noqa: E402
from deeptutor.services.rag.kb_paths import resolve_kb_dir  # noqa: E402


async def run(args: argparse.Namespace) -> None:
    kb_dir = resolve_kb_dir(str(args.kb_base_dir), args.kb)
    version = latest_published_fulltext_index_version(kb_dir)
    if args.version is not None:
        from deeptutor.services.rag.index_probe import inspect_provider_index

        if Path(args.version).name != args.version or args.version in {".", ".."}:
            raise ValueError("kb_version_invalid")
        directory = kb_dir / args.version
        probe = inspect_provider_index("library_search", directory)
        version = {"ready": probe.ready, "storage_path": str(directory)}
    if not version or not version.get("ready"):
        raise ValueError("published_version_missing")
    url = endpoint_url(args.embed_url)
    manifest = await build_index(
        Path(version["storage_path"]),
        SiliconFlow(HybridConfig.from_env()),
        batch_size=args.batch_size,
        embed_url=url,
        key_env=args.key_env,
        embed_model=args.embed_model,
        restart=args.restart,
    )
    # Artifact identity only: no text, URL credentials, or API keys.
    print(json.dumps(manifest, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--kb-base-dir", type=Path, required=True)
    parser.add_argument(
        "--version", help="Published version directory name (default: latest published)"
    )
    config = HybridConfig.from_env()
    parser.add_argument("--embed-url", default=config.embed_url, help="Full embedding endpoint")
    parser.add_argument("--embed-model", default=config.embed_model)
    parser.add_argument("--key-env", default=config.key_env, help="Key env name; empty for no auth")
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument(
        "--restart", action="store_true", help="Archive the embedding checkpoint and start again"
    )
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        parser.error("--batch-size must be positive")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run(args))
    except Exception as exc:
        print(f"dense_build_failed code={type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
