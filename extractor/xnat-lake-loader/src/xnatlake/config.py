"""Settings, all from the environment."""

import os
from dataclasses import dataclass, field
from urllib.parse import quote


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"{name} is not set")
    return value


def _pg_uri(prefix: str, options: str = "") -> str:
    user, password = quote(_env(f"{prefix}_USER"), safe=""), quote(
        _env(f"{prefix}_PASSWORD"), safe=""
    )
    uri = f"postgresql://{user}:{password}@{_env(f'{prefix}_HOST')}:{_env(f'{prefix}_PORT', '5432')}/{_env(f'{prefix}_NAME')}"
    return uri + (f"?options={quote(options)}" if options else "")


@dataclass
class Config:
    xnat_dsn: str = field(
        default_factory=lambda: _pg_uri(
            "XNAT_DB", f"-c statement_timeout={_env('XNAT_STATEMENT_TIMEOUT', '300s')}"
        )
    )
    auth_method: str = field(default_factory=lambda: _env("XNAT_AUTH_METHOD", ""))
    auth_provider: str = field(default_factory=lambda: _env("XNAT_AUTH_PROVIDER", ""))
    state_dsn: str = field(default_factory=lambda: _pg_uri("DB"))
    lake_root: str = field(default_factory=lambda: _env("LAKE_ROOT"))
    parse_workers: int = field(default_factory=lambda: int(_env("PARSE_WORKERS", "4")))
    batch_units: int = field(default_factory=lambda: int(_env("BATCH_UNITS", "5000")))
    overlap_minutes: int = field(
        default_factory=lambda: int(_env("OVERLAP_MINUTES", "10"))
    )
    vacuum_retention_hours: int = field(
        default_factory=lambda: int(_env("VACUUM_RETENTION_HOURS", "168"))
    )
    trino_host: str = field(default_factory=lambda: _env("TRINO_HOST", ""))
    trino_port: int = field(default_factory=lambda: int(_env("TRINO_PORT", "8080")))
    trino_catalog: str = field(default_factory=lambda: _env("TRINO_CATALOG", "delta"))
    temporal_address: str = field(
        default_factory=lambda: _env(
            "TEMPORAL_ADDRESS", "temporal-frontend.temporal:7233"
        )
    )
    temporal_namespace: str = field(
        default_factory=lambda: _env("TEMPORAL_NAMESPACE", "default")
    )
    task_queue: str = field(
        default_factory=lambda: _env("TASK_QUEUE", "xnat-lake-loader")
    )
    incremental_every_seconds: int = field(
        default_factory=lambda: int(_env("INCREMENTAL_EVERY_SECONDS", "300"))
    )
    reconcile_cron: str = field(
        default_factory=lambda: _env("RECONCILE_CRON", "0 8 * * *")
    )
