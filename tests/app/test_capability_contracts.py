# Modified by the Gradus project, 2026.
"""The public SDK returns JSON-compatible capability availability contracts."""

import importlib.util
import json

import pytest

from deeptutor.app import DeepTutorApp


def test_single_capability_contract_serializes_availability() -> None:
    contract = DeepTutorApp().get_capability_contract("chat")

    assert contract["name"] == "chat"
    assert contract["availability"] == {
        "name": "chat",
        "available": True,
        "install_hint": "",
    }
    assert json.loads(json.dumps(contract))["availability"] == contract["availability"]
