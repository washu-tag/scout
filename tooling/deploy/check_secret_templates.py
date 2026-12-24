#!/usr/bin/env python3
"""CI check for the on-prem secret contract (validate-deploy.yaml): renders each set of
Secret templates (``deploy/base/secrets-on-prem`` and every optional component's) through
``flux build kustomization --dry-run`` (the controller's own re-serialize-then-substitute
code, offline) and checks the templates against their consumers, as if a site enabled
every component. Needs flux and kustomize on PATH; never touches a cluster.
"""

from __future__ import annotations

import collections
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from gen_cluster_vars import build as build_cluster_vars
from gen_cluster_vars import component_contract, component_names, component_requires

HERE = Path(__file__).resolve().parent
DEPLOY = HERE.parents[1] / "deploy"
SECRET_VALUES = ("Secret", "scout-secret-values")
# $$ is Flux's escape for a literal $; ${name} and ${name:=default} are substituted.
# A default may itself hold a ${var} (Flux resolves it), e.g. ${valkey_host:=valkey.${ns}}.
VAR = re.compile(
    r"\$\$|\$\{([_A-Za-z][_A-Za-z0-9]*)(:=((?:\$\{[_A-Za-z0-9]+\}|[^}])*))?\}"
)
SQ = "${sq}"
# A base names a Secret under a key ending like these: {name, key?} refs, strings
# (with the key in a secretKey/existingSecretKey sibling), or lists of {name}.
SECRET_KEY_SUFFIXES = ("secret", "secretname", "secretref", "secretkeyref", "secrets")
SIBLING_KEYS = ("secretKey", "existingSecretKey", "key")
# A string under such a key names a Secret only if it is an object name; Grafana's
# `client_secret: $__file{/etc/secrets/...}` provider values are not.
OBJECT_NAME = re.compile(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?")


def flux_files(mode: str, components=None) -> list:
    """The shared Flux files plus one mode set's and the named optional components' for
    that mode (default: every one, as if a site enabled them all), without the
    kustomization.yaml."""
    files = sorted((DEPLOY / "flux").glob("*.yaml"))
    files += sorted((DEPLOY / "modes" / mode).glob("*.yaml"))
    for name in sorted(component_names(DEPLOY / "required-vars.txt")):
        if components is None or name in components:
            files += sorted((DEPLOY / "components" / name / mode).glob("*.yaml"))
    return [f for f in files if f.name != "kustomization.yaml"]


def flux_kustomizations(mode: str, components=None) -> list:
    """(Flux file, path relative to deploy/, doc) of each Flux Kustomization in that
    set that renders the scout-config artifact."""
    out = []
    for f in flux_files(mode, components):
        for d in yaml.safe_load_all(f.read_text()):
            spec = (d or {}).get("spec", {})
            if (
                d
                and d["kind"] == "Kustomization"
                and spec["sourceRef"]["name"] == "scout-config"
            ):
                out.append((f, os.path.normpath(spec["path"].lstrip("/")), d))
    return out


def kustomizations(mode: str, components=None) -> list:
    return [(path, d) for _, path, d in flux_kustomizations(mode, components)]


@functools.lru_cache(maxsize=None)
def kustomize_text(path: str) -> str:
    return subprocess.run(
        ["kustomize", "build", str(DEPLOY / path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def kustomize_build(path: str) -> list:
    return [d for d in yaml.safe_load_all(kustomize_text(path)) if d]


@functools.lru_cache(maxsize=None)
def gates(components=None) -> tuple:
    """(path, Kustomization) of each on-prem one that substitutes scout-secret-values:
    secrets-ready and each named optional component's own (default: every one). Their
    paths hold the templates. components is a tuple, so the result can be cached."""
    return tuple(
        (path, d)
        for path, d in kustomizations("on-prem", components)
        if SECRET_VALUES
        in {
            (s["kind"], s["name"])
            for s in d["spec"].get("postBuild", {}).get("substituteFrom", [])
        }
    )


@functools.lru_cache(maxsize=None)
def templates(components=None) -> tuple:
    docs = []
    for path, _ in gates(components):
        for f in sorted((DEPLOY / path).glob("*.yaml")):
            if f.name != "kustomization.yaml":
                docs.extend(d for d in yaml.safe_load_all(f.read_text()) if d)
    return tuple(docs)


def var_names(text: str) -> set:
    names = set()
    for name, _, default in VAR.findall(text):
        if name:
            names.add(name)
            names |= var_names(default)
    return names


def subst(text: str, env: dict) -> str:
    """Flux's semantics: ${v:=d} takes d when v is unset or empty."""

    def rep(m):
        if m.group(0) == "$$":
            return "$"
        name, has_default, default = m.group(1), m.group(2), m.group(3)
        if name in env and (env[name] != "" or has_default is None):
            return env[name]
        if has_default is not None:
            return subst(default, env)
        raise KeyError(name)

    return VAR.sub(rep, text)


def intended(template_value: str, env: dict) -> str:
    """What a template value should render to: ${sq}...${sq} is a quote, nothing more."""
    if template_value.startswith(SQ) and template_value.endswith(SQ):
        template_value = template_value[len(SQ) : -len(SQ)]
    return subst(template_value, env)


def flux_render(env: dict):
    """(objects, error) of ConfigMap twins of every gate's templates (flux build masks
    Secret values when it prints them), built and substituted by flux."""
    objs = []
    for path, gate in gates():
        got, err = flux_render_gate(path, gate, env)
        if err:
            return None, "{}: {}".format(gate["metadata"]["name"], err)
        objs += got
    return objs, None


def flux_render_gate(path: str, gate: dict, env: dict):
    with tempfile.TemporaryDirectory() as tmp:
        tpl = Path(tmp, "tpl")
        shutil.copytree(DEPLOY / path, tpl)
        for f in tpl.glob("*.yaml"):
            if f.name == "kustomization.yaml":
                continue
            text = f.read_text().replace("kind: Secret", "kind: ConfigMap")
            text = re.sub(r"(?m)^type: .*\n", "", text.replace("stringData:", "data:"))
            f.write_text(text)
        gate = dict(gate, spec=dict(gate["spec"], postBuild={"substitute": env}))
        Path(tmp, "ks.json").write_text(json.dumps(gate))
        p = subprocess.run(
            [
                "flux",
                "build",
                "kustomization",
                gate["metadata"]["name"],
                "--path",
                "./tpl",
                "--kustomization-file",
                "./ks.json",
                "--dry-run",
                "--strict-substitute",
            ],
            cwd=tmp,
            capture_output=True,
            text=True,
            env=dict(os.environ, KUBECONFIG=os.devnull),
        )
        if p.returncode:
            return None, p.stderr.strip()
        return [d for d in yaml.safe_load_all(p.stdout) if d], None


def check_render(env: dict, label: str) -> list:
    """Every key renders to exactly its intended string."""
    objs, err = flux_render(env)
    if err:
        return ["[{}] flux build failed: {}".format(label, err)]
    got = {
        (o["metadata"]["namespace"], o["metadata"]["name"]): o.get("data") or {}
        for o in objs
    }
    problems, n = [], 0
    for d in templates():
        ident = (
            subst(d["metadata"]["namespace"], env),
            subst(d["metadata"]["name"], env),
        )
        data = got.pop(ident, None)
        if data is None:
            problems.append("[{}] {}/{} not rendered".format(label, *ident))
            continue
        for key, tmpl in d["stringData"].items():
            n += 1
            want = intended(tmpl, env)
            if data.get(key) != want:
                problems.append(
                    "[{}] {}/{}:{} renders {!r}, want {!r}".format(
                        label, ident[0], ident[1], key, data.get(key), want
                    )
                )
        problems += [
            "[{}] {}/{}:{} rendered but not templated".format(label, *ident, k)
            for k in sorted(set(data) - set(d["stringData"]))
        ]
    problems += ["[{}] {}/{} rendered but not templated".format(label, *i) for i in got]
    if not problems:
        print(
            "  ok   [{}] {} keys in {} Secrets render exactly".format(
                label, n, len(templates())
            )
        )
    return problems


def hostile(env: dict) -> dict:
    """Swap every value a template substitutes for one that breaks unless wrapped.

    Namespaces keep their real values; vars inside Secret names get octal-looking
    ones (0123 parses as an int); the rest get '0NNN #name: v', which an unwrapped
    placeholder truncates at the comment.
    """
    docs = templates()
    ns_vars = {v for d in docs for v in var_names(d["metadata"]["namespace"])}
    name_vars = {v for d in docs for v in var_names(d["metadata"]["name"])}
    used = {v for d in docs for s in d["stringData"].values() for v in var_names(s)}
    out = dict(env)
    for i, name in enumerate(sorted(used - ns_vars - {"sq"})):
        out[name] = (
            "0" + oct(8 + i)[2:]
            if name in name_vars
            else "0{:03d} #{}: v".format(i, name)
        )
    return out


def check_strict(env: dict) -> list:
    """Strict substitution rejects a missing secret value or cluster-var by name."""
    problems = []
    for name in ("postgres_password", "db_port"):
        _, err = flux_render({k: v for k, v in env.items() if k != name})
        if not err or '"{}"'.format(name) not in err:
            problems.append(
                "strict substitution did not reject a missing {}".format(name)
            )
        else:
            print("  ok   strict substitution rejects a missing {}".format(name))
    return problems


def check_metadata() -> list:
    """prune: disabled everywhere, cnpg.io/reload on the CNPG Secrets, no bare $."""
    problems = []
    for d in (d for path, _ in gates() for d in kustomize_build(path)):
        md = d["metadata"]
        where = "{}/{}".format(md["namespace"], md["name"])
        if d["kind"] != "Secret":
            problems.append("{}: is a {}, not a Secret".format(where, d["kind"]))
        if (md.get("annotations") or {}).get(
            "kustomize.toolkit.fluxcd.io/prune"
        ) != "disabled":
            problems.append(
                "{}: missing kustomize.toolkit.fluxcd.io/prune: disabled".format(where)
            )
        cnpg = md["namespace"] == "${postgres_cluster_namespace}"
        if cnpg and (md.get("labels") or {}).get("cnpg.io/reload") != "true":
            problems.append(
                '{}: CNPG Secret without cnpg.io/reload: "true"'.format(where)
            )
        fields = [("name", md["name"]), ("namespace", md["namespace"])]
        for key, value in fields + list(d["stringData"].items()):
            if "$" in VAR.sub("", value):
                problems.append(
                    "{}:{}: bare $ (Flux substitutes only ${{...}})".format(where, key)
                )
    if not problems:
        print(
            "  ok   templates carry prune: disabled (CNPG: cnpg.io/reload); no bare $"
        )
    return problems


def split_namespaces(cluster_vars: dict) -> dict:
    """Give every namespace var its own value, so a Secret templated into the wrong one
    can't hide behind the fixture, which maps several of them to one namespace."""
    return {
        k: (
            "ns-" + k[: -len("_namespace")].replace("_", "-")
            if k.endswith("_namespace")
            else v
        )
        for k, v in cluster_vars.items()
    }


def check_coverage(cluster_vars: dict, label: str, components=None) -> list:
    """Every (namespace, name[, key]) a base on the on-prem Flux paths references is
    provided, and every template has a consumer, for the base plus the named components
    (a tuple; default: every one)."""
    refs = collections.defaultdict(set)  # (ns, name) -> {(key or None, where)}
    required = set()  # refs not marked optional, which something must provide
    provided, configmaps, helmreleases = set(), {}, []

    def ns_of(d):
        ns = d["metadata"].get("namespace", "")
        if d["kind"] == "HelmRelease":
            ns = d["spec"].get("targetNamespace") or ns
        return subst(ns, cluster_vars)

    def ref(ns, name, key, where, optional=False):
        ident = (ns, subst(name, cluster_vars))
        refs[ident].add((key, where))
        if not optional:
            required.add(ident)

    def walk(node, ns, where):
        if isinstance(node, list):
            for x in node:
                walk(x, ns, where)
        if not isinstance(node, dict):
            return
        for k, v in node.items():
            if k.lower().endswith(SECRET_KEY_SUFFIXES):
                if (
                    isinstance(v, dict)
                    and isinstance(v.get("name"), str)
                    and not v.get("optional")
                ):
                    ref(ns, v["name"], v.get("key"), where)
                elif isinstance(v, str) and OBJECT_NAME.fullmatch(
                    subst(v, cluster_vars)
                ):
                    key = next(
                        (node[s] for s in SIBLING_KEYS if isinstance(node.get(s), str)),
                        None,
                    )
                    ref(ns, v, key, where, optional=node.get("optional") is True)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict) and isinstance(item.get("name"), str):
                            ref(ns, item["name"], None, where)
            walk(v, ns, where)

    on_prem = sorted(
        {path for path, _ in kustomizations("on-prem", components)}
        - {path for path, _ in gates(components)}
    )
    for path in on_prem:
        for d in kustomize_build(path):
            ns, name = ns_of(d), subst(d["metadata"]["name"], cluster_vars)
            where = "{} {}/{}".format(path, d["kind"], name)
            if d["kind"] == "Secret":
                provided.add((ns, name))
            elif d["kind"] == "ConfigMap":
                configmaps[(ns, name)] = d.get("data") or {}
            else:
                if d["kind"] == "Certificate":
                    provided.add((ns, subst(d["spec"]["secretName"], cluster_vars)))
                if d["kind"] == "HelmRelease":
                    helmreleases.append((ns, d, where))
                walk(d, ns, where)
    # Helm values a HelmRelease reads through valuesFrom: a Secret's key directly, a
    # ConfigMap's (the per-mode edge ConfigMaps) by the Secret refs in its values.
    for ns, hr, where in helmreleases:
        for src in hr["spec"].get("valuesFrom", []):
            if src["kind"] == "Secret" and not src.get("optional"):
                ref(ns, src["name"], src.get("valuesKey", "values.yaml"), where)
            data = configmaps.get((ns, subst(src["name"], cluster_vars)))
            if src["kind"] == "ConfigMap" and data and not src.get("targetPath"):
                walk(
                    yaml.safe_load(data[src.get("valuesKey", "values.yaml")]), ns, where
                )

    templated = {
        (
            subst(d["metadata"]["namespace"], cluster_vars),
            subst(d["metadata"]["name"], cluster_vars),
        ): set(d["stringData"])
        for d in templates(components)
    }
    problems = []
    for ident, uses in sorted(refs.items()):
        if ident in templated:
            problems += [
                "{}/{} has no key {} ({})".format(*ident, key, where)
                for key, where in sorted(uses, key=str)
                if key and key not in templated[ident]
            ]
        elif ident not in provided and ident in required:
            where = min(w for _, w in uses)
            problems.append(
                "{}/{} is referenced on-prem but nothing provides it ({})".format(
                    *ident, where
                )
            )
    problems += [
        "template {}/{} has no on-prem consumer".format(*i)
        for i in sorted(set(templated) - set(refs))
    ]
    if not problems:
        print(
            "  ok   [{}] all {} templates have a consumer; every on-prem Secret ref is provided".format(
                label, len(templated)
            )
        )
    return problems


def check_cnpg_roles(env: dict) -> list:
    """CNPG rejects a role Secret whose username differs from the role name, and that
    aborts reconciliation of every managed role; a role without one gets no password.
    A component's DatabaseRole (docs/source/customize/install.md) has the same rule."""
    by_name = {
        d["metadata"]["name"]: d
        for d in templates()
        if d["metadata"]["namespace"] == "${postgres_cluster_namespace}"
    }
    problems, want, roles = [], [], []
    for path in sorted({path for path, _ in kustomizations("on-prem")}):
        text = kustomize_text(path)
        if "kind: Cluster" not in text and "kind: DatabaseRole" not in text:
            continue
        for d in kustomize_build(path):
            # The base Cluster's managed roles and a component's DatabaseRoles share a
            # {name, passwordSecret} shape.
            if d["kind"] == "Cluster" and path == "base/postgres/cluster":
                want.append((d["spec"]["superuserSecret"]["name"], "postgres"))
                roles += d["spec"]["managed"]["roles"]
            elif d["kind"] == "DatabaseRole":
                roles.append(d["spec"])
    for role in roles:
        secret = (role.get("passwordSecret") or {}).get("name")
        if not secret:
            problems.append("CNPG role {} has no passwordSecret".format(role["name"]))
            continue
        want.append((secret, subst(role["name"], env)))
    for secret, user in want:
        tpl = by_name.get(secret)
        got = intended(tpl["stringData"]["username"], env) if tpl else None
        if got != user:
            problems.append(
                "CNPG Secret {} has username {!r}, want {!r}".format(secret, got, user)
            )
    if not problems:
        print("  ok   every CNPG role Secret carries its role's name")
    return problems


def fixture_values() -> tuple:
    """(cluster-vars, secret values) from the fixtures, every optional component enabled:
    their flags and secret values over the base's."""
    fixtures = HERE / "fixtures"
    cv_values = json.loads((fixtures / "cluster-vars.values.json").read_text())
    secret_values = json.loads((fixtures / "secret-values.values.json").read_text())
    components = json.loads((fixtures / "components.values.json").read_text())
    component_vars = {}
    for fixture in components.values():
        component_vars.update(fixture.get("cluster_vars", {}))
        secret_values.update(fixture.get("secret_values", {}))
    required, rules = component_contract(DEPLOY / "required-vars.txt")
    return (
        build_cluster_vars({**cv_values, **component_vars}, required, rules),
        secret_values,
    )


def main() -> None:
    cluster_vars, secret_values = fixture_values()
    inline = {}
    for _, gate in gates():
        inline.update(gate["spec"]["postBuild"].get("substitute", {}))
    env = {**cluster_vars, **secret_values, **inline}
    problems = check_render(env, "fixture")
    problems += check_render(hostile(env), "hostile")
    problems += check_strict(env)
    problems += check_metadata()
    problems += check_coverage(cluster_vars, "fixture")
    problems += check_coverage(split_namespaces(cluster_vars), "split namespaces")
    # A site enables any subset, so the base alone and each component (with the ones it
    # requires) must stand on their own: a base release may not read a component's
    # Secret, nor a component another's it doesn't require.
    base_list = DEPLOY / "required-vars.txt"
    problems += check_coverage(cluster_vars, "base alone", ())
    for name in component_names(base_list):
        names = tuple(sorted({name, *component_requires(base_list, name)}))
        problems += check_coverage(cluster_vars, "with " + "+".join(names), names)
    problems += check_cnpg_roles(env)
    for p in problems:
        print("::error::" + p)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
