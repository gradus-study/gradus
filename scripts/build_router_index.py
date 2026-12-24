# Modified by the Gradus project, 2026.
"""Regenerate the lazy API routing index after changing router declarations.

Run with the project's Python environment: python scripts/build_router_index.py
Use --check to verify the committed index is current (CI does this).
The index is an optimization only: an unreadable index falls back to eager load.
"""

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DEEPTUTOR_CHAT_ENGINE"] = "python"

from starlette.routing import WebSocketRoute  # noqa: E402

from deeptutor.api.main import _router_loader  # noqa: E402
from deeptutor.api.router_loader import INDEX_PATH, render_index, unindexed_modules  # noqa: E402

routers = {}
for reference, router in _router_loader.records.items():
    # Router-level lifecycle callbacks must be installed eagerly by FastAPI.
    if (
        router.on_startup
        or router.on_shutdown
        or type(router.lifespan_context).__name__ != "_DefaultLifespan"
    ):
        continue
    patterns = []
    for route in router.routes:
        if not hasattr(route, "path") or not hasattr(route, "name"):
            raise ValueError(f"Unsupported nested route: {reference}")
        patterns.append(
            {
                "path": route.path,
                "name": route.name,
                "kind": "websocket" if isinstance(route, WebSocketRoute) else "http",
                "methods": sorted(getattr(route, "methods", None) or []),
            }
        )
    routers[reference] = patterns
text = render_index(routers, unindexed_modules(routers))
if "--check" in sys.argv[1:]:
    current = INDEX_PATH.read_text(encoding="utf-8") if INDEX_PATH.exists() else None
    if current != text:
        print(f"{INDEX_PATH.name} is stale; run python scripts/build_router_index.py")
        sys.exit(1)
    print(f"{INDEX_PATH.name} is up to date")
else:
    INDEX_PATH.write_text(text, encoding="utf-8")
    print(f"Indexed {len(routers)} routers; {sum(map(len, routers.values()))} routes")
