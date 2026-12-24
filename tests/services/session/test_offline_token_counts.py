# MIT-licensed project file (not derived from DeepTutor sources).
"""Counting tokens never downloads the tokenizer vocabulary."""

import logging
from pathlib import Path
import re

import pytest

from deeptutor.agents.loop.context_budget import detect_counter_name
from deeptutor.agents.research.utils.token_tracker import TokenTracker
from deeptutor.services.session.context_builder import count_tokens

CACHE_FILE = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
TEXT = "Hello, world! " * 10


@pytest.fixture
def forget_encoding():
    """Load the tokenizer afresh in this test, and again after it."""
    from tiktoken import registry

    def forget():
        registry.ENCODINGS.clear()
        try:
            from deeptutor.utils.token_vocabulary import local_encoding
        except ImportError:  # nothing cached to clear
            return
        local_encoding.cache_clear()

    forget()
    yield
    forget()


@pytest.fixture
def downloads(monkeypatch, tmp_path, forget_encoding):
    """An empty vocabulary directory; returns the addresses the tokenizer tried to open."""
    from tiktoken import load

    addresses = []

    def read_file(address):
        addresses.append(address)
        raise OSError("offline")

    monkeypatch.setattr(load, "read_file", read_file)
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    return addresses


def test_a_missing_vocabulary_gives_an_estimate_without_a_download(downloads, caplog):
    with caplog.at_level(logging.WARNING):
        assert [count_tokens(TEXT) for _ in range(3)] == [len(TEXT) // 4] * 3
    assert detect_counter_name() == "heuristic"
    assert downloads == []
    assert len([r for r in caplog.records if "vocabulary" in r.message]) == 1


def test_a_damaged_vocabulary_is_not_replaced_by_a_download(downloads, tmp_path):
    (tmp_path / CACHE_FILE).write_bytes(b"damaged")
    assert count_tokens(TEXT) == len(TEXT) // 4
    assert downloads == []
    assert (tmp_path / CACHE_FILE).read_bytes() == b"damaged"


@pytest.mark.parametrize("model", ["gpt-4o", "deepseek-chat"])
def test_usage_tracking_estimates_without_a_download(downloads, model):
    tracker = TokenTracker()
    tracker.add_usage("agent", "stage", model, system_prompt="one two", response_text="three")
    assert tracker.usage_records[0].calculation_method == "estimated"
    assert tracker.usage_records[0].prompt_tokens > 0
    assert downloads == []


def test_the_local_vocabulary_is_used(forget_encoding):
    from deeptutor.utils.token_vocabulary import _cache_directory

    if not (_cache_directory() / CACHE_FILE).exists():
        pytest.skip("no local vocabulary; CI caches one")
    assert count_tokens("Hello, world!") == 4
    assert detect_counter_name() == "cl100k_base"


def test_the_image_ships_the_file_the_tokenizer_looks_for():
    import hashlib

    from deeptutor.utils import token_vocabulary

    assert (token_vocabulary.CACHE_FILE, token_vocabulary.SHA256) == (CACHE_FILE, SHA256)
    dockerfile = (Path(__file__).parents[3] / "Dockerfile").read_text()
    stage = dockerfile.split("AS token-vocabulary\n", 1)[1].split("\nFROM ", 1)[0]
    address = re.search(r"https://\S+", stage).group()
    assert hashlib.sha1(address.encode()).hexdigest() == CACHE_FILE
    assert CACHE_FILE in stage and SHA256 in stage
    directory = re.search(r"TIKTOKEN_CACHE_DIR=(\S+)", dockerfile).group(1)
    assert f"COPY --from=token-vocabulary {directory} {directory}\n" in dockerfile
    assert f"-t {directory} " in stage
