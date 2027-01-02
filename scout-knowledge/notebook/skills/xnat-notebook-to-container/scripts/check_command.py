#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Check a Container Service command.json, and print a local docker run line for it.

    uv run check_command.py command.json
    uv run check_command.py command.json --cs-version 3.9.1
    uv run check_command.py command.json --docker repo/name:tag \\
        --mount slides=./sample --mount output=./out --set patch_encoder=uni_v1

Checks references between inputs, mounts, outputs, and wrappers; field names (from the
Container Service source); GPU fields; and auth hazards. It prints the oldest Container
Service release the command needs, from the fields it uses, so nobody has to look up the
site's version. With --cs-version, a field newer than that release is an ERROR (a
trailing suffix such as -INTERNAL is ignored). Exit code 1 if any ERROR.

The docker run line resolves the command line and environment the way Container
Service does: booleans map to true-value/false-value; a blank value drops its flag;
otherwise flag + separator + value. An input with no value (no --set, no default) is
empty on the command line and keeps its literal replacement key in environment
variables, as an optional derived input that matches nothing does in Container Service.
Values for wrapper-derived inputs (labels, IDs) come from --set like any other input.
Relative --mount paths resolve from the directory the line runs in. The line runs as
your own UID, not the image's user, to catch writes to paths an arbitrary UID can't
write. It starts with mkdir -p for the writable mounts, since Docker would create a
missing host folder as root.
"""
import argparse
import json
import math
import os
import re
import shlex
import sys

TOP = {
    "id",
    "name",
    "label",
    "description",
    "version",
    "schema-version",
    "info-url",
    "image",
    "container-name",
    "type",
    "index",
    "hash",
    "working-directory",
    "command-line",
    "command-metadata",
    "override-entrypoint",
    "mounts",
    "environment-variables",
    "ports",
    "inputs",
    "outputs",
    "xnat",
    "reserve-memory",
    "limit-memory",
    "limit-cpu",
    "runtime",
    "ipc-mode",
    "auto-remove",
    "shm-size",
    "network",
    "container-labels",
    "gpus",
    "generic-resources",
    "ulimits",
    "secrets",
    "visibility",
}
MOUNT = {"id", "name", "writable", "path"}
INPUT = {
    "id",
    "name",
    "label",
    "description",
    "type",
    "required",
    "matcher",
    "default-value",
    "replacement-key",
    "command-line-flag",
    "command-line-separator",
    "true-value",
    "false-value",
    "sensitive",
    "select-values",
    "multiple-delimiter",
}
OUTPUT = {"id", "name", "description", "required", "mount", "path", "glob"}
WRAPPER = {
    "id",
    "name",
    "label",
    "description",
    "contexts",
    "external-inputs",
    "derived-inputs",
    "output-handlers",
}
WRAPPER_INPUT = {
    "id",
    "name",
    "label",
    "description",
    "type",
    "matcher",
    "provides-value-for-command-input",
    "provides-files-for-command-mount",
    "via-setup-command",
    "default-value",
    "user-settable",
    "replacement-key",
    "required",
    "load-children",
    "sensitive",
}
DERIVED = WRAPPER_INPUT | {
    "derived-from-wrapper-input",
    "derived-from-xnat-object-property",
    "multiple",
    "parser",
}
HANDLER = {
    "id",
    "name",
    "accepts-command-output",
    "via-wrapup-command",
    "as-a-child-of",
    "as-a-child-of-wrapper-input",
    "type",
    "xsi-type",
    "label",
    "format",
    "description",
    "content",
    "tags",
}

COMMAND_INPUT_TYPES = {"string", "boolean", "number", "select-one", "select-many"}
SELECT_TYPES = {"select-one", "select-many"}
OBJECT_TYPES = {
    "Project",
    "ProjectAsset",
    "Subject",
    "SubjectAssessor",
    "Session",
    "Scan",
    "Assessor",
    "Resource",
}
WRAPPER_INPUT_TYPES = OBJECT_TYPES | {
    "string",
    "boolean",
    "number",
    "Directory",
    "File",
    "File[]",
    "Config",
}
# Derived inputs of these types resolve only from a Resource parent.
RESOURCE_DERIVED_TYPES = {"Directory", "File", "File[]"}
# Wrapper external inputs of these types are not resolved to an XNAT object.
UNRESOLVED_EXTERNAL_TYPES = RESOURCE_DERIVED_TYPES | {"Config"}
# Derived inputs of these types are not implemented in Container Service.
UNIMPLEMENTED_DERIVED_TYPES = {"Config", "number", "boolean"}
HANDLER_TYPES = {"Resource", "Assessor", "Scan"}
# Container Service reads a derived string as JSONPath $.<property> on the parent object's
# JSON, so any field of the object works. These are the documented ones plus the fields of
# the model classes (container-service model/xnat/*.java); others draw a warning.
BASE_PROPERTIES = {"id", "label", "xsiType", "uri", "directory", "datatype-string"}
PROPERTIES = {
    "Project": BASE_PROPERTIES | {"running-title"},
    "ProjectAsset": BASE_PROPERTIES | {"project-id"},
    "Subject": BASE_PROPERTIES | {"project-id", "group", "source", "initials"},
    "SubjectAssessor": BASE_PROPERTIES | {"project-id", "subject-id"},
    "Session": BASE_PROPERTIES
    | {"project-id", "subject-id", "visit-id", "shared-from-project-id"},
    "Scan": BASE_PROPERTIES
    | {
        "integer-id",
        "scan-type",
        "series-description",
        "project-id",
        "session-id",
        "scanner-manufacturer",
        "scanner-model",
        "scanner-software-version",
        "start-time",
    },
    "Assessor": BASE_PROPERTIES | {"project-id", "session-id"},
    "Resource": BASE_PROPERTIES | {"integer-id", "parent-uri"},
}
# Only wrapper inputs of these types can provide files to a mount
# (provides-files-for-command-mount); any other type fails the launch.
MOUNTABLE_TYPES = (OBJECT_TYPES - {"Subject"}) | {"File"}
# Container Service refuses to launch when any input value contains one of these.
UNSAFE_SEQUENCES = (";", "&&", "||", "`", "(")
# First Container Service release with each field, by the release's build.gradle version
# (the "2.1.1" git tag is a 2023 commit of 3.4.0). Older fields are in every release.
FIELD_FLOORS = {
    "sensitive": (1, 6, 0),
    "as-a-child-of": (1, 6, 0),
    "format": (1, 6, 0),
    **dict.fromkeys(
        (
            'type "Scan"',
            "select-values",
            "multiple-delimiter",
            "content",
            "runtime",
            "gpus",
            "generic-resources",
            "shm-size",
            "ipc-mode",
            "ulimits",
            "network",
            "auto-remove",
            "container-name",
            "container-labels",
        ),
        (3, 0, 0),
    ),
    "xsi-type": (3, 2, 0),
    "secrets": (3, 3, 0),
    "visibility": (3, 7, 0),
    "command-metadata": (3, 7, 0),
}
RESERVED_ENV = {"XNAT_HOST", "XNAT_USER", "XNAT_PASS"}
# A variable name that ends in a secret word: HF_TOKEN, XNAT_PASS, DB_PASSWORD, API_KEY;
# not MAX_TOKENS, TOKENIZERS_PARALLELISM or BYPASS.
SECRET_NAME = re.compile(
    r"(?:^|_)(?:PASS|PW)$|(?:PASSWORD|PASSWD|TOKEN|SECRET|API_?KEY|ACCESS_?KEY)$",
    re.IGNORECASE,
)


def names_credential(command_line):
    """True when the command line uses XNAT's credentials or a variable named like a secret."""
    return bool(re.search(r"XNAT_PASS|XNAT_USER", command_line)) or any(
        SECRET_NAME.search(name) for name in re.findall(r"\$\{?(\w+)", command_line)
    )


class Report:
    def __init__(self):
        self.errors, self.warnings = [], []
        self.fields = set()  # version-limited fields the command uses

    def error(self, msg):
        self.errors.append(msg)

    def warn(self, msg):
        self.warnings.append(msg)


def check_keys(obj, allowed, where, report, version):
    """Warn on unknown fields; floor-check version-limited fields that carry a value."""
    for key, value in obj.items():
        if key not in allowed:
            report.warn(
                f'{where}: unknown field "{key}" (Container Service ignores it; typo?)'
            )
        elif key in FIELD_FLOORS and value not in (None, False, "", [], {}):
            if key != "sensitive" or truthy(value):
                floor_check(version, key, where, report)


def shape(obj, key, kind, where, report):
    """obj[key] as a `kind` (dict or list); a missing value is empty, a wrong JSON type is
    an ERROR and empty. List entries that are not objects are reported and dropped."""
    value = obj.get(key)
    if value is None:
        return kind()
    noun = "object" if kind is dict else "array"
    if not isinstance(value, kind):
        report.error(f'{where}: "{key}" must be a JSON {noun}')
        return kind()
    if kind is list and not all(isinstance(v, dict) for v in value):
        report.error(f'{where}: every entry of "{key}" must be a JSON object')
        return [v for v in value if isinstance(v, dict)]
    return value


def sanitize(cmd, report):
    """A shallow copy of a command object whose collections all have the expected type."""
    clean = dict(cmd)
    for key in ("environment-variables", "generic-resources"):
        clean[key] = shape(cmd, key, dict, "command", report)
    for key in ("mounts", "inputs", "outputs", "xnat"):
        clean[key] = shape(cmd, key, list, "command", report)
    return clean


def parse_version(text):
    """Leading numeric version as a 3-tuple: "3.9.1-INTERNAL" -> (3, 9, 1)."""
    match = re.match(r"\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", text)
    if not match:
        raise argparse.ArgumentTypeError(f'"{text}" has no leading numeric version')
    return tuple(int(part or 0) for part in match.groups())


def dotted(version):
    return ".".join(map(str, version))


def floor_check(version, field, where, report):
    report.fields.add(field)
    if version is None:
        return
    floor = FIELD_FLOORS[field]
    if version < floor:
        report.error(
            f"{where}: {field} needs Container Service {dotted(floor)} or later; "
            f"the site runs {dotted(version)}"
        )


def needs_line(fields):
    """The oldest Container Service release with every field in `fields`, as a sentence."""
    if not fields:
        return "Needs any Container Service release: no version-limited fields."
    floor = max(FIELD_FLOORS[f] for f in fields)
    newest = sorted(f for f in fields if FIELD_FLOORS[f] == floor)
    return f"Needs Container Service {dotted(floor)} or later, for {', '.join(newest)}."


def check_gpu(cmd, report):
    runtime = cmd.get("runtime")
    resources = cmd.get("generic-resources") or {}
    if runtime == "nvidia" and "gpu" not in resources:
        report.warn(
            'runtime is "nvidia" but generic-resources has no "gpu"; Kubernetes will not '
            'schedule a GPU (add "generic-resources": {"gpu": "1"})'
        )
    if "gpu" in resources and runtime != "nvidia":
        report.warn(
            'generic-resources has "gpu" but runtime is not "nvidia"; standalone Docker '
            'gives the container no GPU (add "runtime": "nvidia")'
        )
    others = sorted(k for k in resources if k != "gpu")
    if others:
        report.warn(
            f"generic-resources keys other than \"gpu\" ({', '.join(others)}): Kubernetes "
            "ignores them; expected only on Swarm"
        )
    if "NVIDIA_VISIBLE_DEVICES" in (cmd.get("environment-variables") or {}):
        report.warn(
            "environment-variables sets NVIDIA_VISIBLE_DEVICES; remove it (on Kubernetes it "
            "can override the GPU device plugin and expose every GPU on the node). "
            "A base image that lacks it sets it in the Dockerfile instead"
        )
    if "gpus" in cmd:
        report.warn(
            '"gpus" is stored but no backend applies it; use runtime and generic-resources'
        )


def truthy(value):
    return str(value).strip().lower() == "true"


def check_default(where, item, report):
    """Checks on a default-value, for a command input or a wrapper input."""
    if "default-value" not in item:
        return
    default = item["default-value"]
    # An empty default means no default.
    if item.get("type", "string") == "number" and default not in (None, ""):
        try:
            if not math.isfinite(float(default)):
                raise ValueError(default)
        except (TypeError, ValueError):
            report.error(f'{where}: number default "{default}" is not a number')
    for sequence in UNSAFE_SEQUENCES:
        if sequence in str(default):
            report.error(
                f'{where}: default contains "{sequence}"; Container Service refuses every '
                "launch that uses this default"
            )


def check(cmd, report, cs_version=None):
    if not isinstance(cmd, dict):
        report.error("command: every top-level command must be a JSON object")
        return
    cmd = sanitize(cmd, report)
    check_keys(cmd, TOP, "command", report, cs_version)
    check_gpu(cmd, report)
    for field in ("name", "version", "command-line"):
        if not cmd.get(field):
            report.error(f'command: "{field}" is required')
    if cmd.get("schema-version") != "1.0":
        report.error('command: "schema-version" must be "1.0"')
    if cmd.get("type", "docker") != "docker":
        report.error('command: "type" must be "docker"')
    if not cmd.get("image"):
        report.warn(
            'command: no "image"; set it to the tag you build so the label and image agree'
        )
    if not cmd.get("override-entrypoint"):
        report.warn(
            'command: "override-entrypoint" is not true; the command line is split into words and '
            "passed to the image ENTRYPOINT with no shell"
        )

    command_line = cmd.get("command-line", "")
    if names_credential(command_line):
        report.error(
            "command-line mentions a credential; read secrets from the environment inside the code"
        )

    env = cmd.get("environment-variables") or {}
    for key, value in env.items():
        if key in RESERVED_ENV:
            report.error(
                f"environment-variables: {key} is reserved; Container Service sets it"
            )
        if SECRET_NAME.search(key) and value and "#" not in str(value):
            report.error(
                f'environment-variables: {key} has a literal value; use "secrets" instead'
            )

    mounts = {}
    for m in cmd.get("mounts") or []:
        check_keys(m, MOUNT, f"mount {m.get('name')}", report, cs_version)
        if m.get("name") in mounts:
            report.error(f"mount {m.get('name')}: duplicate name")
        mounts[m.get("name")] = m
        if not str(m.get("path", "")).startswith("/"):
            report.error(f"mount {m.get('name')}: path must be absolute")

    inputs = {}
    templates = " ".join(
        [
            command_line,
            json.dumps(env),
            json.dumps([o.get("path") for o in cmd.get("outputs") or []]),
            str(cmd.get("working-directory") or ""),
        ]
    )
    for i in cmd.get("inputs") or []:
        name = i.get("name")
        where = f"input {name}"
        check_keys(i, INPUT, where, report, cs_version)
        if name in inputs:
            report.error(f"{where}: duplicate name")
        inputs[name] = i
        itype = i.get("type", "string")
        if itype not in COMMAND_INPUT_TYPES:
            report.warn(
                f'{where}: type "{itype}" is unusual for a command input '
                f"({', '.join(sorted(COMMAND_INPUT_TYPES))})"
            )
        key = i.get("replacement-key") or f"#{name}#"
        if key not in templates:
            report.warn(
                f"{where}: replacement key {key} is not used in command-line, environment-variables, "
                "outputs, or working-directory"
            )
        choices = i.get("select-values")
        if choices and itype not in SELECT_TYPES:
            report.error(
                f'{where}: select-values on a "{itype}" input; Container Service won\'t install '
                'the command ("not a select type"): use "select-one" or "select-many"'
            )
        if (
            choices
            and itype != "select-many"
            and i.get("default-value") not in (None, "")
            and str(i["default-value"]) not in map(str, choices)
        ):
            report.error(
                f"{where}: default \"{i['default-value']}\" is not in select-values"
            )
        check_default(where, i, report)

    outputs = {}
    for o in cmd.get("outputs") or []:
        check_keys(o, OUTPUT, f"output {o.get('name')}", report, cs_version)
        outputs[o.get("name")] = o
        if o.get("mount") not in mounts:
            report.error(
                f"output {o.get('name')}: mount \"{o.get('mount')}\" is not defined"
            )
        if str(o.get("path", "")).startswith("/"):
            report.error(
                f"output {o.get('name')}: path is relative to the mount; drop the leading /"
            )

    provided_inputs, provided_mounts = set(), set()
    wrappers = cmd.get("xnat") or []
    if not wrappers:
        report.warn('command: no "xnat" wrappers; nobody can launch it from XNAT')
    names = set()
    for w in wrappers:
        wname = w.get("name")
        where = f"wrapper {wname}"
        check_keys(w, WRAPPER, where, report, cs_version)
        if wname in names:
            report.error(f"{where}: duplicate name")
        names.add(wname)
        if not w.get("contexts"):
            report.error(
                f"{where}: no contexts; Container Service never fills them in, and a wrapper "
                'with none never shows in the "Run Containers" menu '
                '(e.g. "contexts": ["xnat:imageSessionData"])'
            )
        winputs = {}
        listed = {
            kind: shape(w, kind, list, where, report)
            for kind in ("external-inputs", "derived-inputs")
        }
        for kind, allowed in (
            ("external-inputs", WRAPPER_INPUT),
            ("derived-inputs", DERIVED),
        ):
            for wi in listed[kind]:
                iwhere = f"{where} {kind[:-1]} {wi.get('name')}"
                check_keys(wi, allowed, iwhere, report, cs_version)
                if wi.get("name") in winputs:
                    report.error(f"{iwhere}: duplicate name in this wrapper")
                winputs[wi.get("name")] = wi
                check_default(iwhere, wi, report)
                wtype = wi.get("type", "string")
                if wtype not in WRAPPER_INPUT_TYPES:
                    report.error(
                        f'{iwhere}: type "{wtype}" is not a wrapper input type'
                    )
                if kind == "external-inputs" and wtype in UNRESOLVED_EXTERNAL_TYPES:
                    report.warn(
                        f"{iwhere}: external {wtype} input is passed through as plain text "
                        "and can't feed a mount; use an XNAT object type (e.g. Resource, "
                        "Session) with a derived Directory or File from a Resource"
                    )
                if kind == "derived-inputs" and wtype in UNIMPLEMENTED_DERIVED_TYPES:
                    report.warn(
                        f"{iwhere}: derived {wtype} input is not implemented and resolves to "
                        "no value" + ('; use "string"' if wtype != "Config" else "")
                    )
                if wtype == "Project" and wi.get("load-children", True):
                    report.warn(
                        f'{iwhere}: Project input loads every child; set "load-children": false'
                    )
                target = wi.get("provides-value-for-command-input")
                if target:
                    provided_inputs.add(target)
                    if target not in inputs:
                        report.error(
                            f'{iwhere}: provides-value-for-command-input "{target}" is not a command input'
                        )
                target = wi.get("provides-files-for-command-mount")
                if target:
                    provided_mounts.add(target)
                    if target not in mounts:
                        report.error(
                            f'{iwhere}: provides-files-for-command-mount "{target}" is not a mount'
                        )
                    if wtype not in MOUNTABLE_TYPES:
                        report.error(
                            f"{iwhere}: a {wtype} input can't provide files for a mount "
                            "(Container Service: \"I don't know how to provide files to a "
                            'mount"); use one of ' + ", ".join(sorted(MOUNTABLE_TYPES))
                        )
        for wi in listed["derived-inputs"]:
            iwhere = f"{where} derived-input {wi.get('name')}"
            parent = winputs.get(wi.get("derived-from-wrapper-input"))
            if parent is None:
                report.error(
                    f"{iwhere}: derived-from-wrapper-input \"{wi.get('derived-from-wrapper-input')}\" "
                    "is not an input of this wrapper"
                )
                continue
            prop = wi.get("derived-from-xnat-object-property")
            ptype = parent.get("type", "string")
            if wi.get("type") in RESOURCE_DERIVED_TYPES and ptype != "Resource":
                report.warn(
                    f"{iwhere}: derived {wi['type']} resolves only from a Resource parent; "
                    f'"{parent.get("name")}" is a {ptype}, so it resolves to nothing'
                )
            if prop and ptype not in PROPERTIES:
                report.error(
                    f"{iwhere}: a property can't be derived from a {ptype} input"
                )
            elif prop and prop not in PROPERTIES[ptype]:
                report.warn(
                    f'{iwhere}: "{prop}" is not a known {ptype} field; it resolves to nothing '
                    f"unless the object's JSON has it (known: {', '.join(sorted(PROPERTIES[ptype]))})"
                )
        handled = set()
        handlers = shape(w, "output-handlers", list, where, report)
        handler_types = {h.get("name"): h.get("type", "Resource") for h in handlers}
        for h in handlers:
            hwhere = f"{where} output-handler {h.get('name')}"
            check_keys(h, HANDLER, hwhere, report, cs_version)
            accepted = h.get("accepts-command-output")
            handled.add(accepted)
            if accepted not in outputs:
                report.error(
                    f'{hwhere}: accepts-command-output "{accepted}" is not a command output'
                )
            if h.get("type", "Resource") not in HANDLER_TYPES:
                report.error(
                    f"{hwhere}: type must be one of {', '.join(sorted(HANDLER_TYPES))}"
                )
            if h.get("type") == "Scan":
                floor_check(cs_version, 'type "Scan"', hwhere, report)
            if h.get("type") == "Assessor" and not h.get("xsi-type"):
                report.warn(
                    f"{hwhere}: no xsi-type; Container Service can't check at launch that the user "
                    "may create the assessor, so a missing permission fails only at upload"
                )
            if (
                h.get("type") in ("Assessor", "Scan")
                and accepted in outputs
                and not str(outputs[accepted].get("path", "")).lower().endswith(".xml")
            ):
                report.error(
                    f'{hwhere}: output "{accepted}" must have a path to one .xml file '
                    f"(got \"{outputs[accepted].get('path', '')}\")"
                )
            parent_name = h.get("as-a-child-of") or h.get("as-a-child-of-wrapper-input")
            parent = winputs.get(parent_name)
            if parent is None and handler_types.get(parent_name) in (
                "Assessor",
                "Scan",
            ):
                pass  # a child of an object another handler creates
            elif parent is None:
                report.error(
                    f"{hwhere}: as-a-child-of "
                    + (
                        f'"{parent_name}" is not an input or an '
                        "Assessor/Scan output handler of this wrapper"
                        if parent_name
                        else "is missing"
                    )
                )
            elif parent.get("type") not in OBJECT_TYPES:
                report.error(
                    f"{hwhere}: parent \"{parent_name}\" is a {parent.get('type')}, not an XNAT object"
                )
            if h.get("type", "Resource") == "Resource" and not h.get("label"):
                report.error(
                    f"{hwhere}: no label; Container Service won't install the command "
                    '("label cannot be blank" for a Resource handler)'
                )
        for name in outputs:
            if name not in handled:
                report.error(
                    f'{where}: output "{name}" has no output handler; Container Service won\'t '
                    'install the command ("not handled by any output handler")'
                )

    for name, m in mounts.items():
        used_by_output = any(o.get("mount") == name for o in outputs.values())
        if not truthy(m.get("writable")) and name not in provided_mounts:
            report.warn(
                f"mount {name}: read-only, but no wrapper input provides files for it"
            )
        if used_by_output and name in provided_mounts:
            report.warn(f"mount {name}: both an input mount and an output mount")
    for name, i in inputs.items():
        if (
            truthy(i.get("required"))
            and i.get("default-value") in (None, "")
            and name not in provided_inputs
        ):
            report.warn(
                f"input {name}: required, no default, and no wrapper provides it; "
                "users must type it at every launch"
            )


def resolve(cmd, sets):
    """Return (command_line, env) as Container Service would resolve them."""
    cmdline_values, raw_values = {}, {}
    for i in cmd.get("inputs") or []:
        name = i.get("name")
        value = sets.get(name, i.get("default-value"))
        key = i.get("replacement-key") or f"#{name}#"
        if name not in sets and value in (None, ""):
            cmdline_values[key] = ""  # unresolved: "" here, the key stays in the env
            continue
        value = str(value)
        if i.get("type") == "boolean" and value.lower() in ("true", "false"):
            mapped = (
                i.get("true-value") if value.lower() == "true" else i.get("false-value")
            )
            value = value.lower() if mapped is None else str(mapped)
        raw_values[key] = value
        flag = i.get("command-line-flag")
        separator = i.get("command-line-separator")
        separator = " " if separator is None else separator
        cmdline_values[key] = (
            "" if value == "" else (f"{flag}{separator}{value}" if flag else value)
        )

    def fill(template, values):
        for key, value in values.items():
            template = template.replace(key, value)
        return template

    line = fill(cmd.get("command-line", ""), cmdline_values)
    env = {
        fill(k, raw_values): fill(str(v), raw_values)
        for k, v in (cmd.get("environment-variables") or {}).items()
    }
    return line, env


class Raw(str):
    """A docker run argument that is already shell syntax."""


def docker_line(cmd, image, sets, host_mounts, xnat):
    line, env = resolve(cmd, sets)
    leftovers = sorted(
        set(re.findall(r"#[\w-]+#", line + " " + " ".join(env.values())))
    )
    args = ["docker", "run", "--rm", "--user", Raw('"$(id -u):$(id -g)"')]
    if cmd.get("override-entrypoint"):
        args += ["--entrypoint", ""]
    if cmd.get("shm-size"):
        args += ["--shm-size", str(cmd["shm-size"])]
    if cmd.get("runtime") == "nvidia" or (cmd.get("generic-resources") or {}):
        args += ["--gpus", "all"]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    if xnat:
        args += ["-e", "XNAT_HOST", "-e", "XNAT_USER", "-e", "XNAT_PASS"]
    missing, writable = [], []
    for m in cmd.get("mounts") or []:
        host = host_mounts.get(m["name"])
        if not host:
            missing.append(m["name"])
            continue
        if truthy(m.get("writable")):
            writable.append(os.path.normpath(host))
        spec = f"{os.path.normpath(host)}:{m['path']}" + (
            "" if truthy(m.get("writable")) else ":ro"
        )
        # Relative to where the line runs, maybe another machine. Older Docker reads a
        # relative -v source as a named volume, so the shell makes it absolute.
        args += [
            "-v",
            spec if os.path.isabs(host) else Raw('"$PWD"/' + shlex.quote(spec)),
        ]
    args.append(image)
    args += (
        ["/bin/sh", "-c", line] if cmd.get("override-entrypoint") else shlex.split(line)
    )
    text = " ".join(a if isinstance(a, Raw) else shlex.quote(a) for a in args)
    if writable:
        # Docker creates a missing host folder as root, which the --user UID can't write.
        text = f"mkdir -p {' '.join(map(shlex.quote, writable))} && {text}"
    return text, missing, leftovers


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command_json")
    parser.add_argument(
        "--cs-version",
        type=parse_version,
        metavar="X.Y.Z",
        help="the site's Container Service version; error on fields newer than it",
    )
    parser.add_argument(
        "--docker", metavar="IMAGE", help="print a docker run line for IMAGE"
    )
    parser.add_argument("--set", action="append", default=[], metavar="INPUT=VALUE")
    parser.add_argument(
        "--mount", action="append", default=[], metavar="MOUNT=HOST_PATH"
    )
    parser.add_argument(
        "--xnat",
        action="store_true",
        help="pass XNAT_HOST/USER/PASS through from your shell",
    )
    args = parser.parse_args()

    with open(args.command_json, encoding="utf-8") as handle:
        data = json.load(handle)
    commands = data if isinstance(data, list) else [data]
    report = Report()
    for cmd in commands:
        check(cmd, report, args.cs_version)
    first = commands[0] if commands and isinstance(commands[0], dict) else None
    for msg in report.errors:
        print(f"ERROR: {msg}")
    for msg in report.warnings:
        print(f"WARN:  {msg}")
    print(f"{len(report.errors)} errors, {len(report.warnings)} warnings")
    print(needs_line(report.fields))

    if args.docker and first is None:
        print("WARN:  no command object to build a docker run line from")
    elif args.docker:
        first = sanitize(first, Report())
        sets = dict(s.split("=", 1) for s in args.set)
        mounts = dict(m.split("=", 1) for m in args.mount)
        known = {i.get("name") for i in first.get("inputs") or []}
        for name in sets:
            if name not in known:
                print(f"WARN:  --set {name}: not a command input")
        text, missing, leftovers = docker_line(
            first, args.docker, sets, mounts, args.xnat
        )
        if missing:
            print(f"WARN:  no --mount for: {', '.join(missing)}")
        if leftovers:
            print(
                f"WARN:  unresolved replacement keys (the code must treat #...# as unset): "
                f"{', '.join(leftovers)}"
            )
        print()
        print(text)
    sys.exit(1 if report.errors else 0)


if __name__ == "__main__":
    main()
