"""The app's own OpenID Connect sign-in.

Authorization code flow with PKCE as a confidential client, the shape Scout expects of a
pluggable app. The session cookie holds only the refresh token, encrypted; access tokens
are minted from it per request and kept in a small in-process cache until they expire.
Nothing here trusts an identity header from an edge."""

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import ssl
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException

from .settings import Settings

SESSION_COOKIE = "data_explorer_session"
# One per sign-in in flight (suffixed with part of its state), so two tabs signing in at
# once do not overwrite each other.
LOGIN_COOKIE = "data_explorer_login"
LOGIN_MAX_AGE = 600
# Tolerated clock difference between this process and Keycloak when checking exp/iat/nbf.
CLOCK_LEEWAY = 30
# Refresh this long before the access token expires, so a token handed to XNAT stays valid
# for the whole request.
REFRESH_MARGIN = 30
CACHE_SIZE = 4096

SIGN_IN_AGAIN = "Please sign in again."
# Not 401, which Scout's oauth2-proxy error middleware answers with its own sign-in page.
SIGN_IN_STATUS = 440
UNAVAILABLE = "Sign-in is temporarily unavailable. Try again in a few minutes."

log = logging.getLogger(__name__)


class SessionEnded(Exception):
    """Keycloak no longer accepts the grant (invalid_grant): the authorization code was used
    or the SSO session ended or was revoked. Never a configuration or outage problem."""


def login_cookie_name(state: str) -> str:
    return f"{LOGIN_COOKIE}_{state[:16]}"


class Cookies:
    """Encrypts and signs cookie payloads with a key derived from the session secret. Fernet
    stamps each payload, so a cookie older than its allowed age is refused on decode."""

    def __init__(self, secret: bytes):
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"data-explorer-cookies",
        )
        self.fernet = Fernet(base64.urlsafe_b64encode(key.derive(secret)))

    def seal(self, data: dict[str, Any]) -> str:
        return self.fernet.encrypt(
            json.dumps(data, separators=(",", ":")).encode()
        ).decode()

    def sealed_at(self, value: str) -> int:
        """When a cookie was sealed, or 0 for one this app didn't seal."""
        try:
            return self.fernet.extract_timestamp(value.encode())
        except (InvalidToken, ValueError, UnicodeEncodeError):
            return 0

    def open(self, value: str | None, max_age: int) -> dict[str, Any] | None:
        if not value:
            return None
        try:
            data = json.loads(self.fernet.decrypt(value.encode(), ttl=max_age))
        except (InvalidToken, ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None


def safe_return_path(value: str | None) -> str:
    """A path on this site to return to after sign-in; anything else becomes the root."""
    if (
        not value
        or len(value) > 2048
        or not value.startswith("/")
        or value[1:2] in ("/", "\\")
    ):
        return "/"
    if any(ch in value for ch in "\r\n\x00"):
        return "/"
    return value


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class OidcClient:
    """Keycloak's endpoints for the realm, and the three calls the flow needs."""

    def __init__(
        self,
        settings: Settings,
        jwks: jwt.PyJWKClient,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self.transport = transport
        base = settings.oidc_issuer.rstrip("/") + "/protocol/openid-connect"
        self.authorization_endpoint = base + "/auth"
        self.token_endpoint = base + "/token"
        # The access-token verifier's key cache; public keys only.
        self.jwks = jwks
        # sha256(refresh token, or scope and access token) -> (access token, expiry). Bounded;
        # never persisted or logged.
        self._access: OrderedDict[str, tuple[str, float]] = OrderedDict()
        # One refresh in flight per session, so a page's parallel calls share it.
        self._refreshing: dict[str, asyncio.Lock] = {}

    def login_url(self, *, state: str, nonce: str, verifier: str) -> str:
        query = {
            "client_id": self.settings.client_id,
            "response_type": "code",
            "scope": self.settings.scopes,
            "redirect_uri": self.settings.redirect_uri,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
        }
        return f"{self.authorization_endpoint}?{urlencode(query)}"

    async def exchange(self, code: str, verifier: str) -> dict[str, Any]:
        """Redeems the authorization code. Returns Keycloak's token response."""
        return await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.settings.redirect_uri,
                "code_verifier": verifier,
            }
        )

    async def refresh(self, refresh_token: str) -> dict[str, Any]:
        return await self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )

    async def exchange_for(self, access_token: str, scope: str, refused: str) -> str:
        """The user's access token exchanged (RFC 8693) for one with another Scout service's
        scope, for the same user. Cached per access token until it nears expiry."""
        key = _key(f"{scope}\n{access_token}")
        if (cached := self._fresh(key)) is not None:
            return cached
        try:
            tokens = await self._token_request(
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                    "subject_token": access_token,
                    "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
                    "scope": scope,
                },
                refused,
            )
        except SessionEnded:
            raise HTTPException(SIGN_IN_STATUS, SIGN_IN_AGAIN) from None
        token = tokens.get("access_token")
        if not isinstance(token, str) or not token:
            raise HTTPException(502, refused)
        self._store(key, tokens)
        return token

    async def client_token(self, scope: str) -> str:
        """A token for the app itself (client-credentials grant), with no user. Cached per scope
        until it nears expiry."""
        key = _key(f"client_credentials\n{scope}")
        if (cached := self._fresh(key)) is not None:
            return cached
        tokens = await self._token_request(
            {"grant_type": "client_credentials", "scope": scope}
        )
        token = tokens.get("access_token")
        if not isinstance(token, str) or not token:
            raise HTTPException(502, UNAVAILABLE)
        self._store(key, tokens)
        return token

    async def _token_request(
        self, data: dict[str, str], refused: str = UNAVAILABLE
    ) -> dict[str, Any]:
        if not self.settings.client_secret:
            raise HTTPException(503, "Sign-in is not configured.")
        options: dict[str, Any] = (
            {"transport": self.transport} if self.transport else {}
        )
        async with httpx.AsyncClient(
            auth=(
                self.settings.client_id,
                self.settings.client_secret.get_secret_value(),
            ),
            verify=ssl.create_default_context(),
            timeout=self.settings.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            **options,
        ) as client:
            try:
                response = await client.post(self.token_endpoint, data=data)
            except httpx.RequestError:
                raise HTTPException(503, UNAVAILABLE) from None
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code == 200 and isinstance(body, dict):
            return body
        error = body.get("error") if isinstance(body, dict) else None
        if response.status_code == 400 and error == "invalid_grant":
            raise SessionEnded(data["grant_type"])
        # Anything else (a wrong client secret, a misconfigured client, an upstream fault)
        # is this deployment's problem, not the user's, and must not sign anyone out.
        log.error("Keycloak refused the request: %s %s", response.status_code, error)
        raise HTTPException(502, refused)

    def validate_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        """The ID token names the user to this client; it never goes to XNAT."""
        try:
            key = self.jwks.get_signing_key_from_jwt(id_token)
            claims = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                issuer=self.settings.oidc_issuer,
                audience=self.settings.client_id,
                leeway=CLOCK_LEEWAY,
                options={
                    "require": [
                        "iss",
                        "exp",
                        "sub",
                        "aud",
                        "nonce",
                        "preferred_username",
                    ]
                },
            )
        except jwt.PyJWKClientConnectionError:
            raise HTTPException(503, UNAVAILABLE) from None
        except jwt.PyJWTError:
            raise HTTPException(SIGN_IN_STATUS, SIGN_IN_AGAIN) from None
        azp_ok = claims.get("azp", self.settings.client_id) == self.settings.client_id
        if not azp_ok or not secrets.compare_digest(
            str(claims["nonce"]).encode(), nonce.encode()
        ):
            raise HTTPException(SIGN_IN_STATUS, SIGN_IN_AGAIN)
        return claims

    def remember(self, refresh_token: str, tokens: dict[str, Any]) -> None:
        """Caches the access token that came with this refresh token."""
        self._store(_key(refresh_token), tokens)

    def forget(self, refresh_token: str) -> None:
        """Drops the access token cached for this refresh token, so the ended session's token
        no longer serves a request."""
        self._access.pop(_key(refresh_token), None)

    def _store(self, key: str, tokens: dict[str, Any]) -> None:
        access, expires_in = tokens.get("access_token"), tokens.get("expires_in")
        if not isinstance(access, str) or not isinstance(expires_in, int | float):
            return
        self._prune()
        self._access[key] = (access, time.monotonic() + float(expires_in))

    async def access_token(self, refresh_token: str) -> tuple[str, str | None]:
        """A valid access token for the session, and the renewed refresh token when Keycloak
        issued one (the caller re-seals the cookie so the session keeps sliding)."""
        key = _key(refresh_token)
        if (cached := self._fresh(key)) is not None:
            return cached, None
        lock = self._refreshing.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                if (cached := self._fresh(key)) is not None:
                    return cached, None
                tokens = await self.refresh(refresh_token)
        finally:
            if not lock.locked():
                self._refreshing.pop(key, None)
        access = tokens.get("access_token")
        renewed = tokens.get("refresh_token")
        if not isinstance(access, str) or not access:
            raise HTTPException(502, UNAVAILABLE)
        # The old refresh token stays usable until its entry expires: a request that fails
        # after the renewal never re-seals the cookie, and the next one must still work.
        self.remember(refresh_token, tokens)
        if isinstance(renewed, str) and renewed and renewed != refresh_token:
            self.remember(renewed, tokens)
            return access, renewed
        return access, None

    def _fresh(self, key: str) -> str | None:
        cached = self._access.get(key)
        if cached and cached[1] - time.monotonic() > REFRESH_MARGIN:
            return cached[0]
        return None

    def _prune(self) -> None:
        now = time.monotonic()
        for key in [k for k, (_, exp) in self._access.items() if exp <= now]:
            del self._access[key]
        while len(self._access) >= CACHE_SIZE:
            self._access.popitem(last=False)


def _key(refresh_token: str) -> str:
    return hashlib.sha256(refresh_token.encode()).hexdigest()
