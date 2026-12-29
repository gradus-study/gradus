# Modified by the Gradus project, 2026.
"""Validation and redaction helpers for custom embedding endpoint URLs."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse

SENSITIVE_ENDPOINT_QUERY_KEYS = frozenset({"access_token", "api_key", "key", "token"})


def redact_embedding_endpoint_for_display(endpoint: str | None) -> str:
    """Hide credential-like query values while retaining endpoint diagnostics."""
    url = str(endpoint or "")
    parsed = urlparse(url)
    if not parsed.query:
        return url
    query = urlencode(
        [
            (
                key,
                "[REDACTED]" if key.lower() in SENSITIVE_ENDPOINT_QUERY_KEYS else value,
            )
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        ]
    )
    return parsed._replace(query=query).geturl()


def normalize_embedding_endpoint_for_display(
    provider: str | None,
    base_url: str | None,
    model: str | None = None,
) -> str:
    """Keep the exact endpoint the user configured for the custom provider."""
    del provider, model
    return str(base_url or "").strip()


def embedding_endpoint_validation_error(provider: str | None, base_url: str | None) -> str | None:
    """Reject an empty custom endpoint without inferring a vendor protocol."""
    del provider
    if not str(base_url or "").strip():
        return "Embedding endpoint URL is empty."
    return None
