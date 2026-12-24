#!/usr/bin/env python3
"""Generate deploy/base/jupyter/files/ from the Ansible jupyter role and scout-knowledge/.

The Ansible role (ansible/roles/jupyter) stays the source of JupyterHub's files until
Ansible retires (Phase 5): it templates some of them and assembles others at deploy
time, which kustomize can't do. This renders those files, with the role's defaults, and
the kustomization.yaml whose configMapGenerator makes them the role's ConfigMaps:

  * copied as-is: custom.css, the code-server extension, scout-set-key.py, codex-key.sh;
  * the quickstart samples, with the latest docs links pointing at ${scout_docs_url} the
    way the role rewrites them to scout_docs_url;
  * spawn.html (templates/spawn.html.j2) and the jupyter-security-headers Middleware
    (templates/security-headers-middleware.yaml.j2, in edge-on-prem), with Flux ${var}s
    for site values;
  * the knowledge ConfigMap data (scout_common's scout_knowledge tasks) and what
    the role builds from it: the codex requirements and the notebook volumes that map
    the skill files into place (knowledge-values.yaml, a values file);
  * the role's default claude-code-managed settings, starter files and VS Code files.

Usage: gen_jupyter_files.py [--check]
--check writes nothing and exits 1 when a committed file differs from what the sources
render, or a file no longer generated is left over.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

import ansible_render as ar

ROLE = ar.ROLES / "jupyter"
KNOWLEDGE = ar.REPO / "scout-knowledge"
# Not the role's scout-knowledge: Ansible's chat role writes that name in the same namespace.
KNOWLEDGE_CM = "jupyter-scout-knowledge"
BASE = ar.REPO / "deploy" / "base"
OUT = "jupyter/files"
MIDDLEWARE = "edge-on-prem/jupyter-security-headers.yaml"
TOOL = "gen_jupyter_files.py"
SUBSTITUTE = "kustomize.toolkit.fluxcd.io/substitute"
# Need ${scout_docs_url}; the other ConfigMaps carry literal $ (shell, JS, TOML) and opt out.
SUBSTITUTED = ("jupyterhub-custom-templates", "scout-quickstart-samples")
# Read through the HelmRelease's valuesFrom: the label rolls the release when it changes.
WATCHED = ("jupyter-knowledge-values",)
WATCH = {"reconcile.fluxcd.io/watch": "Enabled"}
# The skill folders scout_common's scout_knowledge tasks read, in their order, less the
# chat's owui/skills: the role's ConfigMap is shared with chat, this one isn't.
SKILL_DIRS = ("skills", "notebook/skills")
# The front matter scout_knowledge prepends to AGENTS.md for VS Code chat.
VSCODE_FRONT_MATTER = (
    "---\ndescription: Scout tables, query rules and notebook guidance\n"
    "applyTo: '**'\n---\n\n"
)
# spawn.html's cull banner, Ansible side -> hub side: the hub fills cull_max_age_hours
# from its own cull settings (the templates extraConfig), so a site's cull.maxAge shows.
# The newlines stand in for the ones Ansible's trim_blocks drops after a block tag.
SPAWN_CULL = {
    "{% if jupyter_cull_max_age is defined and jupyter_cull_max_age > 0 %}": (
        "{% if cull_max_age_hours %}\n"
    ),
    "{{ '%d' | format((jupyter_cull_max_age / 3600) | int) }}": "{{ cull_max_age_hours }}",
    "{% endif %}": "{% endif %}\n",
}
# Flux values for the Ansible vars the two templates read.
FLUX = {
    "server_hostname": "${server_hostname}",
    "scout_docs_url": "${scout_docs_url}",
    "jupyter_namespace": "${scout_analytics_namespace}",
    "keycloak_base_url": "https://keycloak.${server_hostname}",
    "oauth2_proxy_base_url": "https://${oauth2_proxy_subdomain}.${server_hostname}",
}


def lookup_file(path: Path) -> str:
    """Ansible's lookup('file'): the content with trailing whitespace stripped."""
    return path.read_text().rstrip()


def render(template: Path, **context) -> str:
    return ar.environment().from_string(template.read_text()).render(**context)


def spawn_page() -> str:
    """The role's spawn.html.j2, its cull banner left to the hub's own Jinja."""
    text = (ROLE / "templates" / "spawn.html.j2").read_text()
    for ansible, hub in SPAWN_CULL.items():
        if text.count(ansible) != 1:
            raise SystemExit("spawn.html.j2: expected one " + ansible)
        text = text.replace(ansible, "{% raw %}" + hub + "{% endraw %}")
    return (
        ar.environment().from_string(text).render(scout_docs_url=FLUX["scout_docs_url"])
    )


def knowledge(skill_dirs=SKILL_DIRS) -> dict:
    """scout_common/tasks/scout_knowledge.yaml with no site dir and no excludes."""
    core = lookup_file(KNOWLEDGE / "core.md")
    agents = lookup_file(KNOWLEDGE / "notebook" / "notebook.md") + "\n\n" + core + "\n"
    data = {
        "AGENTS.md": agents,
        "scout.instructions.md": VSCODE_FRONT_MATTER + agents,
    }
    for folder in skill_dirs:
        base = KNOWLEDGE / folder
        prefix = folder.replace("/", "-") + "__"
        # ansible.builtin.find skips hidden files and folders by default.
        files = (
            p
            for p in base.rglob("*")
            if p.is_file()
            and not any(part.startswith(".") for part in p.relative_to(base).parts)
        )
        for f in sorted(files, key=str):
            key = prefix + str(f.relative_to(base)).replace("/", "__")
            data[key] = lookup_file(f) + "\n"
    return data


def notebook_skill_files(data: dict) -> list:
    """scout_knowledge_notebook_skill_files: (key, path) of each notebook skill file."""
    return [
        (key, key.split("__", 1)[1].replace("__", "/"))
        for key in sorted(data)
        if key.startswith(("skills__", "notebook-skills__"))
    ]


def knowledge_values(skills: list) -> str:
    """The notebook volumes values.yaml.j2 builds from the skill files."""
    claude_items = [{"key": "AGENTS.md", "path": "CLAUDE.md"}] + [
        {"key": k, "path": ".claude/skills/" + p} for k, p in skills
    ]
    volumes = {
        "claude-code-managed": {
            "name": "claude-code-managed",
            "projected": {
                "defaultMode": 0o644,
                "sources": [
                    {"configMap": {"name": "claude-code-managed"}},
                    {"configMap": {"name": KNOWLEDGE_CM, "items": claude_items}},
                ],
            },
        },
        "vscode-knowledge": {
            "name": "vscode-knowledge",
            "configMap": {
                "name": KNOWLEDGE_CM,
                "defaultMode": 0o644,
                "items": [
                    {
                        "key": "scout.instructions.md",
                        "path": "instructions/scout.instructions.md",
                    }
                ]
                + [{"key": k, "path": "skills/" + p} for k, p in skills],
            },
        },
    }
    storage = {"extraVolumes": volumes}
    if skills:
        volumes["codex-skills"] = {
            "name": "codex-skills",
            "configMap": {
                "name": KNOWLEDGE_CM,
                "defaultMode": 0o644,
                "items": [{"key": k, "path": p} for k, p in skills],
            },
        }
        storage["extraVolumeMounts"] = {
            "codex-skills": {
                "name": "codex-skills",
                "mountPath": "/etc/codex/skills",
                "readOnly": True,
            }
        }
    return (
        ar.header(TOOL, "scout-knowledge/")
        + "# The notebook volumes that put the scout-knowledge skill files in place\n"
        + "# (values.yaml.j2's scout_knowledge_notebook_skill_files loops).\n"
        + yaml.safe_dump(
            {"singleuser": {"storage": storage}}, sort_keys=False, width=1000
        )
    )


def to_nice_json(value) -> str:
    """Ansible's to_nice_json."""
    return json.dumps(value, indent=4, sort_keys=True, separators=(",", ": "))


def kustomization(generators: dict) -> str:
    """The configMapGenerator for {ConfigMap name: its files entries}."""
    entries = []
    for name, files in generators.items():
        entries.append({"name": name, "files": files})
        if name in SUBSTITUTED:
            entries[-1]["options"] = {"annotations": {SUBSTITUTE: "enabled"}}
        if name in WATCHED:
            entries[-1]["options"] = {"labels": WATCH}
    doc = {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "generatorOptions": {
            "disableNameSuffixHash": True,
            "annotations": {SUBSTITUTE: "disabled"},
        },
        "configMapGenerator": entries,
    }
    return (
        ar.header(TOOL, "ansible/roles/jupyter and scout-knowledge/")
        + "# The role's ConfigMaps with its defaults, under fixed names the HelmRelease reads.\n"
        + yaml.safe_dump(doc, sort_keys=False)
    )


def outputs() -> dict:
    """{path under deploy/base: content} of every generated file."""
    d = ar.defaults("jupyter")
    latest = ar.defaults("scout_common")["scout_docs_latest_url"]
    files, generators = {}, {}

    def put(configmap: str, rel: str, text: str, key: str | None = None):
        """files/``rel``, as ``key`` (default: its file name) of ``configmap``."""
        files[OUT + "/" + rel] = text
        generators.setdefault(configmap, []).append(
            rel if key is None else key + "=" + rel
        )

    src = ROLE / "files"
    put("jupyterlab-custom-css", "custom.css", (src / "custom.css").read_text())
    for name in ("package.json", "extension.js", "chat-models.js"):
        path = src / "code-server-scout" / name
        put(
            "scout-code-server-extension", "code-server-scout/" + name, path.read_text()
        )
    put(
        "scout-gateway-key",
        "scout-set-key.py",
        (src / "scout-set-key.py").read_text(),
        key="scout-set-key",
    )
    put("scout-gateway-key", "codex-key.sh", (src / "codex-key.sh").read_text())
    # The role rewrites the samples' latest docs links to scout_docs_url.
    for f in sorted((src / "samples").iterdir()):
        text = ar.flux_escape(f.read_text()).replace(latest, "${scout_docs_url}")
        put("scout-quickstart-samples", "samples/" + f.name, text)
    put("jupyterhub-custom-templates", "spawn.html", spawn_page())

    data = knowledge()
    for key, text in data.items():
        put(KNOWLEDGE_CM, "knowledge/" + key, text)
    put(
        "jupyter-knowledge-values",
        "knowledge-values.yaml",
        knowledge_values(notebook_skill_files(data)),
        key="values.yaml",
    )
    # The scout-codex-requirements ConfigMap, with an empty jupyter_codex_requirements.
    put(
        "scout-codex-requirements",
        "requirements.toml",
        "additional_developer_instructions = {}\n\n{}\n".format(
            json.dumps(data["AGENTS.md"], ensure_ascii=False),
            d["jupyter_codex_requirements"],
        ),
    )
    # claude-code-managed with no settings, models or gateway env: {}.
    put(
        "claude-code-managed",
        "managed-settings.json",
        to_nice_json(d["jupyter_claude_managed_settings"]) + "\n",
    )
    put(
        "scout-code-server-extensions",
        "vscode-extensions.json",
        "[]\n",
        key="extensions.json",
    )
    # scout-user-starter-files: the default keybindings as file-0, plus the manifest.
    starter = {}
    if d["jupyter_vscode_keybindings"]:
        starter[".local/share/code-server/User/keybindings.json"] = d[
            "jupyter_vscode_keybindings"
        ]
    starter.update(d["jupyter_user_starter_files"])
    manifest = []
    for idx, (rel, value) in enumerate(starter.items()):
        put(
            "scout-user-starter-files",
            "starter/file-{}".format(idx),
            value if isinstance(value, str) else to_nice_json(value),
        )
        manifest.append("file-{} {}".format(idx, rel))
    put("scout-user-starter-files", "starter/manifest", "\n".join(manifest + [""]))
    files[OUT + "/kustomization.yaml"] = kustomization(generators)

    middleware = render(
        ROLE / "templates" / "security-headers-middleware.yaml.j2",
        _vscode_resource="https://*.vscode-resource.vscode-cdn.net",
        **FLUX,
    )
    files[MIDDLEWARE] = (
        ar.header(
            TOOL, "ansible/roles/jupyter/templates/security-headers-middleware.yaml.j2"
        )
        + "# on-prem only (a Traefik CRD); the jupyter base's on-prem ingress names it.\n"
        + middleware.removeprefix("---\n")
    )
    return files


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="fail on drift, write nothing"
    )
    args = parser.parse_args(argv)
    return ar.sync(BASE, outputs(), args.check, TOOL, owned=OUT)


if __name__ == "__main__":
    sys.exit(main())
