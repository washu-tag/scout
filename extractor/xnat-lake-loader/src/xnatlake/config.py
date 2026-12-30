"""Settings, all from the environment."""

import functools
import os
from dataclasses import dataclass, field
from urllib.parse import quote

import botocore.session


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


@functools.cache
def _rds_client(region):
    return botocore.session.get_session().create_client("rds", region_name=region)


# The same login as hl7-transformer's hl7scout/db.py: keep the two in step.
def pg_connect_args(prefix: str) -> dict:
    """psycopg connect kwargs from {prefix}_HOST, _PORT, _NAME, _USER and _PASSWORD. With
    {prefix}_IAM_USER, that role with a new RDS IAM token (valid 15 minutes) over verify-full TLS.
    """
    args = {
        "host": _env(f"{prefix}_HOST"),
        "port": os.environ.get(f"{prefix}_PORT") or "5432",
        "dbname": _env(f"{prefix}_NAME"),
    }
    iam_user = os.environ.get(f"{prefix}_IAM_USER")
    if not iam_user:
        return {
            **args,
            "user": _env(f"{prefix}_USER"),
            "password": _env(f"{prefix}_PASSWORD"),
        }
    # botocore falls back to AWS_DEFAULT_REGION but doesn't read AWS_REGION.
    token = _rds_client(os.environ.get("AWS_REGION")).generate_db_auth_token(
        DBHostname=args["host"], Port=int(args["port"]), DBUsername=iam_user
    )
    return {
        **args,
        "user": iam_user,
        "password": token,
        "sslmode": "verify-full",
        "sslrootcert": os.environ.get("PGSSLROOTCERT") or "/etc/rds/global-bundle.pem",
    }


@dataclass
class Config:
    xnat_dsn: str = field(
        default_factory=lambda: _pg_uri(
            "XNAT_DB", f"-c statement_timeout={_env('XNAT_STATEMENT_TIMEOUT', '300s')}"
        )
    )
    auth_method: str = field(default_factory=lambda: _env("XNAT_AUTH_METHOD", ""))
    auth_provider: str = field(default_factory=lambda: _env("XNAT_AUTH_PROVIDER", ""))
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

    def state_connect_args(self) -> dict:
        """The state database, read again for each connection, so an IAM token is always new."""
        return pg_connect_args("DB")
