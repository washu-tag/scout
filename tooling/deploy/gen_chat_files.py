#!/usr/bin/env python3
"""Generate the chat component's copies of the Ansible open-webui role's files.

The role (ansible/roles/open-webui) stays their source until Ansible retires (Phase 5).
This renders it with its defaults and Flux ${var}s for the site's values:
  * deploy/base/chat/server/files/, which kustomization.yaml makes ConfigMaps:
      - open-webui-defaults.yaml, open-webui-wiring.yaml: the role's Helm values
        (templates/values.yaml.j2), split into what a site may override and what it
        may not. Ollama pulls its models (templates/pull_models_job.yaml.j2's online
        script) in its postStart hook instead of a Job;
      - open-webui-bootstrap-defaults.yaml, open-webui-bootstrap-wiring.yaml: the
        open-webui-bootstrap values (tasks/configure_admin.yaml), split the same way;
      - csp-middleware.yaml (templates/csp-middleware.yaml.j2);
      - knowledge/: scout_common's scout-knowledge ConfigMap data;
  * deploy/base/launchpad-frame-location/open-webui-loader.js: frame-location.js with
    the role's files/viewer-fill.js after it, as tasks/deploy.yaml publishes it.

Usage: gen_chat_files.py [--check]
--check writes nothing and exits 1 when a committed file differs from what the sources
render, or a file no longer generated is left over.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

import jinja2
import jinja2.meta
import yaml

import ansible_render as ar
import gen_jupyter_files

ROLE = ar.ROLES / "open-webui"
BASE = ar.REPO / "deploy" / "base"
OUT = "chat/server/files"
LOADER = "launchpad-frame-location/open-webui-loader.js"
TOOL = "gen_chat_files.py"
KNOWLEDGE_CM = "scout-knowledge"
SUBSTITUTE = "kustomize.toolkit.fluxcd.io/substitute"
# The pull Job's first try and its backoffLimit of 3.
MODEL_SETUP_TRIES = 4
# FLUXVAR{name} stands for ${name} until the YAML is dumped and its own $ escaped.
FLUX = {
    "server_hostname": "FLUXVAR{server_hostname}",
    "chatbot_namespace": "FLUXVAR{scout_analytics_namespace}",
    "report_viewer_namespace": "FLUXVAR{scout_analytics_namespace}",
    "prometheus_namespace": "FLUXVAR{prometheus_namespace}",
    "oauth_provider_name": "FLUXVAR{oauth_provider_name}",
    "keycloak_base_url": "https://keycloak.FLUXVAR{server_hostname}",
    "keycloak_wellknown_url": (
        "FLUXVAR{keycloak_realm_url}/.well-known/openid-configuration"
    ),
    "oauth2_proxy_base_url": "https://FLUXVAR{oauth2_proxy_subdomain}.FLUXVAR{server_hostname}",
    "oauth2_proxy_signout_url": (
        "https://FLUXVAR{oauth2_proxy_subdomain}.FLUXVAR{server_hostname}/oauth2/sign_out"
    ),
    # Scout's fixed 8h session, as the realm's.
    "keycloak_token_lifespan": 28800,
    # Not in the component yet: air-gapped chat (Squid, models on NFS) and a mirrored
    # Traefik CA.
    "air_gapped": False,
    "open_webui_https_proxy": "",
    "open_webui_no_proxy": "",
    "open_webui_trust_traefik_ca": False,
    # Replaced: the frame-location script is a pod annotation (valuesFrom), the
    # knowledge checksum and the bootstrap image are set below, and the HelmRelease pins
    # Ollama's image.
    "frame_location_checksum": "",
    "ollama_image_tag": "",
    "scout_knowledge_checksum": "",
    "_owui_bootstrap_image": "",
}
# extraEnvVars a site may set; the rest are wiring.
TUNABLE_ENV = (
    "BYPASS_ADMIN_ACCESS_CONTROL",
    "CHAT_RESPONSE_MAX_TOOL_CALL_ITERATIONS",
    "CONTEXT_COMPACTION_TOKEN_THRESHOLD",
    "ENABLE_CONTEXT_COMPACTION",
    "ENABLE_EVALUATION_ARENA_MODELS",
    "ENABLE_VERSION_UPDATE_CHECK",
)
# Ollama values a site may set; the rest are wiring.
TUNABLE_OLLAMA = (
    "resources",
    "affinity",
    "tolerations",
    "extraEnv",
    "persistentVolume",
    "lifecycle",
)
SKILL_DIRS = ("skills", "owui/skills", "notebook/skills")
_ONE_EXPRESSION = re.compile(r"^\{\{((?:(?!\{\{|\}\}).)*)\}\}$", re.S)


def lookup_file(name: str) -> str:
    """Ansible's lookup('file') of a role file."""
    return gen_jupyter_files.lookup_file(ROLE / "files" / name)


def combine(a: dict, b: dict, recursive: bool = False) -> dict:
    out = dict(a)
    for k, v in b.items():
        if recursive and isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k] = combine(out[k], v, True)
        else:
            out[k] = v
    return out


def environment() -> jinja2.Environment:
    e = ar.environment()
    e.filters["to_json"] = json.dumps
    e.filters["combine"] = combine
    e.filters["hash"] = lambda s, algo: hashlib.new(algo, s.encode()).hexdigest()
    return e


class Vars:
    """The role's variables as Ansible resolves them: its defaults over scout_common's,
    FLUX over both, each rendered when first read. As in Ansible, a value that is one
    {{ expression }} keeps its type."""

    def __init__(self):
        self.raw = {**ar.defaults("scout_common"), **ar.defaults("open-webui")}
        self.memo = dict(FLUX)
        self.env = environment()

    def __getitem__(self, name):
        if name not in self.memo:
            self.memo[name] = self.render(self.raw[name])
        return self.memo[name]

    def context(self, names) -> dict:
        """The variables among ``names``; the rest stay undefined (for default())."""
        return {n: self[n] for n in names if n in self.memo or n in self.raw}

    def render(self, value):
        if isinstance(value, dict):
            return {k: self.render(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.render(v) for v in value]
        if not isinstance(value, str) or ("{{" not in value and "{%" not in value):
            return value
        ctx = self.context(jinja2.meta.find_undeclared_variables(self.env.parse(value)))
        one = _ONE_EXPRESSION.match(value.strip())
        if one:
            return self.env.compile_expression(one.group(1))(**ctx)
        return self.env.from_string(value).render(**ctx)

    def template(self, name: str, **extra) -> str:
        """A role template, rendered."""
        src = (ROLE / "templates" / name).read_text()
        names = jinja2.meta.find_undeclared_variables(self.env.parse(src))
        ctx = self.context(names - set(extra) - {"lookup"})
        return self.env.from_string(src).render(
            **ctx, lookup=lambda _plugin, file: lookup_file(file), **extra
        )


def model_setup(v: Vars) -> dict:
    """The online model pull Job's script (tasks/pull_models.yaml) as the Ollama pod's
    postStart hook: in the background, so the pod starts while models download, with
    its output in the container log rather than the hook's. It pulls only a missing
    model, so a restart needs no registry, and tries as often as the Job's backoff."""
    models = list(v["ollama_models"])
    if ar.ansible_bool(v["scout_model_create"]):
        models += [m["base"] for m in v["scout_models"]]
    models = list(dict.fromkeys(models))
    job = yaml.safe_load(
        v.template(
            "pull_models_job.yaml.j2",
            _pull_air_gapped=False,
            _pull_namespace="",
            _pull_job_name="",
            _pull_label="",
            _pull_ttl=0,
            _pull_backoff=0,
            ollama_models=models,
        )
    )
    script = job["spec"]["template"]["spec"]["containers"][0]["command"][2]
    script, pulls = re.subn(
        r"^ollama pull (\S+)$",
        r"ollama show \1 > /dev/null 2>&1 || ollama pull \1",
        script,
        flags=re.M,
    )
    assert pulls == len(models), "the role's pull lines changed"
    # Its own sh -e: set -e is ignored where the exit status is tested.
    hook = (
        f"(\nfor attempt in {' '.join(map(str, range(1, MODEL_SETUP_TRIES + 1)))}; do\n"
        "sh -e <<'SCOUT_MODEL_SETUP' && break\n"
        + script.rstrip()
        + "\nSCOUT_MODEL_SETUP\n"
        f'echo "scout model setup failed, attempt $attempt of {MODEL_SETUP_TRIES}"\n'
        f'[ "$attempt" = {MODEL_SETUP_TRIES} ] || sleep 300\n'
        "done\n) > /proc/1/fd/1 2>&1 &\n"
    )
    return {"postStart": {"exec": {"command": ["/bin/sh", "-c", hook]}}}


def middlewares(value):
    """The oauth2-proxy Middlewares are in its namespace in the base, not kube-system."""
    if isinstance(value, str):
        return value.replace(
            "kube-system-oauth2-proxy-", "FLUXVAR{oauth2_proxy_namespace}-oauth2-proxy-"
        )
    if isinstance(value, dict):
        return {k: middlewares(x) for k, x in value.items()}
    if isinstance(value, list):
        return [middlewares(x) for x in value]
    return value


def release_values(v: Vars) -> tuple:
    """(defaults, wiring): templates/values.yaml.j2, split."""
    values = yaml.safe_load(v.template("values.yaml.j2"))
    env = {e["name"]: e["value"] for e in values.pop("extraEnvVars")}
    ollama = values.pop("ollama")
    del ollama["image"]  # the HelmRelease pins it
    ollama["lifecycle"] = model_setup(v)
    defaults = {
        "resources": values.pop("resources"),
        "persistence": values.pop("persistence"),
        "ollama": {
            "ollama": {"gpu": ollama["ollama"].pop("gpu")},
            **{k: ollama.pop(k) for k in TUNABLE_OLLAMA},
        },
        "extraEnvVars": {k: env.pop(k) for k in TUNABLE_ENV},
    }
    annotations = values.pop("podAnnotations")
    wiring = {
        **values,
        "ollama": ollama,
        # A map, so a site's extraEnvVars add to these rather than replace them.
        "extraEnvVars": env,
        "podAnnotations": {"checksum/custom-css": annotations["checksum/custom-css"]},
    }
    return defaults, middlewares(wiring)


def bootstrap_values(v: Vars, checksum: str) -> tuple:
    """(defaults, wiring): tasks/configure_admin.yaml's open-webui-bootstrap values."""
    tasks = yaml.safe_load((ROLE / "tasks" / "configure_admin.yaml").read_text())
    task = next(
        t
        for t in tasks
        if t.get("vars", {}).get("helm_chart_name") == "open-webui-bootstrap"
    )
    values = v.render(task["vars"]["helm_chart_values"])
    del values["image"]  # the HelmRelease pins it
    # The knowledge ConfigMap and its checksum stay defaults, so a site can ship its own.
    values["knowledge"]["checksum"] = checksum
    wiring = {"owuiBaseUrl": values.pop("owuiBaseUrl")}
    return values, wiring


def knowledge() -> dict:
    """scout_common/tasks/scout_knowledge.yaml: the notebook's data plus Open WebUI's
    system prompt and skills."""
    data = gen_jupyter_files.knowledge(SKILL_DIRS)
    k = gen_jupyter_files.KNOWLEDGE
    data["owui-system-prompt.md"] = (
        gen_jupyter_files.lookup_file(k / "owui" / "owui.md")
        + "\n\n"
        + gen_jupyter_files.lookup_file(k / "core.md")
        + "\n"
    )
    return dict(sorted(data.items()))


class _Dumper(yaml.SafeDumper):
    """Multi-line strings (scripts, CSS) as literal blocks."""


_Dumper.add_representer(
    str,
    lambda d, s: d.represent_scalar(
        "tag:yaml.org,2002:str", s, style="|" if "\n" in s else None
    ),
)


def flux_yaml(data, comment: str) -> str:
    """``data`` as YAML for Flux post-build substitution: its own $ escaped, then each
    FLUXVAR{name} turned into ${name}; the free-text oauth provider name in ${dq}."""
    text = yaml.dump(data, Dumper=_Dumper, sort_keys=False, width=1000)
    text = ar.flux_escape(text)
    text = re.sub(
        r"(: )'?FLUXVAR\{oauth_provider_name\}'?$",
        r"\1${dq}${oauth_provider_name}${dq}",
        text,
        flags=re.M,
    )
    text = re.sub(r"FLUXVAR\{([a-z0-9_]+)\}", r"${\1}", text)
    assert "FLUXVAR" not in text, "a FLUXVAR outside a plain value"
    return comment + text


def kustomization(values: list, knowledge_keys: list) -> str:
    doc = {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "resources": ["csp-middleware.yaml"],
        # Fixed names: the HelmReleases read them by name, and Ansible's scout-knowledge
        # is adopted in place (its checksum, in the bootstrap wiring, reruns the Job).
        "generatorOptions": {"disableNameSuffixHash": True},
        "configMapGenerator": [
            {"name": name, "files": ["values.yaml={}.yaml".format(name)]}
            for name in values
        ]
        + [
            {
                "name": KNOWLEDGE_CM,
                "files": ["knowledge/" + k for k in knowledge_keys],
                "options": {"annotations": {SUBSTITUTE: "disabled"}},
            }
        ],
    }
    return ar.header(
        TOOL, "ansible/roles/open-webui and scout-knowledge/"
    ) + yaml.safe_dump(doc, sort_keys=False)


def outputs() -> dict:
    """{path under deploy/base: content} of every generated file."""
    v = Vars()
    data = knowledge()
    checksum = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    head = ar.header(TOOL, "ansible/roles/open-webui")
    site = "# What a site may override, in {}-site-values (deploy/README.md).\n"
    fixed = "# Read after {}-site-values, so a site can't override these.\n"
    files = {}
    for release, (defaults, wiring) in {
        "open-webui": release_values(v),
        "open-webui-bootstrap": bootstrap_values(v, checksum),
    }.items():
        files[release + "-defaults"] = flux_yaml(defaults, head + site.format(release))
        files[release + "-wiring"] = flux_yaml(wiring, head + fixed.format(release))
    values = list(files)
    files["csp-middleware"] = flux_yaml(
        yaml.safe_load(v.template("csp-middleware.yaml.j2")), head
    )
    out = {OUT + "/" + name + ".yaml": text for name, text in files.items()}
    for key, text in data.items():
        out[OUT + "/knowledge/" + key] = text
    out[OUT + "/kustomization.yaml"] = kustomization(values, list(data))
    frame = (BASE / "launchpad-frame-location" / "frame-location.js").read_text()
    out[LOADER] = frame.rstrip() + "\n" + lookup_file("viewer-fill.js") + "\n"
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="fail on drift, write nothing"
    )
    args = parser.parse_args(argv)
    return ar.sync(BASE, outputs(), args.check, TOOL, owned=OUT)


if __name__ == "__main__":
    sys.exit(main())
