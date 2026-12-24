"""Regression tests for the I2/I3 wire-version helpers: a self-describing stamp and a bounded echo."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from deeptutor.adapters.tm_service.contracts import (
    ECHOED_SUPPLIED_MAX_CHARS,
    FIGURES_SCHEMA_VERSION,
    SEARCH_SCHEMA_VERSION,
    UnsupportedSchemaVersion,
    WireContractVersion,
)


def test_the_stamped_version_wins_over_a_payload_supplied_one() -> None:
    """A response can never claim a version the endpoint does not serve."""
    contract = WireContractVersion(SEARCH_SCHEMA_VERSION)
    stamped = contract.stamped({"sources": [], "retrieval": {}, "schema_version": "dt.retrieval_search.v9"})
    assert stamped["schema_version"] == SEARCH_SCHEMA_VERSION
    assert stamped == {"sources": [], "retrieval": {}, "schema_version": SEARCH_SCHEMA_VERSION}


def test_the_stamp_keeps_every_payload_key_and_leaves_the_payload_alone() -> None:
    contract = WireContractVersion(FIGURES_SCHEMA_VERSION)
    payload = {"status": "ok", "figures": [], "viz_suggested": False}
    stamped = contract.stamped(payload)
    assert stamped == {**payload, "schema_version": FIGURES_SCHEMA_VERSION}
    assert payload == {"status": "ok", "figures": [], "viz_suggested": False}


def test_the_unsupported_version_message_echoes_at_most_64_characters() -> None:
    """The echo travels back in the I4 envelope and into logs, so a long caller value is truncated."""
    supplied = "dt.retrieval_search." + "v" * 200
    error = UnsupportedSchemaVersion(SEARCH_SCHEMA_VERSION, supplied)
    assert ECHOED_SUPPLIED_MAX_CHARS == 64
    assert error.status == 400 and error.code == "unsupported_schema_version"
    assert "schema_version" in error.message and "is not supported" in error.message
    assert supplied[:ECHOED_SUPPLIED_MAX_CHARS] in error.message
    assert supplied[: ECHOED_SUPPLIED_MAX_CHARS + 1] not in error.message
    assert error.supplied == supplied


def test_a_supplied_version_within_the_bound_is_echoed_in_full() -> None:
    supplied = "dt.retrieval_figures.v0"
    error = UnsupportedSchemaVersion(FIGURES_SCHEMA_VERSION, supplied)
    assert repr(supplied) in error.message
    assert FIGURES_SCHEMA_VERSION in error.message
