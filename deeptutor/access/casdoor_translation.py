"""Pure legacy-grant translation into deny-override Permission rows and memberships."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from urllib.parse import quote

from .entry import ResourceType


def exec_override_decision(enabled, *, personal_deny, personal_marker):
    """Resolve a personal exec delta independently of shared/default policy rows."""
    if personal_deny:
        return False
    return enabled if personal_marker else None


def personal_exec_override(rows, subject, enabled, *, model_id, default_set=False):
    """Resolve personal Deny/override first, then legacy defaults.

    The personal inherit marker means deployment inheritance (legacy None),
    suppressing the default grant's setting. Shared rows cannot mark a personal override.
    """
    denied = marked = inherited = False
    for row in rows:
        if (
            row.get("model") != model_id
            or row.get("isEnabled") is not True
            or row.get("users") != [subject]
            or row.get("groups")
            or row.get("roles")
            or "use" not in (row.get("actions") or [])
        ):
            continue
        effect = str(row.get("effect") or "").lower()
        resources = row.get("resources") or []
        denied |= effect == "deny" and "system:exec-enabled" in resources
        marked |= effect == "allow" and "system:exec-override" in resources
        inherited |= effect == "allow" and "system:exec-inherit" in resources
    if denied or marked:
        return exec_override_decision(enabled, personal_deny=denied, personal_marker=marked)
    return enabled if default_set and not inherited else None


def casdoor_name(user_id: str, login: str) -> str:
    if not user_id or not login:
        raise ValueError("Missing account mapping")
    return (
        login
        if re.fullmatch(r"[A-Za-z0-9_-]+", login)
        else ("u-" + hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:24])
    )


def encode(resource_type: ResourceType, canonical_id: str, *, whole_type=False) -> str:
    if whole_type:
        if canonical_id != "*":
            raise ValueError("Whole-type policy requires a wildcard")
        return resource_type.value + ":*"
    return resource_type.value + ":" + quote(canonical_id, safe="-._~")


@dataclass(frozen=True, order=True)
class Permission:
    subject: str
    resource: str
    actions: tuple[str, ...]
    effect: str = "Allow"

    @property
    def name(self):
        content = "\0".join((self.subject, self.resource, self.effect, *self.actions))
        return "grant-" + hashlib.sha256(content.encode()).hexdigest()[:24]

    def object(self, organization="gradus", model_id="gradus/model-gradus"):
        field = (
            "groups"
            if self.subject.startswith("group:")
            else (
                "roles"
                if self.subject in {organization + "/admin", organization + "/user"}
                else "users"
            )
        )
        subject = self.subject.removeprefix("group:")
        return {
            "owner": organization,
            "name": self.name,
            "model": model_id,
            "resources": [self.resource],
            "actions": list(self.actions),
            field: [subject],
            "effect": self.effect,
            "isEnabled": True,
        }

    def rows(self, organization="gradus"):
        return tuple(
            (
                self.subject,
                self.resource,
                action,
                self.effect.lower(),
                "",
                organization + "/" + self.name,
            )
            for action in self.actions
        )


@dataclass(frozen=True)
class Translation:
    permissions: tuple[Permission, ...]
    memberships: tuple[tuple[str, str], ...]
    names: tuple[tuple[str, str], ...]


def translate(
    accounts,
    default_grant,
    personal_grants,
    *,
    libraries=(),
    references=None,
    organization="gradus",
) -> Translation:
    """Translate immutable inputs; references map legacy ids to owner-canonical ids.

    No files, credentials, identity loaders, or policy APIs are consulted. Missing
    owner references abort translation rather than inventing resource scopes.
    """
    from deeptutor.multi_user.grants import normalize_grant, validate_grant

    accounts = tuple(accounts)
    refs = references or {}
    permissions: set[Permission] = set()
    memberships: set[tuple[str, str]] = set()
    names = {}
    used_names = set()
    for account in accounts:
        uid, login = account["id"], account["username"]
        name = casdoor_name(uid, login)
        if uid in names or name in used_names or name in {"admin", "user"}:
            raise ValueError("Colliding account mapping")
        names[uid] = name
        used_names.add(name)

    def group(name):
        return "group:" + organization + "/" + name

    def add(subject, kind, rid, actions, *, wildcard=False):
        permission = Permission(
            subject, encode(ResourceType(kind), rid, whole_type=wildcard), tuple(sorted(actions))
        )
        permissions.add(permission)
        return permission

    def reference(kind, value):
        try:
            result = refs[kind][value]
        except KeyError:
            raise ValueError("Missing owner resource reference") from None
        if not isinstance(result, str) or not result or result == "*":
            raise ValueError("Invalid owner resource reference")
        return result

    def normalized(uid, payload):
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ValueError("Malformed grant")
        validate_grant(payload)
        for key in ("knowledge_bases", "skills"):
            if key in payload and (
                not isinstance(payload[key], list)
                or any(not isinstance(item, dict) for item in payload[key])
            ):
                raise ValueError("Malformed assignments")
        if "models" in payload and (
            not isinstance(payload["models"], dict)
            or not isinstance(payload["models"].get("llm", []), list)
            or any(
                not isinstance(item, dict) or not isinstance(item.get("model_ids"), list)
                for item in payload["models"].get("llm", [])
            )
        ):
            raise ValueError("Malformed model assignments")
        for key in ("enabled_tools", "mcp_tools"):
            if payload.get(key) is not None and not isinstance(payload[key], list):
                raise ValueError("Malformed tool list")
            if any(not isinstance(value, str) or not value for value in payload.get(key) or []):
                raise ValueError("Malformed tool name")
        if payload.get("exec_enabled") is not None and type(payload["exec_enabled"]) is not bool:
            raise ValueError("Malformed exec override")
        grant = normalize_grant(uid, payload)
        validate_grant(grant)
        return grant

    def assignments(subject, grant):
        for assignment in grant["models"]["llm"]:
            for mid in assignment["model_ids"]:
                rid = reference("model", assignment["profile_id"] + "/" + mid)
                add(subject, "model", rid, ("use",))
        for assignment in grant["knowledge_bases"]:
            value = (
                assignment.get("resource_id")
                or assignment.get("id")
                or (assignment.get("name") or assignment.get("kb_name"))
            )
            add(subject, "knowledge_base", reference("knowledge_base", value), ("read", "use"))

    def other_fields(subject, grant):
        for skill in grant["skills"]:
            value = skill.get("skill_id") or skill.get("id")
            add(subject, "skill", reference("skill", value), ("read", "use"))
        tools = grant["enabled_tools"]
        if tools is None:
            add(subject, "tool", "*", ("use",), wildcard=True)
            add(subject, "system", "tools-default", ("use",))
        else:
            from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

            for name in set(tools) & set(USER_TOGGLEABLE_TOOL_NAMES):
                add(subject, "tool", name, ("use",))
        for name in grant["mcp_tools"] or []:
            add(subject, "mcp_tool", reference("mcp_tool", name), ("use",))
        override = grant["exec_enabled"]
        if override is not None and not subject.startswith("group:"):
            add(subject, "system", "exec-override", ("use",))
        if override is not None:
            if override:
                add(subject, "system", "exec-enabled", ("use",))

    def grant_permissions(subject, grant):
        before = len(permissions_list)
        assignments(subject, grant)
        other_fields(subject, grant)
        return set(permissions_list[before:])

    if set(personal_grants) - set(names):
        raise ValueError("Unknown personal-grant account")
    default = normalized("__default__", default_grant)
    assignments(group("all-users"), default)
    add(group("all-users"), "system", "create-knowledge-base", ("use",))
    other_fields(group("default-standard"), default)
    if default["exec_enabled"] is not None:
        add(group("default-standard"), "system", "exec-default", ("use",))
    shared_resources = set()
    for library in libraries:
        if library["visible"] and not library["connected"] and library["type"] == "book":
            shared_resources.add(
                add(
                    group("standard-users"), "knowledge_base", library["id"], ("read", "use")
                ).resource
            )

    # Keep the default group as the inherited baseline.  Personal policies are
    # the delta from that baseline: allows add resources and denies remove them.
    permissions_list = []
    original_add = add

    def add(subject, kind, rid, actions, *, wildcard=False):
        permission = original_add(subject, kind, rid, actions, wildcard=wildcard)
        permissions_list.append(permission)
        return permission

    admin = organization + "/admin"
    # Cross-account session powers are deliberately limited to audited reads.
    for kind, actions in {
        "system": ("manage",),
        "tool": ("use",),
        "mcp_tool": ("use",),
        "model": ("use",),
        "knowledge_base": ("read", "use", "write"),
        "skill": ("read", "use", "write"),
        "session": ("read",),
        "persona": ("read", "use", "write"),
    }.items():
        add(admin, kind, "*", actions, wildcard=True)
    add(admin, "system", "tools-default", ("use",))

    for account in sorted(accounts, key=lambda row: row["id"]):
        uid = account["id"]
        subject = organization + "/" + names[uid]
        role = account.get("role", "user")
        if role not in {"admin", "user", "teacher", "student"}:
            raise ValueError("Unknown account role")
        memberships.add((subject, organization + ("/admin" if role == "admin" else "/user")))
        if role == "admin":
            continue
        if uid in personal_grants:
            grant = normalized(uid, personal_grants[uid])
            desired = grant_permissions(subject, grant)
            baseline = grant_permissions(subject, default)
            permissions.difference_update(desired | baseline)
            for permission in desired - baseline:
                permissions.add(permission)
            exec_value = grant["exec_enabled"]
            personal_exec = exec_override_decision(
                exec_value,
                personal_deny=exec_value is False,
                personal_marker=exec_value is not None,
            )
            if personal_exec is not None:
                permissions.add(Permission(subject, "system:exec-override", ("use",)))
            elif default["exec_enabled"] is not None:
                permissions.add(Permission(subject, "system:exec-inherit", ("use",)))
            if personal_exec is False:
                permissions.add(Permission(subject, "system:exec-enabled", ("use",), effect="Deny"))
            from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

            if default["enabled_tools"] is None and grant["enabled_tools"] is not None:
                for name in set(USER_TOGGLEABLE_TOOL_NAMES) - set(grant["enabled_tools"]):
                    permissions.add(
                        Permission(
                            subject, encode(ResourceType.tool, name), ("use",), effect="Deny"
                        )
                    )
            for permission in baseline - desired:
                if permission.resource in shared_resources:
                    continue
                if permission.resource.startswith("tool:") and grant["enabled_tools"] is None:
                    continue
                if permission.resource != "tool:*" or default["enabled_tools"] is not None:
                    if (
                        permission.resource == "system:exec-enabled"
                        and grant["exec_enabled"] is None
                    ):
                        continue
                    if permission.resource in {"system:tools-default", "system:exec-override"}:
                        continue
                    permissions.add(
                        Permission(subject, permission.resource, permission.actions, effect="Deny")
                    )
            # A zero delta still belongs to a personal grant and must survive
            # subsequent default edits without becoming a default follower.
            permissions.add(Permission(subject, "system:grant-personal", ("use",)))
        memberships.add((subject, group("all-users")))
        memberships.add((subject, group("default-standard")))
        memberships.add((subject, group("standard-users")))
    return Translation(
        tuple(sorted(permissions)), tuple(sorted(memberships)), tuple(sorted(names.items()))
    )
