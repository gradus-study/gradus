# MIT-licensed project file (not derived from DeepTutor sources).
"""Application sessions for authenticated tests, issued by the product's own session issuer."""

from deeptutor.services.auth import issue_session


def signed_session_token(user_id: str) -> str:
    """Issue and register a session token the application auth verifier accepts."""
    return issue_session(user_id)
