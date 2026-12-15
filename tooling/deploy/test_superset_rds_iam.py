"""Tests for the Superset RDS IAM override in the config artifact
(deploy/base/superset/server/superset_rds_iam.py), in real SQLAlchemy (CI pins
Superset 5.0's 1.4.54) with boto3 stubbed.
"""

import importlib.util
import re
import sys
import types
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("sqlalchemy")
from sqlalchemy import engine_from_config, event, exc, pool  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

SERVER = Path(__file__).resolve().parents[2] / "deploy/base/superset/server"
MODULE = SERVER / "superset_rds_iam.py"
ENV = {
    "DB_HOST": "db.example.internal",
    "DB_PORT": "5432",
    "DB_NAME": "superset",
    "DB_IAM_USER": "superset_iam",
    "AWS_REGION": "us-east-1",
    "AWS_DEFAULT_REGION": None,
    "DB_SSLROOTCERT": None,
}


class FakeRdsClient:
    def __init__(self, region):
        self.region = region
        self.calls = []

    def generate_db_auth_token(self, **kwargs):
        self.calls.append(kwargs)
        return "token-for-" + kwargs["DBUsername"]


@pytest.fixture
def load(monkeypatch):
    """Import the override under ENV plus overrides (None unsets).

    Returns (module, (target, name, listener), clients); the listener is removed
    from Engine again at teardown.
    """
    registered = []
    real_listens_for = event.listens_for

    def recording(target, name):
        def register(fn):
            registered.append((target, name, fn))
            return real_listens_for(target, name)(fn)

        return register

    def _load(**env):
        clients = []

        def client(service, region_name=None):
            assert service == "rds"
            clients.append(FakeRdsClient(region_name))
            return clients[-1]

        session = types.SimpleNamespace(client=client)
        boto3 = types.SimpleNamespace(
            session=types.SimpleNamespace(Session=lambda: session)
        )
        monkeypatch.setitem(sys.modules, "boto3", boto3)
        monkeypatch.setattr(event, "listens_for", recording)
        for key, value in {**ENV, **env}.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        spec = importlib.util.spec_from_file_location("superset_rds_iam", MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, registered[-1], clients

    yield _load
    for target, name, fn in registered:
        event.remove(target, name, fn)


def own_cparams(module):
    """The extra connect params the dialect takes from the module's URI query."""
    return dict(parse_qsl(urlsplit(module.SQLALCHEMY_DATABASE_URI).query))


class FakeDialect:
    def connect(self, *cargs, **cparams):
        return cparams


def connect(listener, **cparams):
    """The params the DBAPI gets. The engine's own dict must come back untouched."""
    shared = dict(cparams)
    conn = listener[2](FakeDialect(), None, [], shared)
    assert shared == cparams
    return cparams if conn is None else conn


def test_registers_do_connect_on_engine_and_passwordless_uri(load):
    module, (target, name, _), _ = load()
    assert (target, name) == (Engine, "do_connect")
    assert module.SQLALCHEMY_DATABASE_URI.startswith(
        "postgresql+psycopg2://superset_iam@db.example.internal:5432/superset?"
    )
    ((key, nonce),) = own_cparams(module).items()
    assert key == "scout_rds_iam" and re.fullmatch(r"[0-9a-f]{32}", nonce)


def test_nonce_differs_per_import(load):
    assert own_cparams(load()[0]) != own_cparams(load()[0])


def test_only_the_uri_reaches_superset_config(load):
    # The file is concatenated into superset_config.py, which Superset star-imports.
    module, _, _ = load()
    assert sorted(n for n in vars(module) if not n.startswith("_")) == [
        "SQLALCHEMY_DATABASE_URI"
    ]


@pytest.mark.parametrize(
    "env,missing",
    [
        ({"DB_IAM_USER": None}, "DB_IAM_USER"),
        ({"AWS_REGION": None}, "AWS_DEFAULT_REGION"),  # neither region is set
    ],
)
def test_fails_at_import_without_required_env(load, env, missing):
    with pytest.raises(KeyError, match=missing):
        load(**env)


def test_own_connection_gets_token_over_verified_tls(load):
    module, listener, clients = load()
    params = connect(listener, **own_cparams(module))
    assert params == {
        "password": "token-for-superset_iam",
        "sslmode": "verify-full",
        "sslrootcert": "/etc/rds/global-bundle.pem",
    }
    (client,) = clients
    assert client.region == "us-east-1"
    assert client.calls == [
        {
            "DBHostname": "db.example.internal",
            "Port": 5432,
            "DBUsername": "superset_iam",
        }
    ]


# A Database a Superset user adds with the same host and user has no nonce, or a guess.
@pytest.mark.parametrize("guess", [{}, {"scout_rds_iam": "0" * 32}])
def test_other_connections_get_no_token(load, guess):
    _, listener, clients = load()
    cparams = {"host": "db.example.internal", "user": "superset_iam", **guess}
    assert connect(listener, **cparams) == cparams
    assert clients == []


def test_sslrootcert_override_and_region_fallback(load):
    module, listener, clients = load(
        AWS_REGION=None, AWS_DEFAULT_REGION="eu-west-1", DB_SSLROOTCERT="/tmp/ca.pem"
    )
    assert connect(listener, **own_cparams(module))["sslrootcert"] == "/tmp/ca.pem"
    assert clients[0].region == "eu-west-1"


def test_one_rds_client_per_process(load, monkeypatch):
    module, listener, clients = load()
    connect(listener, **own_cparams(module))
    connect(listener, **own_cparams(module))
    assert len(clients) == 1
    monkeypatch.setattr("os.getpid", lambda: -1)  # a forked worker
    connect(listener, **own_cparams(module))
    assert len(clients) == 2


@pytest.mark.parametrize(
    "path", sorted(SERVER.glob("superset_*.py")), ids=lambda p: p.name
)
def test_config_overrides_survive_flux_and_helm_tpl(path):
    # Flux postBuild substitutes ${...} (and $name) in the generated ConfigMap, and the
    # superset chart passes every configOverrides value through tpl.
    text = path.read_text()
    assert "$" not in text and "{{" not in text


class _DBAPIError(Exception):
    pass


class _FakePsycopg2(types.ModuleType):
    """Enough of a DBAPI for SQLAlchemy's psycopg2 dialect to reach connect()."""

    __version__ = "2.9.10 (dt dec pq3 ext lo64)"
    paramstyle = "pyformat"
    Error = OperationalError = _DBAPIError

    def __init__(self):
        super().__init__("psycopg2")
        self.calls = []
        # The dialect imports these while building the engine.
        self.extras = types.ModuleType("psycopg2.extras")
        self.extensions = types.ModuleType("psycopg2.extensions")

    def connect(self, *args, **kwargs):
        self.calls.append(kwargs)
        raise _DBAPIError("stop at connect")


@pytest.fixture
def dbapi(monkeypatch):
    fake = _FakePsycopg2()
    for name, mod in {
        "psycopg2": fake,
        "psycopg2.extras": fake.extras,
        "psycopg2.extensions": fake.extensions,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return fake


def engine_for(uri, dbapi):
    return engine_from_config(
        {"sqlalchemy.url": uri},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        module=dbapi,
    )


def test_token_reaches_an_engine_built_like_superset_db_upgrade(load, dbapi):
    # superset/migrations/env.py builds its own engine from SQLALCHEMY_DATABASE_URI
    # alone; a Database a user adds with the same host and user must get no token.
    module, _, _ = load()
    own = module.SQLALCHEMY_DATABASE_URI
    for uri in (own, own.split("?")[0]):
        with pytest.raises(exc.DBAPIError):
            engine_for(uri, dbapi).connect()
    mine, bare = dbapi.calls
    assert (mine["host"], mine["user"]) == ("db.example.internal", "superset_iam")
    assert mine["password"] == "token-for-superset_iam"
    assert (mine["sslmode"], mine["sslrootcert"]) == (
        "verify-full",
        "/etc/rds/global-bundle.pem",
    )
    assert "scout_rds_iam" not in mine
    assert not {"password", "sslmode", "sslrootcert", "scout_rds_iam"} & set(bare)


def test_every_connection_on_one_engine_gets_a_fresh_token(load, dbapi):
    # A token is valid for 15 minutes, so a pool that grows or reconnects later must
    # not reuse the first one.
    module, _, clients = load()
    engine = engine_for(module.SQLALCHEMY_DATABASE_URI, dbapi)
    for _ in range(3):
        with pytest.raises(exc.DBAPIError):
            engine.connect()
    assert len(clients[0].calls) == 3
    for params in dbapi.calls:
        assert params["password"] == "token-for-superset_iam"
        assert "scout_rds_iam" not in params
