#!/usr/bin/env python3
"""Render the Grafana dashboards and alert rules for the GitOps base (ADR 0031).

The Ansible grafana role is the single source: its ``templates/dashboards`` and
``templates/alerts`` Jinja files (``[% var %]`` delimiters, so Grafana's own ``{{ }}``
passes through). This tool renders each into a JSON file under
``deploy/base/monitoring/grafana-content`` and writes the kustomization.yaml whose
configMapGenerator makes the ConfigMaps the role's ``kubernetes.core.k8s`` tasks create
(same names, labels and data keys), as ``data`` (not ``binaryData``) so Flux post-build
substitution reaches them. The output is committed; validate-deploy runs ``--check``
and fails when it no longer matches the templates.

A site variable becomes a Flux ``${cluster_var}`` placeholder. Each ``[% var %]`` renders
to a sentinel, every literal ``$`` of the rendered content (Grafana's ``${datasource}``,
``$__rate_interval``, PromQL/LogQL ``$1``...) is escaped as Flux's ``$$``, and then the
sentinels become ``${cluster_var}``. Variables that are not site scalars in the GitOps
lane render to fixed values (``STATIC``), and an unmapped variable fails the render.

Two choices differ from the role on purpose:
  * Templates gated on ``enable_xnat`` (the XNAT role reconciler alerts) render with it
    on into the xnat component's ``deploy/base/xnat/grafana-alerts``, not the base: a
    site without the component gets neither the rules nor the disabled branch's
    ``deleteRules``, which would remove an Ansible XNAT site's live rules.
  * Alert rules drop ``notification_settings`` (simplified routing to the
    ``grafana_alert_contact_point`` receiver). Grafana rejects a rule whose receiver does
    not exist, and the contact point holds site credentials, so the site provides it with
    its notification policy (deploy/README.md); without one, the rules still load and
    route to Grafana's default policy.

Usage:
  gen_grafana_content.py            # rewrite both output dirs
  gen_grafana_content.py --check    # fail when the committed output differs
"""

from __future__ import annotations

import argparse
import json
import re
import sys

import jinja2
import yaml

import ansible_render as ar

ROLE = ar.ROLES / "grafana"
OUT = ar.REPO / "deploy" / "base" / "monitoring" / "grafana-content"
XNAT_OUT = ar.REPO / "deploy" / "base" / "xnat" / "grafana-alerts"
TOOL = "gen_grafana_content.py"

# Role variable -> the cluster-var it becomes. Ansible derives the left-hand names from
# these (scout_common: opa_namespace = trino_namespace = scout_analytics_namespace,
# chatbot_namespace = scout_analytics_namespace; hl7-listener: hl7_listener_namespace =
# scout_extractor_namespace).
CLUSTER_VARS = {
    "server_hostname": "server_hostname",
    "keycloak_namespace": "keycloak_namespace",
    "minio_tenant_namespace": "minio_tenant_namespace",
    "scout_core_namespace": "scout_core_namespace",
    "scout_extractor_namespace": "scout_extractor_namespace",
    "hl7_listener_namespace": "scout_extractor_namespace",
    "valkey_namespace": "valkey_namespace",
    "opa_namespace": "scout_analytics_namespace",
    "chatbot_namespace": "scout_analytics_namespace",
    "xnat_namespace": "xnat_namespace",
}

RECEIVER = "@@SCOUT_STRIPPED_RECEIVER@@"
# Role variables the GitOps lane fixes: the alert flags are the role defaults
# (grafana_disabled_alerts: [], no staging guard).
STATIC = {
    "alert_is_disabled": False,
    "staging_guard_enabled": False,
    # Only ever in a rule's notification_settings, which strip_receivers drops.
    "grafana_alert_contact_point": RECEIVER,
}
# Taken from scout_common's defaults, so a change there reaches the rendered rules.
COMMON_STATIC = (
    "open_webui_token_refresh_alert_seconds",
    "valkey_helm_release_name",
    "valkey_cache_helm_release_name",
)

SENTINEL = "@@SCOUT_CLUSTER_VAR_{}@@"
SENTINEL_RE = re.compile(r"@@SCOUT_CLUSTER_VAR_([a-z0-9_]+)@@")
# Template and output dir -> ConfigMap label.
KINDS = {"dashboards": "grafana_dashboard", "alerts": "grafana_alert"}
KUSTOMIZATION = """\
# Scout's Grafana dashboards and alert rules, loaded by the Grafana chart's sidecars.
# ${prometheus_namespace} resolved by Flux post-build substitution.
"""
XNAT_KUSTOMIZATION = """\
# The XNAT role reconciler's alert rules (the role's enable_xnat-gated templates), for
# the xnat component. ${prometheus_namespace} resolved by Flux post-build substitution.
"""


class GenError(Exception):
    """A template could not be rendered into Flux-safe content."""


def context(values: dict | None = None, xnat: bool = False) -> dict:
    """Template vars: sentinels for site vars (or concrete ``values``, for tests), with
    ``enable_xnat`` on for the xnat component's templates."""
    common = ar.defaults("scout_common")
    ctx = dict(STATIC, enable_xnat=xnat)
    ctx.update({k: common[k] for k in COMMON_STATIC})
    for role_var, cluster_var in CLUSTER_VARS.items():
        ctx[role_var] = (
            values[cluster_var] if values is not None else SENTINEL.format(cluster_var)
        )
    return ctx


def render(
    kind_dir: str, name: str, values: dict | None = None, xnat: bool = False
) -> str:
    """Render one template the way the role does (sentinels unless ``values``)."""
    env = ar.environment(
        loader=jinja2.FileSystemLoader(str(ROLE / "templates" / kind_dir)),
        variable_start_string="[%",
        variable_end_string="%]",
    )
    try:
        return env.get_template(name).render(context(values, xnat))
    except jinja2.UndefinedError as e:
        raise GenError(
            "{}/{}: {} (map it in CLUSTER_VARS or STATIC)".format(kind_dir, name, e)
        )


def strip_receivers(text: str, name: str) -> str:
    """Drop each rule's notification_settings (see the module docstring)."""
    doc = json.loads(text)
    for group in doc.get("groups", []):
        for rule in group.get("rules", []):
            rule.pop("notification_settings", None)
    out = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if "notification_settings" in out or RECEIVER in out:
        raise GenError("alerts/{}: notification_settings outside a rule".format(name))
    return out


def flux_safe(text: str) -> str:
    """Escape literal $ for Flux, then turn sentinels into ${cluster_var}."""
    text = SENTINEL_RE.sub(lambda m: "${" + m.group(1) + "}", ar.flux_escape(text))
    if "@@SCOUT_" in text:
        raise GenError("a sentinel survived rendering")
    return text


def templates(kind_dir: str, xnat: bool = False) -> list:
    """The role's templates in ``kind_dir`` for the base, or with ``xnat`` the
    XNAT-gated ones."""
    return [
        tpl
        for tpl in sorted((ROLE / "templates" / kind_dir).glob("*.json.j2"))
        if ("enable_xnat" in tpl.read_text()) == xnat
    ]


def generate(xnat: bool = False) -> dict:
    """{path under OUT (XNAT_OUT): content}: each template's JSON and the
    kustomization.yaml."""
    files, generators = {}, []
    for kind_dir, label in KINDS.items():
        for tpl in templates(kind_dir, xnat):
            name = tpl.name[: -len(".json.j2")]
            text = render(kind_dir, tpl.name, xnat=xnat)
            if kind_dir == "alerts":
                text = strip_receivers(text, tpl.name)
            rel = "{}/{}.json".format(kind_dir, name)
            files[rel] = flux_safe(text)
            generators.append(
                {"name": name, "files": [rel], "options": {"labels": {label: "1"}}}
            )
    kustomization = {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "namespace": "${prometheus_namespace}",
        "generatorOptions": {"disableNameSuffixHash": True},
        "configMapGenerator": generators,
    }
    files["kustomization.yaml"] = (
        ar.header(TOOL, "ansible/roles/grafana/templates")
        + (XNAT_KUSTOMIZATION if xnat else KUSTOMIZATION)
        + yaml.safe_dump(kustomization, sort_keys=False)
    )
    return files


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="fail on drift, write nothing")
    args = ap.parse_args(argv)
    try:
        outputs = {OUT: generate(), XNAT_OUT: generate(xnat=True)}
    except GenError as e:
        print("::error::" + str(e), file=sys.stderr)
        return 1
    return max(
        ar.sync(root, files, args.check, TOOL) for root, files in outputs.items()
    )


if __name__ == "__main__":
    sys.exit(main())
