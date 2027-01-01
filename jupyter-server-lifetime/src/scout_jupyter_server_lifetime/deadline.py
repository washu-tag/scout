"""A server's stop time and what is due for it at a given moment. No I/O."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

DURATION = re.compile(r"^([0-9]+)([mhd])$")
UNITS = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}

# A warning is due from its threshold until WINDOW later, so a pass missed during a
# restart still sends it, and one that comes much later does not say the wrong time.
WARNINGS = (("1h", timedelta(hours=1)), ("15m", timedelta(minutes=15)))
WINDOW = timedelta(minutes=10)
STOP = "stop"


def parse_duration(value: object) -> timedelta | None:
    match = DURATION.match(value) if isinstance(value, str) else None
    if not match or int(match[1]) == 0:
        return None
    return int(match[1]) * UNITS[match[2]]


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def isoformat(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Server:
    """One JupyterHub server, from the hub's server model."""

    user: str
    name: str
    started: datetime | None
    ready: bool
    pending: str | None
    options: dict = field(default_factory=dict, compare=False)

    @classmethod
    def from_model(cls, user: str, model: dict) -> Server:
        options = model.get("user_options")
        return cls(
            user=user,
            name=model.get("name") or "",
            started=parse_time(model.get("started")),
            ready=bool(model.get("ready")),
            pending=model.get("pending") or None,
            options=options if isinstance(options, dict) else {},
        )

    @property
    def stop_after(self) -> str | None:
        value = self.options.get("stop_after")
        return value if parse_duration(value) else None

    @property
    def lifetime(self) -> timedelta | None:
        return parse_duration(self.options.get("stop_after"))

    @property
    def stop_at(self) -> datetime | None:
        if self.started is None or self.lifetime is None:
            return None
        return self.started + self.lifetime

    @property
    def state(self) -> str:
        if self.pending == "stop":
            return "stopping"
        if self.ready:
            return "running"
        return "starting"

    @property
    def session(self) -> tuple[str, str, str]:
        """Names this run of the server: a restart starts a new session."""
        return (self.user, self.name, isoformat(self.started) or "")


def due(server: Server, now: datetime) -> str | None:
    """`stop`, the warning to send, or None. A server without a stop time is left to
    the idle culler."""
    stop_at = server.stop_at
    if stop_at is None or server.pending == "stop":
        return None
    left = stop_at - now
    if left <= timedelta(0):
        return STOP
    for kind, threshold in WARNINGS:
        if threshold < server.lifetime and threshold - WINDOW < left <= threshold:
            return kind
    return None
