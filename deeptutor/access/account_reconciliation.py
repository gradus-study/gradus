"""Leader-owned account reconciliation; provider reads never enable local accounts."""

import asyncio
from contextvars import Context
import logging

from deeptutor.multi_user.identity import list_user_info, set_disabled

from .account import Unauthenticated, account_context
from .casdoor_client import CasdoorClient, Config, Deadline, Denied

logger = logging.getLogger(__name__)
POLL_SECONDS = 300
PAGE_SIZE = 100


def _disable(user_id: str) -> None:
    try:
        with account_context(user_id):
            set_disabled(user_id, True, sync_provider=False)
    except Unauthenticated:
        pass  # A concurrent lifecycle write has already removed or denied it.


async def reconcile_once(client: CasdoorClient) -> None:
    # Enumerating identities uses system paths, never an unbound user PathService.
    users = await asyncio.to_thread(list_user_info)
    for offset in range(0, len(users), PAGE_SIZE):
        for user in users[offset : offset + PAGE_SIZE]:
            if user["disabled"]:
                continue
            user_id = user["id"]
            try:
                data = await client.acall("get-user", user_id, Deadline())
                if data is not None and (
                    not isinstance(data, dict)
                    or data.get("id") != user_id
                    or data.get("owner") != client.config.organization
                    or type(data.get("isForbidden")) is not bool
                    or type(data.get("isDeleted", False)) is not bool
                ):
                    raise Denied("account_shape")
                if data is None or data["isForbidden"] or data.get("isDeleted", False):
                    await asyncio.to_thread(_disable, user_id)
                    logger.info("Account reconciliation target=%s outcome=disabled", user_id)
            except Exception:
                # Transport failures are not evidence of account deletion.
                logger.error("Account reconciliation target=%s outcome=retry_required", user_id)
        await asyncio.sleep(0)


class AccountReconciliation:
    def __init__(self):
        self._task = None

    async def start(self) -> None:
        if self._task is None:
            # Do not inherit the startup/request account or workspace context.
            self._task = asyncio.create_task(
                self._run(), name="account-reconciliation", context=Context()
            )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            client = None
            try:
                client = CasdoorClient(Config.from_env())
                await reconcile_once(client)
            except Exception:
                logger.error("Account reconciliation outcome=retry_required")
            finally:
                if client is not None:
                    await client.aclose()
                    client.close()
            await asyncio.sleep(POLL_SECONDS)
