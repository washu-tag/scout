#!/usr/bin/env python3
"""Generate the xnat component's copies of the Ansible xnat role's files.

The role (ansible/roles/xnat) stays their source until Ansible retires (Phase 5). This
renders, with Flux ${var}s for the site values:
  * deploy/base/xnat/secrets/: the role's Secrets (tasks/create_secrets.yaml), with
    prefs-init.ini (templates/prefs-init.ini.j2) and the openid provider properties
    (scout_common's xnat_plugins_default through templates/plugin-properties.j2), plus
    the xnat_role_reconciler role's two (tasks/deploy.yaml) and admin's password for
    the xnat-setup Job;
  * deploy/base/xnat/edge/: the Traefik Middlewares and bearer IngressRoute the role
    applies (tasks/deploy.yaml, tasks/bearer_route.yaml).

Usage: gen_xnat_files.py [--check]
--check writes nothing and exits 1 when a committed file differs from what the sources
render, or a file no longer generated is left over.
"""

from __future__ import annotations

import argparse
import json
import sys

import yaml

import ansible_render as ar

ROLE = ar.ROLES / "xnat"
BASE = ar.REPO / "deploy" / "base"
TOOL = "gen_xnat_files.py"
# Flux values for the Ansible vars the sources read; an unmapped one fails the render.
FLUX = {
    "server_hostname": "${server_hostname}",
    "xnat_namespace": "${xnat_namespace}",
    "xnat_helm_release_name": "xnat",  # fixed by the base
    "xnat_site_id": "${xnat_site_id}",
    "xnat_admin_email": "${xnat_admin_email}",
    "xnat_admin_password": "${xnat_admin_password}",
    "keycloak_xnat_client_secret": "${keycloak_xnat_client_secret}",
    "keycloak_base_url": "https://keycloak.${server_hostname}",
    "keycloak_realm_url": "${keycloak_realm_url}",
    "keycloak_oidc_certs_url": "${keycloak_realm_url}/protocol/openid-connect/certs",
    "oauth2_proxy_base_url": "https://${oauth2_proxy_subdomain}.${server_hostname}",
    "oauth2_proxy_signout_url": "https://${oauth2_proxy_subdomain}.${server_hostname}/oauth2/sign_out",
}
KUSTOMIZATION = "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\n"
SECRETS = """\
apiVersion: v1
kind: Secret
metadata:
  name: xnat-postgres-credentials
  namespace: ${xnat_namespace}
type: kubernetes.io/basic-auth
stringData:
  username: xnat
  password: ${sq}${xnat_postgres_password}${sq}
---
apiVersion: v1
kind: Secret
metadata:
  name: xnat-prefs-init
  namespace: ${xnat_namespace}
type: Opaque
stringData:
  prefs-init.ini: |
@prefs_init@---
apiVersion: v1
kind: Secret
metadata:
  name: xnat-plugin-@entry@
  namespace: ${xnat_namespace}
type: Opaque
stringData:
  @provider@-provider-properties: |
@properties@---
# admin's password, for the xnat-setup Job's REST API calls (the role's k8s_exec ones).
apiVersion: v1
kind: Secret
metadata:
  name: xnat-admin
  namespace: ${xnat_namespace}
type: Opaque
stringData:
  password: ${sq}${xnat_admin_password}${sq}
---
apiVersion: v1
kind: Secret
metadata:
  name: xnat-role-reconciler-xnat
  namespace: ${xnat_namespace}
type: Opaque
stringData:
  password: ${sq}${xnat_role_reconciler_xnat_password}${sq}
---
apiVersion: v1
kind: Secret
metadata:
  name: xnat-role-reconciler-keycloak
  namespace: ${xnat_namespace}
type: Opaque
stringData:
  client-secret: ${sq}${keycloak_xnat_role_reconciler_svc_client_secret}${sq}
"""


def env():
    e = ar.environment()
    e.filters["to_json"] = json.dumps
    return e


def render(text: str, **extra) -> str:
    """Jinja with FLUX, after escaping the source's own $ for Flux."""
    return env().from_string(ar.flux_escape(text)).render(**FLUX, **extra)


def block(text: str) -> str:
    """A literal block scalar's body at stringData's value indent."""
    return "".join("    " + ln if ln.strip() else ln for ln in text.splitlines(True))


def secrets() -> str:
    defaults = ar.defaults("xnat")
    providers = defaults["xnat_enabled_providers"]
    prefs_init = render(
        (ROLE / "templates" / "prefs-init.ini.j2").read_text(),
        xnat_enabled_providers=providers,
    )
    openid = ar.defaults("scout_common")["xnat_plugins_default"][0]["config"][0]
    props = {k: render(str(v)) for k, v in openid["properties"].items()}
    properties = env().from_string(
        (ROLE / "templates" / "plugin-properties.j2").read_text()
    )
    return ar.header(TOOL, "ansible/roles/xnat/tasks/create_secrets.yaml") + (
        SECRETS.replace("@entry@", openid["entry"])
        .replace("@provider@", openid["provider"])
        .replace("@prefs_init@", block(prefs_init))
        .replace("@properties@", block(properties.render(props=props)))
    )


def definitions(tasks_file: str) -> list:
    """The definitions of a task file's kubernetes.core.k8s state: present tasks."""
    tasks = yaml.safe_load((ROLE / "tasks" / tasks_file).read_text())
    return [
        t["kubernetes.core.k8s"]["definition"]
        for t in tasks
        if t.get("kubernetes.core.k8s", {}).get("state") == "present"
        and "definition" in t["kubernetes.core.k8s"]
    ]


def edge() -> str:
    middleware = [
        d
        for d in definitions("deploy.yaml")
        if d.get("kind") == "Middleware"
        and d["metadata"]["name"] == "security-headers-sameorigin"
    ]
    ancestors = render(ar.defaults("xnat")["traefik_sameorigin_frame_ancestors"])

    def walk(node):  # render each string, so the dump quotes what it inserts
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            return render(node, traefik_sameorigin_frame_ancestors=ancestors)
        return node

    docs = [walk(d) for d in middleware + definitions("bearer_route.yaml")]
    return ar.header(
        TOOL, "ansible/roles/xnat/tasks/{deploy,bearer_route}.yaml"
    ) + yaml.safe_dump_all(docs, sort_keys=False, width=float("inf"))


def outputs() -> dict:
    return {
        "xnat/secrets/kustomization.yaml": ar.header(TOOL, "its own template")
        + KUSTOMIZATION
        + "# Filled from scout-secret-values by the xnat-secrets Kustomization, with\n"
        "# base/secrets-on-prem's rules; kept when the Kustomization goes.\n"
        "commonAnnotations:\n  kustomize.toolkit.fluxcd.io/prune: disabled\n"
        "resources:\n  - xnat.yaml\n",
        "xnat/secrets/xnat.yaml": secrets(),
        "xnat/edge/kustomization.yaml": ar.header(TOOL, "its own template")
        + KUSTOMIZATION
        + "resources:\n  - edge.yaml\n",
        "xnat/edge/edge.yaml": edge(),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="fail on drift, write nothing"
    )
    args = parser.parse_args(argv)
    files = outputs()
    return max(
        ar.sync(
            BASE,
            {k: v for k, v in files.items() if k.startswith(d)},
            args.check,
            TOOL,
            owned=d,
        )
        for d in ("xnat/secrets", "xnat/edge")
    )


if __name__ == "__main__":
    sys.exit(main())
