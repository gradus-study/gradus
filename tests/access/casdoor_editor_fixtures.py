"""Synthetic grant editor and Casdoor server setup."""
import httpx

from deeptutor.access import casdoor_grants
from tests.access.test_casdoor import FakeCasdoor
from tests.access.test_casdoor_grants import GrantCasdoor, writer


def make_catalog(default, personal, *, shared=False):
    ids = ("admin:kb:book", "admin:kb:hidden")
    return {
        "accounts": [{"id": "alice-id", "username": "alice", "role": "user"}],
        "default_grant": default,
        "personal_grants": {} if personal is None else {"alice-id": personal},
        "libraries": [
            {"id": rid, "visible": shared and i == 0, "connected": False, "type": "book"}
            for i, rid in enumerate(ids)
        ],
        "resources": [{"type": "knowledge_base", "id": rid, "canonical_id": rid} for rid in ids]
        + [
            {"type": "model", "id": "admin:model:p/" + mid, "canonical_id": "admin:model:p/" + mid}
            for mid in ("a", "b")
        ],
        "references": {
            "knowledge_base": {rid: rid for rid in ids},
            "model": {"p/" + mid: "admin:model:p/" + mid for mid in ("a", "b")},
        },
        "requests": [],
    }
def editor_for(catalog, monkeypatch):
    remote = FakeCasdoor(catalog)
    editor = GrantCasdoor(remote.policies["permissions"])
    accounts = {row["id"]: row for row in catalog["accounts"]}

    def respond(request):
        if request.url.path == "/api/get-user":
            params = request.url.params
            account = next(
                (
                    row
                    for row in accounts.values()
                    if row["id"] == params.get("userId")
                    or "gradus/" + row["username"] == params.get("id")
                ),
                None,
            )
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": None
                    if account is None
                    else {
                        "id": account["id"],
                        "name": account["username"],
                        "owner": "gradus",
                    },
                },
            )
        return editor(request)

    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(respond))
    monkeypatch.setattr(
        casdoor_grants, "_account", lambda uid: (accounts[uid]["username"], accounts[uid])
    )
    return remote, editor
