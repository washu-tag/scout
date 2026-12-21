"""Parse the environment, wire the pieces, run the worker. No logic."""

import logging
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from . import account_rules, health, shutdown
from .config import parse_mappings
from .keycloak import Keycloak
from .logfmt import event
from .metrics import Metrics
from .model import AccountSyncMode
from .settings import ENV_PREFIX, RequiredSettings
from .worker import Worker
from .xnat import Xnat

log = logging.getLogger("xnat-role-reconciler")


def resolve_log_level(value: str) -> tuple[int, str | None]:
    levels = logging.getLevelNamesMapping()
    name = value.strip().upper()
    if name in levels:
        return levels[name], None
    if name.isdecimal() and int(name) in levels.values():
        return int(name), None
    return logging.INFO, value


def package_version() -> str:
    try:
        return version("scout-xnat-role-reconciler")
    except PackageNotFoundError:
        return "unknown"


def missing_secrets(*paths: str) -> list[str]:
    problems = []
    for path in paths:
        try:
            if not Path(path).read_text(encoding="utf-8").strip():
                problems.append(f"{path} is empty")
        except OSError as exc:
            problems.append(f"{path} is unreadable: {exc.strerror}")
    return problems


def configure_logging() -> None:
    level, unknown = resolve_log_level(os.environ.get(f"{ENV_PREFIX}LOG_LEVEL", "INFO"))
    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    log.setLevel(level)
    if unknown is not None:
        log.warning(
            "%sLOG_LEVEL=%r is not a log level, using INFO", ENV_PREFIX, unknown
        )


def main() -> int:
    configure_logging()
    settings = RequiredSettings()
    problems = missing_secrets(settings.client_secret_file, settings.xnat_password_file)
    if problems:
        raise SystemExit("; ".join(problems))
    mappings, config_problems = parse_mappings(settings.mappings)
    tuning = settings.tuning()
    clock = shutdown.SystemClock()
    mode = account_rules.mode(
        settings.account_sync, settings.account_sync_dry_run, settings.dry_run
    )
    account_sync = mode is not AccountSyncMode.OFF
    metrics = Metrics([m.role for m in mappings], account_sync=account_sync)
    shutdown.install()
    changed = settings.changed_tuning()
    event(
        logging.WARNING if changed else logging.INFO,
        "start",
        version=package_version(),
        dry_run=settings.dry_run,
        mappings=len(mappings),
        changed_tuning=",".join(changed) or "none",
        **({"account_sync": mode} if account_sync else {}),
    )
    if config_problems:
        event(logging.ERROR, "config_invalid", detail="; ".join(config_problems))
        server = health.serve(
            settings.port, ready=lambda: False, metrics=metrics.render
        )
        shutdown.requested.wait()
        server.shutdown()
        return 0
    xnat = Xnat(
        settings.xnat_url,
        settings.xnat_username,
        settings.xnat_password_file,
        tuning,
        clock,
        observe=metrics.observe_request,
    )
    kc = Keycloak(
        settings.keycloak_url,
        settings.realm,
        settings.client_id,
        settings.client_secret_file,
        tuning,
        clock,
        observe=metrics.observe_request,
    )
    worker = Worker(mappings, settings.dry_run, xnat, kc, tuning, clock, metrics, mode)
    server = health.serve(
        settings.port, ready=lambda: worker.ready, metrics=metrics.render
    )
    try:
        worker.run_forever()
    finally:
        server.shutdown()
        event(logging.INFO, "shutdown")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
