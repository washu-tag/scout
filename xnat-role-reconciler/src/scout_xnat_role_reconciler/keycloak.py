"""Keycloak's Admin REST API, read-only.

A refused token counts as a Keycloak outage: the cause is a rotated or missing
credential, or a lost `view-users` grant, and no mapping can be checked
without it. Member answers carry profile fields; only `id`, `username`,
`enabled` and `createdTimestamp` are kept, with a keyed digest of the names and
email for account sync. `user(names=True)` returns names and email for one
create call, and nothing keeps them. No body reaches a log line or an exception.
"""

from collections.abc import Iterator
from pathlib import Path

import httpx2 as httpx

from .account_rules import profile_digest
from .errors import BadResponse, Unavailable
from .httpio import (
    Clock,
    Observe,
    checked,
    decoded,
    json_int,
    no_observe,
    segment,
    send,
)
from .model import KcMember, LiveUser
from .tuning import Tuning

SERVICE = "keycloak"
AUTH_STATUSES = (401, 403)
PROFILE_FIELDS = {"first_name": "firstName", "last_name": "lastName", "email": "email"}


class Keycloak:
    def __init__(
        self,
        base_url: str,
        realm: str,
        client_id: str,
        secret_file: str | Path,
        tuning: Tuning,
        clock: Clock,
        transport: httpx.BaseTransport | None = None,
        observe: Observe = no_observe,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._realm = realm
        self._client_id = client_id
        self._secret_file = Path(secret_file)
        self._tuning = tuning
        self._clock = clock
        self._observe = observe
        self._token = ""
        self._expires_at = 0.0
        self._http = httpx.Client(transport=transport, timeout=tuning.keycloak_timeout)

    def _secret(self) -> str:
        try:
            secret = self._secret_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise Unavailable(SERVICE, "token") from None
        if not secret:
            raise Unavailable(SERVICE, "token")
        return secret

    def _access_token(self, force: bool = False) -> str:
        if self._token and not force and self._clock.now() < self._expires_at:
            return self._token
        response = send(
            self._http,
            SERVICE,
            "token",
            self._clock,
            self._observe,
            "POST",
            f"{self._base}/realms/{self._realm}/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._secret(),
            },
        )
        if response.status_code != 200:
            raise Unavailable(SERVICE, "token", response.status_code)
        body = decoded(response, SERVICE, "token")
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise BadResponse(SERVICE, "token")
        lifetime = body.get("expires_in", self._tuning.default_token_lifetime)
        if not isinstance(lifetime, (int, float)):
            lifetime = self._tuning.default_token_lifetime
        self._token = token
        self._expires_at = self._clock.now() + lifetime * (
            1 - self._tuning.token_refresh_fraction
        )
        return token

    def _get(self, call: str, path: str, params: dict[str, object]) -> object:
        url = f"{self._base}/admin/realms/{self._realm}{path}"
        response = self._send(call, url, params, force=False)
        if response.status_code == 401:
            response = self._send(call, url, params, force=True)
        if response.status_code in AUTH_STATUSES:
            raise Unavailable(SERVICE, call, response.status_code)
        return decoded(checked(response, SERVICE, call), SERVICE, call)

    def _send(
        self, call: str, url: str, params: dict[str, object], force: bool
    ) -> httpx.Response:
        token = self._access_token(force)
        return send(
            self._http,
            SERVICE,
            call,
            self._clock,
            self._observe,
            "GET",
            url,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )

    def _pages(
        self, call: str, path: str, size: int, extra: dict[str, object]
    ) -> Iterator[dict]:
        seen: set[str] = set()
        for page in range(self._tuning.max_pages):
            body = self._get(call, path, {**extra, "first": page * size, "max": size})
            if not isinstance(body, list) or not all(isinstance(i, dict) for i in body):
                raise BadResponse(SERVICE, call)
            ids = {str(item.get("id")) for item in body}
            if body and ids <= seen:
                raise BadResponse(SERVICE, call)
            seen |= ids
            yield from body
            if len(body) < size:
                return
        raise BadResponse(SERVICE, call)

    def top_level_groups(self) -> dict[str, str]:
        groups = self._pages(
            "groups",
            "/groups",
            self._tuning.group_page_size,
            {"briefRepresentation": "true"},
        )
        return {_text(g, "path", "groups"): _text(g, "id", "groups") for g in groups}

    def _member_pages(self, group_id: str) -> Iterator[tuple[str, bool, dict]]:
        """Each member's username, enabled flag and row."""
        rows = self._pages(
            "members",
            f"/groups/{segment(group_id)}/members",
            self._tuning.member_page_size,
            {"briefRepresentation": "true"},
        )
        for r in rows:
            yield _text(r, "username", "members"), _flag(r, "enabled", "members"), r

    def members(self, group_id: str) -> dict[str, bool]:
        return {user: enabled for user, enabled, _ in self._member_pages(group_id)}

    def member_rows(self, group_id: str) -> dict[str, KcMember]:
        return {
            user: KcMember(
                enabled,
                _created(row),
                *profile_digest(*(row.get(k) for k in PROFILE_FIELDS.values())),
            )
            for user, enabled, row in self._member_pages(group_id)
        }

    def _find(self, username: str) -> dict | None:
        """The user with exactly this username, or None."""
        body = self._get(
            "user",
            "/users",
            {"username": username, "exact": "true", "briefRepresentation": "true"},
        )
        if not isinstance(body, list) or not all(isinstance(u, dict) for u in body):
            raise BadResponse(SERVICE, "user")
        match = [u for u in body if u.get("username") == username]
        if match:
            _flag(match[0], "enabled", "user")
        return match[0] if match else None

    def user_enabled(self, username: str) -> bool | None:
        """Whether the user is enabled, or None when no such user exists."""
        found = self._find(username)
        return None if found is None else found["enabled"]

    def user(
        self, username: str, details: bool = False, names: bool = False
    ) -> LiveUser | None:
        """`details` adds the creation time, `names` the names and email."""
        found = self._find(username)
        if found is None:
            return None
        user_id = _text(found, "id", "user")
        groups = self._pages(
            "user_groups",
            f"/users/{segment(user_id)}/groups",
            self._tuning.group_page_size,
            {"briefRepresentation": "true"},
        )
        paths = frozenset(_text(g, "path", "user_groups") for g in groups)
        profile = (
            {name: _plain(found.get(key)) for name, key in PROFILE_FIELDS.items()}
            if names
            else {}
        )
        return LiveUser(
            found["enabled"], paths, _created(found) if details else None, **profile
        )


def _plain(value: object) -> str:
    return value if isinstance(value, str) else ""


def _created(item: dict) -> int | None:
    return json_int(item.get("createdTimestamp"))


def _flag(item: dict, key: str, call: str) -> bool:
    value = item.get(key)
    if not isinstance(value, bool):
        raise BadResponse(SERVICE, call)
    return value


def _text(item: dict, key: str, call: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value:
        raise BadResponse(SERVICE, call)
    return value
