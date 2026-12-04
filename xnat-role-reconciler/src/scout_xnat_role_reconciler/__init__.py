"""Keeps XNAT site roles in step with Keycloak groups (ADR 0044).

`rules` holds every decision as a pure function; `worker` is the only loop and
orders the I/O that `keycloak_check` and `executor` perform through the two
clients. The rest are adapters.
"""

__version__ = "0.0.dev0"
