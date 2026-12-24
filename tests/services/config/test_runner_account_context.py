"""Connection probes keep the initiating stored identity on their worker."""

import threading

import pytest

from deeptutor.access.account import account_context, current_principal, get_current_user_or_none
from deeptutor.services.config.test_runner import ConfigTestRunner

pytestmark = pytest.mark.no_account


def test_start_copies_account_to_real_worker(make_user, monkeypatch):
    assert get_current_user_or_none() is None
    user = make_user("probe-owner")
    finished = threading.Event()
    seen = []
    runner = ConfigTestRunner()

    def probe(run, catalog):
        try:
            seen.append(current_principal().user_id)
            run.status = "completed"
        finally:
            finished.set()

    monkeypatch.setattr(runner, "_test_search", probe)
    with account_context(user.id):
        run = runner.start("search", {"version": 1})
    assert finished.wait(5), run.events
    assert run.status == "completed", run.events
    assert seen == [user.id]
    assert get_current_user_or_none() is None
