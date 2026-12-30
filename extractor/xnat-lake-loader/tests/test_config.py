"""Database logins: a password, or an RDS IAM token minted for each connection."""

from unittest import mock

import pytest

from xnatlake import config, state

DB_ENV = {
    "XNAT_DB_HOST": "db.example.internal",
    "XNAT_DB_PORT": "5433",
    "XNAT_DB_NAME": "xnat",
    "XNAT_DB_USER": "owner",
    "XNAT_DB_PASSWORD": "static-pw",
}


@pytest.fixture(autouse=True)
def fresh_db_env(monkeypatch):
    """Each test gets only the env it sets; the RDS client cache is cleared after it."""
    for name in (
        "XNAT_DB_IAM_USER",
        "PGSSLROOTCERT",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in DB_ENV.items():
        monkeypatch.setenv(name, value)
    yield
    config._rds_client.cache_clear()


@pytest.fixture
def rds_client(monkeypatch):
    client = mock.Mock()
    client.generate_db_auth_token.side_effect = ["token-1", "token-2"]
    session = mock.Mock()
    session.create_client.return_value = client
    monkeypatch.setattr(config.botocore.session, "get_session", lambda: session)
    return session, client


@pytest.fixture
def iam_env(monkeypatch):
    monkeypatch.setenv("XNAT_DB_IAM_USER", "xnat_app")
    monkeypatch.setenv("AWS_REGION", "us-east-2")


@pytest.mark.parametrize("iam_user", [None, ""])
def test_password_login_is_the_default(monkeypatch, iam_user):
    if iam_user is not None:
        monkeypatch.setenv("XNAT_DB_IAM_USER", iam_user)
    monkeypatch.setattr(
        config.botocore.session, "get_session", mock.Mock(side_effect=AssertionError)
    )

    assert config.pg_connect_args("XNAT_DB") == {
        "host": "db.example.internal",
        "port": "5433",
        "dbname": "xnat",
        "user": "owner",
        "password": "static-pw",
    }


def test_password_login_needs_the_password(monkeypatch):
    monkeypatch.delenv("XNAT_DB_PASSWORD")

    with pytest.raises(RuntimeError, match="XNAT_DB_PASSWORD is not set"):
        config.pg_connect_args("XNAT_DB")


@pytest.mark.usefixtures("iam_env")
def test_iam_login_mints_a_token_per_connection(monkeypatch, rds_client):
    # An IAM login reads neither the user nor the password.
    monkeypatch.delenv("XNAT_DB_USER")
    monkeypatch.delenv("XNAT_DB_PASSWORD")
    session, _ = rds_client

    first = config.pg_connect_args("XNAT_DB")
    second = config.pg_connect_args("XNAT_DB")

    assert first == {
        "host": "db.example.internal",
        "port": "5433",
        "dbname": "xnat",
        "user": "xnat_app",
        "sslmode": "verify-full",
        "sslrootcert": "/etc/rds/global-bundle.pem",
        "password": "token-1",
    }
    assert second["password"] == "token-2"
    session.create_client.assert_called_once_with("rds", region_name="us-east-2")


@pytest.mark.usefixtures("iam_env")
def test_iam_login_uses_the_ca_path_set(monkeypatch, rds_client):
    monkeypatch.setenv("PGSSLROOTCERT", "/certs/rds.pem")

    assert config.pg_connect_args("XNAT_DB")["sslrootcert"] == "/certs/rds.pem"


@pytest.mark.usefixtures("iam_env")
def test_iam_login_empty_port_is_the_default(monkeypatch, rds_client):
    monkeypatch.setenv("XNAT_DB_PORT", "")
    _, client = rds_client

    assert config.pg_connect_args("XNAT_DB")["port"] == "5432"
    client.generate_db_auth_token.assert_called_with(
        DBHostname="db.example.internal", Port=5432, DBUsername="xnat_app"
    )


@pytest.mark.parametrize(
    ("region_env", "region_name"),
    [
        ({"AWS_REGION": "us-east-2", "AWS_DEFAULT_REGION": "eu-west-1"}, "us-east-2"),
        ({"AWS_DEFAULT_REGION": "eu-west-1"}, None),
    ],
)
def test_iam_login_region(monkeypatch, rds_client, region_env, region_name):
    monkeypatch.setenv("XNAT_DB_IAM_USER", "xnat_app")
    for name, value in region_env.items():
        monkeypatch.setenv(name, value)
    session, _ = rds_client

    config.pg_connect_args("XNAT_DB")

    session.create_client.assert_called_once_with("rds", region_name=region_name)


def test_state_reads_its_login_for_each_connection(monkeypatch):
    logins = iter([{"password": "token-1"}, {"password": "token-2"}])
    connect = mock.MagicMock()
    monkeypatch.setattr(state.psycopg, "connect", connect)
    store = state.PostgresState(lambda: next(logins))

    store.get("feed")
    store.release("holder")

    assert [c.kwargs for c in connect.call_args_list] == [
        {"password": "token-1"},
        {"password": "token-2"},
    ]
