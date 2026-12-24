# Modified by the Gradus project, 2026.
"""ConsoleFormatter must surface exc_info, not swallow it.

Previously it printed only ``record.getMessage()``, so ``logger.error(...,
exc_info=True)`` produced a one-line summary on the console with no traceback —
hiding the real cause of failures (the stale SSL_CERT_FILE crash was diagnosed
only because the JSONL file handler still wrote the exception).
"""

from __future__ import annotations

import logging
import sys

import httpx
import pytest

from deeptutor.logging.formatters import ConsoleFormatter, JsonlFormatter
from deeptutor.logging.redaction import install_oidc_log_redaction


def _make_record(msg: str, exc_info=None) -> logging.LogRecord:
    return logging.LogRecord(
        name="deeptutor.test.formatter",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=exc_info,
        func="fn",
    )


def test_console_formatter_without_exc_info_has_no_traceback() -> None:
    out = ConsoleFormatter().format(_make_record("hello"))
    assert "hello" in out
    assert "Traceback" not in out


def test_console_formatter_appends_traceback() -> None:
    try:
        raise ValueError("kaboom")
    except ValueError:
        exc_info = sys.exc_info()
    out = ConsoleFormatter().format(_make_record("boom", exc_info=exc_info))
    assert "boom" in out
    assert "Traceback" in out
    assert "ValueError" in out
    assert "kaboom" in out


def test_traceback_is_redacted_once_before_handlers(monkeypatch) -> None:
    install_oidc_log_redaction()
    original = logging.Formatter.formatException
    calls = []

    def counted_format(formatter, exc_info):
        calls.append(exc_info)
        return original(formatter, exc_info)

    monkeypatch.setattr(logging.Formatter, "formatException", counted_format)
    url = "https://app.example/ws?token=synthetic-app-jwt&%63ode=synthetic-code"
    outer_url = (
        "https://auth.example/logout?%73TATE=synthetic-state&refresh_token=synthetic-refresh"
    )
    logger = logging.getLogger("deeptutor.test.formatter")
    try:
        try:
            raise ValueError(url)
        except ValueError as cause:
            raise RuntimeError(outer_url) from cause
    except RuntimeError:
        record = logger.makeRecord(
            logger.name, logging.ERROR, __file__, 1, "Request failed", (), sys.exc_info()
        )

    assert record.exc_info is None
    assert record.exc_text is not None
    for formatter in (logging.Formatter(), ConsoleFormatter(), JsonlFormatter()):
        output = formatter.format(record)
        assert "synthetic-" not in output
        assert "Traceback" in output
        assert "ValueError" in output
        assert "RuntimeError" in output
        assert "token=[REDACTED]" in output
        assert "%63ode=[REDACTED]" in output
        assert "%73TATE=[REDACTED]" in output
        assert "refresh_token=[REDACTED]" in output
    assert len(calls) == 1


def test_zotero_user_id_is_redacted_from_http_library_logs(caplog) -> None:
    install_oidc_log_redaction()
    link = '<https://api.zotero.org/users/42424242/items/top?start=5>; rel="next"'

    def answer(request):
        return httpx.Response(200, headers={"Link": link})

    # Another test in this process may have silenced these two.
    with (
        caplog.at_level(logging.DEBUG),
        caplog.at_level(logging.DEBUG, logger="httpx"),
        caplog.at_level(logging.DEBUG, logger="httpcore"),
        httpx.Client(transport=httpx.MockTransport(answer)) as client,
    ):
        client.get("https://api.zotero.org/users/42424242/items/top?limit=5")
        client.get("https://other.example/users/42424242/items")
        # httpcore logs response headers, and Zotero repeats the path in them.
        logging.getLogger("httpcore.http11").debug("headers=%r", [(b"Link", link.encode())])

    lines = [record.getMessage() for record in caplog.records]
    assert any("api.zotero.org/users/[REDACTED]/items/top?limit=5" in line for line in lines)
    assert any("other.example/users/42424242/items" in line for line in lines)
    assert not any("zotero.org/users/42424242" in line for line in lines)


@pytest.mark.parametrize(
    "url, safe",
    [
        ("https://api.zotero.org:443/users/42424242/items", "/users/[REDACTED]/items"),
        ("https://api.zotero.org//users//42424242/items", "//users//[REDACTED]/items"),
        ("https://www.zotero.org/users/42424242/items/K", "/users/[REDACTED]/items/K"),
        ("https://api.zotero.org/keys/42424242", "/keys/[REDACTED]"),
        ("https://api.zotero.org/items?key=42424242&v=3", "?key=[REDACTED]&v=3"),
        ("https://api.zotero.org/users/42424242/i?v=3&key=42424242", "/i?v=3&key=[REDACTED]"),
    ],
)
def test_zotero_identity_is_redacted_in_every_url_form(caplog, url, safe) -> None:
    install_oidc_log_redaction()
    caplog.set_level(logging.INFO)
    logging.getLogger("x").info("GET %s %d", url, 200)
    logging.getLogger("x").info("GET " + url)
    for record in caplog.records:
        assert safe in record.getMessage() and "42424242" not in record.getMessage()


def test_zotero_redaction_keeps_log_templates_working(caplog) -> None:
    install_oidc_log_redaction()
    caplog.set_level(logging.INFO)
    log = logging.getLogger("x")
    log.info("https://api.zotero.org/users/%s/items?key=%s took %.1f", "42424242", "42424242", 1.5)
    log.info("https://api.zotero.org/users/%(user)s/%(what)s", {"user": "42424242", "what": "i"})
    assert [record.getMessage() for record in caplog.records] == [
        "https://api.zotero.org/users/[REDACTED]/items?key=[REDACTED] took 1.5",
        "https://api.zotero.org/users/[REDACTED]/i",
    ]


def test_key_parameters_of_other_sites_are_left_alone(caplog) -> None:
    install_oidc_log_redaction()
    caplog.set_level(logging.INFO)
    text = "https://zotero.org.example/users/1?key=2 https://notzotero.org/keys/3"
    logging.getLogger("x").info(text)
    assert caplog.records[0].getMessage() == text


@pytest.mark.parametrize(
    ("text", "hidden", "kept"),
    [
        ("GET https://a.example/v1?api_key=abc123&q=1", "abc123", "&q=1"),
        ("GET https://a.example/v1?q=1&apikey=abc123", "abc123", "q=1"),
        ("GET https://a.example/v1?key=AIzaXyz9 200", "AIzaXyz9", " 200"),
        ("{'Authorization': 'Bearer abcDEF123.x-y_z=='}", "abcDEF123", "'}"),
        ("Incorrect API key provided: sk-proj-Ab12Cd34Ef56Gh.", "Ab12Cd34", "Incorrect API key"),
        ("{'api_key': 'Ab3dEf6hIj', 'n': 1}", "Ab3dEf6hIj", "'n': 1}"),
        ('{"api_key": "Ab3dEf6hIj", "n": 1}', "Ab3dEf6hIj", '"n": 1}'),
        ('"{\\"client_secret\\": \\"Ab3dEf6hIj\\", \\"n\\": 1}"', "Ab3dEf6hIj", '\\"n\\": 1}'),
        ("{'password': 'open sesame', 'n': 1}", "sesame", "'n': 1}"),
        ("api_key='Ab3dEf6hIj', n=1", "Ab3dEf6hIj", "', n=1"),
        ("x-api-key: Ab3dEf6hIj n", "Ab3dEf6hIj", " n"),
        ("[(b'x-api-key', b'Ab3dEf6hIj'), (b'n', b'1')]", "Ab3dEf6hIj", "(b'n', b'1')]"),
        ("Authorization: Basic dXNlcjpwYXNz n", "dXNlcjpwYXNz", " n"),
        ("(b'Authorization', b'Basic dXNlcjpwYXNz')", "dXNlcjpwYXNz", "')"),
        ("Authorization: Ab3dEf6hIj n", "Ab3dEf6hIj", " n"),
        ("key AIzaSyAb3dEf6hIj9kLm2nOp5qAb3dEf6hIj9 bad", "Ab3dEf6hIj9", " bad"),
        ("key gsk_Ab3dEf6hIj9kLm2nOp5q bad", "Ab3dEf6hIj9", " bad"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1In0.Ab3dEf6hIj bad", "Ab3dEf6hIj", " bad"),
        ("password=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("client_secret=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("secret_key=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("passwd=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ('{"token": "Ab3dEf6hIj", "n": 1}', "Ab3dEf6hIj", '"n": 1}'),
        ("{'secret_key': 'Ab3dEf6hIj', 'passwd': 'x', 'n': 1}", "Ab3dEf6hIj", "'n': 1}"),
        ("postgresql://u:Ab3d@Ef6@db.example/x", "Ab3d", "@db.example/x"),
        ("redis://:Ab3dEf6hIj@r:6379/0", "Ab3dEf6hIj", "@r:6379/0"),
        ("GET /callback?code=Ab3dEf6hIj&state=Kl9mNo&n=1", "Ab3dEf6hIj", "&n=1"),
        ("GET /callback?code=Ab3dEf6hIj&state=Kl9mNo&n=1", "Kl9mNo", "&n=1"),
        ("GET https://a.example/f?x-cos-security-token=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("GET https://a.example/f?x-oss-signature=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("GET https://a.example/f?X-Goog-Signature=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("GET https://a.example/f?security-token=Ab3dEf6hIj&n=1", "Ab3dEf6hIj", "&n=1"),
        ("ima-openapi-apikey: Ab3dEf6hIj n", "Ab3dEf6hIj", " n"),
        ("{'ima-openapi-clientid': 'Ab3dEf6hIj', 'n': 1}", "Ab3dEf6hIj", "'n': 1}"),
        ("Authorization: token Ab3dEf6hIj n", "Ab3dEf6hIj", " n"),
        ("remote ghp_Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z bad", "Ab3dEf6hIj9", " bad"),
        ("key AKIAIOSFODNN7EXAMPLE bad", "IOSFODNN7", " bad"),
        ("bot xoxb-123456789012-Ab3dEf6hIj bad", "Ab3dEf6hIj", " bad"),
        ("Cookie: session=s%3AAb3dEf6hIj; b=Kl9mNo\nHost: a", "Ab3dEf6hIj", "\nHost: a"),
        ("Cookie: a=Ab3dEf6hIj; b=Kl9mNo\nHost: a", "Kl9mNo", "\nHost: a"),
        ("{'set-cookie': 'sid=Ab3dEf6hIj; Path=/', 'n': 1}", "Ab3dEf6hIj", "'n': 1}"),
    ],
)
def test_provider_credentials_are_redacted(text: str, hidden: str, kept: str) -> None:
    from deeptutor.logging.redaction import _redact_text

    redacted = _redact_text(text)
    assert hidden not in redacted
    assert "[REDACTED]" in redacted
    assert kept in redacted


@pytest.mark.parametrize(
    "text",
    [
        "the sort key=name was used",
        "Bearer authentication is required",
        "OPENAI key sk-no-key-required is a placeholder",
        "task-1234567890abcdef finished; risk-2026-assessment",
        "cache key: a1b2c3d4e5f6a7b8",
        "exit code=137 state=running",
        "code=ENOENT, state=waiting_input",
        "{'code': 'a1b2c3d4', 'state': 'running'}",
        "Authorization: required",
        "api_key: missing",
        "Authorization: token authentication is required",
        "ima-openapi-apikey: missing",
        "Cookie: %s and session=%s",
        "Cookie: session=%s",
        "the AKIA prefix, a ghp_ token and an xoxb- token",
        "secret=derive(password), password: str",
        "GET https://a.example/users/me@b.example?q=1 200",
    ],
)
def test_ordinary_text_is_not_redacted(text: str) -> None:
    from deeptutor.logging.redaction import _redact_text

    assert _redact_text(text) == text


def test_a_bearer_token_passed_as_an_argument_is_redacted(caplog) -> None:
    install_oidc_log_redaction()
    logging.getLogger("deeptutor.test.bearer").warning("sent Bearer %s to %d hosts", "opaque", 2)
    assert "opaque" not in caplog.text
    assert "to 2 hosts" in caplog.text


def test_a_credential_in_a_logged_dictionary_is_redacted(caplog) -> None:
    """``logging`` takes a single dictionary argument apart before the record exists."""
    install_oidc_log_redaction()
    logging.getLogger("deeptutor.test.dict").warning("config %s", {"api_key": "opaque", "n": 1})
    assert "opaque" not in caplog.text
    assert "'n': 1" in caplog.text


@pytest.mark.parametrize(
    "text",
    [
        "a" * 100_000,
        "token=%" + "0" * 100_000,
        "-sk-" * 25_000,
        "Bearer %(" * 10_000,
        "api_key=" + "%(" * 40_000,
        "'api_key':" * 10_000,
        "Authorization:" * 8_000,
        "Authorization:" + " " * 100_000,
        "://" * 30_000,
        "://" + "a@" * 50_000,
        "eyJaaaaaa." * 10_000,
        "x-api-key" * 10_000,
        "ima-openapi-apikey: " * 5_000,
        "Authorization: token " * 5_000,
        "Cookie: a=" * 10_000,
        "Cookie: " + "a" * 100_000,
        "Cookie: a=" + "%" * 100_000,
        "xoxb-" * 20_000,
    ],
)
def test_redacting_a_long_text_stays_fast(text: str) -> None:
    from time import thread_time

    from deeptutor.logging.redaction import _redact_text

    started = thread_time()
    _redact_text(text)
    assert thread_time() - started < 1  # quadratic matching took about 40 seconds
