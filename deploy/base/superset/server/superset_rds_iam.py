"""RDS IAM database auth for Superset's metadata database (aws, opt-in).

Nothing loads this by default. A site that loads it into configOverrides
(deploy/required-secrets.md) logs in to the metadata database as DB_IAM_USER with a
fresh RDS auth token per new connection, minted from the pod's AWS credentials, over
verify-full TLS.

The listener is registered on the Engine class, so it reaches every engine in the
process: Flask-SQLAlchemy's, the one `superset db upgrade` builds from
SQLALCHEMY_DATABASE_URI alone, the Celery workers' and the dashboards import Job's.
RDS checks a token only at login, so pooled connections outlive its 15 minutes.
"""


def _rds_iam_database_uri():
    import os

    import boto3
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    host = os.environ["DB_HOST"]
    port = int(os.getenv("DB_PORT") or 5432)
    user = os.environ["DB_IAM_USER"]
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
    sslmode = os.getenv("DB_SSLMODE") or "verify-full"
    sslrootcert = os.getenv("DB_SSLROOTCERT") or "/etc/rds/global-bundle.pem"
    clients = {}

    def rds_client():
        # One per process: gunicorn and Celery fork after the config is imported.
        pid = os.getpid()
        if pid not in clients:
            clients[pid] = boto3.session.Session().client("rds", region_name=region)
        return clients[pid]

    @event.listens_for(Engine, "do_connect")
    def _rds_iam_do_connect(dialect, conn_rec, cargs, cparams):
        # Fires for every engine, Trino's included: only the metadata login changes.
        if (
            dialect.name != "postgresql"
            or cparams.get("host") != host
            or cparams.get("user") != user
        ):
            return
        cparams["password"] = rds_client().generate_db_auth_token(
            DBHostname=host,
            Port=int(cparams.get("port") or port),
            DBUsername=user,
            Region=region,
        )
        cparams["sslmode"] = sslmode
        cparams["sslrootcert"] = sslrootcert

    return f"postgresql+psycopg2://{user}@{host}:{port}/{os.environ['DB_NAME']}"


SQLALCHEMY_DATABASE_URI = _rds_iam_database_uri()
