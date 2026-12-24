"""Configuration consumers resolve settings within an explicit stored account."""

import pytest


@pytest.fixture(autouse=True)
def config_account(request):
    if not request.node.get_closest_marker("no_account"):
        request.getfixturevalue("explicit_account")
    yield
