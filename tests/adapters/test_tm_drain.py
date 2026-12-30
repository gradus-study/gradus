"""Post-done events are discarded and rejected terminal events counted."""

import asyncio

from deeptutor.adapters.tm_service.drain import PostDoneDrain


def test_counts_rejected_types_separately():
    async def events():
        yield {"type": "content", "data": {"content": "late"}}
        yield {"type": "handoff", "data": {"request": "Save notes."}}

    drain = PostDoneDrain(rejected_types=frozenset({"handoff"}))
    assert asyncio.run(drain.drain(events())) == 2
    assert drain.rejected == 1
    assert drain.rejected_seen == {"handoff"}


def test_default_rejects_nothing():
    async def events():
        yield {"type": "status", "data": {}}

    drain = PostDoneDrain()
    assert asyncio.run(drain.drain(events())) == 1
    assert drain.rejected == 0
    assert drain.rejected_seen == set()
