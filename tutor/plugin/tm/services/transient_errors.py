"""Which model-call errors are worth one more try: the network or a busy relay, not the request."""

from __future__ import annotations

import re

from tm.infra.model_gateway import STREAM_INCOMPLETE

#: Pause before a retry, in seconds.
TRANSIENT_RETRY_DELAY_SECONDS = 2.0

#: Rate limits and overloaded relays (MiniMax answers HTTP 500 or 529 "集群负载较高" in bursts).
_HTTP = re.compile(r"^HTTP (408|429|5\d\d)\b")
#: Exception names the gateway reports (``ModelGateway._error``) when the connection failed, broke
#: or stayed silent.
_CONNECTION = frozenset({
    "APIConnectionError", "APITimeoutError", "BrokenPipeError", "ConnectError", "ConnectTimeout",
    "ConnectionError", "ConnectionRefusedError", "ConnectionResetError", "PoolTimeout", "ReadError",
    "ReadTimeout", "RemoteProtocolError", "TimeoutError", "WriteError", "WriteTimeout",
})


def is_transient(error: str) -> bool:
    """Whether a gateway error string names a passing condition."""
    text = str(error or "")
    return bool(_HTTP.match(text)) or text.startswith(("stream_truncated", STREAM_INCOMPLETE)) or (
        text.split(":", 1)[0].strip() in _CONNECTION)


__all__ = ["TRANSIENT_RETRY_DELAY_SECONDS", "is_transient"]
