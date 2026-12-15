"""One log line per event, `event=<name> key=value ...`.

A value outside the bare set is JSON-quoted, so a Keycloak username holding a
newline or a quote cannot forge a second line or a field.
"""

import json
import logging
import re

BARE = re.compile(r"[A-Za-z0-9_./@:+-]+")

log = logging.getLogger("xnat-role-reconciler")


def value(item: object) -> str:
    text = str(item).lower() if isinstance(item, bool) else str(item)
    return text if BARE.fullmatch(text) else json.dumps(text)


def line(name: str, **fields: object) -> str:
    parts = [f"event={value(name)}"]
    parts += [f"{key}={value(item)}" for key, item in fields.items()]
    return " ".join(parts)


def event(level: int, name: str, **fields: object) -> None:
    log.log(level, "%s", line(name, **fields))
