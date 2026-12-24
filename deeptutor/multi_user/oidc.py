"""Confidential Casdoor OIDC login with public issuer validation and private RPCs."""

import base64
from dataclasses import dataclass, field
import hashlib
import os
import re
import secrets
import time
from urllib.parse import quote, unquote, urlencode, urlsplit, urlunsplit

import httpx
from jose import JWTError, jwt

from deeptutor.access.casdoor_client import CasdoorClient, Config, Deadline, Denied
from deeptutor.logging.redaction import install_oidc_log_redaction

from . import oidc_state as state
from .display_name import DisplayNameField, InvalidDisplayName
from .identity import get_user_by_id, set_display_name

OIDCRejected = state.OIDCRejected
install_oidc_log_redaction()
LOGIN_COOKIE = "__Host-gradus_oidc_login"
LOGOUT_COOKIE = "__Host-gradus_oidc_logout"
_ENCODED_PATH_DELIMITER = re.compile(r"%(?:2f|3f|23|5c)", re.IGNORECASE)


# Browsers send Secure cookies to these names over plain http, and the traffic never leaves
# the machine, so a developer can sign in without a certificate.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _origin(url: str, *, https: bool = True) -> str:
    """Return the origin of *url*; with *https*, only a loopback host may use plain http."""
    try:
        parsed = urlsplit(url)
        parsed.port
        plain_http_allowed = not https or parsed.hostname in _LOOPBACK_HOSTS
        if (
            parsed.scheme not in ({"http", "https"} if plain_http_allowed else {"https"})
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.query
            or any(ord(c) < 33 or c == "\\" for c in url)
        ):
            raise ValueError
        return f"{parsed.scheme}://{parsed.netloc}"
    except ValueError:
        raise OIDCRejected("Invalid OIDC URL configuration") from None


@dataclass(frozen=True)
class OIDCConfig:
    issuer: str
    internal: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    post_logout_uri: str

    @classmethod
    def from_env(cls):
        values = [
            os.environ.get(name, "")
            for name in (
                "CASDOOR_PUBLIC_URL",
                "CASDOOR_INTERNAL_URL",
                "CASDOOR_CLIENT_ID",
                "CASDOOR_CLIENT_SECRET",
                "GRADUS_OIDC_REDIRECT_URI",
                "GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI",
            )
        ]
        if not all(values):
            raise OIDCRejected("OIDC configuration is incomplete")
        config = cls(*values)
        if _origin(config.issuer) != config.issuer.rstrip("/"):
            raise OIDCRejected("Invalid public issuer")
        if _origin(config.internal, https=False) != config.internal.rstrip("/"):
            raise OIDCRejected("Invalid internal OIDC URL")
        if _origin(config.redirect_uri) != _origin(config.post_logout_uri):
            raise OIDCRejected("OIDC callbacks must have the same origin")
        if urlsplit(config.redirect_uri).path != "/api/auth/oidc/callback":
            raise OIDCRejected("OIDC login callback path is not registered")
        if urlsplit(config.post_logout_uri).path != "/api/auth/oidc/logout/callback":
            raise OIDCRejected("OIDC logout callback path is not registered")
        return config


def return_target(raw: str) -> str:
    # Only application pages may receive the post-login navigation, never API redirects.
    try:
        if (
            not raw.startswith("/")
            or raw.startswith("//")
            or "\\" in raw
            or any(ord(c) < 32 or ord(c) == 127 for c in raw)
        ):
            raise ValueError
        parsed = urlsplit(raw)
        path = parsed.path
        for _ in range(4):
            if _ENCODED_PATH_DELIMITER.search(path) or any(
                ord(c) < 32 or ord(c) == 127 for c in path
            ):
                raise ValueError
            decoded = unquote(path, errors="strict")
            if decoded == path:
                break
            path = decoded
        else:
            raise ValueError
        segments = []
        for segment in path.split("/")[1:]:
            if segment == "..":
                if segments:
                    segments.pop()
            elif segment != ".":
                segments.append(segment)
        if path.rsplit("/", 1)[-1] in {".", ".."}:
            segments.append("")
        path = "/" + "/".join(segments)
        allowed = (
            "/chat",
            "/learning",
            "/workspaces",
            "/settings",
            "/profile",
            "/admin",
            "/calendar",
            "/kanban",
            "/space",
            "/knowledge-bases",
            "/personalization",
            "/agents",
            "/co-writer",
        )
        if (
            parsed.scheme
            or parsed.netloc
            or path.startswith("//")
            or not (path == "/" or any(path == p or path.startswith(p + "/") for p in allowed))
        ):
            raise ValueError
        return urlunsplit(
            ("", "", quote(path, safe="/:@!$&'()*+,;=-._~"), parsed.query, parsed.fragment)
        )
    except (ValueError, UnicodeError):
        raise OIDCRejected("Return target is not an allowed application page") from None


class OIDCClient:
    def __init__(self, config: OIDCConfig, *, transport=None):
        self.config = config
        self.transport = transport

    def _request(self, method, path, **kwargs):
        try:
            with httpx.Client(
                base_url=self.config.internal.rstrip("/"),
                transport=self.transport,
                follow_redirects=False,
                trust_env=False,
                timeout=3,
            ) as client:
                response = client.request(method, path, **kwargs)
                response.raise_for_status()
                payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except (httpx.HTTPError, ValueError):
            raise OIDCRejected("OIDC provider unavailable or invalid response") from None

    def metadata(self):
        data = self._request("GET", "/.well-known/openid-configuration")
        if data.get("issuer") != self.config.issuer:
            raise OIDCRejected("OIDC issuer mismatch")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = data.get(key)
            if (
                not isinstance(value, str)
                or _origin(value) != _origin(self.config.issuer)
                or not urlsplit(value).path.startswith("/")
                or urlsplit(value).path.startswith("//")
            ):
                raise OIDCRejected("Untrusted OIDC endpoint")
        return data

    def begin(self, target: str):
        target = return_target(target)
        metadata = self.metadata()
        binding = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        handle = state.create(
            "login",
            binding,
            {
                "nonce": nonce,
                "verifier": verifier,
                "target": target,
            },
        )
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        query = urlencode(
            {
                "client_id": self.config.client_id,
                "redirect_uri": self.config.redirect_uri,
                "response_type": "code",
                "scope": "openid profile",
                "state": handle,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return metadata["authorization_endpoint"] + "?" + query, binding

    def validate_id_token(self, token: str, nonce: str, metadata: dict) -> dict:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise ValueError
            jwks = self._request("GET", urlsplit(metadata["jwks_uri"]).path)
            keys = [
                key
                for key in jwks.get("keys", [])
                if (
                    isinstance(key, dict)
                    and key.get("kid") == header["kid"]
                    and key.get("kty") == "RSA"
                    and key.get("use", "sig") == "sig"
                    and key.get("alg", "RS256") == "RS256"
                    and "verify" in key.get("key_ops", ["verify"])
                )
            ]
            if len(keys) != 1:
                raise ValueError
            claims = jwt.decode(
                token,
                keys[0],
                algorithms=["RS256"],
                issuer=self.config.issuer,
                audience=self.config.client_id,
                # Access tokens are not consumed by Gradus. In code flow at_hash is optional;
                # the ID token is authenticated by the confidential exchange and signature.
                options={
                    "require_exp": True,
                    "require_iat": True,
                    "require_sub": True,
                    "verify_at_hash": False,
                },
            )
            now = int(time.time())
            if (
                claims.get("aud") not in (self.config.client_id, [self.config.client_id])
                or ("azp" in claims and claims["azp"] != self.config.client_id)
                or type(claims["iat"]) is not int
                or type(claims["exp"]) is not int
                or claims["iat"] > now
                or claims["exp"] <= now
                or claims["exp"] <= claims["iat"]
                or not claims.get("sub")
                or not isinstance(claims.get("nonce"), str)
                or not secrets.compare_digest(claims["nonce"], nonce)
            ):
                raise ValueError
            return claims
        except (JWTError, ValueError, TypeError, KeyError):
            raise OIDCRejected("Invalid OIDC ID token") from None

    def resolve_account(self, user_id: str) -> None:
        stored = get_user_by_id(user_id)
        if stored is None or stored[1].get("disabled", False):
            raise OIDCRejected("Account is not provisioned or enabled")
        client = CasdoorClient(Config.from_env(), transport=self.transport)
        try:
            data = client.call("get-user", user_id, Deadline())
        except Denied:
            raise OIDCRejected("Account provider unavailable") from None
        finally:
            client.close()
        if (
            not isinstance(data, dict)
            or data.get("id") != user_id
            or data.get("owner") != os.environ.get("CASDOOR_ORGANIZATION")
            or data.get("isForbidden") is not False
            or data.get("isDeleted", False) is not False
        ):
            raise OIDCRejected("Account is not eligible")
        try:
            name = DisplayNameField.normalize(data.get("displayName"))
        except InvalidDisplayName:
            name = None
        if name is not None and set_display_name(stored[0], name) is None:
            raise OIDCRejected("Account no longer exists")

    def complete(self, code: str, handle: str, binding: str):
        transaction = state.consume("login", handle, binding)
        if not code or len(code) > 4096:
            raise OIDCRejected("Invalid authorization code")
        metadata = self.metadata()
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.config.redirect_uri,
            "code_verifier": transaction["verifier"],
        }
        methods = metadata.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
        if not isinstance(methods, list):
            raise OIDCRejected("Invalid token endpoint authentication metadata")
        authentication = None
        if "client_secret_post" in methods:
            data.update(client_id=self.config.client_id, client_secret=self.config.client_secret)
        elif "client_secret_basic" in methods:
            authentication = httpx.BasicAuth(self.config.client_id, self.config.client_secret)
        else:
            raise OIDCRejected("A confidential token endpoint is required")
        payload = self._request(
            "POST",
            urlsplit(metadata["token_endpoint"]).path,
            auth=authentication,
            data=data,
        )
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or len(id_token) > 65536:
            raise OIDCRejected("Missing OIDC ID token")
        claims = self.validate_id_token(id_token, transaction["nonce"], metadata)
        self.resolve_account(claims["sub"])
        from deeptutor.services.auth import issue_session

        token = issue_session(
            claims["sub"],
            encrypted_id_token=state.encrypt(id_token, "id_token:" + claims["sub"]),
        )
        return token, return_target(transaction["target"])


def client() -> OIDCClient:
    return OIDCClient(OIDCConfig.from_env())
