"""JupyterHub's REST API, with the service's own token (scopes list:users,
read:servers, delete:servers)."""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import quote

import httpx2 as httpx

from .deadline import Server

PAGINATION = "application/jupyterhub-pagination+json"
PAGE = 200


class HubError(Exception):
    pass


class Hub:
    def __init__(self, client: httpx.Client):
        self.client = client

    @classmethod
    def connect(
        cls, url: str, token: str, transport: httpx.BaseTransport | None = None
    ) -> Hub:
        return cls(
            httpx.Client(
                base_url=url.rstrip("/") + "/",
                headers={"Authorization": f"token {token}"},
                timeout=10,
                follow_redirects=False,
                trust_env=False,
                transport=transport,
            )
        )

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise HubError(f"{method} {path}: {type(exc).__name__}") from None

    def active_servers(self) -> Iterator[Server]:
        """Every active server, named servers too, across all pages of users."""
        offset = 0
        while True:
            response = self._request(
                "GET",
                "users",
                params={"state": "active", "offset": offset, "limit": PAGE},
                headers={"Accept": PAGINATION},
            )
            if response.status_code != 200:
                raise HubError(f"listing users: {response.status_code}")
            body = response.json()
            for user in body.get("items", []):
                for model in (user.get("servers") or {}).values():
                    yield Server.from_model(user["name"], model)
            following = (body.get("_pagination") or {}).get("next")
            if not following:
                return
            offset = following["offset"]

    def server(self, user: str) -> Server | None:
        """The user's default server while it is active, else None."""
        response = self._request("GET", f"users/{quote(user, safe='')}")
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise HubError(f"reading a user: {response.status_code}")
        model = (response.json().get("servers") or {}).get("")
        return Server.from_model(user, model) if model else None

    def stop(self, server: Server) -> None:
        path = f"users/{quote(server.user, safe='')}/server"
        if server.name:
            path = f"{path}s/{quote(server.name, safe='')}"
        # The hub answers once the server is down, or 202 after its slow_stop_timeout (10 s by default).
        response = self._request("DELETE", path, timeout=30)
        if response.status_code not in (202, 204):
            raise HubError(f"stopping a server: {response.status_code}")
