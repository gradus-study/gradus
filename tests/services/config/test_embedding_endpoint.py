# Modified by the Gradus project, 2026.
"""Tests for custom embedding endpoint preservation and credential redaction."""

from deeptutor.services.config.embedding_endpoint import (
    embedding_endpoint_validation_error,
    normalize_embedding_endpoint_for_display,
    redact_embedding_endpoint_for_display,
)


def test_custom_embedding_endpoint_is_preserved_exactly() -> None:
    endpoint = "https://proxy.example.test/embed?tenant=demo"
    assert normalize_embedding_endpoint_for_display("custom", endpoint) == endpoint


def test_embedding_endpoint_display_redacts_query_credentials() -> None:
    displayed = redact_embedding_endpoint_for_display(
        "https://proxy.example.test/v1/embeddings?tenant=demo&key=secret"
    )
    assert displayed == (
        "https://proxy.example.test/v1/embeddings?tenant=demo&key=%5BREDACTED%5D"
    )


def test_custom_embedding_endpoint_validation_rejects_only_empty_endpoint() -> None:
    assert embedding_endpoint_validation_error("custom", "") == "Embedding endpoint URL is empty."
    assert (
        embedding_endpoint_validation_error("custom", "https://proxy.example.test/custom-path")
        is None
    )
