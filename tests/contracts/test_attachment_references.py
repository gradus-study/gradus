"""The attachment references and upload answer written in the browser protocol document."""

from __future__ import annotations

import json
from pathlib import Path
import re

from pydantic import TypeAdapter, ValidationError
import pytest

from deeptutor.api.contracts.attachments import QUOTE_MAX_CHARS, TurnAttachment, UploadedFile
from deeptutor.services.session import quote_attachments

DOCUMENT = Path(__file__).parents[2] / "contracts" / "browser-turn-protocol.md"
REFERENCE = TypeAdapter(TurnAttachment)


def test_the_documented_examples_are_valid():
    text = DOCUMENT.read_text(encoding="utf-8")
    items = [json.loads(item) for item in re.findall(r'^\| `(\{"type".*?\})` \|', text, re.M)]
    assert [REFERENCE.validate_python(item).type for item in items] == ["upload", "sent", "quote"]
    [answer] = re.findall(r"```json\n(\{\"upload_id\".*?\})\n```", text, re.S)
    UploadedFile.model_validate_json(answer)


@pytest.mark.parametrize(
    "item",
    [
        {"type": "file", "base64": "eA=="},
        {"type": "upload", "upload_id": "0" * 32, "url": "/files/attachments/s/a/b"},
        {"type": "upload", "upload_id": "../../secret"},
        {"type": "upload", "id": "a1"},
        {"type": "sent", "id": ""},
        {"type": "quote", "text": "x" * (QUOTE_MAX_CHARS + 1)},
    ],
)
def test_bytes_addresses_and_unknown_forms_are_refused(item):
    with pytest.raises(ValidationError):
        REFERENCE.validate_python(item)


def test_a_quote_has_the_same_limit_in_both_places():
    assert quote_attachments.QUOTE_MAX_CHARS == QUOTE_MAX_CHARS
