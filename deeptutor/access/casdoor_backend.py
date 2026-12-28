"""Casdoor decisions with fresh identity, owner constraints and bounded operations."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
import json
import logging
import threading
import time

from .account import Principal
from .casdoor_client import LOCAL_READS, CasdoorClient, Config, Deadline, Denied, is_undecided
from .casdoor_translation import casdoor_name, encode, personal_exec_override
from .entry import Action, Busy, Decision, Forbidden, Resource, ResourceType

logger = logging.getLogger(__name__)

_answers: ContextVar[dict[str, object] | None] = ContextVar("casdoor_answers", default=None)


def _plan_or_denial(resolver, *args):
    """Return a denial, since an error raised by a local read ends the whole decision."""
    try:
        return resolver(*args)
    except Denied as exc:
        return exc


@contextmanager
def single_decision() -> Iterator[None]:
    """Ask Casdoor each distinct question once until the block ends.

    Opening one library file checks the storage scope and then the library, and
    each check used to repeat the same account and administrator questions. Only
    received answers are shared, never failures or conclusions, and nothing
    outlives the block: keep it around one authorization step, not around the
    work that follows, so a revocation still applies to the next request.
    """
    if _answers.get() is not None:
        yield
        return
    token = _answers.set({})
    try:
        yield
    finally:
        _answers.reset(token)


#: Every list waits this long at most for the libraries other accounts granted.
GRANTED_SECONDS = 1


@dataclass(frozen=True)
class Local:
    function: object
    args: tuple = ()


@dataclass(frozen=True)
class RPC:
    operation: str
    value: object


def local_account(principal):
    from deeptutor.multi_user.context import account_state_by_id

    if not isinstance(principal, Principal) or not principal.user_id:
        raise Denied("account_unknown")
    stored, denial = account_state_by_id(principal.user_id)
    if stored is None:
        raise Denied(denial)
    return casdoor_name(principal.user_id, stored[0])


class CasdoorBackend:
    """One decision generator serves both sync workers and native async callers."""

    def __init__(self, client=None, *, account_reader=local_account, owner_resolver=None):
        self.client = client
        self._lock = threading.Lock()
        self.account_reader = account_reader
        self._native_owner = owner_resolver is None
        if owner_resolver is None:
            from .casdoor_resources import resolve

            owner_resolver = resolve
        self.owner_resolver = owner_resolver

    def _client(self):
        if self.client is None:
            with self._lock:
                if self.client is None:
                    self.client = CasdoorClient(Config.from_env())
        return self.client

    def _account(self, principal):
        subject, _ = yield from self._account_record(principal)
        return subject

    def _account_record(self, principal):
        """The fresh Casdoor subject and its group memberships."""
        expected_name = yield Local(self.account_reader, (principal,))
        if str(expected_name).lower() in {"admin", "user"}:
            raise Denied("reserved_subject")
        client = self._client()
        data = yield RPC("get-user", principal.user_id)
        if (
            not isinstance(data, dict)
            or data.get("id") != principal.user_id
            or data.get("owner") != client.config.organization
            or data.get("name") != expected_name
            or data.get("isForbidden") is not False
            or data.get("isDeleted", False) is not False
        ):
            raise Denied("account_state")
        groups = data.get("groups")
        groups = frozenset(
            group
            for group in (groups if isinstance(groups, list) else ())
            if isinstance(group, str)
        )
        return client.config.organization + "/" + expected_name, groups

    def _owner(self, subject, principal, action, resource):
        if not self._native_owner:
            return (yield Local(self.owner_resolver, (principal, action, resource)))
        from .casdoor_resources import administrative_scope

        administrative = yield Local(administrative_scope)
        if administrative and not (
            yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*"))
        ):
            raise Denied("owner_scope")
        plan = yield Local(
            _plan_or_denial, (self.owner_resolver, principal, action, resource, administrative)
        )
        if isinstance(plan, Denied):
            raise plan
        return plan

    def _enforce(self, subject, action, resource):
        request = [
            subject,
            encode(
                resource.type,
                resource.id,
                whole_type=resource.type is ResourceType.system and resource.id == "*",
            ),
            action.value,
        ]
        data = yield RPC("enforce", request)
        return self._client().decisions(data, 1, batch=False)[0]

    def _permission_rows(self, text, field="users"):
        """Every Permission row whose *field* contains *text*, paged and checked for consistency."""
        rows, total, page = [], None, 1
        while True:
            data, reported = yield RPC("get-permissions", (text, page, field))
            if (
                not isinstance(data, list)
                or any(not isinstance(row, dict) for row in data)
                or type(reported) is not int
                or reported < 0
                or (total is not None and reported != total)
            ):
                raise Denied("permission_rows")
            total = reported
            rows.extend(data)
            if len(rows) > total:
                raise Denied("permission_total")
            if len(rows) == total:
                return rows
            if not data:
                raise Denied("permission_pagination")
            page += 1

    @staticmethod
    def _personal_allow(rows, subject, resource, action, model_id):
        """An enabled direct user Allow row on this model matching the request."""
        for row in rows:
            users, actions, patterns = (row.get("users"), row.get("actions"), row.get("resources"))
            if (
                row.get("model") == model_id
                and row.get("isEnabled") is True
                and str(row.get("effect") or "").lower() == "allow"
                and isinstance(users, list)
                and subject in users
                and isinstance(actions, list)
                and action.value in actions
                and isinstance(patterns, list)
                and any(_key_match(resource, pattern) for pattern in patterns)
            ):
                return True
        return False

    def _library_visibility(self, policy_ids):
        """Map admin library policy ids to the fresh local visibility answer."""
        from deeptutor.multi_user import paths

        from .casdoor_resources import admin_library_visibility

        if not policy_ids:
            return {}
        names = {pid: pid.removeprefix("admin:kb:") for pid in policy_ids}
        root = paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"
        shown = yield Local(admin_library_visibility, (root, tuple(set(names.values()))))
        return {pid: shown[name] for pid, name in names.items()}

    def _explicit_library_allows(self, subject, groups, action, policy_ids):
        """Policy ids that an assignment other than library publication allows.

        Called only for hidden libraries Casdoor already allowed, so no Deny
        applies. Publication grants only the ``standard-users`` group; any other
        source is an explicit assignment that legacy kept additive: the admin
        role's policies, the default ``all-users`` grant, or a direct user row.
        """
        client = self._client()
        resources = {pid: encode(ResourceType.knowledge_base, pid) for pid in policy_ids}
        requests = [[subject, encode(ResourceType.system, "*", whole_type=True), "manage"]]
        assignments = [
            (group, pid) for group in groups
            if group != client.config.organization + "/standard-users"
            for pid in policy_ids
        ]
        requests += [
            ["group:" + group, resources[pid], action.value] for group, pid in assignments
        ]
        data = yield RPC("batch-enforce", requests)
        values = client.decisions(data, len(requests), batch=True)
        if values[0]:
            return set(policy_ids)
        allowed = {pid for (_, pid), value in zip(assignments, values[1:]) if value}
        remaining = [pid for pid in policy_ids if pid not in allowed]
        if remaining:
            rows = yield from self._permission_rows(subject)
            allowed.update(
                pid
                for pid in remaining
                if self._personal_allow(
                    rows, subject, resources[pid], action, client.config.model_id
                )
            )
        return allowed

    def _granted_libraries(self, principal, subject, groups, administrative):
        """Other accounts' libraries that an access list lets the caller read.

        The search starts from the access-list rows, so its cost follows the
        number of grants and no account's storage is scanned.
        """
        from .casdoor_resources import GrantedLibrary, granted_library_names

        kind = ResourceType.knowledge_base
        rows = yield from self._permission_rows(encode(kind, "account:"), "resources")
        named = {
            resource
            for row in rows
            if subject in (row.get("users") or []) or groups.intersection(row.get("groups") or [])
            for resource in row.get("resources") or []
        }
        names = yield Local(granted_library_names, (principal, named, administrative))
        if not names:
            return ()
        actions = (Action.read, Action.write)
        requests = [
            [subject, encode(kind, library_id), action.value]
            for library_id in names
            for action in actions
        ]
        data = yield RPC("batch-enforce", requests)
        values = self._client().decisions(data, len(requests), batch=True)
        return tuple(
            GrantedLibrary(library_id, name, writable or administrative)
            for (library_id, name), readable, writable in zip(
                names.items(), values[::2], values[1::2]
            )
            if readable
        )

    def _granted_ids(self, principal):
        from .casdoor_resources import administrative_scope

        subject, groups = yield from self._account_record(principal)
        administrative = yield Local(administrative_scope)
        granted = yield from self._granted_libraries(principal, subject, groups, administrative)
        return frozenset(library.id for library in granted)

    def _shared_library_allowed(self, subject, groups, action, plan):
        """After a Casdoor allow, require local visibility or an explicit assignment."""
        if not plan.shared_admin_library or action not in {Action.read, Action.use}:
            return True
        policy_id = plan.canonical_id
        if (yield from self._library_visibility((policy_id,)))[policy_id]:
            return True
        explicit = yield from self._explicit_library_allows(subject, groups, action, (policy_id,))
        return policy_id in explicit

    def _check(self, principal, action, resource):
        subject, groups = yield from self._account_record(principal)
        if not isinstance(action, Action) or not isinstance(resource.type, ResourceType):
            raise Denied("unsupported_request")
        if resource.id == "*" and not (
            resource.type is ResourceType.system and action is Action.manage
        ):
            raise Denied("unsupported_request")
        if resource.type in {ResourceType.tool, ResourceType.system}:
            expected = (
                Action.manage
                if resource.type is ResourceType.system and resource.id != "create-knowledge-base"
                else Action.use
            )
            supported = action is expected
            if resource.type is ResourceType.system:
                supported = supported and resource.id in {"*", "create-knowledge-base"}
            if resource.type is ResourceType.tool:
                names = yield Local(tool_names)
                supported = supported and resource.id in names
            if not supported:
                raise Denied("unsupported_request")
            if resource.type is ResourceType.system and resource.id == "create-knowledge-base":
                # The administrator role owns the system wildcard and implicitly
                # receives the create-library permission.
                return bool(
                    (yield from self._enforce(subject, action, resource))
                    or (yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*")))
                )
            return (yield from self._enforce(subject, action, resource))
        plan = yield from self._owner(subject, principal, action, resource)
        if not plan.available:
            raise Denied("owner_unavailable")
        if plan.owned:
            return plan.allowed
        if not plan.allowed:
            return False
        if plan.admin_required and not (
            (yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*")))
            or (
                action is Action.write
                and (yield from self._enforce(subject, action, Resource(resource.type, plan.canonical_id)))
            )
        ):
            return False
        if plan.selections is not None:
            if (yield from self._enforce(subject, action, resource)):
                return True
            requests = [
                [subject, encode(ResourceType.model, rid), "use"] for rid in plan.selections
            ]
            if not requests:
                return False
            data = yield RPC("batch-enforce", requests)
            return any(self._client().decisions(data, len(requests), batch=True))
        allowed = yield from self._enforce(
            subject, action, Resource(resource.type, plan.canonical_id)
        )
        if allowed and not (yield from self._shared_library_allowed(subject, groups, action, plan)):
            return False
        if allowed and plan.audit:
            yield Local(plan.audit, (principal, Resource(resource.type, plan.canonical_id)))
        return allowed

    def _listing(self, principal, kind):
        if kind not in {
            ResourceType.tool,
            ResourceType.system,
            ResourceType.knowledge_base,
            ResourceType.model,
            ResourceType.mcp_tool,
            ResourceType.skill,
            ResourceType.session,
            ResourceType.persona,
        }:
            raise Denied("listing_not_supported")
        subject, groups = yield from self._account_record(principal)
        if kind in {
            ResourceType.knowledge_base,
            ResourceType.model,
            ResourceType.mcp_tool,
            ResourceType.skill,
            ResourceType.session,
            ResourceType.persona,
        }:
            from .casdoor_resources import administrative_scope

            administrative = yield Local(administrative_scope)
            if administrative and not (
                yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*"))
            ):
                raise Denied("owner_scope")
            from .casdoor_resources import listing_candidates

            candidates = yield Local(listing_candidates, (principal, kind, administrative))
            if kind is ResourceType.session:
                # Session catalog metadata is confined to the caller's stores.
                return "all"
            if kind is ResourceType.model:
                if administrative or (
                    yield from self._enforce(
                        subject, Action.manage, Resource(ResourceType.system, "*")
                    )
                ):
                    return frozenset({"llm"})
                direct = yield from self._enforce(
                    subject, Action.use, Resource(ResourceType.model, "llm")
                )
                shared = [row for row in candidates if not row[2]]
                allowed = []
                if shared:
                    data = yield RPC(
                        "batch-enforce",
                        [[subject, encode(kind, policy_id), "use"] for _, policy_id, _ in shared],
                    )
                    allowed = self._client().decisions(data, len(shared), batch=True)
                return (
                    frozenset({"llm"})
                    if (direct or any(row[2] for row in candidates) or any(allowed))
                    else frozenset()
                )
            action = Action.use if kind is ResourceType.mcp_tool else Action.read
            shared = [row for row in candidates if not row[2]]
            if not shared:
                return frozenset(row[0] for row in candidates)
            data = yield RPC(
                "batch-enforce",
                [[subject, encode(kind, policy_id), action.value] for _, policy_id, _ in shared],
            )
            allowed = self._client().decisions(data, len(shared), batch=True)
            visible = {row[0] for row in candidates if row[2]}
            permitted = [row for row, allow in zip(shared, allowed) if allow]
            if kind is ResourceType.knowledge_base and permitted:
                # Same rule as _check: reread visibility after Casdoor allowed.
                shown = yield from self._library_visibility([row[1] for row in permitted])
                hidden = [row[1] for row in permitted if not shown[row[1]]]
                explicit = (
                    (yield from self._explicit_library_allows(subject, groups, action, hidden))
                    if hidden
                    else set()
                )
                permitted = [row for row in permitted if shown[row[1]] or row[1] in explicit]
            visible.update(row[0] for row in permitted)
            return frozenset(visible)
        candidates = ("*",) if kind is ResourceType.system else (yield Local(tool_names))
        requests = [
            [
                subject,
                encode(kind, item, whole_type=kind is ResourceType.system),
                "manage" if kind is ResourceType.system else "use",
            ]
            for item in candidates
        ]
        data = yield RPC("batch-enforce", requests)
        values = self._client().decisions(data, len(requests), batch=True)
        if kind is ResourceType.system:
            return "all" if values[0] else frozenset()
        return frozenset(
            item
            for item, allowed in zip(candidates, values)
            if allowed and item != "__unrestricted__"
        )

    def _projection(self, principal):
        subject = yield from self._account(principal)
        rows = yield from self._permission_rows(subject)
        data = yield RPC(
            "batch-enforce",
            [[subject, encode(ResourceType.system, "exec-enabled"), "use"]],
        )
        enabled = self._client().decisions(data, 1, batch=True)[0]
        data = yield RPC(
            "batch-enforce",
            [[subject, encode(ResourceType.system, "exec-default"), "use"]],
        )
        default_set = self._client().decisions(data, 1, batch=True)[0]
        return personal_exec_override(
            rows,
            subject,
            enabled,
            model_id=self._client().config.model_id,
            default_set=default_set,
        )

    @staticmethod
    def _finish(generator, value):
        try:
            return False, generator.send(value)
        except StopIteration as result:
            return True, result.value

    def _run(self, generator, operation, resource, fallback, *, raise_busy=False, seconds=None):
        deadline = Deadline(time.monotonic() + seconds) if seconds else Deadline()
        try:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                raise Denied("sync_on_event_loop")
            result = None
            while True:
                finished, step = self._finish(generator, result)
                if finished:
                    deadline.remaining()
                    return step
                if isinstance(step, Local):
                    result = LOCAL_READS.run(deadline, step.function, *step.args)
                else:
                    result = self._ask(step, deadline)
        except Exception as exc:
            self._log(operation, resource, exc, deadline, seconds or 3)
            # Nothing was decided: still refused, but worth asking again.
            # The caller's own storage root involves nothing the request named, so
            # an unexpected failure there is a fault here and not a refusal.
            undecided = is_undecided(exc) or (
                operation == "storage_paths" and not isinstance(exc, Denied)
            )
            if raise_busy and undecided:
                raise Busy("Authorization is busy") from None
            return fallback
        finally:
            generator.close()

    def _ask(self, step, deadline):
        answers = _answers.get()
        if answers is None:
            return self._client().call(step.operation, step.value, deadline)
        question = json.dumps([step.operation, step.value])
        if question not in answers:
            answers[question] = self._client().call(step.operation, step.value, deadline)
        return answers[question]

    async def _arun(
        self, generator, operation, resource, fallback, *, raise_busy=False, seconds=None
    ):
        deadline = Deadline(time.monotonic() + seconds) if seconds else Deadline()
        try:
            async with asyncio.timeout(deadline.remaining()):
                result = None
                while True:
                    finished, step = self._finish(generator, result)
                    if finished:
                        deadline.remaining()
                        return step
                    if isinstance(step, Local):
                        result = await LOCAL_READS.arun(deadline, step.function, *step.args)
                    else:
                        result = await self._client().acall(step.operation, step.value, deadline)
        except Exception as exc:
            self._log(operation, resource, exc, deadline, seconds or 3)
            if raise_busy and is_undecided(exc):
                raise Busy("Authorization is busy") from None
            return fallback
        finally:
            generator.close()

    @staticmethod
    def _log(operation, resource, exc, deadline, seconds=3):
        # The type names an unexpected failure; its message could hold credentials.
        category = str(exc) if isinstance(exc, Denied) else "dependency:" + type(exc).__name__
        resource_id = "".join(
            char for char in str(getattr(resource, "id", "")) if char.isprintable()
        )
        logger.info(
            "access operation=%s type=%s id=%s category=%s elapsed_ms=%.1f",
            operation,
            getattr(getattr(resource, "type", None), "value", "unknown"),
            resource_id,
            category,
            (time.monotonic() - deadline.ends + seconds) * 1000,
        )

    # Lists raise Busy when nothing was decided: an empty one would say "not permitted".
    # A single check stays a refusal unless its answer is shown as a list.

    def check(self, principal, action, resource, *, raise_busy=False):
        allowed = self._run(
            self._check(principal, action, resource),
            "check",
            resource,
            False,
            raise_busy=raise_busy,
        )
        return Decision(allowed, "Casdoor authorization " + ("allowed" if allowed else "denied"))

    async def acheck(self, principal, action, resource, *, raise_busy=False):
        allowed = await self._arun(
            self._check(principal, action, resource),
            "acheck",
            resource,
            False,
            raise_busy=raise_busy,
        )
        return Decision(allowed, "Casdoor authorization " + ("allowed" if allowed else "denied"))

    def require(self, principal, action, resource):
        if not self.check(principal, action, resource).allowed:
            raise Forbidden("Casdoor authorization denied")

    async def arequire(self, principal, action, resource):
        if not (await self.acheck(principal, action, resource)).allowed:
            raise Forbidden("Casdoor authorization denied")

    def list_visible(self, principal, kind):
        resource = Resource(kind, "")
        visible = self._run(
            self._listing(principal, kind), "list_visible", resource, None, raise_busy=True
        )
        if visible is None:
            return frozenset()
        if kind is not ResourceType.knowledge_base:
            return visible
        return visible | self._run(
            self._granted_ids(principal),
            "granted_libraries",
            resource,
            frozenset(),
            seconds=GRANTED_SECONDS,
        )

    async def alist_visible(self, principal, kind):
        resource = Resource(kind, "")
        visible = await self._arun(
            self._listing(principal, kind), "alist_visible", resource, None, raise_busy=True
        )
        if visible is None:
            return frozenset()
        if kind is not ResourceType.knowledge_base:
            return visible
        return visible | await self._arun(
            self._granted_ids(principal),
            "granted_libraries",
            resource,
            frozenset(),
            seconds=GRANTED_SECONDS,
        )

    def exec_override(self, principal):
        return self._run(
            self._projection(principal),
            "exec_override",
            Resource(ResourceType.system, "exec-enabled"),
            False,
        )

    async def aexec_override(self, principal):
        return await self._arun(
            self._projection(principal),
            "exec_override",
            Resource(ResourceType.system, "exec-enabled"),
            False,
        )

    def _tools(self, principal):
        subject = yield from self._account(principal)
        names = yield Local(tool_names)
        data = yield RPC(
            "batch-enforce", [[subject, encode(ResourceType.tool, name), "use"] for name in names]
        )
        values = self._client().decisions(data, len(names), batch=True)
        allowed = {name for name, permitted in zip(names, values) if permitted}
        return None if len(allowed) == len(names) else allowed

    def tools(self, principal):
        return self._run(
            self._tools(principal),
            "tools",
            Resource(ResourceType.tool, ""),
            set(),
            raise_busy=True,
        )

    async def atools(self, principal):
        return await self._arun(
            self._tools(principal),
            "tools",
            Resource(ResourceType.tool, ""),
            set(),
            raise_busy=True,
        )

    def _paths(self, principal, account_only):
        from .casdoor_resources import owner_paths

        subject = yield from self._account(principal)
        administrative = yield from self._enforce(
            subject, Action.manage, Resource(ResourceType.system, "*")
        )
        paths, _ = yield Local(owner_paths, (principal, administrative, account_only))
        return paths

    def storage_paths(self, principal, *, account_only=False):
        result = self._run(
            self._paths(principal, account_only),
            "storage_paths",
            Resource(ResourceType.system, "*"),
            None,
            raise_busy=True,
        )
        if result is None:
            raise Forbidden("Storage scope unavailable")
        return result

    def _knowledge_scope(self, principal):
        from .casdoor_resources import KnowledgeScope, knowledge_scope_candidates

        subject, groups = yield from self._account_record(principal)
        administrative = yield from self._enforce(
            subject, Action.manage, Resource(ResourceType.system, "*")
        )
        root, shared, shared_unreadable = yield Local(
            knowledge_scope_candidates, (principal, administrative)
        )
        allowed = []
        if shared:
            data = yield RPC(
                "batch-enforce",
                [
                    [subject, encode(ResourceType.knowledge_base, f"admin:kb:{name}"), "read"]
                    for name in shared
                ],
            )
            allowed = self._client().decisions(data, len(shared), batch=True)
        permitted = [f"admin:kb:{name}" for name, allow in zip(shared, allowed) if allow]
        if permitted:
            # Same rule as _check: reread visibility after Casdoor allowed.
            shown = yield from self._library_visibility(permitted)
            hidden = [pid for pid in permitted if not shown[pid]]
            explicit = (
                (yield from self._explicit_library_allows(subject, groups, Action.read, hidden))
                if hidden
                else set()
            )
            permitted = [pid for pid in permitted if shown[pid] or pid in explicit]
        scope = KnowledgeScope(
            root,
            administrative,
            tuple(pid.removeprefix("admin:kb:") for pid in permitted),
            shared_unreadable=shared_unreadable,
        )
        return scope, subject, groups

    def knowledge_scope(self, principal, *, granted=True):
        """Return the caller's KB root and readable shared libraries, or None when refused.

        Libraries granted by other accounts are looked up afterwards, unless *granted*
        is False. A failure there leaves only them out.

        Raises:
            Busy: nothing was decided about the caller's own and shared libraries.
        """
        resource = Resource(ResourceType.knowledge_base, "")
        found = self._run(
            self._knowledge_scope(principal), "knowledge_scope", resource, None, raise_busy=True
        )
        if found is None:
            return None
        scope, subject, groups = found
        if not granted:
            return scope
        libraries = self._run(
            self._granted_libraries(principal, subject, groups, scope.administrative),
            "granted_libraries",
            resource,
            (),
            seconds=GRANTED_SECONDS,
        )
        return replace(scope, granted=libraries)

    def _ask_as_if_present(self, subject, groups, action, resource):
        """Ask what a library of this name would need, and ignore the answer.

        Otherwise a failing check answers 503 for a library that exists and
        404 for one that does not, which tells them apart.
        """
        if resource.type is not ResourceType.knowledge_base:
            return
        prefixes = ("admin:kb:", "account:", "user:kb:", "workspace:")
        name = resource.id
        policy_id = name if name.startswith(prefixes) else f"admin:kb:{name}"
        allowed = yield from self._enforce(subject, action, Resource(resource.type, policy_id))
        if action is Action.write:
            yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*"))
        elif allowed and policy_id.startswith("admin:kb:"):
            # As for a library that is not published to learners.
            yield from self._explicit_library_allows(subject, groups, action, (policy_id,))

    def _resolve(self, principal, action, resource):
        subject, groups = yield from self._account_record(principal)
        try:
            plan = yield from self._owner(subject, principal, action, resource)
        except Denied as exc:
            if str(exc) in {"owner_unavailable", "owner_scope"}:
                yield from self._ask_as_if_present(subject, groups, action, resource)
            raise
        if not plan.available or not plan.allowed:
            raise Denied("owner_unavailable")
        if not plan.owned and resource.type is ResourceType.knowledge_base and action is Action.write and not (
            yield from self._enforce(subject, action, Resource(resource.type, plan.canonical_id))
        ) and not (
            yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*"))
        ):
            raise Denied("policy")
        if plan.admin_required and not (
            (yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*")))
            or (
                action is Action.write
                and (yield from self._enforce(subject, action, Resource(resource.type, plan.canonical_id)))
            )
        ):
            raise Denied("policy")
        if not plan.owned and not (
            yield from self._enforce(subject, action, Resource(resource.type, plan.canonical_id))
        ):
            raise Denied("policy")
        if not plan.owned and not (
            yield from self._shared_library_allowed(subject, groups, action, plan)
        ):
            raise Denied("policy")
        if plan.audit:
            yield Local(plan.audit, (principal, Resource(resource.type, plan.canonical_id)))
        value = plan.value
        if resource.type is ResourceType.knowledge_base and action is Action.write:
            value = replace(value, assigned=False, read_only=False)
        elif plan.granted_library:
            data = yield RPC(
                "batch-enforce",
                [
                    [subject, encode(resource.type, plan.canonical_id), "write"],
                    [subject, encode(ResourceType.system, "*", whole_type=True), "manage"],
                ],
            )
            writable = any(self._client().decisions(data, 2, batch=True))
            value = replace(value, read_only=not writable)
        return value

    def _resolved_projection(self, principal, action, resource, project):
        value = yield from self._resolve(principal, action, resource)
        return (yield Local(project, (value,))) if project else value

    def resolve(self, principal, action, resource, *, project=None):
        value = self._run(
            self._resolved_projection(principal, action, resource, project),
            "resolve",
            resource,
            None,
            raise_busy=True,
        )
        if value is None:
            raise Forbidden("Casdoor authorization denied")
        return value

    def _model_projection(self, principal):
        from .casdoor_resources import administrative_scope, model_rows

        subject = yield from self._account(principal)
        administrative = yield Local(administrative_scope)
        if administrative and not (
            yield from self._enforce(subject, Action.manage, Resource(ResourceType.system, "*"))
        ):
            raise Denied("owner_scope")
        rows = yield Local(model_rows, (principal, administrative))
        if any(row.get("admin_required") for row in rows):
            administrator = yield from self._enforce(
                subject, Action.manage, Resource(ResourceType.system, "*")
            )
            rows = [row for row in rows if not row.get("admin_required") or administrator]
        shared = [row for row in rows if row["source"] != "personal"]
        allowed = []
        if shared:
            data = yield RPC(
                "batch-enforce",
                [
                    [subject, encode(ResourceType.model, row["canonical_id"]), "use"]
                    for row in shared
                ],
            )
            allowed = self._client().decisions(data, len(shared), batch=True)
        permitted = {row["canonical_id"] for row, allow in zip(shared, allowed) if allow}
        return {
            "llm": [
                {
                    key: value
                    for key, value in row.items()
                    if key not in {"canonical_id", "admin_required"}
                }
                for row in rows
                if row["source"] == "personal" or row["canonical_id"] in permitted
            ]
        }

    def models(self, principal):
        return self._run(
            self._model_projection(principal),
            "models",
            Resource(ResourceType.model, "llm"),
            {"llm": []},
            raise_busy=True,
        )

    async def amodels(self, principal):
        return await self._arun(
            self._model_projection(principal),
            "models",
            Resource(ResourceType.model, "llm"),
            {"llm": []},
            raise_busy=True,
        )


def _key_match(value, pattern):
    """The resource-pattern subset used by Casbin keyMatch."""
    if not isinstance(pattern, str):
        return False
    if value == pattern:
        return True
    if "*" not in pattern:
        return False
    prefix, suffix = pattern.split("*", 1)
    return value.startswith(prefix) and value.endswith(suffix)


def tool_names():
    from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

    return tuple(USER_TOGGLEABLE_TOOL_NAMES)
