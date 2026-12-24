"""Configuration tests for the independent retrieval bridge credentials."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest

from deeptutor.adapters.tm_service.errors import TmServiceError
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings

SECRET = "synthetic-secret-0123456789"
TOKEN = "synthetic-token-0123456789"
SERVICE_TOKEN = "synthetic-service-token-0123456789"


def test_missing_credentials_return_an_unconfigured_settings_object() -> None:
    settings = TmRetrievalSettings.from_env({})
    assert settings.configured is False
    assert settings.secret == ""
    assert settings.token == ""
    assert SECRET not in repr(settings)
    assert TOKEN not in repr(settings)


def test_complete_credentials_are_configured_and_hidden_from_repr() -> None:
    settings = TmRetrievalSettings.from_env(
        {
            "TM_RETRIEVAL_SECRET": SECRET,
            "TM_RETRIEVAL_TOKEN": TOKEN,
            "TM_SERVICE_TOKEN": SERVICE_TOKEN,
        }
    )
    assert settings.configured is True
    assert settings.secret == SECRET
    assert settings.token == TOKEN
    assert SECRET not in repr(settings)
    assert TOKEN not in repr(settings)


@pytest.mark.parametrize(
    "environ",
    [
        {"TM_RETRIEVAL_SECRET": SECRET},
        {"TM_RETRIEVAL_TOKEN": TOKEN},
        {"TM_RETRIEVAL_SECRET": "too-short", "TM_RETRIEVAL_TOKEN": TOKEN},
        {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": SECRET},
        {
            "TM_RETRIEVAL_SECRET": SERVICE_TOKEN,
            "TM_RETRIEVAL_TOKEN": TOKEN,
            "TM_SERVICE_TOKEN": SERVICE_TOKEN,
        },
        {
            "TM_RETRIEVAL_SECRET": SECRET,
            "TM_RETRIEVAL_TOKEN": SERVICE_TOKEN,
            "TM_SERVICE_TOKEN": SERVICE_TOKEN,
        },
    ],
)
def test_invalid_credentials_raise_without_echoing_values(environ: dict[str, str]) -> None:
    with pytest.raises(TmServiceError) as exc_info:
        TmRetrievalSettings.from_env(environ)
    message = str(exc_info.value)
    assert exc_info.value.error_code == "tm_service_config"
    assert SECRET not in message
    assert TOKEN not in message
    assert SERVICE_TOKEN not in message
