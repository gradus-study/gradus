# Modified by the Gradus project, 2026.
"""Defer unrelated API schemas in the experimental native-engine profile.

The generated index contains only routing patterns. Authentication, dependency
injection and handlers always come from the original FastAPI router.
OpenAPI expands every router before schema generation.

The index is JSON Lines, one route per line, routers sorted by reference and
routes in declaration order (matching order matters). It carries no global
fingerprint, so branches that add different routes merge without conflicts.
Freshness is enforced by CI (``build_router_index.py --check`` and the
repository-index test). At startup a cheap guard also requires the index to
account for exactly the router modules on disk (indexed or listed as
``unindexed``); otherwise it warns and loads eagerly. An unreadable index
also disables deferral.
"""

from __future__ import annotations

from copy import copy
from importlib import import_module
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI
from starlette.routing import BaseRoute, Match, Route, WebSocketRoute

from deeptutor.services.file_io import read_text

logger = logging.getLogger(__name__)

INDEX_PATH = Path(__file__).with_name("router_index.jsonl")


def router_modules() -> set[str]:
    """Dotted names of the router modules on disk (private modules excluded)."""
    root = Path(__file__).with_name("routers")
    return {
        ".".join(("deeptutor.api.routers", *path.relative_to(root).with_suffix("").parts))
        for path in root.rglob("*.py")
        if not any(part.startswith("_") for part in path.relative_to(root).parts)
    }


def unindexed_modules(routers: dict[str, list[dict]]) -> list[str]:
    """Router modules on disk that have no deferred entry (helpers, lifecycle routers)."""
    indexed = {reference.split(":", 1)[0] for reference in routers}
    return sorted(router_modules() - indexed)


def render_index(routers: dict[str, list[dict]], unindexed: list[str] | None = None) -> str:
    """Serialize as JSON Lines: sorted ``unindexed`` module lines, then one line per route."""
    lines = [json.dumps({"unindexed": name}) for name in sorted(unindexed or [])]
    for reference in sorted(routers):
        for pattern in routers[reference]:
            record = {"router": reference, **pattern}
            lines.append(json.dumps(record, ensure_ascii=False, separators=(", ", ": ")))
    return "\n".join(lines) + "\n"


def parse_index(text: str) -> tuple[dict[str, list[dict]], list[str]]:
    routers: dict[str, list[dict]] = {}
    unindexed: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if "unindexed" in record:
            unindexed.append(record["unindexed"])
            continue
        reference = record.pop("router")
        routers.setdefault(reference, []).append(record)
    return routers, unindexed


def index_is_current(routers: dict[str, list[dict]], unindexed: list[str]) -> bool:
    """Cheap staleness guard: the index must account for exactly the modules on disk."""
    accounted = {reference.split(":", 1)[0] for reference in routers} | set(unindexed)
    return accounted == router_modules()


async def _unreachable(*_args: Any) -> None:
    raise RuntimeError("Deferred routing pattern cannot execute a request")


class DeferredRouter(BaseRoute):
    def __init__(
        self, app: FastAPI, reference: str, options: dict[str, Any], patterns: list[dict]
    ) -> None:
        self.app = app
        self.reference = reference
        self.options = options
        self.loaded: APIRouter | None = None
        prefix = options.get("prefix", "")
        self.patterns: list[BaseRoute] = []
        for pattern in patterns:
            path = prefix + pattern["path"]
            if pattern["kind"] == "websocket":
                route = WebSocketRoute(path, _unreachable, name=pattern["name"])
            else:
                route = Route(path, _unreachable, methods=pattern["methods"], name=pattern["name"])
                # Starlette implicitly adds HEAD; FastAPI APIRoute does not.
                route.methods = set(pattern["methods"])
            self.patterns.append(route)

    def load(self) -> APIRouter:
        if self.loaded is None:
            module, attribute = self.reference.split(":", 1)
            router = APIRouter(redirect_slashes=False, dependency_overrides_provider=self.app)
            router.include_router(getattr(import_module(module), attribute), **self.options)
            # Publish only a fully constructed router. There is no await during
            # initialization, so concurrent requests cannot observe half a load.
            self.loaded = router
        return self.loaded

    def matches(self, scope: dict) -> tuple[Match, dict]:
        partial: tuple[Match, dict] = (Match.NONE, {})
        for route in self.patterns:
            match, child = route.matches(scope)
            if match == Match.FULL:
                return match, child
            if match == Match.PARTIAL and partial[0] == Match.NONE:
                partial = (match, child)
        return partial

    async def handle(self, scope: dict, receive: Any, send: Any) -> None:
        await self.load()(scope, receive, send)

    def url_path_for(self, name: str, /, **path_params: Any) -> Any:
        from starlette.routing import NoMatchFound

        for route in self.patterns:
            try:
                return route.url_path_for(name, **path_params)
            except NoMatchFound:
                pass
        raise NoMatchFound(name, path_params)


class RouterLoader:
    def __init__(self, app: FastAPI, *, lazy: bool = False) -> None:
        self.app = app
        self.records: dict[str, APIRouter] = {}
        self.index: dict[str, list[dict]] = {}
        if lazy:
            try:
                routers, unindexed = parse_index(read_text(INDEX_PATH))
                if index_is_current(routers, unindexed):
                    self.index = routers
                else:
                    logger.warning(
                        "router_index.jsonl does not match deeptutor/api/routers; "
                        "loading routers eagerly. Run scripts/build_router_index.py"
                    )
            except (OSError, ValueError, KeyError):
                pass
        original_openapi = app.openapi

        def openapi() -> dict:
            self.expand()
            return original_openapi()

        app.openapi = openapi

    def include(
        self, reference: str, *, exclude_paths: tuple[str, ...] = (), **options: Any
    ) -> None:
        if reference in self.index and not exclude_paths:
            self.app.router.routes.append(
                DeferredRouter(self.app, reference, options, self.index[reference])
            )
        else:
            module, attribute = reference.split(":", 1)
            router = getattr(import_module(module), attribute)
            if exclude_paths:
                router = copy(router)
                prefix = options.get("prefix", "")
                router.routes = [
                    route
                    for route in router.routes
                    if not any(
                        prefix + getattr(route, "path", "") == path
                        or (prefix + getattr(route, "path", "")).startswith(path + "/")
                        for path in exclude_paths
                    )
                ]
            self.records[reference] = router
            self.app.include_router(router, **options)

    def expand(self) -> None:
        routes: list[BaseRoute] = []
        for route in self.app.router.routes:
            routes.extend(route.load().routes if isinstance(route, DeferredRouter) else [route])
        self.app.router.routes[:] = routes
