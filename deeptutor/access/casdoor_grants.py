"""Privileged Casdoor grant projection and grant-editor writes."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import logging
import os
import sqlite3
from urllib.parse import unquote

from .casdoor_translation import Permission, casdoor_name, encode, personal_exec_override
from .entry import ResourceType
from .provisioning import MigrationWriter, ProvisioningError, migration_config

_DEFAULT_GROUPS = ("gradus/all-users", "gradus/default-standard")
_STANDARD_GROUP = "gradus/standard-users"
_MODEL_ID = "gradus/model-gradus"
logger = logging.getLogger(__name__)


class RuntimeGrantWriter:
    """Resource policies use runtime credentials, deadlines and the existing model."""

    def __init__(self):
        from .casdoor_client import CasdoorClient

        self.client = CasdoorClient.from_env()
        self.config = self.client.config

    def close(self):
        self.client.close()

    def permission_rows(self):
        from .casdoor_client import Deadline, Denied

        deadline = Deadline()
        result = []
        for page in range(1, 101):
            rows, total = self.client.call("get-permissions", ("", page), deadline)
            if not isinstance(rows, list) or type(total) is not int:
                raise Denied("malformed_permissions")
            result.extend(rows)
            if len(result) == total:
                return _valid(result)
            if not rows or len(result) > total:
                break
        raise Denied("incomplete_permissions")

    def _write(self, operation, value, actor):
        from .casdoor_client import Deadline, Denied

        if value.get("owner") != self.config.organization:
            raise Denied("permission_owner")
        logger.info("Casdoor runtime actor=%s operation=%s target=%s",
                    actor, operation, value["name"])
        if self.client.call(operation, value, Deadline()) not in ("Affected", True):
            raise Denied("unconfirmed_permission_write")

    def add_permission(self, value, *, actor):
        if value.get("model") != self.config.model_id:
            raise ValueError("Permission model mismatch")
        self._write("add-permission", value, actor)

    def delete_permission(self, value, *, actor):
        self._write("delete-permission",
                    {"owner": value["owner"], "name": value["name"]}, actor)


def _account(user_id):
    from deeptutor.multi_user.identity import get_user_by_id

    found = get_user_by_id(user_id)
    if found is None:
        raise ProvisioningError("unknown account")
    return found


def _subject(user_id):
    username, _ = _account(user_id)
    return "gradus/" + casdoor_name(user_id, username)


def _valid(rows):
    return [
        row
        for row in rows
        if (
            isinstance(row, dict)
            and row.get("model") == _MODEL_ID
            and row.get("isEnabled") is True
            and str(row.get("effect") or "").lower() in {"allow", "deny"}
        )
    ]


def _resources(row):
    resources = row.get("resources")
    actions = row.get("actions")
    if not isinstance(resources, list) or not isinstance(actions, list):
        return ()
    actions = frozenset(action for action in actions if isinstance(action, str))
    if not actions:
        return ()
    return tuple(
        (resource, actions) for resource in resources if isinstance(resource, str) and resource
    )


def _logical(kind, value):
    if kind == "mcp_tool" and value.startswith(("admin:", "account:", "workspace:", "builtin:")):
        return value
    if kind == "mcp_tool" and value.startswith("_shared:"):
        return value[len("_shared:") :]
    if kind == "mcp_tool" and ":mcp_tool:" in value:
        return value.rsplit(":mcp_tool:", 1)[1]
    return value


def _canonical(kind, value):
    if kind in {"model", "knowledge_base", "skill"} and value.startswith(
        ("admin:", "account:", "workspace:", "builtin:")
    ):
        return value
    if kind == "mcp_tool" and value.startswith(
        ("_shared:", "admin:", "account:", "workspace:", "builtin:")
    ):
        return value
    if kind in {"tool", "system"}:
        return value
    return {
        "model": "admin:model:" + value,
        "knowledge_base": "admin:kb:" + value,
        "skill": "admin:skill:" + value,
        "mcp_tool": "_shared:" + value,
    }[kind]


def _key_match(value, pattern):
    """The resource-pattern subset used by Casbin keyMatch."""
    if value == pattern:
        return True
    if "*" not in pattern:
        return False
    prefix, suffix = pattern.split("*", 1)
    return value.startswith(prefix) and value.endswith(suffix)


def evaluate_rows(rows, subject, resource, action, *, groups=()):
    """Evaluate rows with Casdoor's allow-plus-deny policy effect."""
    allowed = denied = False
    subjects = {subject, *groups}
    for row in _valid(rows):
        row_subjects = {
            *(row.get("users") or []),
            *(row.get("roles") or []),
            *(("group:" + group) for group in row.get("groups") or []),
        }
        if not subjects & row_subjects or action not in (row.get("actions") or []):
            continue
        if any(_key_match(resource, pattern) for pattern in row.get("resources") or []):
            if str(row.get("effect") or "").lower() == "deny":
                denied = True
            else:
                allowed = True
    return allowed and not denied


def _available(user_id, kind, value):
    if kind == "tool":
        from .casdoor_backend import tool_names

        return value in tool_names()
    if kind == "system":
        return value == "exec-enabled"
    try:
        from .account import Principal
        from .casdoor_resources import listing_candidates

        candidates = []
        for administrative in (False, True):
            try:
                candidates.extend(
                    listing_candidates(Principal(user_id, ""), ResourceType(kind), administrative)
                )
            except Exception:
                continue
        return any(value in {row[0], row[1]} for row in candidates)
    except Exception:
        return False


def project(rows, user_id, *, administrator=False, subject=None):
    """Project effective default and direct Permission rows into grant fields."""
    from deeptutor.multi_user.grants import empty_grant, normalize_grant
    from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

    grant = empty_grant(user_id)
    subject = subject if subject is not None else _subject(user_id)
    models, knowledge_bases, skills = {}, {}, {}
    tools, mcp_tools = set(), set()
    tool_wildcard, tools_default_marker, denied_tools = False, False, set()
    denied_resources = set()
    for row in _valid(rows):
        if _STANDARD_GROUP in set(row.get("groups") or []):
            continue
        effect = str(row.get("effect") or "").lower()
        for resource, actions in _resources(row):
            key = (resource, tuple(sorted(actions)))
            if effect == "deny":
                denied_resources.add(key)
                if resource.startswith("tool:") and resource != "tool:*" and "use" in actions:
                    name = unquote(resource.split(":", 1)[1])
                    if name in USER_TOGGLEABLE_TOOL_NAMES:
                        denied_tools.add(name)
                continue
            if resource.startswith("model:") and "use" in actions:
                canonical = unquote(resource.split(":", 1)[1])
                if "/" in canonical:
                    profile, model = canonical.rsplit("/", 1)
                    models.setdefault(
                        (profile, not _available(user_id, "model", canonical)), set()
                    ).add(model)
            elif resource.startswith("knowledge_base:") and {"read", "use"} & actions:
                canonical = unquote(resource.split(":", 1)[1])
                knowledge_bases[canonical] = not _available(user_id, "knowledge_base", canonical)
            elif resource.startswith("skill:") and {"read", "use"} & actions:
                canonical = unquote(resource.split(":", 1)[1])
                skills[canonical] = not _available(user_id, "skill", canonical)
            elif resource.startswith("tool:") and "use" in actions:
                if resource == "tool:*":
                    tool_wildcard = True
                else:
                    name = unquote(resource.split(":", 1)[1])
                    if name in USER_TOGGLEABLE_TOOL_NAMES:
                        tools.add(name)
            elif resource.startswith("mcp_tool:") and "use" in actions:
                mcp_tools.add(_logical("mcp_tool", unquote(resource.split(":", 1)[1])))
            elif resource == "system:tools-default" and "use" in actions:
                tools_default_marker = True

    if tool_wildcard and not tools_default_marker:
        # A bare wildcard is an actual Casbin wildcard, but not the editor's
        # null/default marker. Project its toggleable effect as an explicit list.
        tools.update(USER_TOGGLEABLE_TOOL_NAMES)
    elif tools_default_marker and not tool_wildcard:
        # A stale marker grants nothing; project the remaining explicit rows.
        tools_default_marker = False

    for resource, actions in denied_resources:
        if resource.startswith("model:") and "use" in actions:
            canonical = unquote(resource.split(":", 1)[1])
            if "/" in canonical:
                profile, model = canonical.rsplit("/", 1)
                for key in list(models):
                    if key[0] == profile:
                        models[key].discard(model)
        elif resource.startswith("knowledge_base:"):
            knowledge_bases.pop(unquote(resource.split(":", 1)[1]), None)
        elif resource.startswith("skill:"):
            skills.pop(unquote(resource.split(":", 1)[1]), None)
        elif resource.startswith("mcp_tool:"):
            mcp_tools.discard(_logical("mcp_tool", unquote(resource.split(":", 1)[1])))

    grant["models"]["llm"] = [
        {
            "profile_id": profile,
            "model_ids": sorted(model_ids),
            **({"available": False} if unavailable else {}),
        }
        for (profile, unavailable), model_ids in sorted(models.items())
        if model_ids
    ]
    grant["knowledge_bases"] = [
        {
            "resource_id": _logical("knowledge_base", value),
            **({"available": False} if unavailable else {}),
        }
        for value, unavailable in sorted(knowledge_bases.items())
    ]
    grant["skills"] = [
        {"skill_id": _logical("skill", value), **({"available": False} if unavailable else {})}
        for value, unavailable in sorted(skills.items())
    ]
    grant["enabled_tools"] = (
        None
        if tool_wildcard and tools_default_marker and not denied_tools
        else sorted(
            (set(USER_TOGGLEABLE_TOOL_NAMES) - denied_tools)
            if tool_wildcard
            else tools - denied_tools
        )
    )
    grant["mcp_tools"] = None if administrator else sorted(mcp_tools)
    grant["exec_enabled"] = (
        None
        if administrator
        else personal_exec_override(
            rows,
            subject,
            evaluate_rows(
                rows,
                subject,
                "system:exec-enabled",
                "use",
                groups=tuple("group:" + group for group in _DEFAULT_GROUPS),
            ),
            model_id=_MODEL_ID,
            default_set=any(
                row.get("effect") == "Allow"
                and row.get("resources") == ["system:exec-default"]
                and set(row.get("groups") or []) & set(_DEFAULT_GROUPS)
                for row in _valid(rows)
            ),
        )
    )
    return normalize_grant(user_id, grant)


def _writer():
    return MigrationWriter(migration_config(os.environ.get("CASDOOR_INTERNAL_URL", "")))


def _personal_marker(row):
    return (
        len(row.get("users") or []) == 1
        and not row.get("roles")
        and not row.get("groups")
        and str(row.get("effect") or "").lower() == "allow"
        and row.get("resources") == ["system:grant-personal"]
        and "use" in (row.get("actions") or [])
    )


def has_individual_grant(user_id):
    username, _ = _account(user_id)
    writer = _writer()
    try:
        return any(
            _personal_marker(row)
            for row in _valid(
                writer.permission_rows(subject="gradus/" + casdoor_name(user_id, username))
            )
        )
    finally:
        writer.close()


def load_grant(user_id):
    username, record = _account(user_id)
    writer = _writer()
    try:
        subject = "gradus/" + casdoor_name(user_id, username)
        user = writer.read("user", {"owner": writer.config.organization, "id": user_id}, by_id=True)
        if (
            not isinstance(user, dict)
            or user.get("name") != casdoor_name(user_id, username)
            or user.get("owner") != writer.config.organization
        ):
            raise ProvisioningError("account identity mismatch")
        rows = _valid(writer.permission_rows(subject=subject))
        if str(record.get("role") or "user") != "admin":
            rows.extend(
                row
                for row in _valid(writer.permission_rows())
                if set(row.get("groups") or []) & set(_DEFAULT_GROUPS)
            )
        return project(rows, user_id, administrator=str(record.get("role") or "user") == "admin")
    finally:
        writer.close()


def _permission_semantics(value):
    return (
        value.get("model"),
        tuple(value.get("resources") or ()),
        tuple(sorted(value.get("actions") or ())),
        tuple(sorted(value.get("users") or ())),
        tuple(sorted(value.get("roles") or ())),
        tuple(sorted(value.get("groups") or ())),
        str(value.get("effect") or "").lower(),
        value.get("isEnabled"),
    )


def _permission_rows(user_id, grant, *, effect="Allow", subject=None):
    """Translate submitted assignments into direct, one-resource rows."""
    subject = subject if subject is not None else _subject(user_id)
    permissions = []

    def add(kind, value, actions):
        if kind == "tool" and value == "*":
            resource = encode(ResourceType.tool, "*", whole_type=True)
        elif kind == "system":
            resource = encode(ResourceType.system, value)
        else:
            resource = encode(ResourceType(kind), _canonical(kind, value))
        permissions.append(Permission(subject, resource, tuple(actions), effect=effect).object())

    for assignment in grant["models"]["llm"]:
        profile = assignment.get("profile_id")
        for model in assignment.get("model_ids") or []:
            if isinstance(profile, str) and isinstance(model, str) and profile and model:
                add("model", profile + "/" + model, ("use",))
    for item in grant["knowledge_bases"]:
        value = item.get("resource_id") or item.get("id")
        if isinstance(value, str) and value:
            add("knowledge_base", value, ("read", "use"))
    for item in grant["skills"]:
        value = item.get("skill_id") or item.get("id")
        if isinstance(value, str) and value:
            add("skill", value, ("read", "use"))
    if grant["enabled_tools"] is None:
        add("tool", "*", ("use",))
        add("system", "tools-default", ("use",))
    else:
        for name in grant["enabled_tools"]:
            if isinstance(name, str) and name:
                add("tool", name, ("use",))
    for name in grant["mcp_tools"] or []:
        if isinstance(name, str) and name:
            add("mcp_tool", name, ("use",))
    if grant["exec_enabled"] is not None:
        add("system", "exec-override", ("use",))
        add("system", "exec-enabled", ("use",))
    return permissions


def _validate_deny_rows(rows, record, user_id, *, subject=None):
    if str(record.get("role") or "user") == "admin":
        raise ProvisioningError("administrators cannot receive Deny permissions")
    subject = subject if subject is not None else _subject(user_id)
    for row in rows:
        if str(row.get("effect") or "").lower() != "deny":
            continue
        if row.get("users") != [subject] or row.get("roles") or row.get("groups"):
            raise ProvisioningError("Deny permissions must target one user")
        if any("*" in resource for resource in row.get("resources") or []):
            raise ProvisioningError("Deny permissions cannot use wildcard resources")
        if any(
            resource.startswith("system:") and resource != "system:exec-enabled"
            for resource in row.get("resources") or []
        ):
            raise ProvisioningError("Deny permissions cannot target this system resource")


def _grant_rows(user_id, grant, default_rows, shared_rows=()):
    defaults = {
        (resource, tuple(sorted(actions)))
        for row in default_rows
        for resource, actions in _resources(row)
        if str(row.get("effect") or "").lower() == "allow"
    }
    desired = _permission_rows(user_id, grant)
    wanted = {(row["resources"][0], tuple(sorted(row["actions"]))) for row in desired}
    default_wildcard = ("tool:*", ("use",)) in defaults
    result = [
        row
        for row in desired
        if (
            row["resources"] == ["system:exec-override"]
            or (
                (row["resources"][0], tuple(sorted(row["actions"]))) not in defaults
                and not (
                    default_wildcard
                    and row["resources"][0].startswith("tool:")
                    and row["resources"][0] != "tool:*"
                )
            )
        )
    ]
    if grant["exec_enabled"] is None and ("system:exec-default", ("use",)) in defaults:
        result.append(Permission(_subject(user_id), "system:exec-inherit", ("use",)).object())
    if default_wildcard and grant["enabled_tools"] is not None:
        from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

        wanted_tools = set(grant["enabled_tools"])
        for name in set(USER_TOGGLEABLE_TOOL_NAMES) - wanted_tools:
            result.append(
                Permission(
                    _subject(user_id), encode(ResourceType.tool, name), ("use",), effect="Deny"
                ).object()
            )
    # A false exec setting is an explicit denial of the inherited capability.
    exec_key = ("system:exec-enabled", ("use",))
    if grant["exec_enabled"] is False:
        wanted.discard(exec_key)
        result = [
            row
            for row in result
            if (row["resources"][0], tuple(sorted(row["actions"]))) != exec_key
        ]
        result.append(
            Permission(_subject(user_id), exec_key[0], exec_key[1], effect="Deny").object()
        )
    elif grant["exec_enabled"] is True and exec_key in defaults:
        result = [
            row
            for row in result
            if (row["resources"][0], tuple(sorted(row["actions"]))) != exec_key
        ]
    for resource, actions in defaults - wanted:
        if resource in {
            "tool:*",
            "system:tools-default",
            "system:exec-override",
            "system:exec-default",
            "system:create-knowledge-base",
        }:
            continue
        if resource.startswith("tool:") and grant["enabled_tools"] is None:
            continue
        if resource == "system:exec-enabled" and grant["exec_enabled"] is None:
            continue
        if all(
            evaluate_rows(
                shared_rows,
                "",
                resource,
                action,
                groups=("group:" + _STANDARD_GROUP,),
            )
            for action in actions
        ):
            continue
        result.append(Permission(_subject(user_id), resource, actions, effect="Deny").object())
    result.append(Permission(_subject(user_id), "system:grant-personal", ("use",)).object())
    return result


def _same_grant(left, right):
    def clean(value):
        if isinstance(value, dict):
            return {
                key: clean(item)
                for key, item in value.items()
                if key not in {"available", "source", "access"}
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return clean(left) == clean(right)


@contextmanager
def _save_lock(user_id, *, scope="user"):
    # The turn coordinator has only expiring turn/leader leases, no mutex API.
    # A per-user SQLite write transaction serializes workers on the shared data
    # volume without lease expiry during provider I/O; process death releases it.
    from deeptutor.multi_user.paths import SYSTEM_ROOT

    directory = SYSTEM_ROOT / "casdoor-grant-locks"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256((scope + ":" + user_id).encode()).hexdigest() + ".sqlite3")
    connection = sqlite3.connect(path, timeout=30)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield
    finally:
        connection.close()


@contextmanager
def clearing_account(user_id, *, actor):
    """Remove all that Casdoor holds for a shut-out account while the caller deletes it.

    Nothing can be granted to the account until the caller is done. After a failure it can be
    called again and goes on with what is left.
    """
    with ExitStack() as locks:
        try:
            locks.enter_context(_save_lock("default-editor", scope="system"))
            locks.enter_context(_save_lock(user_id))
            _clear_account(user_id, actor=actor)
        except _RenamedAccount as exc:
            logger.error("Casdoor names a deleted account differently user_id=%s", user_id)
            raise ProvisioningError(str(exc), category="retry_required") from None
        except Exception as exc:
            logger.error(
                "Casdoor permissions of a deleted account remain user_id=%s reason=%s",
                user_id,
                exc if isinstance(exc, ProvisioningError) else type(exc).__name__,
            )
            raise ProvisioningError(
                "The account is disabled but keeps its permissions; delete it again",
                category="retry_required",
            ) from None
        yield


def remove_library_permissions(user_id, *, actor):
    """Remove every permission that names a library of a deleted account, denials last.

    Returns how many went. Raises unless Casdoor, asked again, names none of them any more; it can
    then be called again and goes on with what is left. A permission that cannot be read stops it
    if the account's id occurs there; any other is none of its business and only logged.
    """
    from .casdoor_resources import library_owner

    writer = _writer()
    unreadable = set()

    def unrelated(row):
        """Pass over a permission that cannot be read, unless it may be about this account."""
        text = str(row.get("resources"))
        if user_id in text or user_id in unquote(text):
            raise ProvisioningError("An unreadable permission may be about this account")
        if row.get("name") not in unreadable:
            unreadable.add(row.get("name"))
            logger.warning("Casdoor permission cannot be read and stays name=%s", row.get("name"))

    def naming():
        rows = [
            row for row in writer.permission_rows() if row.get("model") == writer.config.model_id
        ]
        if not any(isinstance(row.get("resources"), list) for row in rows):
            # The default permissions are always there, so this is not what is in use.
            raise ProvisioningError("Casdoor named no permission at all")
        found = []
        for row in rows:
            resources = row.get("resources")
            try:
                if not isinstance(resources, list):
                    raise ValueError("Unreadable permission resources")
                ours = [library_owner(resource) == user_id for resource in resources]
            except ValueError:
                unrelated(row)
                continue
            if any(ours):
                if not all(ours):
                    raise ProvisioningError("A permission also names something of others")
                found.append(row)
        return found

    def allowing(rows):
        return [row for row in rows if str(row.get("effect") or "").lower() != "deny"]

    try:
        with _save_lock("default-editor", scope="system"):
            rows = naming()
            allowed = allowing(rows)
            for row in allowed:
                writer.delete_permission(row, actor=actor)
            if allowed and allowing(naming()):
                raise ProvisioningError("Library permission removal could not be verified")
            denials = [row for row in rows if row not in allowed]
            for row in denials:
                writer.delete_permission(row, actor=actor)
            if denials and naming():
                raise ProvisioningError("Library permission removal could not be verified")
            return len(rows)
    finally:
        writer.close()


class _RenamedAccount(ProvisioningError):
    """Casdoor holds the permissions under a name this app does not know."""


def _clear_account(user_id, *, actor):
    from deeptutor.multi_user.identity import get_user_by_id

    found = get_user_by_id(user_id)
    if found is None:
        return  # Another request has deleted it.
    name = casdoor_name(user_id, found[0])
    writer = _writer()
    try:
        subject = writer.config.organization + "/" + name

        def account():
            """The account in Casdoor; None if it is gone there."""
            user = writer.read(
                "user", {"owner": writer.config.organization, "id": user_id}, by_id=True
            )
            if user is None:
                return None
            if user.get("id") != user_id or user.get("owner") != writer.config.organization:
                raise ProvisioningError("account identity mismatch")
            if user.get("name") != name:
                raise _RenamedAccount(
                    "The account is disabled, but Casdoor has it under another name, so its"
                    " permissions were left alone; whoever runs the server has to settle the name first"
                )
            return user

        def naming(rows):
            return [row for row in rows if subject in (row.get("users") or [])]

        def permissions():
            return [
                row
                for row in writer.permission_rows(subject=subject)
                if row.get("model") == writer.config.model_id
            ]

        def others(row):
            return [user for user in row["users"] if user != subject]

        def remove(rows):
            for row in rows:
                if others(row) or row.get("groups") or row.get("roles"):
                    writer.set_members("permission", row, others(row), actor=actor)
                else:
                    writer.delete_permission(row, actor=actor)

        user = account()
        for role in naming(writer.role_rows()):
            writer.set_members("role", role, others(role), actor=actor)
        # Denials go last, after the groups they narrow: the administrator may enable the
        # account again after a stop halfway, and it must not be allowed more than before.
        rows = permissions()
        denials = [row for row in rows if str(row.get("effect") or "").lower() == "deny"]
        remove(row for row in rows if row not in denials)
        if user is not None and user.get("groups"):
            writer.set_user_groups(user, [], actor=actor)
            if (account() or {}).get("groups"):
                raise ProvisioningError("Group removal could not be verified")
        if naming(writer.role_rows()) or any(
            str(row.get("effect") or "").lower() == "allow" for row in permissions()
        ):
            logger.error(
                "Casdoor allow permissions or roles of a deleted account remain user_id=%s",
                user_id,
            )
            raise ProvisioningError("Allow or role removal could not be verified")
        remove(denials)
        if permissions() or naming(writer.role_rows()) or (account() or {}).get("groups"):
            raise ProvisioningError("Permission removal could not be verified")
    finally:
        writer.close()


def save_grant(user_id, grant, *, actor):
    with _save_lock("default-editor", scope="system"), _save_lock(user_id):
        return _save_grant(user_id, grant, actor=actor)


def reset_grant(user_id, *, actor):
    with _save_lock("default-editor", scope="system"), _save_lock(user_id):
        return _save_grant(user_id, None, actor=actor)


def _save_grant(user_id, grant, *, actor):
    """Reconcile personal rows.

    Removals (new Denies and obsolete Allow deletions) land before additions, so
    a failure never leaves a right that neither the old nor new grant gives.
    """
    username, record = _account(user_id)
    writer = _writer()
    try:
        subject = "gradus/" + casdoor_name(user_id, username)
        user = writer.read("user", {"owner": writer.config.organization, "id": user_id}, by_id=True)
        if (
            not isinstance(user, dict)
            or user.get("name") != casdoor_name(user_id, username)
            or user.get("owner") != writer.config.organization
        ):
            raise ProvisioningError("account identity mismatch")
        if str(record.get("role") or "user") == "admin":
            raise ProvisioningError("administrators cannot receive grants")
        shared = _valid(writer.permission_rows())
        defaults = [row for row in shared if set(row.get("groups") or []) & set(_DEFAULT_GROUPS)]
        existing = [
            row
            for row in _valid(writer.permission_rows(subject=subject))
            if subject in (row.get("users") or [])
            and row.get("resources") != ["system:create-knowledge-base"]
        ]
        for row in existing:
            if row.get("users") != [subject] or row.get("roles") or row.get("groups"):
                raise ProvisioningError("cannot edit a Permission shared with another subject")
        desired = [] if grant is None else _grant_rows(user_id, grant, defaults, shared)
        _validate_deny_rows(desired, record, user_id)

        def read():
            rows = [
                row for row in _valid(writer.permission_rows(subject=subject))
                if row.get("resources") != ["system:create-knowledge-base"]
            ]
            if any(
                row.get("users") != [subject] or row.get("roles") or row.get("groups")
                for row in rows
            ):
                raise ProvisioningError("cannot repair a shared Permission")
            return rows

        _reconcile(writer, existing, desired, read, actor=actor)
        return bool(existing) if grant is None else grant
    except Exception as exc:
        logger.critical("Casdoor grant save failed for user_id=%s", user_id)
        if isinstance(exc, ProvisioningError):
            raise
        raise ProvisioningError("Casdoor grant transition failed") from exc
    finally:
        writer.close()


def _reconcile(writer, existing, desired, read, *, actor):
    current = {row.get("name") or row.get("id"): row for row in existing}
    current_semantics = {_permission_semantics(row): name for name, row in current.items()}
    desired = [
        row | {"name": current_semantics[_permission_semantics(row)]}
        if _permission_semantics(row) in current_semantics
        else row
        for row in desired
    ]
    target = {row["name"]: row for row in desired}
    try:
        _write_transition(writer, current, target, actor)
        actual = {row.get("name") or row.get("id"): row for row in read()}
        if set(actual) != set(target) or any(
            _permission_semantics(actual[name]) != _permission_semantics(row)
            for name, row in target.items()
        ):
            raise ProvisioningError("Permission transition could not be verified")
    except Exception:
        _repair(writer, target, read, actor)
        raise


def _repair(writer, target, read, actor):
    current = {row.get("name") or row.get("id"): row for row in read()}
    changed = {
        name
        for name in current.keys() & target.keys()
        if _permission_semantics(current[name]) != _permission_semantics(target[name])
    }
    # A changed provider identity gets a fresh name, so a replacement Deny can
    # land before the wider row is deleted.
    if changed:
        target = dict(target)
        for name in changed:
            row = target.pop(name)
            digest = hashlib.sha256(repr(_permission_semantics(row)).encode()).hexdigest()[:24]
            replacement = "repair-" + digest
            target[replacement] = row | {"name": replacement}
    _write_transition(writer, current, target, actor)
    if sorted(map(_permission_semantics, read())) != sorted(
        map(_permission_semantics, target.values())
    ):
        raise ProvisioningError("Permission repair could not be verified")


def _write_transition(writer, current, target, actor):
    additions = [row for name, row in target.items() if name not in current]
    removals = [row for name, row in current.items() if name not in target]
    for row in additions:
        if _personal_marker(row):
            writer.add_permission(row, actor=actor)
    for row in additions:
        if str(row["effect"]).lower() == "deny":
            writer.add_permission(row, actor=actor)
    for row in removals:
        if str(row["effect"]).lower() == "allow":
            writer.delete_permission(row, actor=actor)
    for row in additions:
        if str(row["effect"]).lower() == "allow" and not _personal_marker(row):
            writer.add_permission(row, actor=actor)
    for row in removals:
        if str(row["effect"]).lower() == "deny":
            writer.delete_permission(row, actor=actor)


def _default_rows(rows):
    selected = [row for row in _valid(rows) if set(row.get("groups") or []) & set(_DEFAULT_GROUPS)]
    for row in selected:
        if (
            len(row.get("groups") or []) != 1
            or row.get("users")
            or row.get("roles")
            or str(row.get("effect") or "").lower() != "allow"
        ):
            raise ProvisioningError("cannot edit a shared or denied default Permission")
    return selected


def load_default_grant():
    with _save_lock("default-editor", scope="system"):
        writer = _writer()
        try:
            rows = _default_rows(writer.permission_rows())
            return {
                "grant": project(rows, "__default__", subject=""),
                "configured": bool(rows),
            }
        finally:
            writer.close()


def _default_permissions(grant):
    # Reuse the personal encoder, but never publish personal exec markers on groups.
    rows = _permission_rows("__default__", grant, subject="")
    result = [
        Permission("group:" + _DEFAULT_GROUPS[0],
                   "system:create-knowledge-base", ("use",)).object()
    ]
    for row in rows:
        resource = row["resources"][0]
        if resource in {"system:exec-override", "system:exec-enabled"}:
            continue
        group = _DEFAULT_GROUPS[0 if resource.startswith(("model:", "knowledge_base:")) else 1]
        result.append(Permission("group:" + group, resource, tuple(row["actions"])).object())
    if grant["exec_enabled"] is not None:
        result.append(
            Permission("group:" + _DEFAULT_GROUPS[1], "system:exec-default", ("use",)).object()
        )
    if grant["exec_enabled"] is True:
        result.append(
            Permission("group:" + _DEFAULT_GROUPS[1], "system:exec-enabled", ("use",)).object()
        )
    return result


def save_default_grant(grant, *, actor):
    # All editors take the system lock before any user lock. Rebase personal
    # deltas in the same transition so changing defaults cannot broaden them.
    with _save_lock("default-editor", scope="system"), ExitStack() as locks:
        writer = _writer()
        try:
            rows = _valid(writer.permission_rows())
            defaults = _default_rows(rows)
            desired = _default_permissions(grant)
            target_defaults = list(desired)
            subjects = {row["users"][0] for row in rows if _personal_marker(row)}
            personal_subjects = set()
            existing = list(defaults)
            for subject in sorted(subjects):
                user = writer.read(
                    "user", {"owner": "gradus", "name": subject.removeprefix("gradus/")}
                )
                if (
                    not user
                    or not user.get("id")
                    or user.get("owner") != writer.config.organization
                    or "gradus/" + str(user.get("name")) != subject
                ):
                    raise ProvisioningError("unknown personal Permission account")
                uid = user["id"]
                username, record = _account(uid)
                if subject != "gradus/" + casdoor_name(uid, username):
                    raise ProvisioningError("account identity mismatch")
                personal = [
                    row for row in rows if subject in (row.get("users") or [])
                    and row.get("resources") != ["system:create-knowledge-base"]
                ]
                if str(record.get("role") or "user") == "admin":
                    if any(str(row.get("effect") or "").lower() == "deny" for row in personal):
                        raise ProvisioningError("administrators cannot receive Deny permissions")
                    continue
                locks.enter_context(_save_lock(uid))
                if any(
                    row.get("users") != [subject] or row.get("groups") or row.get("roles")
                    for row in personal
                ):
                    raise ProvisioningError("cannot edit a Permission shared with another subject")
                effective = project([*defaults, *personal], uid, subject=subject)
                rebased = _grant_rows(uid, effective, target_defaults, rows)
                _validate_deny_rows(rebased, record, uid, subject=subject)
                existing.extend(personal)
                desired.extend(rebased)
                personal_subjects.add(subject)

            def read():
                stored = _valid(writer.permission_rows())
                selected = _default_rows(stored)
                for row in stored:
                    if (
                        personal_subjects & set(row.get("users") or [])
                        and row.get("resources") != ["system:create-knowledge-base"]
                    ):
                        if (
                            len(row.get("users") or []) != 1
                            or row.get("roles")
                            or row.get("groups")
                        ):
                            raise ProvisioningError("cannot repair a shared Permission")
                        selected.append(row)
                return selected

            _reconcile(writer, existing, desired, read, actor=actor)
            return grant
        except Exception as exc:
            logger.critical("Casdoor default grant save failed")
            if isinstance(exc, ProvisioningError):
                raise
            raise ProvisioningError("Casdoor default grant transition failed") from exc
        finally:
            writer.close()
