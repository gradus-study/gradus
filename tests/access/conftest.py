"""Reuse the isolated multi-user fixtures for facade tests."""

from collections import defaultdict
from contextlib import nullcontext

import pytest

from tests.multi_user.conftest import (
    as_user as as_user,
)
from tests.multi_user.conftest import (
    make_user as make_user,
)
from tests.multi_user.conftest import (
    mu_isolated_root as mu_isolated_root,
)
from tests.multi_user.conftest import (
    seed_user as seed_user,
)


@pytest.fixture(autouse=True)
def fresh_account_event_handlers(monkeypatch):
    from deeptutor.access import account

    monkeypatch.setattr(account, "_handlers", defaultdict(list))


@pytest.fixture(autouse=True)
def account_lifecycle_provider(monkeypatch):
    from deeptutor.access import casdoor_grants, provisioning

    monkeypatch.setattr(provisioning, "forbid_account", lambda *args, **kwargs: None)
    monkeypatch.setattr(casdoor_grants, "clearing_account", lambda *a, **kw: nullcontext())
