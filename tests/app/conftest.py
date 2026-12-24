"""SDK execution tests supply an explicit stored account."""

import pytest


@pytest.fixture(autouse=True)
def sdk_account(explicit_account):
    yield explicit_account
