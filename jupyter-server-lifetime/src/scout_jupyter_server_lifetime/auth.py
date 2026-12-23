"""Who is asking: a Keycloak access token from the realm, addressed to this service."""

from __future__ import annotations

import re
from typing import Protocol

import jwt

BEARER = re.compile(r"^Bearer +([A-Za-z0-9._~+/-]+=*)$")
LEEWAY = 30


class Unauthorized(Exception):
    pass


class KeysUnavailable(Exception):
    pass


class SigningKeys(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


class TokenVerifier:
    def __init__(self, issuer: str, audience: str, keys: SigningKeys):
        self.issuer = issuer
        self.audience = audience
        self.keys = keys

    @classmethod
    def from_jwks(cls, issuer: str, audience: str, jwks_url: str) -> TokenVerifier:
        return cls(issuer, audience, jwt.PyJWKClient(jwks_url, timeout=10))

    def username(self, authorization: str | None) -> str:
        """The caller's username (`preferred_username`, the hub's username claim)."""
        match = BEARER.match(authorization or "")
        if not match:
            raise Unauthorized("missing_token")
        token = match[1]
        try:
            key = self.keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.audience,
                leeway=LEEWAY,
                options={"require": ["iss", "exp", "aud", "typ", "preferred_username"]},
            )
        except jwt.PyJWKClientConnectionError:
            raise KeysUnavailable() from None
        except jwt.PyJWTError:
            raise Unauthorized("invalid_token") from None
        username = claims["preferred_username"]
        # A client-credentials token is a service account's, never a person's.
        if claims["typ"] != "Bearer" or "client_id" in claims:
            raise Unauthorized("invalid_token")
        if not isinstance(username, str) or not username:
            raise Unauthorized("invalid_token")
        return username
