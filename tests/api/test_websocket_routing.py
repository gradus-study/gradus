# Modified by the Gradus project, 2026.
"""WebSocket routes must not inherit HTTP-only application dependencies."""

from deeptutor.api.main import app
from tests.api.route_introspection import iter_effective_websocket_routes


def test_websocket_routes_share_one_canonical_namespace() -> None:
    expected_paths = {
        "/ws",
        "/ws/questions/judge",
        "/ws/knowledge-bases/{kb_name}/progress",
        "/ws/mastery-paths",
    }
    websocket_routes = {route.path: route for route in iter_effective_websocket_routes(app)}

    assert set(websocket_routes) == expected_paths
