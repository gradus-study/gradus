"""Synthetic Casdoor policies and owner/account adapters."""
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import Denied
from deeptutor.access.casdoor_resources import OwnerPlan
from deeptutor.access.casdoor_translation import casdoor_name, translate
from deeptutor.access.entry import Action, ResourceType


def policy_set(catalog, organization="gradus", model_id=None):
    translated = translate(
        catalog["accounts"],
        catalog.get("default_grant"),
        catalog.get("personal_grants", {}),
        libraries=catalog.get("libraries", []),
        references=catalog.get("references", {}),
        organization=organization,
    )
    return {
        "permissions": [
            permission.object(organization, model_id or organization + "/model-gradus")
            for permission in translated.permissions
        ],
        "memberships": [list(row) for row in translated.memberships],
        "names": [list(row) for row in translated.names],
    }
def fixture_backend(catalog, client):
    accounts = {row["id"]: row for row in catalog["accounts"]}

    def account(principal):
        row = accounts.get(getattr(principal, "user_id", None))
        if not row or row.get("disabled") or row.get("deleted"):
            raise Denied("identity")
        return casdoor_name(row["id"], row["username"])

    def owner(principal, action, resource):
        for row in catalog.get("resources", []):
            if row["type"] == resource.type.value and row["id"] == resource.id:
                owned = row.get("owner") == principal.user_id
                shared_kb = resource.type is ResourceType.knowledge_base and resource.id.startswith(
                    "admin:kb:"
                )
                allowed = action.value in row.get(
                    "actions", ["read", "use", "write"] if shared_kb else ["read", "use"]
                )
                return OwnerPlan(
                    row["canonical_id"],
                    available=row.get("available", True),
                    owned=owned,
                    allowed=allowed,
                    admin_required=shared_kb and action is Action.write,
                )
        raise Denied("owner_unavailable")

    return CasdoorBackend(client, account_reader=account, owner_resolver=owner)
