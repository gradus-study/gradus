# Modified by the Gradus project, 2026.
"""Resolved capability descriptors for this deployment.

Chat surfaces address capabilities by name, including optional capabilities
registered by plugins. Pages query this registry before offering an entry.

This endpoint exposes the backend-owned identity, manifest, and validated
configuration schema for every turn capability. Presentation remains a
frontend concern.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("/registered")
async def list_registered_capabilities() -> dict[str, list[dict[str, object]]]:
    """Describe every turn capability the deployment can execute."""
    from deeptutor.runtime.registry.capability_registry import get_capability_registry

    descriptors: list[dict[str, object]] = []
    for item in get_capability_registry().get_manifests():
        manifest = {
            key: value for key, value in item.items() if key not in {"request_schema", "kind"}
        }
        descriptors.append(
            {
                "id": str(item["name"]),
                "kind": str(item.get("kind") or "turn"),
                "available": True,
                "manifest": manifest,
                "config_schema": item.get("request_schema") or {},
            }
        )
    descriptors.sort(key=lambda item: str(item["id"]))
    return {"capabilities": descriptors}
