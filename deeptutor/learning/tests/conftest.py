"""Learning unit tests run under an isolated, explicitly stored account."""

import pytest

from tests.conftest import explicit_account as explicit_account
from tests.multi_user.conftest import (
    make_user as make_user,
)
from tests.multi_user.conftest import (
    mu_isolated_root as mu_isolated_root,
)


@pytest.fixture(autouse=True)
def learning_account(explicit_account):
    yield explicit_account
