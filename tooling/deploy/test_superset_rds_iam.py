"""Tests for the Superset RDS IAM override in the config artifact
(deploy/base/superset/server/superset_rds_iam.py). boto3 is always stubbed; most
tests stub SQLAlchemy too, and one runs the hook in real SQLAlchemy 1.4 (Superset
5.0's pin) when it is installed.
"""

import importlib.util
import sys
import types
from pathlib import Path

import pytest

MODULE = (
    Path(__file__).resolve().parents[2]
    / "deploy/base/superset/server/superset_rds_iam.py"
)
ENV = {
    "DB_HOST": "db.example.internal",
    "DB_PORT": "5432",
    "DB_NAME": "superset",
    "DB_USER": "superset",
    "DB_IAM_USER": "superset_iam",
    "AWS_REGION": "us-east-1",
}
URI = "postgresql+psycopg2://superset_iam@db.example.internal:5432/superset"


class FakeRdsClient:
    def __init__(self, region):
        self.region = region
        self.calls = []

    def generate_db_auth_token(self, **kwargs):
        self.calls.append(kwargs)
        return "token-for-" + kwargs["DBUsername"]


@pytest.fixture
def load(monkeypatch):
    """Import the override under ENV (+ overrides, None unsets).

    Returns (module, listeners, clients). With real_sqlalchemy the listener goes on
    the real Engine class and is removed again at teardown.
    """
    registered = []

    def _load(real_sqlalchemy=False, **env):
        listeners, clients = [], []

        def client(service, region_name=None):
            assert service == "rds"
            clients.append(FakeRdsClient(region_name))
            return clients[-1]

        boto3 = types.ModuleType("boto3")
        boto3.session = types.SimpleNamespace(
            Session=lambda: types.SimpleNamespace(client=client)
        )
        monkeypatch.setitem(sys.modules, "boto3", boto3)

        if real_sqlalchemy:
            from sqlalchemy import event

            real_listens_for = event.listens_for

            def listens_for(target, name):
                def register(fn):
                    listeners.append((target, name, fn))
                    registered.append((target, name, fn))
                    return real_listens_for(target, name)(fn)

                return register

            monkeypatch.setattr(event, "listens_for", listens_for)
        else:

            def listens_for(target, name):
                def register(fn):
                    listeners.append((target, name, fn))
                    return fn

                return register

            sqlalchemy = types.ModuleType("sqlalchemy")
            sqlalchemy.event = types.SimpleNamespace(listens_for=listens_for)
            engine_mod = types.ModuleType("sqlalchemy.engine")
            engine_mod.Engine = type("Engine", (), {})
            monkeypatch.setitem(sys.modules, "sqlalchemy", sqlalchemy)
            monkeypatch.setitem(sys.modules, "sqlalchemy.engine", engine_mod)

        for key in ("DB_SSLMODE", "DB_SSLROOTCERT", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(key, raising=False)
        for key, value in {**ENV, **env}.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        spec = importlib.util.spec_from_file_location("superset_rds_iam", MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, listeners, clients

    yield _load
    if registered:
        from sqlalchemy import event

        for target, name, fn in registered:
            event.remove(target, name, fn)


def connect(listeners, dialect="postgresql", **cparams):
    params = {
        "host": ENV["DB_HOST"],
        "port": 5432,
        "user": ENV["DB_IAM_USER"],
        "dbname": "superset",
        **cparams,
    }
    for _, _, fn in listeners:
        fn(types.SimpleNamespace(name=dialect), None, [], params)
    return params


def test_registers_class_level_do_connect_and_passwordless_uri(load):
    module, listeners, _ = load()
    ((target, name, _),) = listeners
    assert target is sys.modules["sqlalchemy.engine"].Engine
    assert name == "do_connect"
    assert module.SQLALCHEMY_DATABASE_URI == URI


def test_only_the_uri_reaches_superset_config(load):
    # The file is concatenated into superset_config.py, which Superset star-imports.
    module, _, _ = load()
    public = sorted(n for n in vars(module) if not n.startswith("_"))
    assert public == ["SQLALCHEMY_DATABASE_URI"]


def test_requires_the_iam_user(load):
    with pytest.raises(KeyError, match="DB_IAM_USER"):
        load(DB_IAM_USER=None)


def test_metadata_connection_gets_token_over_verified_tls(load):
    _, listeners, clients = load()
    params = connect(listeners)
    assert params["password"] == "token-for-superset_iam"
    assert params["sslmode"] == "verify-full"
    assert params["sslrootcert"] == "/etc/rds/global-bundle.pem"
    (client,) = clients
    assert client.region == "us-east-1"
    assert client.calls == [
        {
            "DBHostname": "db.example.internal",
            "Port": 5432,
            "DBUsername": "superset_iam",
            "Region": "us-east-1",
        }
    ]


@pytest.mark.parametrize(
    "dialect,cparams",
    [
        ("trino", {}),
        ("postgresql", {"host": "other.example.internal"}),
        ("postgresql", {"user": "superset"}),
    ],
)
def test_other_connections_untouched(load, dialect, cparams):
    _, listeners, clients = load()
    params = connect(listeners, dialect=dialect, **cparams)
    assert not {"password", "sslmode", "sslrootcert"} & set(params)
    assert clients == []


def test_tls_overrides_and_region_fallback(load):
    _, listeners, clients = load(
        AWS_REGION=None,
        AWS_DEFAULT_REGION="eu-west-1",
        DB_SSLMODE="verify-ca",
        DB_SSLROOTCERT="/tmp/ca.pem",
    )
    params = connect(listeners)
    assert (params["sslmode"], params["sslrootcert"]) == ("verify-ca", "/tmp/ca.pem")
    assert clients[0].region == "eu-west-1"
    assert clients[0].calls[0]["Region"] == "eu-west-1"


def test_one_rds_client_per_process(load, monkeypatch):
    _, listeners, clients = load()
    connect(listeners)
    connect(listeners)
    assert len(clients) == 1
    monkeypatch.setattr("os.getpid", lambda: -1)  # a forked worker
    connect(listeners)
    assert len(clients) == 2


def test_survives_flux_substitution_and_helm_tpl():
    # Flux postBuild substitutes ${...} (and $name) in the generated ConfigMap, and the
    # superset chart passes every configOverrides value through tpl.
    text = MODULE.read_text()
    assert "$" not in text
    assert "{{" not in text


class _DBAPIError(Exception):
    pass


class _FakePsycopg2(types.ModuleType):
    """Enough of a DBAPI for SQLAlchemy's psycopg2 dialect to reach connect()."""

    __version__ = "2.9.10 (dt dec pq3 ext lo64)"
    paramstyle = "pyformat"
    Error = _DBAPIError
    OperationalError = _DBAPIError

    def __init__(self):
        super().__init__("psycopg2")
        self.calls = []
        # The dialect imports these while building the engine.
        self.extras = types.ModuleType("psycopg2.extras")
        self.extensions = types.ModuleType("psycopg2.extensions")

    def connect(self, *args, **kwargs):
        self.calls.append(kwargs)
        raise _DBAPIError("stop at connect")


def test_token_reaches_an_engine_built_like_superset_db_upgrade(load, monkeypatch):
    # superset/migrations/env.py builds its own engine from SQLALCHEMY_DATABASE_URI
    # alone, so the class-level listener must reach it.
    sqlalchemy = pytest.importorskip("sqlalchemy")
    from sqlalchemy import engine_from_config, exc, pool

    module, _, _ = load(real_sqlalchemy=True)
    for user, token in (("superset_iam", "token-for-superset_iam"), ("superset", None)):
        dbapi = _FakePsycopg2()
        for name in ("psycopg2", "psycopg2.extras", "psycopg2.extensions"):
            mod = dbapi if name == "psycopg2" else getattr(dbapi, name.split(".")[1])
            monkeypatch.setitem(sys.modules, name, mod)
        uri = module.SQLALCHEMY_DATABASE_URI.replace("superset_iam@", user + "@")
        engine = engine_from_config(
            {"sqlalchemy.url": uri},
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
            module=dbapi,
        )
        with pytest.raises(exc.DBAPIError):
            engine.connect()
        (kwargs,) = dbapi.calls
        assert kwargs.get("password") == token
        if token:
            assert kwargs["sslmode"] == "verify-full"
            assert kwargs["sslrootcert"] == "/etc/rds/global-bundle.pem"
            assert (kwargs["host"], kwargs["user"]) == ("db.example.internal", user)
        else:
            assert "sslmode" not in kwargs
    assert sqlalchemy.__version__.startswith("1.4")
