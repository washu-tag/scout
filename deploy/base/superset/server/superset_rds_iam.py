"""RDS IAM database auth for Superset's metadata database (aws, opt-in).

Nothing loads this by default. A site that loads it into configOverrides
(deploy/required-secrets.md) logs in to the metadata database as DB_IAM_USER with a
fresh RDS auth token per new connection, minted from the pod's AWS credentials, over
verify-full TLS.

The listener is registered on the Engine class, so it reaches every engine in the
process: Flask-SQLAlchemy's, the one `superset db upgrade` builds from
SQLALCHEMY_DATABASE_URI alone, the Celery workers' and the dashboards import Job's.
Only engines built from that URI get a token: it carries a per-process nonce that a
Database added in Superset can't know. RDS checks a token only at login, so pooled
connections outlive its 15 minutes.
"""


def _rds_iam_database_uri():
    import os
    import secrets

    import boto3
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    host = os.environ["DB_HOST"]
    port = int(os.getenv("DB_PORT") or 5432)
    db_name = os.environ["DB_NAME"]
    user = os.environ["DB_IAM_USER"]
    region = os.getenv("AWS_REGION") or os.environ["AWS_DEFAULT_REGION"]
    sslrootcert = os.getenv("DB_SSLROOTCERT") or "/etc/rds/global-bundle.pem"
    marker, nonce = "scout_rds_iam", secrets.token_hex(16)
    clients = {}

    def rds_client():
        # One per process: gunicorn and Celery fork after the config is imported.
        pid = os.getpid()
        if pid not in clients:
            clients[pid] = boto3.session.Session().client("rds", region_name=region)
        return clients[pid]

    @event.listens_for(Engine, "do_connect")
    def _rds_iam_do_connect(dialect, conn_rec, cargs, cparams):
        if cparams.get(marker) != nonce:
            return None
        # The engine passes this same dict to every connect: copy it, so the next
        # connection still matches and gets its own token.
        params = {k: v for k, v in cparams.items() if k != marker}
        params["password"] = rds_client().generate_db_auth_token(
            DBHostname=host, Port=port, DBUsername=user
        )
        params["sslmode"] = "verify-full"
        params["sslrootcert"] = sslrootcert
        return dialect.connect(*cargs, **params)

    return f"postgresql+psycopg2://{user}@{host}:{port}/{db_name}?{marker}={nonce}"


SQLALCHEMY_DATABASE_URI = _rds_iam_database_uri()
