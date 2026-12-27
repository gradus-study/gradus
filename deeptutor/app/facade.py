# Modified by the Gradus project, 2026.
"""Stable application-layer facade for DeepTutor entry points."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import wraps
import inspect
from typing import Any, AsyncIterator

from deeptutor.core.turn_request import TurnRequest

from .container import get_application_container


def _in_account(method):
    if inspect.isasyncgenfunction(method):

        @wraps(method)
        async def stream(self, *args, **kwargs):
            with self._account_context():
                async for item in method(self, *args, **kwargs):
                    yield item

        return stream

    @wraps(method)
    async def call(self, *args, **kwargs):
        with self._account_context():
            return await method(self, *args, **kwargs)

    return call


def _in_app_workspace(method):
    from deeptutor.services.workspace.activity import data_activity
    from deeptutor.services.workspace.models import WorkspaceError

    def validate(scope):
        if scope.archived and method.__name__ in {
            "rename_session",
            "delete_session",
        }:
            raise WorkspaceError("Restore this workspace before changing its data.")

    if inspect.iscoroutinefunction(method):

        @wraps(method)
        async def call(self, *args, **kwargs):
            with self._workspace_context() as scope, data_activity():
                validate(scope)
                return await method(self, *args, **kwargs)
    else:

        @wraps(method)
        def call(self, *args, **kwargs):
            with self._workspace_context() as scope, data_activity():
                validate(scope)
                return method(self, *args, **kwargs)

    return call


@dataclass(slots=True)
class CapabilityAvailability:
    """Availability result for optional capabilities."""

    name: str
    available: bool
    install_hint: str = ""


class DeepTutorApp:
    """Facade around runtime, session, and capability contracts."""

    def __init__(self, *, workspace_id: str | None = None, account_id: str | None = None) -> None:
        if account_id is not None:
            from deeptutor.access.account import resolve_user

            resolve_user(account_id)
        self.account_id = account_id
        self.workspace_id = workspace_id
        self._turn_workspaces: dict[str, str] = {}
        self.container = get_application_container()
        self.turns = self.container.turns
        self.capabilities = self.container.capability_registry

    @contextmanager
    def _account_context(self):
        from deeptutor.access.account import account_context, current_principal

        account_id = self.account_id or current_principal().user_id
        with account_context(account_id):
            yield

    @contextmanager
    def _workspace_context(self):
        from deeptutor.services.workspace.context import current_workspace_id, workspace_context

        with self._account_context():
            with workspace_context(
                self.workspace_id if self.workspace_id is not None else current_workspace_id()
            ) as scope:
                yield scope

    def resolve_capability(self, value: str | None) -> str:
        requested = str(value or "chat").strip() or "chat"
        manifests = self.capabilities.get_manifests()
        for manifest in manifests:
            if manifest["name"] == requested:
                return requested
            aliases = {str(alias).strip() for alias in manifest.get("cli_aliases", [])}
            if requested in aliases:
                return str(manifest["name"])
        available = ", ".join(sorted(manifest["name"] for manifest in manifests))
        raise ValueError(f"Unknown capability `{requested}`. Available: {available}")

    def get_capability_contracts(self) -> list[dict[str, Any]]:
        contracts = []
        for manifest in self.capabilities.get_manifests():
            contracts.append(
                {
                    **manifest,
                    "availability": asdict(self.get_capability_availability(manifest["name"])),
                }
            )
        return contracts

    def get_capability_contract(self, value: str) -> dict[str, Any]:
        resolved = self.resolve_capability(value)
        for manifest in self.capabilities.get_manifests():
            if manifest["name"] == resolved:
                return {
                    **manifest,
                    "availability": asdict(self.get_capability_availability(resolved)),
                }
        raise ValueError(f"Capability not found: {resolved}")

    def get_capability_availability(self, capability: str) -> CapabilityAvailability:
        resolved = self.resolve_capability(capability)
        from deeptutor.modules.catalog import contribution_owner, module_statuses

        owner = contribution_owner("capabilities", resolved)
        status = next(row for row in module_statuses() if row["id"] == owner)
        return CapabilityAvailability(
            name=resolved,
            available=status["ready"],
            install_hint="; ".join(status["issues"]) if not status["ready"] else "",
        )

    @_in_account
    async def start_turn(
        self, request: TurnRequest | dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if isinstance(request, dict):
            request = TurnRequest(**request)
        await self.container.start()
        resolved_capability = self.resolve_capability(request.capability)
        from deeptutor.services.workspace.context import current_workspace_id, workspace_context

        workspace_id = (
            request.workspace_id
            if "workspace_id" in request.model_fields_set
            else self.workspace_id
        )
        if workspace_id is None:
            workspace_id = current_workspace_id()
        with workspace_context(workspace_id):
            result = await self.turns.start_turn(
                {
                    **request.to_payload(),
                    "capability": resolved_capability,
                    "workspace_id": workspace_id,
                }
            )
        self._turn_workspaces[result[1]["id"]] = workspace_id
        return result

    @_in_account
    async def stream_turn(self, turn_id: str, after_seq: int = 0) -> AsyncIterator[dict[str, Any]]:
        await self.container.start()
        from deeptutor.services.workspace.context import current_workspace_id, workspace_context

        with workspace_context(
            self._turn_workspaces.get(
                turn_id,
                self.workspace_id if self.workspace_id is not None else current_workspace_id(),
            )
        ):
            async for item in self.turns.subscribe_turn(turn_id, after_seq=after_seq):
                yield item

    @_in_account
    async def cancel_turn(self, turn_id: str) -> bool:
        await self.container.start()
        from deeptutor.services.workspace.context import current_workspace_id, workspace_context

        with workspace_context(
            self._turn_workspaces.get(
                turn_id,
                self.workspace_id if self.workspace_id is not None else current_workspace_id(),
            )
        ):
            return await self.turns.cancel_turn(turn_id)

    @_in_account
    async def submit_user_reply(
        self,
        turn_id: str,
        text: str | None = None,
        *,
        answers: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Deliver the user's reply to a turn paused on ``ask_user``."""
        await self.container.start()
        from deeptutor.services.workspace.context import workspace_context

        with (
            workspace_context(self._turn_workspaces[turn_id])
            if turn_id in self._turn_workspaces
            else self._workspace_context()
        ):
            return await self.turns.submit_user_reply(turn_id, text=text, answers=answers)

    @_in_app_workspace
    async def regenerate_last_turn(
        self,
        session_id: str,
        overrides: dict[str, Any] | None = None,
        *,
        message_id: int | None = None,
        newest_seen_message_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        await self.container.start()
        return await self.turns.regenerate_last_turn(
            session_id,
            overrides=overrides,
            message_id=message_id,
            newest_seen_message_id=newest_seen_message_id,
        )

    @_in_app_workspace
    async def list_sessions(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        await self.container.start()
        return await self.turns.list_sessions(limit=limit, offset=offset)

    @_in_app_workspace
    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        await self.container.start()
        return await self.turns.get_session(session_id)

    @_in_app_workspace
    async def rename_session(self, session_id: str, title: str) -> bool:
        await self.container.start()
        return await self.turns.rename_session(session_id, title)

    @_in_app_workspace
    async def delete_session(self, session_id: str) -> bool:
        await self.container.start()
        return await self.turns.delete_session(session_id)

    @_in_app_workspace
    async def get_active_turn(self, session_id: str) -> dict[str, Any] | None:
        await self.container.start()
        return await self.turns.check_active_turn(session_id)
