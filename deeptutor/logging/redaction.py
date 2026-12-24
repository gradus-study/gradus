"""Remove credentials and Zotero identities before any logging handler receives a record."""

from collections.abc import Mapping
import logging
import re
from urllib.parse import unquote_plus, urlsplit, urlunsplit

_FORMAT_FIELD = re.compile(
    r"%(?:\((?P<key>[^()%\s]{1,64})\))?[#0 +\-]*+(?P<width>\*|\d++)?"
    r"(?:\.(?P<precision>\*|\d++))?(?P<type>[diouxXeEfFgGcrsa%])"
)
# Starting only where a name starts keeps a long text without "=" linear.
_QUERY_NAME = re.compile(r"(?<![\w%+.-])(?P<name>[\w%+.-]++)=")
_QUERY_VALUE = re.compile(r"(?:" + _FORMAT_FIELD.pattern + r"|[^&\s\"'<>])*")
_CREDENTIAL_NAMES = frozenset(
    {
        "token",
        "access_token",
        "id_token",
        "refresh_token",
        "id_token_hint",
        "session_state",
        "nonce",
        "code_verifier",
        "api_key",
        "api-key",
        "apikey",
        "x-api-key",
        "client_secret",
        "secret_key",
        "password",
        "passwd",
    }
)
# Ordinary words outside a URL, as in "exit code=137".
_URL_CREDENTIAL_NAMES = frozenset(
    {
        "code",
        "state",
        "sig",
        "sign",
        "signature",
        "q-signature",
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "x-cos-security-token",
        "x-oss-signature",
        "x-goog-signature",
        "security-token",
    }
)
# Zotero puts the account's user ID or key in the URL, and httpx logs every URL at INFO.
_ZOTERO_URL = re.compile(
    r"(?<![\w-])(?:api\.|www\.)?zotero\.org(?::[^/?\s]*)?(?P<rest>[/?][^\s\"'<>]*)", re.IGNORECASE
)
_ZOTERO_IDENTITY = re.compile(
    r"(?:/+(?:users|keys)/+|[?&]key=)"
    r"(?P<value>(?:" + _FORMAT_FIELD.pattern + r"|[^/?#&\s\"'<>\\])+)",
    re.IGNORECASE,
)
# ``key`` is an ordinary word outside a URL's query, and short values there are not credentials.
_URL_KEY = re.compile(
    r"[?&]key=(?P<value>" + _FORMAT_FIELD.pattern + r"|[^&#\s\"'<>]{8,})", re.IGNORECASE
)
# A digit tells a token from prose such as "Bearer authentication" or "sk-loading-indicator".
_BEARER = re.compile(
    r"\bBearer\s+(?P<value>" + _FORMAT_FIELD.pattern + r"|(?=[a-z._~+/=-]*\d)[\w.~+/=-]{8,})",
    re.IGNORECASE,
)
_SK_KEY = re.compile(r"(?<![\w-])(?P<value>sk-(?=[a-z_-]*\d)[\w-]{12,})", re.IGNORECASE)
_FIELD_NAMES = (
    r"(?:access_|id_|refresh_)?token|client_secret|secret_key|passw(?:or)?d|(?:x-)?api[_-]?key"
)
# A dictionary or JSON entry; JSON inside a string has a backslash before each quote.
_QUOTED_FIELD = re.compile(
    r"\\?['\"](?:" + _FIELD_NAMES + r")\\?['\"]\s{0,4}[:,]\s{0,4}"
    r"(?:b?'(?P<single>[^'\\]++)|b?\\?\"(?P<double>[^\"\\]++))",
    re.IGNORECASE,
)
_HEADER_VALUE = r"(?P<value>" + _FORMAT_FIELD.pattern + r"|(?=[a-z._~+/=-]*\d)[\w.~+/=-]{8,})"
_KEY_HEADER = re.compile(r"(?<![\w-])(?:x-)?api[_-]?key:\s{0,4}" + _HEADER_VALUE, re.IGNORECASE)
_AUTHORIZATION = re.compile(
    r"\bAuthorization['\"]?\s{0,4}[:=,]\s{0,4}b?['\"]?(?:Basic\s{1,4}(?P<basic>[\w+/=-]{8,})|"
    + r"token\s{1,4}(?P<token>(?=[\w.~+/=-]*\d)[\w.~+/=-]{8,})|"
    + _HEADER_VALUE
    + r")",
    re.IGNORECASE,
)
# Tencent IMA's own headers, as a header line or as an entry of a dictionary.
_IMA_HEADER = re.compile(
    r"\bima-openapi-(?:apikey|clientid)['\"]?\s{0,4}[:=,]\s{0,4}b?['\"]?(?P<value>(?=[\w.~+/=-]*\d)[\w.~+/=-]{8,})",
    re.IGNORECASE,
)
_COOKIE = re.compile(
    r"\b(?:Set-)?Cookie['\"]?\s{0,4}[:,]\s{0,4}b?['\"]?"
    r"(?P<value>[\w.-]{1,64}=(?:[^\r\n'\"%]|%[0-9A-F]{2}){8,})",
    re.IGNORECASE,
)
_KNOWN_KEY = re.compile(
    r"(?<![\w-])(?P<value>AIza[\w-]{20,}|gsk_\w{16,}|eyJ[\w-]{5,}+\.[\w-]{5,}+\.[\w-]*+"
    # GitHub, AWS and Slack.
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}(?![\w-])"
    r"|xox[abeoprs]-[A-Za-z0-9-]{10,})"
)
# Greedy up to the last "@", since a password may hold one itself.
_URL_LOGIN = re.compile(r"://(?P<value>[^\s/?#'\"<>]+)@")
_INSTALLED = False


def _secret_spans(text: str) -> list[tuple[int, int]]:
    """Return the ranges to hide, in order and without overlaps."""
    spans = list(_credential_spans(text))
    for url in _ZOTERO_URL.finditer(text):
        for match in _ZOTERO_IDENTITY.finditer(text, *url.span("rest")):
            spans.append(match.span("value"))
    for pattern in (
        _URL_KEY,
        _BEARER,
        _SK_KEY,
        _KEY_HEADER,
        _KNOWN_KEY,
        _URL_LOGIN,
        _IMA_HEADER,
        _COOKIE,
    ):
        spans.extend(match.span("value") for match in pattern.finditer(text))
    for pattern in (_QUOTED_FIELD, _AUTHORIZATION):
        spans.extend(match.span(match.lastgroup) for match in pattern.finditer(text))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _is_credential(match: re.Match[str]) -> bool:
    name = unquote_plus(match["name"]).casefold()
    in_url = match.string[max(0, match.start() - 1) : match.start()] in {"?", "&"}
    return name in _CREDENTIAL_NAMES or (in_url and name in _URL_CREDENTIAL_NAMES)


def _credential_spans(text: str):
    end = 0
    for match in _QUERY_NAME.finditer(text):
        if match.start() >= end and _is_credential(match):
            opening = match.end() + (text[match.end() : match.end() + 1] in {"'", '"'})
            value = _QUERY_VALUE.match(text, opening)
            end = value.end()
            yield value.span()


def _redact_text(text: str, *, keep_fields: bool = False) -> str:
    parts = []
    offset = 0
    for start, end in _secret_spans(text):
        parts.append(text[offset:start])
        fields = list(_FORMAT_FIELD.finditer(text, start, end)) if keep_fields else []
        parts.append("".join(field[0] for field in fields) if fields else "[REDACTED]")
        offset = end
    parts.append(text[offset:])
    return "".join(parts)


def redact_text(text: str) -> str:
    """``text`` without credentials, for readers other than the log."""
    return _redact_text(text)


# httpx names the full request URL in its error messages ("Client error '403
# Forbidden' for url '<url>'"). The URL may carry a credential in a query
# parameter of any name, such as a signature, or in userinfo.
_URL_IN_TEXT = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.IGNORECASE)


def redact_urls(text: str) -> str:
    """Hide the whole query and login of every URL in ``text``."""

    def _redact(match: re.Match[str]) -> str:
        url = match.group(0)
        trailing = ""
        # Punctuation the message put after the URL, not part of it.
        while url and url[-1] in ").,;:":
            url, trailing = url[:-1], url[-1] + trailing
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return "[REDACTED]"
        netloc = parts.hostname or ""
        if port:
            netloc = f"{netloc}:{port}"
        if parts.username or parts.password:
            netloc = f"***@{netloc}"
        query = "***" if parts.query else ""
        return urlunsplit((parts.scheme, netloc, parts.path, query, "")) + trailing

    return _URL_IN_TEXT.sub(_redact, text)


def _redact_value(value):
    text = str(value)
    redacted = _redact_text(text)
    # Preserve numeric arguments used by %-formatting and structured diagnostics.
    return redacted if isinstance(value, str) or redacted != text else value


def _redact_message(record: logging.LogRecord) -> None:
    text = str(record.msg)
    if not record.args:
        record.msg = _redact_text(text)
        return
    spans = _secret_spans(text)
    args = dict(record.args) if isinstance(record.args, Mapping) else list(record.args)
    index = 0
    for field in _FORMAT_FIELD.finditer(text):
        if field["type"] == "%":
            continue
        index += (field["width"] == "*") + (field["precision"] == "*")
        if any(start <= field.start() < end for start, end in spans):
            key = field["key"] if isinstance(args, dict) else index
            if field["type"] in "rsa":
                args[key] = "[REDACTED]"
            elif field["type"] == "c":
                args[key] = "?"
            else:
                args[key] = 0
        index += 1
    record.args = args if isinstance(args, dict) else tuple(args)
    record.msg = _redact_text(text, keep_fields=True)


def install_oidc_log_redaction() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_value(value) for value in record.args)
        elif isinstance(record.args, Mapping):
            record.args = {
                key: "[REDACTED]"
                if isinstance(value, str) and str(key).casefold() in _CREDENTIAL_NAMES
                else _redact_value(value)
                for key, value in record.args.items()
            }
        _redact_message(record)
        if record.exc_info:
            exception_text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = _redact_text(exception_text)
            if record.exc_text != exception_text:
                record.exc_info = None
        elif record.exc_text:
            record.exc_text = _redact_text(record.exc_text)
        return record

    logging.setLogRecordFactory(factory)
    _INSTALLED = True
