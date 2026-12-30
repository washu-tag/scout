"""The Valkey endpoint vars (ADR 0050) through the GitOps lane: their defaults keep a site
with a hand-written cluster-vars on the in-cluster Valkey, and over rediss every Superset
Valkey client verifies the server's certificate and hostname."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest
import yaml

from gen_cluster_vars import build, load_required

HERE = Path(__file__).resolve().parent
DEPLOY = HERE.parents[1] / "deploy"
KEYS = ("valkey_host", "valkey_cache_host", "valkey_scheme")
TLS = {"ssl_cert_reqs": ["required"], "ssl_check_hostname": ["true"]}

pytestmark = pytest.mark.skipif(
    shutil.which("flux") is None, reason="flux required; validate-deploy installs it"
)


def flux_render(flux_file, name, drop=(), **site):
    """Render one Kustomization as its site root would, without the keys in drop."""
    fixtures = HERE / "fixtures"
    values = json.loads((fixtures / "cluster-vars.values.json").read_text())
    env = build(dict(values, **site), load_required(DEPLOY / "required-vars.txt"))
    for key in drop:
        del env[key]
    ks = next(
        d
        for d in yaml.safe_load_all((DEPLOY / flux_file).read_text())
        if d and d["metadata"]["name"] == name
    )
    post_build = ks["spec"].get("postBuild", {})
    if any(s["kind"] == "Secret" for s in post_build.get("substituteFrom", [])):
        secrets = json.loads((fixtures / "secret-values.values.json").read_text())
        env.update({k: v for k, v in secrets.items() if not k.startswith("_")})
    env.update(post_build.get("substitute", {}))
    ks["spec"]["postBuild"] = {"substitute": env}
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "ks.json").write_text(json.dumps(ks))
        out = subprocess.run(
            [
                "flux",
                "build",
                "kustomization",
                name,
                "--path",
                str(DEPLOY / ks["spec"]["path"]),
                "--kustomization-file",
                "./ks.json",
                "--dry-run",
                "--strict-substitute",
            ],
            cwd=tmp,
            capture_output=True,
            text=True,
            check=True,
            env=dict(os.environ, KUBECONFIG=os.devnull),
        ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


@pytest.mark.parametrize(
    "flux_file,name",
    [
        ("flux/superset.yaml", "superset-server"),
        ("modes/on-prem/oauth2-proxy.yaml", "oauth2-proxy"),
        ("flux/report-viewer.yaml", "report-viewer"),
        ("modes/on-prem/secrets.yaml", "secrets-ready"),
    ],
)
def test_defaults_match_the_generated_values(flux_file, name):
    """A cluster-vars without the keys renders what gen_cluster_vars' defaults do."""
    assert flux_render(flux_file, name, drop=KEYS) == flux_render(flux_file, name)


# The chart's superset_config.py up to configOverrides (helm/superset 0.15.5 _helpers.tpl
# "superset-config"), resolved for Scout's values: redis_password set, redis_ssl off.
CHART_VERSION = "0.15.5"
CHART_PRELUDE = """
import os
from flask_caching.backends.rediscache import RedisCache
def env(key, default=None):
    return os.getenv(key, default)
REDIS_BASE_URL=f"{env('REDIS_PROTO')}://{env('REDIS_USER', '')}:{env('REDIS_PASSWORD')}@{env('REDIS_HOST')}:{env('REDIS_PORT')}"
REDIS_URL_PARAMS = ""
CACHE_REDIS_URL = f"{REDIS_BASE_URL}/{env('REDIS_DB', 1)}{REDIS_URL_PARAMS}"
CELERY_REDIS_URL = f"{REDIS_BASE_URL}/{env('REDIS_CELERY_DB', 0)}{REDIS_URL_PARAMS}"
CACHE_CONFIG = {'CACHE_TYPE': 'RedisCache', 'CACHE_DEFAULT_TIMEOUT': 300, 'CACHE_KEY_PREFIX': 'superset_', 'CACHE_REDIS_URL': CACHE_REDIS_URL}
DATA_CACHE_CONFIG = CACHE_CONFIG
class CeleryConfig:
    imports = ("superset.sql_lab", )
    broker_url = CELERY_REDIS_URL
    result_backend = CELERY_REDIS_URL
CELERY_CONFIG = CeleryConfig
RESULTS_BACKEND = RedisCache(host=env('REDIS_HOST'), password=env('REDIS_PASSWORD'), port=env('REDIS_PORT'), key_prefix='superset_results')
"""


def superset_config(monkeypatch, scheme):
    """Superset's config with the rendered valkey_* overrides, as the chart orders them."""
    docs = flux_render(
        "flux/superset.yaml",
        "superset-server",
        valkey_scheme=scheme,
        valkey_cache_host="cache.example.test",
    )
    hr = next(d for d in docs if d["kind"] == "HelmRelease")
    assert (
        hr["spec"]["chart"]["spec"]["version"] == CHART_VERSION
    ), "chart bumped: re-check CHART_PRELUDE against its superset-config template"
    overrides = hr["spec"]["values"]["configOverrides"]

    class RedisCache:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    module = types.ModuleType("flask_caching.backends.rediscache")
    module.RedisCache = RedisCache
    monkeypatch.setitem(sys.modules, "flask_caching.backends.rediscache", module)
    for key, value in {
        "REDIS_PROTO": scheme,
        "REDIS_HOST": "main.example.test",
        "REDIS_PORT": "6379",
        "REDIS_PASSWORD": "main-password",
        "REDIS_DB": "0",
        "REDIS_CELERY_DB": "0",
        "VALKEY_CACHE_PASSWORD": "cache/password",
    }.items():
        monkeypatch.setenv(key, value)
    source = CHART_PRELUDE + "".join(
        "\n" + overrides[k] for k in sorted(overrides) if k.startswith("valkey_")
    )
    conf = {}
    exec(compile(source, "superset_config.py", "exec"), conf)
    return conf


def test_rediss_verifies_certificate_and_hostname(monkeypatch):
    conf = superset_config(monkeypatch, "rediss")
    cache = urlsplit(conf["CACHE_CONFIG"]["CACHE_REDIS_URL"])
    assert (cache.scheme, cache.hostname) == ("rediss", "cache.example.test")
    assert cache.username == "superset" and cache.password == quote(
        "cache/password", safe=""
    )
    assert parse_qs(cache.query) == TLS
    celery = conf["CELERY_CONFIG"]
    for url in (celery.broker_url, celery.result_backend):
        parts = urlsplit(url)
        assert (parts.scheme, parts.hostname) == ("rediss", "main.example.test")
        assert parse_qs(parts.query) == TLS
    assert conf["RESULTS_BACKEND"].kwargs == {
        "host": "main.example.test",
        "password": "main-password",
        "port": "6379",
        "key_prefix": "superset_results",
        "ssl": True,
        "ssl_cert_reqs": "required",
        "ssl_check_hostname": True,
    }


def test_redis_has_no_tls_options(monkeypatch):
    conf = superset_config(monkeypatch, "redis")
    cache = urlsplit(conf["CACHE_CONFIG"]["CACHE_REDIS_URL"])
    assert (cache.scheme, cache.hostname, cache.query) == (
        "redis",
        "cache.example.test",
        "",
    )
    celery = conf["CELERY_CONFIG"]
    for url in (celery.broker_url, celery.result_backend):
        assert urlsplit(url).scheme == "redis" and urlsplit(url).query == ""
    assert "ssl" not in conf["RESULTS_BACKEND"].kwargs


def test_report_viewer_follows_the_cache_endpoint():
    docs = flux_render(
        "flux/report-viewer.yaml",
        "report-viewer",
        valkey_scheme="rediss",
        valkey_cache_host="cache.example.test",
    )
    hr = next(d for d in docs if d["kind"] == "HelmRelease")
    url = hr["spec"]["values"]["env"]["REPORT_VIEWER_VALKEY_URL"]
    assert url == "rediss://cache.example.test:6379"
