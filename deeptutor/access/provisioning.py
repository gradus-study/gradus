"""Casdoor provisioning writes with dedicated credentials and redacted audit events."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path

import httpx

from .casdoor_client import CasdoorClient, Config

logger = logging.getLogger(__name__)


def library_repair_path(base_dir: Path, name: str) -> Path:
    """Persisted hint for retrying a possibly incomplete Casdoor revoke."""
    return base_dir / ".casdoor-publication" / (hashlib.sha256(name.encode()).hexdigest() + ".json")


def _persisted_library_entry(manager, name):
    from deeptutor.services.file_io import shared_path_lock

    with shared_path_lock(manager.config_file):
        try:
            config = json.loads(manager.config_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(config, dict) or not isinstance(config.get("knowledge_bases"), dict):
            raise ProvisioningError("invalid local knowledge catalog")
        entry = config["knowledge_bases"].get(name)
        return entry if isinstance(entry, dict) else None


def _mark_published(manager, name):
    """Record an explicit ``visible_to_students: true`` after a publish.

    Casdoor-mode runtime checks treat a missing flag as hidden, so a created
    library (whose new entry carries no flag) becomes visible only here, after
    its grant was verified.
    """
    from deeptutor.knowledge.kb_types import is_default_shared_library
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
    from deeptutor.services.file_io import shared_path_lock

    with shared_path_lock(manager.config_file):
        current = _persisted_library_entry(manager, name)
        if (
            current is not None
            and "visible_to_students" not in current
            and is_default_shared_library(current)
        ):
            KnowledgeBaseConfigService.get_instance(manager.config_file).set_kb_config(
                name, {"visible_to_students": True}
            )


@contextmanager
def library_publication(manager, name, entry, *, repair_first=False):
    """Order local visibility and Casdoor policy so hidden data stays hidden.

    ``repair_first`` serves routes that claim a name for a library publication
    never grants (connected libraries): the Permission is first brought in line
    with persisted metadata, revoking any orphan grant for that name, and the
    route's write runs only after that succeeded.
    """
    from .knowledge import admin_kb_base_dir

    if manager.base_dir.resolve() != admin_kb_base_dir().resolve():
        yield
        return
    from deeptutor.knowledge.kb_types import is_default_shared_library
    from deeptutor.services.file_io import atomic_write_json

    from .account import current_principal
    from .casdoor_grants import _reconcile, _save_lock
    from .casdoor_translation import Permission, encode
    from .entry import Action, Resource, ResourceType, require

    principal = current_principal()
    require(principal, Action.manage, Resource(ResourceType.system, "*"))
    resource = encode(ResourceType.knowledge_base, "admin:kb:" + name)
    with _save_lock(resource, scope="library"):
        writer = MigrationWriter(migration_config(os.environ.get("CASDOOR_INTERNAL_URL", "")))
        try:
            group = writer.config.organization + "/standard-users"
            pending = library_repair_path(manager.base_dir, name)

            def read():
                rows = [
                    row
                    for row in writer.permission_rows()
                    if row.get("model") == writer.config.model_id
                    and not str(row.get("name") or "").endswith("-library-access")
                    and group in (row.get("groups") or [])
                    and resource in (row.get("resources") or [])
                ]
                if any(
                    row.get("groups") != [group]
                    or row.get("users")
                    or row.get("roles")
                    or row.get("resources") != [resource]
                    or set(row.get("actions") or []) - {"read", "use"}
                    for row in rows
                ):
                    raise ProvisioningError("cannot edit a shared library Permission")
                return rows

            def desired(value):
                return (
                    [
                        Permission("group:" + group, resource, ("read", "use")).object(
                            writer.config.organization, writer.config.model_id
                        )
                    ]
                    if value is not None and is_default_shared_library(value)
                    else []
                )

            def reconcile(value):
                _reconcile(writer, read(), desired(value), read, actor=principal.user_id)

            try:
                if pending.exists():
                    # A retry hint from an earlier unfinished change: bring the
                    # Permission back in line with local metadata first. Runtime
                    # authorization never reads the hint; it rereads local
                    # visibility after every Casdoor allow.
                    reconcile(_persisted_library_entry(manager, name))
                atomic_write_json(pending, {"resource": resource}, durable=True)
                if entry is not None and is_default_shared_library(entry):
                    # Publish: grant first. Until the caller's metadata write
                    # lands, the library is still hidden locally and runtime
                    # checks deny it despite the grant.
                    reconcile(entry)
                    yield
                    _mark_published(manager, name)
                elif repair_first:
                    reconcile(_persisted_library_entry(manager, name))
                    yield
                    reconcile(_persisted_library_entry(manager, name))
                else:
                    # Hide/delete: change local metadata first, then revoke.
                    # A failed revoke leaves an orphan grant that runtime
                    # checks ignore, and the hint for the next retry.
                    yield
                    reconcile(None)
                pending.unlink(missing_ok=True)
            except Exception:
                # Resolve uncertain provider writes from persisted local metadata.
                # This is repair bookkeeping, never a runtime authorization gate.
                try:
                    reconcile(_persisted_library_entry(manager, name))
                    pending.unlink(missing_ok=True)
                except Exception:
                    logger.error("Library publication repair required target=%s", resource)
                    raise ProvisioningError(
                        "Library publication repair required; retry the operation",
                        category="retry_required",
                    ) from None
                raise
        finally:
            writer.close()


def claim_library_name(manager, name, register):
    """Run a connected-library registration after repairing its name's publication.

    A connected library is never published, but a deleted book of the same name
    may have left an orphan ``standard-users`` grant. In Casdoor mode for the
    admin store the grant is repaired first, or the request fails for retry.
    """
    from .library import library_registration

    with library_registration(manager, name):
        with library_publication(manager, name, None, repair_first=True):
            return register()


MODEL_TEXT = """[request_definition]
r = sub, obj, act
[policy_definition]
p = sub, obj, act, eft, unused, permissionId
[role_definition]
g = _, _
[policy_effect]
e = some(where (p.eft == allow)) && !some(where (p.eft == deny))
[matchers]
m = (r.sub == p.sub || g(r.sub, p.sub)) && keyMatch(r.obj, p.obj) && r.act == p.act
"""


class ProvisioningError(RuntimeError):
    """A safe error category; provider bodies and transport exceptions are secret."""

    def __init__(self, message, *, category="validation"):
        super().__init__(message)
        self.category = category


def migration_config(target):
    """Accept writer credentials exclusively from the provisioning environment."""
    if target.rstrip("/") != os.environ.get("CASDOOR_INTERNAL_URL", "").rstrip("/"):
        raise ProvisioningError("target must match CASDOOR_INTERNAL_URL")
    if os.environ.get("CASDOOR_VERSION", "4.34.0") != "4.34.0":
        raise ProvisioningError("unsupported Casdoor version")
    try:
        return Config(
            target,
            os.environ.get("CASDOOR_ORGANIZATION", ""),
            os.environ.get("CASDOOR_PROVISION_APPLICATION", ""),
            os.environ.get("CASDOOR_PROVISION_CLIENT_ID", ""),
            os.environ.get("CASDOOR_PROVISION_CLIENT_SECRET", ""),
            os.environ.get("CASDOOR_MODEL_ID", ""),
        )
    except Exception:
        raise ProvisioningError("missing or invalid provisioning environment") from None





class MigrationWriter:
    """Audited writes for migration, explicit cutover and account lifecycle operations."""

    def __init__(self, config, *, transport=None):
        self.config = config
        self.audit = []
        self.client = CasdoorClient(config, transport=transport)
        self.http = httpx.Client(
            base_url=config.url.rstrip("/"),
            auth=httpx.BasicAuth(config.client_id, config.client_secret),
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(3, connect=0.25, pool=0.25),
        )

    def close(self):
        self.http.close()
        self.client.close()

    def _request(self, method, operation, **kwargs):
        return self._request_payload(method, operation, **kwargs).get("data")

    def _request_payload(self, method, operation, **kwargs):
        failure = "uncertain_write" if method == "POST" else "read_failed"
        try:
            response = self.http.request(method, "/api/" + operation, **kwargs)
            if not 200 <= response.status_code < 300:
                category = (
                    "definite_failure"
                    if method == "POST" and 400 <= response.status_code < 500
                    else failure
                )
                raise ProvisioningError("Casdoor provisioning HTTP failure", category=category)
            payload = response.json()
            if not isinstance(payload, dict) or payload.get("status") not in {"ok", "error"}:
                raise ProvisioningError("malformed Casdoor response", category=failure)
            if payload["status"] == "error":
                category = "definite_failure" if method == "POST" else failure
                raise ProvisioningError("Casdoor rejected provisioning request", category=category)
            return payload
        except ProvisioningError:
            raise
        except Exception:
            raise ProvisioningError(
                "Casdoor provisioning request failed", category=failure
            ) from None

    def permission_rows(self, *, subject=None, page_size=100):
        """Read Permission objects through the authenticated writer client.

        Casdoor's ``field=value`` filter is substring based, so the final
        exact membership check is required even after a filtered response.
        """
        if subject is not None and (not isinstance(subject, str) or not subject):
            raise ProvisioningError("invalid permission subject")
        if type(page_size) is not int or not 1 <= page_size <= 1000:
            raise ProvisioningError("invalid permission page size")
        page = 1
        rows = []
        total = None
        while True:
            params = {
                "owner": self.config.organization,
                "p": page,
                "pageSize": page_size,
            }
            if subject is not None:
                params.update(field="users", value=subject)
            payload = self._request_payload("GET", "get-permissions", params=params)
            data = payload.get("data")
            reported = payload.get("data2")
            if not isinstance(data, list) or type(reported) is not int or reported < 0:
                raise ProvisioningError("malformed permission response")
            if total is None:
                total = reported
            elif total != reported:
                raise ProvisioningError("inconsistent permission response")
            if any(not isinstance(row, dict) for row in data):
                raise ProvisioningError("malformed permission row")
            rows.extend(data)
            if len(rows) > total:
                raise ProvisioningError("inconsistent permission response")
            if len(rows) == total:
                break
            if not data:
                raise ProvisioningError("incomplete permission response")
            page += 1
            if page > total + 1:
                raise ProvisioningError("invalid permission pagination")
        if subject is None:
            return rows
        return [
            row for row in rows if isinstance(row.get("users"), list) and subject in row["users"]
        ]

    @staticmethod
    def _permission_target(value):
        if not isinstance(value, dict):
            raise ProvisioningError("malformed permission target")
        owner = value.get("owner")
        name = value.get("name") or value.get("id")
        if not isinstance(owner, str) or not owner or not isinstance(name, str) or not name:
            raise ProvisioningError("malformed permission target")
        return {"owner": owner, "name": name}

    @staticmethod
    def _permission_shape(value):
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("resources"), list)
            or len(value["resources"]) != 1
            or not isinstance(value.get("actions"), list)
            or not value["actions"]
            or value.get("model") is None
            or str(value.get("effect") or "").lower() not in {"allow", "deny"}
            or value.get("isEnabled") is not True
        ):
            raise ProvisioningError("invalid permission write")

    def _audit_write(self, event):
        self.audit.append(event)
        logger.info(
            "Casdoor provisioning actor=%s operation=%s target=%s time=%s",
            event["actor"],
            event["operation"],
            event["target"],
            event["time"],
        )

    def add_permission(self, value, *, actor):
        """Add one validated Permission and record a redacted audit event."""
        self._permission_shape(value)
        target = self._permission_target(value)
        event = {
            "actor": actor,
            "time": datetime.now(timezone.utc).isoformat(),
            "operation": "add-permission",
            "target": target["owner"] + "/" + target["name"],
            "outcome": "attempted",
        }
        self._audit_write(event)
        try:
            result = self._request("POST", "add-permission", json=value)
            if result != "Affected" and result is not True:
                raise ProvisioningError("unconfirmed permission write", category="uncertain_write")
        except ProvisioningError as exc:
            event["outcome"] = exc.category
            raise
        event["outcome"] = "verified"

    def delete_permission(self, value, *, actor):
        """Delete one existing Permission by its provider identity."""
        target = self._permission_target(value)
        event = {
            "actor": actor,
            "time": datetime.now(timezone.utc).isoformat(),
            "operation": "delete-permission",
            "target": target["owner"] + "/" + target["name"],
            "outcome": "attempted",
        }
        self._audit_write(event)
        try:
            result = self._request("POST", "delete-permission", json=target)
            if result != "Affected" and result is not True:
                raise ProvisioningError(
                    "unconfirmed permission deletion", category="uncertain_write"
                )
        except ProvisioningError as exc:
            event["outcome"] = exc.category
            raise
        event["outcome"] = "verified"

    def set_user_groups(self, value, groups, *, actor):
        """Persist a default/personal membership transition through the writer."""
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            raise ProvisioningError("malformed target account")
        if not isinstance(groups, list) or any(not isinstance(group, str) for group in groups):
            raise ProvisioningError("malformed account groups")
        target = self.config.organization + "/" + value["name"]
        event = {
            "actor": actor,
            "time": datetime.now(timezone.utc).isoformat(),
            "operation": "update-user",
            "target": target,
            "outcome": "attempted",
        }
        self._audit_write(event)
        try:
            result = self._request(
                "POST",
                "update-user",
                params={"id": target, "columns": "groups"},
                json={"owner": self.config.organization, "name": value["name"], "groups": groups},
            )
            if result != "Affected" and result is not True:
                raise ProvisioningError(
                    "unconfirmed account group write", category="uncertain_write"
                )
        except ProvisioningError as exc:
            event["outcome"] = exc.category
            raise
        event["outcome"] = "verified"

    def role_rows(self):
        """Every role with its members; Casdoor keeps them on the role, not on the user."""
        rows = self._request("GET", "get-roles", params={"owner": self.config.organization})
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in rows
        ):
            raise ProvisioningError("malformed role response")
        return rows

    def set_members(self, kind, value, users, *, actor):
        """Replace the accounts a ``permission`` or ``role`` names; all else in it stays."""
        if kind not in {"permission", "role"}:
            raise ProvisioningError("invalid membership write")
        target = self._permission_target(value)
        identity = target["owner"] + "/" + target["name"]
        event = {
            "actor": actor,
            "time": datetime.now(timezone.utc).isoformat(),
            "operation": "update-" + kind,
            "target": identity,
            "outcome": "attempted",
        }
        self._audit_write(event)
        try:
            result = self._request(
                "POST",
                "update-" + kind,
                params={"id": identity},
                # Casdoor writes the whole object, so a missing field would be emptied.
                json=value | {"users": users},
            )
            if result != "Affected" and result is not True:
                raise ProvisioningError("unconfirmed membership write", category="uncertain_write")
        except ProvisioningError as exc:
            event["outcome"] = exc.category
            raise
        event["outcome"] = "verified"

    def read(self, kind, value, *, by_id=False):
        if kind == "user" and by_id:
            params = {"owner": value["owner"], "userId": value["id"]}
        else:
            params = {"id": value["owner"] + "/" + value["name"]}
        result = self._request("GET", "get-" + kind, params=params)
        if result is not None and not isinstance(result, dict):
            raise ProvisioningError("malformed target object")
        return result

    def configure_model(self, *, apply=False):
        """Compare exact text hashes; successful update-model may return data:null."""
        value = {
            "owner": self.config.organization,
            "name": self.config.model_id.split("/")[1],
        }

        def digest(current):
            if (
                not isinstance(current, dict)
                or any(current.get(key) != item for key, item in value.items())
                or not isinstance(current.get("modelText"), str)
            ):
                raise ProvisioningError("missing or invalid target model")
            return hashlib.sha256(current["modelText"].encode("utf-8")).hexdigest()

        current = self.read("model", value)
        hashes = {
            "current_sha256": digest(current),
            "expected_sha256": hashlib.sha256(MODEL_TEXT.encode("utf-8")).hexdigest(),
        }
        if not apply or hashes["current_sha256"] == hashes["expected_sha256"]:
            return hashes
        event = {
            "actor": "gr472-configure-model",
            "time": datetime.now(timezone.utc).isoformat(),
            "operation": "update-model",
            "target": self.config.model_id,
            "outcome": "attempted",
        }
        self._audit_write(event)
        try:
            self._request(
                "POST",
                "update-model",
                params={"id": self.config.model_id},
                json=current | {"modelText": MODEL_TEXT},
            )
            try:
                matches = digest(self.read("model", value)) == hashes["expected_sha256"]
            except Exception:
                matches = False
            if not matches:
                raise ProvisioningError("model read-back mismatch", category="uncertain_write")
        except ProvisioningError as exc:
            event["outcome"] = exc.category
            raise
        event["outcome"] = "verified"
        return hashes

    def activation_account(self, value):
        """Require the immutable id and mapped login to identify one held account."""
        current = self.read("user", value, by_id=True)
        named = self.read("user", value)
        for row in (current, named):
            if (
                not isinstance(row, dict)
                or any(row.get(key) != value[key] for key in ("owner", "name", "id"))
                or row.get("isDeleted") is not False
                or type(row.get("isForbidden")) is not bool
            ):
                raise ProvisioningError("missing, deleted or conflicting target account")
        if current["isForbidden"] != named["isForbidden"]:
            raise ProvisioningError("inconsistent target account state")
        return current





def account_lifecycle_actor() -> str:
    """Capture the actor before local denial; writer authorization happens afterward."""
    from .account import Unauthenticated, current_principal

    try:
        return current_principal().user_id
    except Unauthenticated:
        return ""


def enable_account(user_id: str, *, actor: str) -> None:
    from deeptutor.multi_user.identity import get_user_by_id

    from .account import current_principal
    from .casdoor_translation import casdoor_name
    from .entry import Action, Resource, ResourceType, require

    event = {
        "actor": actor,
        "operation": "enable-user",
        "target": user_id,
        "time": datetime.now(timezone.utc).isoformat(),
        "outcome": "attempted",
    }
    writer = None
    logger.info("Casdoor provisioning %s", event)
    try:
        principal = current_principal()
        if not actor or actor != principal.user_id:
            raise ProvisioningError("Account lifecycle requires an explicit actor")
        require(principal, Action.manage, Resource(ResourceType.system, "*"))
        stored = get_user_by_id(user_id)
        if stored is None:
            raise ProvisioningError("Unknown local account")
        writer = MigrationWriter(migration_config(os.environ.get("CASDOOR_INTERNAL_URL", "")))
        reference = {"owner": writer.config.organization, "id": user_id}

        def read():
            data = writer.read("user", reference, by_id=True)
            if (
                not isinstance(data, dict)
                or data.get("id") != user_id
                or data.get("owner") != writer.config.organization
                or data.get("name") != casdoor_name(user_id, stored[0])
                or data.get("isDeleted", False) is not False
                or type(data.get("isForbidden")) is not bool
            ):
                raise ProvisioningError("Provider account identity mismatch")
            return data

        data = read()
        if data["isForbidden"]:
            result = writer._request(
                "POST",
                "update-user",
                params={
                    "id": writer.config.organization + "/" + data["name"],
                    "columns": "is_forbidden",
                },
                json={
                    "owner": writer.config.organization,
                    "name": data["name"],
                    "isForbidden": False,
                },
            )
            if result != "Affected" and result is not True:
                raise ProvisioningError("Account enable unconfirmed", category="uncertain_write")
        if read()["isForbidden"] is not False:
            raise ProvisioningError("Account enable unconfirmed", category="uncertain_write")
        event["outcome"] = "verified"
    except Exception:
        event["outcome"] = "retry_required"
        raise ProvisioningError(
            "Local account remains disabled; retry the Casdoor enable", category="retry_required"
        ) from None
    finally:
        logger.info("Casdoor provisioning %s", event)
        if writer is not None:
            writer.close()


def forbid_account(user_id: str, *, actor: str) -> None:
    """Set only isForbidden; deletion retains the provider's immutable identity."""
    event_time = datetime.now(timezone.utc).isoformat()
    logger.info(
        "Casdoor provisioning actor=%s operation=forbid-user target=%s time=%s outcome=attempted",
        actor,
        user_id,
        event_time,
    )
    writer = None
    try:
        from .account import current_principal
        from .entry import Action, Resource, ResourceType, require

        principal = current_principal()
        if not actor or principal.user_id != actor:
            raise ProvisioningError("Account lifecycle requires an explicit actor")
        require(principal, Action.manage, Resource(ResourceType.system, "*"))
        writer = MigrationWriter(migration_config(os.environ.get("CASDOOR_INTERNAL_URL", "")))
        data = writer.read("user", {"owner": writer.config.organization, "id": user_id}, by_id=True)
        # A previously deleted provider account already denies new logins.
        if data is not None:
            if (
                data.get("id") != user_id
                or data.get("owner") != writer.config.organization
                or not isinstance(data.get("name"), str)
                or not data["name"]
            ):
                raise ProvisioningError("Provider account identity mismatch")
            if data.get("isForbidden") is not True and data.get("isDeleted") is not True:
                target = writer.config.organization + "/" + data["name"]
                result = writer._request(
                    "POST",
                    "update-user",
                    params={"id": target, "columns": "is_forbidden"},
                    json={
                        "owner": writer.config.organization,
                        "name": data["name"],
                        "isForbidden": True,
                    },
                )
                if result != "Affected" and result is not True:
                    raise ProvisioningError(
                        "Account forbid unconfirmed", category="uncertain_write"
                    )
                current = writer.read(
                    "user", {"owner": writer.config.organization, "id": user_id}, by_id=True
                )
                if (
                    not isinstance(current, dict)
                    or current.get("id") != user_id
                    or current.get("isForbidden") is not True
                ):
                    raise ProvisioningError(
                        "Account forbid unconfirmed", category="uncertain_write"
                    )
    except Exception:
        logger.error(
            "Casdoor provisioning actor=%s operation=forbid-user target=%s time=%s outcome=retry_required",
            actor,
            user_id,
            event_time,
        )
        raise ProvisioningError(
            "Local account remains disabled; retry the Casdoor forbid", category="retry_required"
        ) from None
    finally:
        if writer is not None:
            writer.close()
    logger.info(
        "Casdoor provisioning actor=%s operation=forbid-user target=%s time=%s outcome=verified",
        actor,
        user_id,
        event_time,
    )
