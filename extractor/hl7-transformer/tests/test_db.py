"""Connection args for the ingest status DB: password login, or RDS IAM auth."""

from unittest import mock
from urllib.parse import parse_qs, urlsplit

import botocore.exceptions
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
    """Each test gets only the env it sets; the RDS client cache is cleared after it."""
    for name in ("DB_IAM_USER", "PGSSLROOTCERT", "AWS_REGION", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(name, raising=False)
    for name, value in DB_ENV.items():
        monkeypatch.setenv(name, value)
    yield
    db._rds_client.cache_clear()


@pytest.fixture
def static_aws_creds(monkeypatch):
    """Real botocore with static test credentials and no shared AWS config."""
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")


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

    assert db.get_db_connection_args() == {
        "host": "db.example.internal",
        "port": "5433",
        "dbname": "ingest",
        "user": "owner",
        "password": "static-pw",
    }


@pytest.mark.usefixtures("iam_env")
def test_iam_auth_mints_a_token_per_connection(rds_client):
    session, _ = rds_client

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
    session.create_client.assert_called_once_with("rds", region_name="us-east-2")


@pytest.mark.usefixtures("iam_env")
def test_iam_auth_uses_the_stage_ca_path(monkeypatch, rds_client):
    monkeypatch.setenv("PGSSLROOTCERT", "/certs/rds.pem")

    assert db.get_db_connection_args()["sslrootcert"] == "/certs/rds.pem"


@pytest.mark.usefixtures("iam_env")
def test_iam_auth_empty_port_is_the_default(monkeypatch, rds_client):
    monkeypatch.setenv("DB_PORT", "")
    _, client = rds_client

    assert db.get_db_connection_args()["port"] == "5432"
    client.generate_db_auth_token.assert_called_with(
        DBHostname="db.example.internal", Port=5432, DBUsername="ingest_iam"
    )


@pytest.mark.parametrize(
    ("region_env", "region_name"),
    [
        ({"AWS_REGION": "us-east-2", "AWS_DEFAULT_REGION": "eu-west-1"}, "us-east-2"),
        ({"AWS_DEFAULT_REGION": "eu-west-1"}, None),
    ],
)
def test_iam_auth_region(monkeypatch, rds_client, region_env, region_name):
    monkeypatch.setenv("DB_IAM_USER", "ingest_iam")
    for name, value in region_env.items():
        monkeypatch.setenv(name, value)
    session, _ = rds_client

    db.get_db_connection_args()

    session.create_client.assert_called_once_with("rds", region_name=region_name)


@pytest.mark.usefixtures("static_aws_creds")
def test_iam_auth_without_a_region_fails(monkeypatch):
    monkeypatch.setenv("DB_IAM_USER", "ingest_iam")

    with pytest.raises(botocore.exceptions.NoRegionError):
        db.get_db_connection_args()


@pytest.mark.usefixtures("static_aws_creds")
@pytest.mark.parametrize("region_var", ["AWS_REGION", "AWS_DEFAULT_REGION"])
def test_iam_token_is_a_presigned_connect_url(monkeypatch, region_var):
    """A real botocore token, signed locally from static test credentials."""
    monkeypatch.setenv("DB_IAM_USER", "ingest_iam")
    monkeypatch.setenv(region_var, "us-east-2")

    token = db.get_db_connection_args()["password"]

    url = urlsplit(f"https://{token}")
    query = parse_qs(url.query)
    assert url.netloc == "db.example.internal:5433"
    assert query["Action"] == ["connect"]
    assert query["DBUser"] == ["ingest_iam"]
    assert query["X-Amz-Credential"][0].startswith("AKIDEXAMPLE/")
    assert "/us-east-2/rds-db/" in query["X-Amz-Credential"][0]
