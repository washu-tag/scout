"""The deploy side of signing out of every Scout app at once.

- The launchpad's end address per mode: on-prem (Flux and Ansible) Keycloak's logout
  for the launchpad client, then oauth2-proxy's sign-out; aws Keycloak's logout for the
  oauth2-proxy client, with no post_logout_redirect_uri.
- The launchpad chart: SCOUT_SIGNOUT_HOSTS and SCOUT_SIGNOUT_EDGE, and the on-prem
  IngressRoute that sends /_scout/signout on every app host to the launchpad.
- The realm's launchpad client accepts oauth2-proxy's sign-out as a post-logout address.
- The chips of the charts and of deploy/base name their sign-out recipe (signOut).
- Superset's app login ends with the Keycloak login (artifact lane), and the apps' own
  logout destinations stay oauth2-proxy's sign-out.
- The Ansible lane's settings, through ansible/tests/unit/roles/signout-settings.yaml.

Flux substitutes ${name} in deploy/base; the tests put example values in its place.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
LAUNCHPAD = REPO / "helm/launchpad"
HOST = "scout.example.org"
FLUX = {
    "server_hostname": HOST,
    "oauth2_proxy_subdomain": "auth",
    "oauth2_proxy_namespace": "kube-system",
    "keycloak_realm_name": "scout",
    "keycloak_realm_url": f"https://keycloak.{HOST}/realms/scout",
    "scout_core_namespace": "scout-core",
    "scout_extractor_namespace": "scout-extractor",
    "dq": '"',
    "sq": "'",
}
NEEDED = {"catalog": {"discovery": {"image": {"tag": "test"}}}}
ISSUER = {"auth": {"keycloak": {"issuer": FLUX["keycloak_realm_url"]}}}
KEYCLOAK_LOGOUT = f"https://keycloak.{HOST}/realms/scout/protocol/openid-connect/logout"
OAUTH2_PROXY_SIGN_OUT = f"https://auth.{HOST}/oauth2/sign_out"
END_ADDRESS = {
    "on-prem": f"{KEYCLOAK_LOGOUT}?client_id=launchpad"
    f"&post_logout_redirect_uri={OAUTH2_PROXY_SIGN_OUT}",
    "aws": f"{KEYCLOAK_LOGOUT}?client_id=oauth2-proxy",
}
SIGNOUT_PATH = "/_scout/signout"


def flux(text: str, strict: bool = True) -> str:
    """Substitute ${name} and ${name:=default} as Flux does, leaving $${...} alone.
    Strict, a name with neither an example value nor a default stops the test;
    otherwise it becomes "example"."""

    def value(match: re.Match) -> str:
        name, default = match.group(1), match.group(2)
        if name in FLUX:
            return FLUX[name]
        if default is not None:
            return default
        if strict:
            raise KeyError(f"no example value for ${{{name}}}")
        return "example"

    return re.sub(r"(?<!\$)\$\{([a-z0-9_]+)(?::=([^}]*))?\}", value, text)


def flux_docs(path: str, strict: bool = True) -> list[dict]:
    text = flux((REPO / path).read_text(), strict)
    return [d for d in yaml.safe_load_all(text) if d]


def edge_values(mode: str) -> dict:
    """The values the ConfigMap launchpad-edge-<mode> gives the launchpad chart."""
    for doc in flux_docs("deploy/base/launchpad/edge.yaml"):
        if doc["metadata"]["name"] == f"launchpad-edge-{mode}":
            return yaml.safe_load(doc["data"]["values.yaml"])
    raise KeyError(mode)


def deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def helm(tmp_path, chart: Path, *values: dict) -> subprocess.CompletedProcess:
    merged: dict = {}
    for v in values:
        merged = deep_merge(merged, v)
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(merged))
    return subprocess.run(
        ["helm", "template", "t", str(chart), "-n", "scout-core", "-f", str(path)],
        capture_output=True,
        text=True,
    )


def render(tmp_path, chart: Path, *values: dict) -> list[dict]:
    result = helm(tmp_path, chart, *values)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def launchpad_env(docs: list[dict]) -> dict[str, str]:
    deployment = next(d for d in docs if d["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value") for e in container["env"]}


def named(docs: list[dict], kind: str, name: str) -> dict:
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    assert len(found) == 1, f"{kind} {name}: {len(found)} found"
    return found[0]


def chips(catalog_yaml: str) -> dict[str, dict]:
    return {c["id"]: c for c in yaml.safe_load(catalog_yaml).get("chips", [])}


# --- end address -----------------------------------------------------------------


def test_end_address_per_mode(tmp_path):
    for mode, expected in END_ADDRESS.items():
        values = edge_values(mode)
        assert values["auth"]["oauth2ProxySignOutUrl"] == expected, mode
        env = launchpad_env(render(tmp_path, LAUNCHPAD, NEEDED, ISSUER, values))
        assert env["OAUTH2_PROXY_SIGN_OUT_URL"] == expected, mode
        # Only the aws edge names its mode; on-prem keeps the chart default.
        assert env["SCOUT_SIGNOUT_EDGE"] == mode, mode
        assert ("signOutEdge" in values["auth"]) == (mode == "aws"), mode


def test_ansible_signout_settings_playbook():
    playbook = shutil.which("ansible-playbook")
    assert playbook, "ansible-playbook is not installed (pip install ansible-core)"
    result = subprocess.run(
        [playbook, "-i", "localhost,", "tests/unit/roles/signout-settings.yaml"],
        cwd=REPO / "ansible",
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert re.search(r"localhost\s*:\s*ok=\d+\s+changed=0\s.*failed=0", result.stdout)


# --- realm -----------------------------------------------------------------------


def test_launchpad_client_accepts_the_oauth2_proxy_sign_out(tmp_path):
    for subdomain in ("auth", "signin"):
        docs = render(
            tmp_path,
            REPO / "helm/keycloak-config-cli",
            {"oauth2ProxySubdomain": subdomain},
        )
        realm = next(
            json.loads(d["data"]["scout-realm.json"])
            for d in docs
            if "scout-realm.json" in (d.get("data") or {})
        )
        client = next(c for c in realm["clients"] if c["clientId"] == "launchpad")
        allowed = client["attributes"]["post.logout.redirect.uris"].split("##")
        assert allowed == [
            f"https://{subdomain}.$(env:server_hostname)/oauth2/sign_out"
        ], allowed


# --- launchpad chart: settings and route --------------------------------------------


def test_signout_env_defaults_and_hosts(tmp_path):
    env = launchpad_env(render(tmp_path, LAUNCHPAD, NEEDED))
    assert json.loads(env["SCOUT_SIGNOUT_HOSTS"]) == []
    assert env["SCOUT_SIGNOUT_EDGE"] == "on-prem"
    hosts = [{"label": "report", "signOut": "report-viewer"}]
    env = launchpad_env(
        render(tmp_path, LAUNCHPAD, NEEDED, {"auth": {"signOutHosts": hosts}})
    )
    assert json.loads(env["SCOUT_SIGNOUT_HOSTS"]) == hosts


@pytest.mark.parametrize(
    "edge", ["AWS", "onprem", "", "gcp"], ids=["AWS", "onprem", "empty", "gcp"]
)
def test_signout_edge_refuses_other_values(tmp_path, edge):
    result = helm(tmp_path, LAUNCHPAD, NEEDED, {"auth": {"signOutEdge": edge}})
    assert result.returncode != 0
    assert "auth.signOutEdge must be on-prem or aws" in result.stderr


@pytest.mark.parametrize(
    "route,message",
    [
        (
            {"enabled": True, "host": HOST},
            "signoutRoute.authAddress must be set",
        ),
        (
            {"enabled": True, "authAddress": f"https://auth.{HOST}/oauth2/auth"},
            "signoutRoute needs a host",
        ),
    ],
    ids=["no-auth-address", "no-host"],
)
def test_signout_route_needs_auth_address_and_host(tmp_path, route, message):
    result = helm(tmp_path, LAUNCHPAD, NEEDED, {"signoutRoute": route})
    assert result.returncode != 0
    assert message in result.stderr


def route_matches(match: str, host: str, path: str) -> bool:
    """Evaluate the route's rule for one request (only the matchers it uses)."""
    if f"Path(`{path}`)" not in match or "Method(`GET`)" not in match:
        return False
    if host in re.findall(r"!Host\(`([^`]+)`\)", match):
        return False
    return any(
        re.search(p, host) for p in re.findall(r"HostRegexp\(`([^`]+)`\)", match)
    )


def test_signout_route_on_prem(tmp_path):
    assert not [
        d
        for d in render(tmp_path, LAUNCHPAD, NEEDED)
        if d["kind"] in ("IngressRoute", "Middleware")
    ], "off by default"

    auth_address = f"https://auth.{HOST}/oauth2/auth"
    values = edge_values("on-prem")
    assert values["signoutRoute"] == {"enabled": True, "authAddress": auth_address}
    docs = render(tmp_path, LAUNCHPAD, NEEDED, ISSUER, values)
    route = named(docs, "IngressRoute", "launchpad-signout")
    auth = named(docs, "Middleware", "launchpad-signout-auth")
    strip = named(docs, "Middleware", "launchpad-signout-strip-cookie")
    service = next(d for d in docs if d["kind"] == "Service")

    for doc in (route, auth, strip):
        assert doc["metadata"]["namespace"] == "scout-core"
        text = yaml.safe_dump(doc)
        assert "oauth2-proxy-error" not in text and "frameDeny" not in text

    assert auth["spec"] == {
        "forwardAuth": {"address": auth_address, "trustForwardHeader": True}
    }
    assert strip["spec"] == {"headers": {"customRequestHeaders": {"Cookie": ""}}}

    [rule] = route["spec"]["routes"]
    assert rule["priority"] == 10001 and rule["priority"] > 10000
    assert rule["middlewares"] == [
        {"name": "launchpad-signout-auth"},
        {"name": "launchpad-signout-strip-cookie"},
    ]
    assert "@" not in yaml.safe_dump(rule["middlewares"])
    assert rule["services"] == [
        {
            "name": service["metadata"]["name"],
            "port": service["spec"]["ports"][0]["port"],
        }
    ]

    match = rule["match"]
    for host in (
        f"grafana.{HOST}",
        f"superset.{HOST}",
        f"jupyter.{HOST}",
        f"alice.jupyter.{HOST}",
        f"data-explorer.{HOST}",
    ):
        assert route_matches(match, host, SIGNOUT_PATH), host
    for host in (
        HOST,
        f"auth.{HOST}",
        f"keycloak.{HOST}",
        f"a.b.{HOST}",
        f"a.b.jupyter.{HOST}",
        f"grafana.{HOST}.example.net",
        "grafana.scoutxexample.org",
    ):
        assert not route_matches(match, host, SIGNOUT_PATH), host
    assert not route_matches(match, f"grafana.{HOST}", SIGNOUT_PATH + ".js")
    assert not route_matches(match, f"grafana.{HOST}", SIGNOUT_PATH + "/x")


AWS_RULES = [
    "deploy/base/edge-aws/superset-ingress.yaml",
    "deploy/base/edge-aws/temporal-ingress.yaml",
    "deploy/base/edge-aws/signout-rules/signout-rule.yaml",
]


@pytest.mark.parametrize("path", AWS_RULES, ids=lambda p: Path(p).name)
def test_aws_rules_route_the_sign_out_path_first(path):
    """The page itself is checked by launchpad/src/lib/signout/page.test.ts."""
    [ingress] = [d for d in yaml.safe_load_all((REPO / path).read_text()) if d]
    action = json.loads(
        ingress["metadata"]["annotations"][
            "alb.ingress.kubernetes.io/actions.scout-signout"
        ]
    )
    assert action["type"] == "fixed-response"
    assert action["fixedResponseConfig"]["contentType"] == "text/html"
    assert action["fixedResponseConfig"]["statusCode"] == "200"
    paths = ingress["spec"]["rules"][0]["http"]["paths"]
    assert paths[0] == {
        "path": SIGNOUT_PATH,
        "pathType": "Exact",
        "backend": {
            "service": {"name": "scout-signout", "port": {"name": "use-annotation"}}
        },
    }
    assert [p["path"] for p in paths[1:]] in ([], ["/"])
    if "signout-rules/" in path:
        # For sites to copy: outside the kustomization, and says what to replace.
        kustomization = yaml.safe_load(
            (REPO / "deploy/base/edge-aws/kustomization.yaml").read_text()
        )
        assert not [r for r in kustomization["resources"] if "signout" in r]
        assert "${server_hostname} is a Flux substitution" in (REPO / path).read_text()


# --- chips -----------------------------------------------------------------------


def test_chart_chips_carry_their_sign_out_value(tmp_path):
    docs = render(tmp_path, LAUNCHPAD, NEEDED)
    core = chips(named(docs, "ConfigMap", "t-launchpad-catalog")["data"]["core.yaml"])
    assert core["analytics"]["signOut"] == "superset"
    assert core["notebooks"]["signOut"] == "jupyterhub"
    assert "signOut" not in core["admin-users"], "a launchpad page needs no frame"

    docs = render(
        tmp_path,
        REPO / "helm/data-explorer",
        {"domain": HOST, "database": {"secretName": "data-explorer-db"}},
    )
    explorer = chips(named(docs, "ConfigMap", "t-launchpad")["data"]["apps.yaml"])
    assert explorer["data-explorer"]["signOut"] == "data-explorer"

    [temporal] = flux_docs("deploy/base/temporal/server/catalog.yaml")
    orchestrator = chips(temporal["data"]["apps.yaml"])["orchestrator"]
    assert orchestrator["signOut"] == "temporal-ui"


# --- app logins ------------------------------------------------------------------


def test_superset_session_lifetime_artifact_lane():
    release = next(
        d
        for d in flux_docs("deploy/base/superset/server/resources.yaml", strict=False)
        if d["kind"] == "HelmRelease"
    )
    overrides = release["spec"]["values"]["configOverrides"]
    found = [
        v
        for v in overrides.values()
        if re.search(r"(?m)^PERMANENT_SESSION_LIFETIME = 28800$", v)
    ]
    assert len(found) == 1, overrides.keys()
    launchpad = next(
        d
        for d in flux_docs("deploy/base/launchpad/resources.yaml", strict=False)
        if d["kind"] == "HelmRelease"
    )
    assert launchpad["spec"]["values"]["auth"]["sessionMaxAge"] == 28800


# The apps' own Sign out menus keep sending the browser to oauth2-proxy's sign-out
# (on aws, Superset to Keycloak's end-session for its own host), as before.
LOGOUT_DESTINATIONS = [
    (
        "ansible/roles/scout_common/defaults/main.yaml",
        "oauth2_proxy_signout_url: '{{ oauth2_proxy_base_url }}/oauth2/sign_out'",
    ),
    (
        "ansible/roles/scout_common/defaults/main.yaml",
        "openid.keycloak.logoutUri: '{{ oauth2_proxy_signout_url }}'",
    ),
    (
        "ansible/roles/grafana/templates/grafana.values.yaml.j2",
        "signout_redirect_url: '{{ oauth2_proxy_signout_url }}'",
    ),
    (
        "ansible/roles/jupyter/templates/values.yaml.j2",
        "logout_redirect_url: '{{ oauth2_proxy_signout_url }}'",
    ),
    (
        "ansible/roles/open-webui/templates/values.yaml.j2",
        "- name: WEBUI_AUTH_SIGNOUT_REDIRECT_URL\n    value: '{{ oauth2_proxy_signout_url }}'",
    ),
    (
        "ansible/roles/superset/templates/values.yaml.j2",
        "return redirect('{{ oauth2_proxy_signout_url }}')",
    ),
    (
        "deploy/base/superset/server/edge.yaml",
        "SCOUT_LOGOUT_URL = 'https://${oauth2_proxy_subdomain}.${server_hostname}/oauth2/sign_out'",
    ),
    (
        "deploy/base/superset/server/edge.yaml",
        "SCOUT_LOGOUT_URL = 'https://keycloak.${server_hostname}/realms/${keycloak_realm_name}"
        "/protocol/openid-connect/logout?client_id=oauth2-proxy"
        "&post_logout_redirect_uri=https://superset.${server_hostname}/'",
    ),
    (
        "deploy/base/superset/server/resources.yaml",
        "'SCOUT_LOGOUT_URL', 'https://${oauth2_proxy_subdomain}.${server_hostname}/oauth2/sign_out'))",
    ),
]


def test_app_logout_destinations_unchanged():
    missing = [
        (path, line)
        for path, line in LOGOUT_DESTINATIONS
        if line not in (REPO / path).read_text()
    ]
    assert not missing, missing
