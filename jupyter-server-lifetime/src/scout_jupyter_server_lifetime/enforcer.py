"""One pass over the hub's active servers: warn, stop, and tell the user."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Protocol

from .deadline import STOP, Server, due
from .hub import Hub, HubError

log = logging.getLogger("jupyter-server-lifetime")


class Sender(Protocol):
    def send(self, server: Server, kind: str) -> bool: ...


class Enforcer:
    """Remembers the notices it has sent for the sessions it still sees, so each is
    sent once; the launchpad's idempotency key covers a restart."""

    def __init__(self, hub: Hub, notices: Sender):
        self.hub = hub
        self.notices = notices
        self.sent: set[tuple[tuple[str, str, str], str]] = set()

    def run_once(self, now: datetime) -> None:
        seen = set()
        for server in self.hub.active_servers():
            seen.add(server.session)
            kind = due(server, now)
            if kind == STOP:
                if not self._stop(server):
                    continue
            if kind and (server.session, kind) not in self.sent:
                if self.notices.send(server, kind):
                    self.sent.add((server.session, kind))
        self.sent = {entry for entry in self.sent if entry[0] in seen}

    def _stop(self, server: Server) -> bool:
        try:
            self.hub.stop(server)
        except HubError as exc:
            log.warning(
                "stop_failed user=%s server=%r %s", server.user, server.name, exc
            )
            return False
        log.info(
            "stopped user=%s server=%r stop_after=%s",
            server.user,
            server.name,
            server.stop_after,
        )
        return True
