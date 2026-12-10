"""Connection args for the ingest status DB: password login, or RDS IAM auth."""

from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest

from hl7scout import db

DB_ENV = {
    "DB_HOST": "db.example.internal",
    "DB_PORT": "5433",
    "DB_NAME": "ingest",
    "DB_USER": "owner",
    "DB_PASSWORD": "static-pw",
}


@pytest.fixture(autouse=True)
def fresh_db_env(monkeypatch):
    """Each test starts from an unloaded module and only the env it sets."""
    for name in (
        *DB_ENV,
        "DB_IAM_USER",
        "DB_SSLROOTCERT",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in DB_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(db, "_connection_args", None)
    monkeypatch.setattr(db, "_rds_client", None)


@pytest.fixture
def rds_client(monkeypatch):
    client = mock.Mock()
    client.generate_db_auth_token.side_effect = ["token-1", "token-2"]
    session = mock.Mock()
    session.create_client.return_value = client
    monkeypatch.setattr(db.botocore.session, "get_session", lambda: session)
    return session, client


@pytest.fixture
def iam_env(monkeypatch):
    monkeypatch.setenv("DB_IAM_USER", "ingest_iam")
    monkeypatch.setenv("AWS_REGION", "us-east-2")


@pytest.mark.parametrize("iam_user", [None, ""])
def test_password_login_is_the_default(monkeypatch, iam_user):
    if iam_user is not None:
        monkeypatch.setenv("DB_IAM_USER", iam_user)
    monkeypatch.setattr(
        db.botocore.session, "get_session", mock.Mock(side_effect=AssertionError)
    )

    args = db.get_db_connection_args()

    assert args == {
        "host": "db.example.internal",
        "port": "5433",
        "dbname": "ingest",
        "user": "owner",
        "password": "static-pw",
    }
    assert db.get_db_connection_args() is args


@pytest.mark.usefixtures("iam_env")
def test_iam_auth_mints_a_token_per_connection(rds_client):
    session, client = rds_client

    first = db.get_db_connection_args()
    second = db.get_db_connection_args()

    assert first == {
        "host": "db.example.internal",
        "port": "5433",
        "dbname": "ingest",
        "user": "ingest_iam",
        "sslmode": "verify-full",
        "sslrootcert": "/etc/rds/global-bundle.pem",
        "password": "token-1",
    }
    assert second["password"] == "token-2"
    assert "password" not in db._connection_args
    client.generate_db_auth_token.assert_called_with(
        DBHostname="db.example.internal", Port=5433, DBUsername="ingest_iam"
    )
    session.create_client.assert_called_once_with("rds", region_name="us-east-2")


@pytest.mark.usefixtures("iam_env")
def test_iam_auth_ca_path_override(monkeypatch, rds_client):
    monkeypatch.setenv("DB_SSLROOTCERT", "/certs/rds.pem")

    assert db.get_db_connection_args()["sslrootcert"] == "/certs/rds.pem"


@pytest.mark.parametrize(
    ("region_env", "expected"),
    [
        ({"AWS_REGION": "us-east-2", "AWS_DEFAULT_REGION": "eu-west-1"}, "us-east-2"),
        ({"AWS_DEFAULT_REGION": "eu-west-1"}, "eu-west-1"),
    ],
)
def test_iam_auth_region(monkeypatch, rds_client, region_env, expected):
    monkeypatch.setenv("DB_IAM_USER", "ingest_iam")
    for name, value in region_env.items():
        monkeypatch.setenv(name, value)

    db.get_db_connection_args()

    rds_client[0].create_client.assert_called_once_with("rds", region_name=expected)


def test_iam_auth_without_a_region_fails(monkeypatch):
    monkeypatch.setenv("DB_IAM_USER", "ingest_iam")

    with pytest.raises(KeyError, match="AWS_DEFAULT_REGION"):
        db.get_db_connection_args()


@pytest.mark.usefixtures("iam_env")
def test_iam_token_is_a_presigned_connect_url(monkeypatch):
    """A real botocore token, signed locally from static test credentials."""
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_CONFIG_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")

    token = db.get_db_connection_args()["password"]

    url = urlsplit(f"https://{token}")
    query = parse_qs(url.query)
    assert url.netloc == "db.example.internal:5433"
    assert query["Action"] == ["connect"]
    assert query["DBUser"] == ["ingest_iam"]
    assert query["X-Amz-Credential"][0].startswith("AKIDEXAMPLE/")
    assert "/us-east-2/rds-db/" in query["X-Amz-Credential"][0]
