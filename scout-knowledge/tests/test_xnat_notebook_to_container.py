"""Tests for the xnat-notebook-to-container skill's scripts and templates. Standard library
only; synthetic data only. They live outside the skill so they aren't mounted into notebooks.

    python3 -B -m unittest discover -s scout-knowledge/tests -v
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL = (
    Path(__file__).resolve().parent.parent
    / "notebook/skills/xnat-notebook-to-container"
)


def load(relative):
    path = SKILL / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_command = load("scripts/check_command.py")
notebook_digest = load("scripts/notebook_digest.py")
clean_notebook = load("scripts/clean_notebook.py")
capture_env = load("scripts/capture_env.py")
xnat_xml = load("templates/xnat_xml.py")


def reference_example():
    text = (SKILL / "references/command-json.md").read_text()
    return json.loads(
        text.split("## Minimal session wrapper example")[1]
        .split("```json")[1]
        .split("```")[0]
    )


def checked(cmd, cs_version=None):
    report = check_command.Report()
    check_command.check(cmd, report, cs_version)
    return report


def notebook(cells, **top):
    return {"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": cells, **top}


class CheckCommandTest(unittest.TestCase):
    def test_reference_example_is_clean(self):
        report = checked(reference_example())
        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])

    def test_flags_auth_and_reference_errors(self):
        cmd = reference_example()
        cmd["command-line"] = "python /app/run.py --password $XNAT_PASS"
        cmd["environment-variables"]["XNAT_HOST"] = "http://elsewhere"
        cmd["outputs"][0]["mount"] = "missing"
        cmd["xnat"][0]["output-handlers"][0]["type"] = "Assessor"
        errors = "\n".join(checked(cmd).errors)
        self.assertIn("command-line mentions a credential", errors)
        self.assertIn("XNAT_HOST is reserved", errors)
        self.assertIn('mount "missing" is not defined', errors)
        self.assertIn("must have a path to one .xml file", errors)

    def test_select_values_need_a_select_type(self):
        cmd = reference_example()
        cmd["inputs"][0]["type"] = "string"
        errors = "\n".join(checked(cmd).errors)
        self.assertIn('select-values on a "string" input', errors)
        for itype in ("select-one", "select-many"):
            with self.subTest(itype):
                cmd["inputs"][0]["type"] = itype
                report = checked(cmd)
                self.assertEqual(report.errors, [])
                self.assertEqual(report.warnings, [])

    def test_resource_handler_without_label_errors(self):
        cmd = reference_example()
        del cmd["xnat"][0]["output-handlers"][0]["label"]
        self.assertTrue(any("no label" in e for e in checked(cmd).errors))

    def test_output_without_handler_errors(self):
        cmd = reference_example()
        cmd["xnat"][0]["output-handlers"] = []
        self.assertTrue(any("has no output handler" in e for e in checked(cmd).errors))

    def test_secret_names_match_the_end_of_the_name(self):
        for key in ("HF_TOKEN", "DB_PASSWORD", "API_KEY", "MY_SECRET", "hf_token"):
            with self.subTest(key):
                cmd = reference_example()
                cmd["environment-variables"][key] = "literal"
                self.assertTrue(
                    any("has a literal value" in e for e in checked(cmd).errors)
                )
        for key in ("TOKENIZERS_PARALLELISM", "MAX_TOKENS", "BYPASS", "PASSES"):
            with self.subTest(key):
                cmd = reference_example()
                cmd["environment-variables"][key] = "false"
                self.assertEqual(checked(cmd).errors, [])
        cmd = reference_example()
        cmd["command-line"] = "python /app/run.py --max-tokens $MAX_TOKENS"
        self.assertEqual(checked(cmd).errors, [])
        cmd["command-line"] = "python /app/run.py --token ${HF_TOKEN}"
        self.assertTrue(any("mentions a credential" in e for e in checked(cmd).errors))

    def test_assessor_handler_without_xsi_type_warns(self):
        cmd = reference_example()
        cmd["outputs"][0]["path"] = "assessor.xml"
        cmd["xnat"][0]["output-handlers"][0]["type"] = "Assessor"
        report = checked(cmd)
        self.assertEqual(report.errors, [])
        self.assertTrue(any("no xsi-type" in w for w in report.warnings))
        cmd["xnat"][0]["output-handlers"][0]["xsi-type"] = "trident:tridentResultData"
        self.assertFalse(any("no xsi-type" in w for w in checked(cmd).warnings))

    def test_unknown_derived_property_warns(self):
        cmd = reference_example()
        cmd["xnat"][0]["derived-inputs"][1][
            "derived-from-xnat-object-property"
        ] = "subject-id"
        self.assertEqual(checked(cmd).errors, [])
        cmd["xnat"][0]["derived-inputs"][1][
            "derived-from-xnat-object-property"
        ] = "not-a-field"
        report = checked(cmd)
        self.assertEqual(report.errors, [])
        self.assertTrue(any("not-a-field" in w for w in report.warnings))

    def test_docker_line_resolves_relative_mounts_where_it_runs(self):
        mounts = {"slides": "./sample", "output": "/abs/out"}
        text, missing, _ = check_command.docker_line(
            reference_example(), "lab/x:1", {}, mounts, False
        )
        self.assertEqual(missing, [])
        self.assertIn('-v "$PWD"/sample:', text)
        self.assertIn("-v /abs/out:", text)
        self.assertNotIn("./sample", text)
        self.assertIn('--user "$(id -u):$(id -g)"', text)
        # Only the writable mount is created, before docker run.
        self.assertTrue(text.startswith("mkdir -p /abs/out && docker run "), text)
        self.assertNotIn("mkdir -p sample", text)

    def test_wrapper_without_contexts_errors(self):
        cmd = reference_example()
        for contexts in ("missing", [], None):
            if contexts == "missing":
                cmd["xnat"][0].pop("contexts", None)
            else:
                cmd["xnat"][0]["contexts"] = contexts
            errors = "\n".join(checked(cmd).errors)
            self.assertIn("no contexts", errors)
            self.assertIn("never fills them in", errors)
            self.assertIn("xnat:imageSessionData", errors)

    def test_number_default_must_parse(self):
        cmd = reference_example()
        number = next(i for i in cmd["inputs"] if i.get("type") == "number")
        wrapper_input = {"name": "extra", "type": "number"}
        cmd["xnat"][0]["external-inputs"].append(wrapper_input)
        for good in ("5", "-2", "0.5", "", None):
            number["default-value"] = wrapper_input["default-value"] = good
            self.assertEqual(checked(cmd).errors, [], good)
        for bad in ("five", "1,5", "nan", "inf", "-Infinity", float("nan")):
            number["default-value"] = wrapper_input["default-value"] = bad
            errors = checked(cmd).errors
            self.assertEqual(len(errors), 2, bad)
            self.assertTrue(all("is not a number" in e for e in errors))

    def test_default_with_unsafe_sequence_errors(self):
        cmd = reference_example()
        self.assertEqual(len(check_command.UNSAFE_SEQUENCES), 5)
        for sequence in check_command.UNSAFE_SEQUENCES:
            value = f"a{sequence}b"
            cmd["inputs"][0]["default-value"] = value
            cmd["xnat"][0]["external-inputs"][0]["default-value"] = value
            cmd["xnat"][0]["derived-inputs"][0]["default-value"] = value
            errors = [e for e in checked(cmd).errors if f'"{sequence}"' in e]
            self.assertEqual(len(errors), 3, sequence)
            self.assertIn(f"input {cmd['inputs'][0]['name']}:", errors[0])
            self.assertIn("refuses every launch", errors[0])
        cmd["inputs"][0]["default-value"] = "plain-value"
        cmd["xnat"][0]["external-inputs"][0].pop("default-value")
        cmd["xnat"][0]["derived-inputs"][0].pop("default-value")
        report = checked(cmd)
        self.assertFalse(any("refuses every launch" in e for e in report.errors))
        self.assertEqual(report.warnings, [])

    def test_external_input_of_unresolved_type_warns(self):
        cmd = reference_example()
        extra = {"name": "extra", "type": "Directory"}
        cmd["xnat"][0]["external-inputs"].append(extra)
        for wtype in ("Directory", "File", "File[]", "Config"):
            extra["type"] = wtype
            warnings = [w for w in checked(cmd).warnings if "plain text" in w]
            self.assertEqual(len(warnings), 1, wtype)
            self.assertIn("can't feed a mount", warnings[0])
        extra["type"] = "Resource"
        self.assertEqual(checked(cmd).warnings, [])

    def test_unimplemented_derived_type_warns(self):
        cmd = reference_example()
        derived = cmd["xnat"][0]["derived-inputs"][0]
        parent = derived["derived-from-wrapper-input"]
        extra = {"name": "extra", "derived-from-wrapper-input": parent}
        cmd["xnat"][0]["derived-inputs"].append(extra)
        for wtype in ("Config", "number", "boolean"):
            extra["type"] = wtype
            warnings = [w for w in checked(cmd).warnings if "not implemented" in w]
            self.assertEqual(len(warnings), 1, wtype)
            self.assertEqual('use "string"' in warnings[0], wtype != "Config")
        extra["type"] = "string"
        self.assertEqual(checked(cmd).warnings, [])

    def test_derived_file_type_needs_resource_parent(self):
        cmd = reference_example()
        wrapper = cmd["xnat"][0]
        parent = wrapper["derived-inputs"][0]["derived-from-wrapper-input"]
        extra = {"name": "extra", "derived-from-wrapper-input": parent}
        wrapper["derived-inputs"].append(extra)
        parent_type = next(
            i["type"] for i in wrapper["external-inputs"] if i["name"] == parent
        )
        self.assertNotEqual(parent_type, "Resource")
        for wtype in ("Directory", "File", "File[]"):
            extra["type"] = wtype
            warnings = [w for w in checked(cmd).warnings if "only from a Resource" in w]
            self.assertEqual(len(warnings), 1, wtype)
        resource = {"name": "res", "type": "Resource"}
        wrapper["external-inputs"].append(resource)
        extra["derived-from-wrapper-input"] = "res"
        self.assertEqual(checked(cmd).warnings, [])

    def test_cs_version_floors(self):
        cases = {
            "as-a-child-of": (
                (1, 5, 9),
                lambda c: c["xnat"][0]["output-handlers"][0].update(
                    **{"as-a-child-of": "session"}
                ),
            ),
            "sensitive": (
                (1, 5, 9),
                lambda c: c["inputs"][0].update(sensitive=True),
            ),
            "select-values": (
                (2, 1, 0),
                lambda c: c["inputs"][0].update(**{"select-values": ["a", "b"]}),
            ),
            'type "Scan"': (
                (2, 1, 0),
                lambda c: c["xnat"][0]["output-handlers"][0].update(type="Scan"),
            ),
            "xsi-type": (
                (3, 1, 9),
                lambda c: c["xnat"][0]["output-handlers"][0].update(
                    **{"xsi-type": "x:y"}
                ),
            ),
            "generic-resources": (
                (2, 1, 0),
                lambda c: c.update(**{"generic-resources": {"gpu": "1"}}),
            ),
            "secrets": (
                (3, 2, 1),
                lambda c: c.update(secrets=[{"source": {}, "destination": {}}]),
            ),
            "visibility": ((3, 6, 3), lambda c: c.update(visibility="private")),
        }
        for field, (version, mutate) in cases.items():
            with self.subTest(field=field):
                cmd = reference_example()
                mutate(cmd)
                report = checked(cmd, version)
                self.assertTrue(any(field in e for e in report.errors), report.errors)

    def test_falsy_sensitive_and_empty_select_values_do_not_trigger_floor(self):
        cmd = reference_example()
        cmd["inputs"][0].update(**{"sensitive": False, "select-values": []})
        cmd["inputs"][0].pop("default-value", None)
        report = check_command.Report()
        check_command.check(cmd, report, (1, 6, 0))  # below select-values' 3.0.0
        self.assertEqual([e for e in report.errors if "select-values" in e], [])
        cmd["inputs"][0]["select-values"] = ["a"]
        report = checked(cmd, (1, 6, 0))
        self.assertTrue(any("select-values" in e for e in report.errors))

    def test_invalid_cs_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "command.json"
            path.write_text(json.dumps(reference_example()))
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SKILL / "scripts/check_command.py"),
                    str(path),
                    "--cs-version",
                    "x",
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn("no leading numeric version", result.stderr)

    def test_wrong_json_types_are_errors_not_tracebacks(self):
        def wrapper(key, value):
            return lambda c: c["xnat"][0].update({key: value})

        mutations = {
            "generic-resources": lambda c: c.update({"generic-resources": ["gpu"]}),
            "environment-variables": lambda c: c.update({"environment-variables": []}),
            "inputs object": lambda c: c.update({"inputs": {"a": 1}}),
            "input entry": lambda c: c["inputs"].append("x"),
            "wrappers": lambda c: c.update({"xnat": {}}),
            "wrapper entry": lambda c: c["xnat"].append(3),
            "external-inputs": wrapper("external-inputs", {"a": 1}),
            "derived-inputs": wrapper("derived-inputs", "x"),
            "output-handlers": wrapper("output-handlers", {"a": 1}),
            "handler entry": lambda c: c["xnat"][0]["output-handlers"].append([]),
            "outputs": lambda c: c.update({"outputs": "x"}),
            "mounts": lambda c: c.update({"mounts": 5}),
        }
        for label, mutate in mutations.items():
            with self.subTest(label):
                cmd = reference_example()
                mutate(cmd)
                self.assertTrue(checked(cmd).errors)
        report = check_command.Report()
        check_command.check("not an object", report)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("must be a JSON object", report.errors[0])

    def test_cs_version_3_2_0_accepts_select_values_child_of_and_scan_handler(self):
        cmd = reference_example()
        cmd["inputs"][0]["select-values"] = ["a", "b"]
        handler = cmd["xnat"][0]["output-handlers"][0]
        handler.update(**{"as-a-child-of": "session", "xsi-type": "x:y"}, type="Scan")
        report = checked(cmd, (3, 2, 0))
        self.assertEqual([e for e in report.errors if "Container Service" in e], [])

    def test_xsi_type_floor_has_no_backport(self):
        # The "2.1.1" git tag is 3.4.0 code; no 2.x release has xsi-type.
        cmd = reference_example()
        cmd["xnat"][0]["output-handlers"][0]["xsi-type"] = "x:y"
        for version, fails in (
            ((2, 1, 1), True),
            ((3, 1, 1), True),
            ((3, 2, 0), False),
        ):
            report = checked(cmd, version)
            errors = [e for e in report.errors if "xsi-type" in e]
            self.assertEqual(bool(errors), fails, (version, errors))

    def test_sensitive_wrapper_input_checked_against_floor(self):
        cmd = reference_example()
        cmd["xnat"][0]["external-inputs"][0]["sensitive"] = True
        report = checked(cmd, (1, 5, 9))
        self.assertTrue(
            any("external-input" in e and "sensitive" in e for e in report.errors)
        )

    def test_file_providing_input_must_be_mountable_type(self):
        cmd = reference_example()
        wrapper = cmd["xnat"][0]
        derived = wrapper["derived-inputs"][0]
        self.assertIn("provides-files-for-command-mount", derived)
        parent = next(
            i
            for i in wrapper["external-inputs"]
            if i["name"] == derived["derived-from-wrapper-input"]
        )
        parent["type"] = "Subject"
        parent["provides-files-for-command-mount"] = derived[
            "provides-files-for-command-mount"
        ]
        errors = [e for e in checked(cmd).errors if "can't provide files" in e]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Subject", errors[0])
        parent["type"] = "Session"
        self.assertEqual(
            [e for e in checked(cmd).errors if "can't provide files" in e], []
        )

    def test_cs_version_at_or_above_floors_is_clean(self):
        cmd = reference_example()
        cmd["inputs"][0]["sensitive"] = True
        handler = cmd["xnat"][0]["output-handlers"][0]
        handler["xsi-type"] = "x:y"
        for version in ("3.2.0", "3.9.1-INTERNAL"):
            report = checked(cmd, check_command.parse_version(version))
            self.assertEqual(report.errors, [], version)
        self.assertEqual(check_command.parse_version("3.9.1-INTERNAL"), (3, 9, 1))

    def test_needs_line_names_the_oldest_release(self):
        self.assertEqual(
            check_command.needs_line(set()),
            "Needs any Container Service release: no version-limited fields.",
        )
        cmd = reference_example()
        self.assertEqual(
            check_command.needs_line(checked(cmd).fields),
            "Needs Container Service 3.0.0 or later, for generic-resources, runtime, "
            "select-values, shm-size.",
        )
        cmd["xnat"][0]["output-handlers"][0]["xsi-type"] = "x:y"
        self.assertEqual(
            check_command.needs_line(checked(cmd).fields),
            "Needs Container Service 3.2.0 or later, for xsi-type.",
        )
        cmd["secrets"] = [{"source": {}, "destination": {}}]
        self.assertEqual(
            check_command.needs_line(checked(cmd).fields),
            "Needs Container Service 3.3.0 or later, for secrets.",
        )

    def gpu_warnings(self, mutate):
        cmd = reference_example()
        mutate(cmd)
        return "\n".join(checked(cmd).warnings)

    def test_runtime_without_gpu_resource_warns(self):
        warnings = self.gpu_warnings(lambda c: c.pop("generic-resources"))
        self.assertIn("Kubernetes will not schedule a GPU", warnings)

    def test_gpu_resource_without_runtime_warns(self):
        warnings = self.gpu_warnings(lambda c: c.pop("runtime"))
        self.assertIn("standalone Docker gives the container no GPU", warnings)

    def test_other_generic_resource_keys_warn(self):
        warnings = self.gpu_warnings(
            lambda c: c["generic-resources"].update({"NVIDIA-GPU": "1"})
        )
        self.assertIn("Kubernetes ignores them", warnings)

    def test_nvidia_visible_devices_warns(self):
        warnings = self.gpu_warnings(
            lambda c: c["environment-variables"].update(NVIDIA_VISIBLE_DEVICES="all")
        )
        self.assertIn("NVIDIA_VISIBLE_DEVICES; remove it", warnings)

    def test_gpus_field_warns(self):
        warnings = self.gpu_warnings(lambda c: c.update(gpus="all"))
        self.assertIn("no backend applies it", warnings)

    def test_resolve_matches_container_service(self):
        cmd = {
            "command-line": "run #FLAG# #NAME# #EMPTY#",
            "environment-variables": {
                "FLAG": "#FLAG#",
                "NAME": "#NAME#",
                "EMPTY": "#EMPTY#",
            },
            "inputs": [
                {
                    "name": "flag",
                    "type": "boolean",
                    "replacement-key": "#FLAG#",
                    "command-line-flag": "--flag",
                    "command-line-separator": "=",
                    "true-value": "yes",
                    "false-value": "no",
                },
                {
                    "name": "name",
                    "type": "string",
                    "replacement-key": "#NAME#",
                    "command-line-flag": "--name",
                },
                {
                    "name": "empty",
                    "type": "string",
                    "replacement-key": "#EMPTY#",
                    "command-line-flag": "--empty",
                },
            ],
        }
        line, env = check_command.resolve(cmd, {"flag": "true", "name": "a b"})
        self.assertEqual(line, "run --flag=yes --name a b ")
        self.assertEqual(env, {"FLAG": "yes", "NAME": "a b", "EMPTY": "#EMPTY#"})
        line, _ = check_command.resolve(cmd, {"flag": "false", "name": "", "empty": ""})
        self.assertEqual(line, "run --flag=no  ")


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class BuildScriptTest(unittest.TestCase):
    STUB = """#!/usr/bin/env bash
case "$1" in
build)
    for arg in "$@"; do
        case "$arg" in org.nrg.commands=*) printf '%s' "${arg#org.nrg.commands=}" > "$STUB_LABEL" ;; esac
    done ;;
image) if [ -n "${STUB_CORRUPT:-}" ]; then echo '{"corrupt":true}'; else cat "$STUB_LABEL"; fi ;;
esac
"""

    def run_build(
        self, command_json, image="registry.example.org/lab/tool:1.0.0", **extra_env
    ):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "build.sh").write_text((SKILL / "templates/build.sh").read_text())
            (tmp / "command.json").write_text(json.dumps(command_json))
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            docker = bin_dir / "docker"
            docker.write_text(self.STUB)
            docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
            env = dict(
                os.environ,
                PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                STUB_LABEL=str(tmp / "label"),
                **extra_env,
            )
            result = subprocess.run(
                ["bash", str(tmp / "build.sh"), image],
                env=env,
                capture_output=True,
                text=True,
            )
            label = tmp / "label"
            return result, json.loads(label.read_text()) if label.exists() else None

    def check_shape(self, wrap):
        command = {"name": "tool", "image": "registry.example.org/lab/tool:1.0.0"}
        result, label = self.run_build(wrap(command))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "OK: registry.example.org/lab/tool:1.0.0 carries command.json",
            result.stdout,
        )
        self.assertEqual(label, [command])

    def test_object_command_json_is_labelled_as_array(self):
        self.check_shape(lambda c: c)

    def test_array_command_json_is_not_nested(self):
        self.check_shape(lambda c: [c])

    def test_image_mismatch_exits_before_building(self):
        good = {"name": "a", "image": "registry.example.org/lab/tool:1.0.0"}
        bad = {"name": "b", "image": "registry.example.org/lab/other:2.0.0"}
        for label, command_json in {
            "single": bad,
            "second command": [good, bad],
            "first command": [bad, good],
        }.items():
            with self.subTest(label):
                result, built = self.run_build(command_json)
                self.assertEqual(result.returncode, 1)
                self.assertIn("registry.example.org/lab/other:2.0.0", result.stderr)
                self.assertIsNone(built)

    def test_label_that_differs_on_read_back_fails(self):
        command = {"name": "tool", "image": "registry.example.org/lab/tool:1.0.0"}
        result, _ = self.run_build(command, STUB_CORRUPT="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("differs from command.json", result.stderr)
        self.assertNotIn("OK:", result.stdout)


class NotebookDigestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "nb.ipynb"
        cells = [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": "Case list MARKDOWN_SECRET",
            },
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": 1,
                "source": [
                    "import xnat, requests\n",
                    "for x in items:\n",
                    "    s = xnat.connect(host)\n",
                    "    requests.get(url, auth=(u, p))\n",
                ],
                "outputs": [
                    {
                        "output_type": "stream",
                        "name": "stdout",
                        "text": "OUTPUT_SECRET\n",
                    }
                ],
            },
        ]
        self.path.write_text(
            json.dumps(notebook(cells, metadata={"kernelspec": {"name": "python3"}}))
        )

    def tearDown(self):
        self.tmp.cleanup()

    def digest(self, code_only=False):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            notebook_digest.main(str(self.path), code_only)
        return buffer.getvalue()

    def test_outputs_never_printed(self):
        text = self.digest()
        self.assertNotIn("OUTPUT_SECRET", text)
        self.assertIn("outputs in 1 cells", text)
        self.assertIn("MARKDOWN_SECRET", text)
        self.assertNotIn("MARKDOWN_SECRET", self.digest(code_only=True))

    def test_session_hazards_flagged(self):
        text = self.digest()
        self.assertIn("per-call basic auth", text)
        self.assertIn("indented: inside a loop", text)
        self.assertIn(
            "xnat.connect calls: 1, in `with`: 0, `.disconnect()` calls: 0", text
        )

    def write(self, cells):
        self.path.write_text(json.dumps(notebook(cells)))

    def test_literal_credentials_masked_names_kept(self):
        # Synthetic values only.
        code = (
            'password = "SyntheticPw-1"\n'
            "HF_TOKEN = 'hf_" + "A" * 34 + "'\n"
            'os.environ["HF_TOKEN"] = "SyntheticTok-2"\n'
            'cfg = {"api_key": "SyntheticKey-3"}\n'
            'requests.get(url, auth=("alice", "SyntheticPw-4"))\n'
            "!curl -u alice:SyntheticPw-5 https://xnat.example.org/data/projects\n"
            'key = "AKIAABCDEFGHIJKLMNOP"\n'
        )
        self.write(
            [
                {"cell_type": "code", "metadata": {}, "source": code, "outputs": []},
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": 'token = "SyntheticTok-6"',
                },
            ]
        )
        text = self.digest()
        for secret in (
            "SyntheticPw-1",
            "hf_" + "A" * 34,
            "SyntheticTok-2",
            "SyntheticKey-3",
            "SyntheticPw-4",
            "SyntheticPw-5",
            "AKIAABCDEFGHIJKLMNOP",
            "SyntheticTok-6",
        ):
            self.assertNotIn(secret, text)
        for kept in (
            'password = "<redacted>"',
            "HF_TOKEN = '<redacted>'",
            'os.environ["HF_TOKEN"] = "<redacted>"',
            '{"api_key": "<redacted>"}',
            'auth=("alice", "<redacted>")',
            "-u alice:<redacted> https://xnat.example.org/data/projects",
            'key = "<redacted>"',
            'token = "<redacted>"',
        ):
            self.assertIn(kept, text)
        self.assertIn("literal credential values masked: 8", text)
        self.assertIn("literal credential, value masked", text)
        code_only = self.digest(code_only=True)
        self.assertIn("literal credential values masked: 7", code_only)
        self.assertNotIn("SyntheticTok-6", code_only)

    def test_mask_covers_common_forms_and_spares_lookalikes(self):
        # Synthetic values only.
        masked = (
            'os.environ["XNAT_PASS"] = "Pw-1"',
            "%env XNAT_PASS=Pw-1",
            "!export TOKEN=Pw-1",
            'auth=(user, "Pw-1")',
            'password: str = "Pw-1"',
            'password = "it\'s-Pw-1"',
            'xnat.connect("https://alice:Pw-1@xnat.example.org")',
            'HTTPBasicAuth("alice", "Pw-1")',
            'xnat.connect(host, "alice", "Pw-1")',
            "!curl -ualice:Pw-1 https://x",
            'headers = {"Authorization": "Bearer Pw-1-abcdef"}',
            'xnatPassword = "Pw-1"',
        )
        for line in masked:
            with self.subTest(line):
                text, count = notebook_digest.mask(line)
                self.assertEqual(count, 1)
                self.assertNotIn("Pw-1", text)
        spared = (
            'tokenizer = "bert-base-uncased"',
            'token_url = "https://x/tokens/issue"',
            'max_tokens = "512"',
            'secret_name = "db"',
            'password_file = "/run/x"',
            "!pip install --user git+https://github.com/org/repo",
            'bypass = "yes"',
            'url = "http://host:8080/path"',
            '!curl -u "$XNAT_USER:$XNAT_PASS" https://x',
            "%env TOKENIZERS_PARALLELISM=false",
            'token = f"Bearer {tok}"',
        )
        for line in spared:
            with self.subTest(line):
                self.assertEqual(notebook_digest.mask(line), (line, 0))

    def test_mask_covers_basic_headers_session_ids_and_getenv_defaults(self):
        # Synthetic values only: base64 of "synthetic:Pw-1", and a made-up session ID.
        basic, session = "c3ludGhldGljOlB3LTE=", "0123456789ABCDEF0123456789ABCDEF"
        masked = {
            f'headers = {{"Authorization": "Basic {basic}"}}': basic,
            f'!curl -H "Authorization: Basic {basic}" https://x': basic,
            f'cookies = {{"JSESSIONID": "{session}"}}': session,
            f'!curl -b "JSESSIONID={session}" https://x': session,
            'p = os.getenv("XNAT_PASS", "Pw-1")': "Pw-1",
            "t = os.environ.get('HF_TOKEN', 'Pw-1')": "Pw-1",
        }
        for line, secret in masked.items():
            with self.subTest(line):
                text, count = notebook_digest.mask(line)
                self.assertEqual(count, 1)
                self.assertNotIn(secret, text)
        spared = (
            "# Basic authentication",
            'p = os.getenv("XNAT_PASS")',
            'os.getenv("TOKENIZERS_PARALLELISM", "false")',
            'os.environ.get("MAX_TOKENS", "512")',
        )
        for line in spared:
            with self.subTest(line):
                self.assertEqual(notebook_digest.mask(line), (line, 0))

    def test_imports_found_after_comments_and_semicolons(self):
        code = (
            "import cv2  # opencv\n"
            "import torch; import timm\n"
            "from h5py import File  # features\n"
            "x = 1  # import notreal\n"
        )
        self.write([{"cell_type": "code", "metadata": {}, "source": code}])
        self.assertIn("- top-level imports: cv2, h5py, timm, torch\n", self.digest())

    def test_data_uri_pattern_matches_clean_notebook(self):
        self.assertEqual(
            notebook_digest.DATA_URI.pattern, clean_notebook.DATA_URI.pattern
        )

    def test_code_and_markdown_printed_exactly_as_written(self):
        code = (
            "def f(x):\n"
            "\tif x > 0:  # tab indent, trailing comment\n"
            '        return f"{x!r:>10} {{literal}} \\n"\n'
            "s = 'single \" double \\' escaped'\n"
            'name = "Ünïcødé — ✓"\n'
            "long = '" + "x" * 200 + "'\n"
            "%time sum(range(10))\n"
            "!echo $HOME | grep -E '^/h' > /tmp/out.txt\n"
            "doc = '''triple\n"
            "  quoted ``` fence'''\n"
            "\n"
            "    \n"
            "y = [1, 2,\n"
            "     3]  # continuation"
        )
        markdown = "# Title\n\n- item with `code` and $math$\n\n| a | b |\n|---|---|"
        self.write(
            [
                {"cell_type": "markdown", "metadata": {}, "source": markdown},
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": code.splitlines(keepends=True),
                    "outputs": [],
                },
            ]
        )
        text = self.digest()
        self.assertIn("literal credential values masked: 0", text)
        code_block = text.split("### Cell 2 [code]\n```python\n", 1)[1]
        self.assertTrue(code_block.startswith(code.rstrip() + "\n```\n"))
        md_block = text.split("### Cell 1 [markdown]\n```\n", 1)[1]
        self.assertTrue(md_block.startswith(markdown + "\n```\n"))
        for line in code.splitlines():
            if line.strip():
                self.assertIn(line, text)

    def test_attachments_data_uris_and_all_output_types_never_printed(self):
        self.write(
            [
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": "Figure ![x](data:image/png;base64,QUJDRA==) after",
                    "attachments": {"a.png": {"image/png": "ATTACHMENT_SECRET"}},
                },
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": "print(1)",
                    "outputs": [
                        {
                            "output_type": "stream",
                            "name": "stderr",
                            "text": "STDERR_SECRET",
                        },
                        {
                            "output_type": "execute_result",
                            "data": {"text/plain": "RESULT_SECRET"},
                            "metadata": {},
                        },
                        {
                            "output_type": "display_data",
                            "data": {"image/png": "IMAGE_SECRET"},
                            "metadata": {},
                        },
                        {
                            "output_type": "error",
                            "ename": "E",
                            "evalue": "ERROR_SECRET",
                            "traceback": ["TRACE_SECRET"],
                        },
                    ],
                },
            ]
        )
        text = self.digest()
        for secret in (
            "ATTACHMENT_SECRET",
            "QUJDRA==",
            "STDERR_SECRET",
            "RESULT_SECRET",
            "IMAGE_SECRET",
            "ERROR_SECRET",
            "TRACE_SECRET",
        ):
            self.assertNotIn(secret, text)
        self.assertIn("Figure ![x](data:(removed)) after", text)
        self.assertIn("outputs in 1 cells, attachments in 1 cells", text)
        self.assertIn("print(1)", text)


class CleanNotebookTest(unittest.TestCase):
    def test_strips_outputs_and_state_keeps_code(self):
        sources = [["import os\n", "print(os.name)\n"], "x = 1"]
        nb = notebook(
            metadata={
                "kernelspec": {"name": "python3"},
                "widgets": {"state": "WIDGET_SECRET"},
            },
            cells=[
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": ["Notes\n", "![i](data:image/png;base64,QUJD/+=)\n"],
                    "attachments": {"a.png": {"image/png": "ATTACH_SECRET"}},
                },
                {
                    "cell_type": "code",
                    "metadata": {},
                    "execution_count": 3,
                    "source": sources[0],
                    "outputs": [
                        {
                            "output_type": "stream",
                            "name": "stdout",
                            "text": "OUTPUT_SECRET",
                        }
                    ],
                },
                {
                    "cell_type": "code",
                    "metadata": {},
                    "execution_count": 4,
                    "source": sources[1],
                    "outputs": [
                        {
                            "output_type": "display_data",
                            "data": {"text/plain": "OUTPUT_SECRET2"},
                        }
                    ],
                },
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "in.ipynb", Path(tmp) / "out.ipynb"
            src.write_text(json.dumps(nb))
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                clean_notebook.main(str(src), str(dest))
            raw = dest.read_text()
            printed = buffer.getvalue()
        for secret in ("OUTPUT_SECRET", "ATTACH_SECRET", "WIDGET_SECRET", "QUJD"):
            self.assertNotIn(secret, raw)
            self.assertNotIn(secret, printed)
        out = json.loads(raw)
        self.assertNotIn("widgets", out["metadata"])
        self.assertEqual(out["metadata"]["kernelspec"], {"name": "python3"})
        md, *code = out["cells"]
        self.assertNotIn("attachments", md)
        self.assertIn("data:(removed)", "".join(md["source"]))
        self.assertTrue("".join(md["source"]).startswith("Notes\n"))
        for cell, source in zip(code, sources):
            self.assertEqual(cell["source"], source)
            self.assertEqual(cell["outputs"], [])
            self.assertIsNone(cell["execution_count"])
        self.assertIn("outputs 2", printed)
        self.assertIn("attachments 1", printed)
        self.assertIn("data URIs 1", printed)

    def clean_file(self, nb, in_place=False):
        """Run main on `nb`; return (exit message or None, dest text or None)."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.ipynb"
            dest = src if in_place else Path(tmp) / "out.ipynb"
            src.write_text(json.dumps(nb))
            message = None
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    clean_notebook.main(str(src), str(dest))
                except SystemExit as exc:
                    message = str(exc.code)
            text = dest.read_text() if dest.exists() else None
        return message, text

    def md_source(self, source, cell_type="markdown"):
        message, text = self.clean_file(
            notebook([{"cell_type": cell_type, "metadata": {}, "source": source}])
        )
        self.assertIsNone(message)
        return json.loads(text)["cells"][0]["source"]

    def test_help_exits_zero(self):
        done = subprocess.run(
            [sys.executable, "-B", str(SKILL / "scripts/clean_notebook.py"), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.returncode, 0)
        self.assertIn("IN.ipynb", done.stdout)
        self.assertIn("OUT.ipynb", done.stdout)

    def test_refuses_what_is_not_a_v4_notebook(self):
        refused = {
            "nbformat 3": ({"nbformat": 3, "worksheets": [], "cells": []}, "nbconvert"),
            "no nbformat": ({"cells": []}, "nbconvert"),
            "array": ([1, 2], "not a notebook"),
            "no cells": ({"nbformat": 4}, "cells"),
            "cells not a list": ({"nbformat": 4, "cells": {}}, "cells"),
        }
        for label, (nb, expect) in refused.items():
            with self.subTest(label):
                message, text = self.clean_file(nb)
                self.assertIn(expect, message)
                self.assertIsNone(text)
        message, _ = self.clean_file({"nbformat": 3, "cells": []})
        self.assertIn("jupyter nbconvert --to notebook --nbformat 4", message)

    def test_removes_data_uris_in_raw_and_markdown_cells(self):
        uri = "data:image/png;base64,QUJD"
        self.assertEqual(self.md_source(f"x {uri}", "raw"), "x data:(removed)")
        self.assertEqual(
            self.md_source([f"{uri}\n", "end"], "raw"), ["data:(removed)\n", "end"]
        )

    def test_removes_uri_with_params_and_non_base64_forms(self):
        for uri in (
            "data:image/svg+xml;charset=utf-8;base64,QUJD",
            "data:image/png,%89PNG",
            "data:text/plain;name=a.txt;base64,QUJD==",
        ):
            with self.subTest(uri):
                self.assertEqual(self.md_source(f"a {uri} b"), "a data:(removed) b")

    def test_prose_after_uri_is_kept(self):
        source = "![i](data:image/png;base64,QUJD) and more text.\nNext line"
        self.assertEqual(
            self.md_source(source),
            "![i](data:(removed)) and more text.\nNext line",
        )
        self.assertEqual(
            self.md_source('<img src="data:image/png;base64,QUJD"> tail'),
            '<img src="data:(removed)"> tail',
        )

    def test_quoted_uri_removed_to_its_closing_quote(self):
        self.assertEqual(
            self.md_source('<img src="data:image/png;base64,QUJD\nRUZH"> tail'),
            '<img src="data:(removed)"> tail',
        )
        self.assertEqual(
            self.md_source("<img src='data:image/svg+xml,<svg width=\"1\">'> t"),
            "<img src='data:(removed)'> t",
        )

    def test_run_metadata_removed(self):
        nb = notebook(
            [
                {
                    "cell_type": "code",
                    "metadata": {
                        "tags": ["parameters"],
                        "papermill": {"duration": 1},
                        "execution": {"iopub.execute_input": "t"},
                    },
                    "source": "x = 1",
                    "outputs": [],
                }
            ],
            metadata={"kernelspec": {}, "papermill": {"parameters": {"label": "S1"}}},
        )
        message, text = self.clean_file(nb)
        self.assertIsNone(message)
        out = json.loads(text)
        self.assertNotIn("papermill", out["metadata"])
        self.assertEqual(out["cells"][0]["metadata"], {"tags": ["parameters"]})

    def test_list_source_splits_only_on_newlines(self):
        source = ["a\x0cb\u2028c\n", "d\n", "e"]
        self.assertEqual(self.md_source(source), source)
        self.assertEqual(
            self.md_source(["x data:image/png,QQ\x0b\n", "y"]),
            ["x data:(removed)\x0b\n", "y"],
        )

    def test_null_outputs_and_in_place_cleaning(self):
        nb = notebook(
            [
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": "x = 1",
                    "outputs": None,
                    "execution_count": 2,
                },
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": "y",
                    "outputs": [{"output_type": "stream", "text": "SECRET"}],
                    "execution_count": 3,
                },
            ]
        )
        message, text = self.clean_file(nb, in_place=True)
        self.assertIsNone(message)
        self.assertNotIn("SECRET", text)
        for cell in json.loads(text)["cells"]:
            self.assertEqual(cell["outputs"], [])
            self.assertIsNone(cell["execution_count"])


class CaptureEnvTest(unittest.TestCase):
    def test_scrub_url(self):
        self.assertEqual(
            capture_env.scrub_url("https://user:tok@github.com/o/r.git"),
            "https://github.com/o/r.git",
        )

    def test_packages_lists_this_interpreter(self):
        packages, _, _ = capture_env.packages()
        self.assertTrue(all("==" in p for p in packages))

    def test_report_outside_a_kernel_records_the_interpreter(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run(
                [sys.executable, str(SKILL / "scripts/capture_env.py")],
                cwd=tmp,
                capture_output=True,
                text=True,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            report = json.loads(Path(tmp, "env-report.json").read_text())
        self.assertNotIn("kernel_name", report)
        self.assertEqual(report["python"]["executable"], sys.executable)
        self.assertIn("%run", done.stdout)

    def test_local_only_commit_has_no_remote_branches(self):
        with tempfile.TemporaryDirectory() as repo:
            git = [
                "git",
                "-C",
                repo,
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.org",
            ]
            subprocess.run(["git", "init", "-q", repo], check=True)
            Path(repo, "f").write_text("x")
            subprocess.run(git + ["add", "f"], check=True)
            subprocess.run(git + ["commit", "-qm", "c"], check=True)
            info = capture_env.git_info(repo)
        self.assertEqual(info["on_remote_branches"], [])
        self.assertFalse(info["dirty"])


class RunBatchTest(unittest.TestCase):
    def test_empty_input_returns_2_without_calling_the_tool(self):
        run_batch = load("templates/run_batch.py")
        with tempfile.TemporaryDirectory() as tmp:
            run_batch.INPUT_DIR = Path(tmp)
            run_batch.OUTPUT_DIR = Path(tmp) / "out"
            run_batch.run_tool = lambda *a: self.fail("tool called")
            with self.assertLogs("run", "ERROR"):
                self.assertEqual(run_batch.main(), 2)

    def test_policy_from_exit_code_and_failed_items(self):
        # (tool exit code, failed items) -> container exit code
        cases = {
            (0, ()): 0,
            (0, ("b.dat",)): 0,  # tool exit 0 but one item failed: list it
            (0, ("a.dat", "b.dat")): 1,  # tool exit 0 but every item failed
            (1, ("b.dat",)): 0,  # some items failed: list them, upload the rest
            (1, ("a.dat", "b.dat")): 1,  # nothing succeeded
            (1, ()): 1,  # the tool failed and no item can be blamed
        }
        for (code, failed), expected in cases.items():
            run_batch = load("templates/run_batch.py")
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                (tmp / "in").mkdir()
                for name in ("a.dat", "b.dat"):
                    (tmp / "in" / name).write_bytes(b"")
                run_batch.INPUT_DIR, run_batch.OUTPUT_DIR = tmp / "in", tmp / "out"
                run_batch.INPUT_EXTENSIONS = {".dat"}
                run_batch.run_tool = lambda *a, code=code: code
                run_batch.failed_items = lambda *a, failed=failed: list(failed)
                with self.assertLogs("run", "INFO"):
                    self.assertEqual(run_batch.main(), expected, (code, failed))
                listed = tmp / "out" / "failures.txt"
                self.assertEqual(listed.exists(), bool(failed), (code, failed))


class XnatXmlTest(unittest.TestCase):
    def test_dynamic_type_assessor_lets_xnat_assign_the_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.xml"
            xnat_xml.write_assessor(
                path,
                session_id="E1",
                project="P",
                label="S_T",
                element="TridentResult",
                prefix="trident",
                namespace="http://xnat.org/trident",
                custom_fields={"form-uuid": {"slides": 2}},
            )
            root = ET.parse(path).getroot()
        ns = "{http://nrg.wustl.edu/xnat}"
        self.assertEqual(root.tag, "{http://xnat.org/trident}TridentResult")
        self.assertEqual(
            (root.get("ID"), root.get("project"), root.get("label")), ("", "P", "S_T")
        )
        self.assertEqual(
            [c.tag[len(ns) :] for c in root],
            ["date", "custom_fields", "imageSession_ID"],
        )
        self.assertEqual(
            json.loads(root.find(ns + "custom_fields").text),
            {"form-uuid": {"slides": 2}},
        )

    def test_custom_fields_take_numpy_values(self):
        class Scalar:  # stands in for a NumPy scalar or array; tests use no NumPy
            def __init__(self, value):
                self.value = value

            def tolist(self):
                return self.value

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.xml"
            xnat_xml.write_assessor(
                path,
                session_id="E1",
                project="P",
                label="S_T",
                element="TridentResult",
                custom_fields={
                    "f": {"tiles": Scalar(18), "shape": Scalar([18, 768])},
                    "when": datetime.date(2026, 1, 2),
                },
            )
            root = ET.parse(path).getroot()
        self.assertEqual(
            json.loads(root.find("{http://nrg.wustl.edu/xnat}custom_fields").text),
            {"f": {"tiles": 18, "shape": [18, 768]}, "when": "2026-01-02"},
        )

    def test_qc_assessor_element_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.xml"
            xnat_xml.write_assessor(
                path,
                assessor_id="XNAT_E00042",
                session_id="E1",
                project="P",
                label="S_QC",
                element="QCManualAssessment",
                type_elements=[("pass", "1")],
                fields={"slides": 2},
            )
            root = ET.parse(path).getroot()
        ns = "{http://nrg.wustl.edu/xnat}"
        self.assertEqual(root.get("ID"), "XNAT_E00042")
        self.assertEqual(
            [c.tag[len(ns) :] for c in root],
            ["date", "fields", "imageSession_ID", "pass"],
        )

    def test_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.xml"
            xnat_xml.write_scan(
                path,
                session_id="E1",
                scan_id="9001",
                scan_type="T",
                series_description="d",
                element="SMScan",
            )
            root = ET.parse(path).getroot()
        ns = "{http://nrg.wustl.edu/xnat}"
        self.assertEqual((root.tag, root.get("ID")), (ns + "SMScan", "9001"))
        self.assertEqual(
            [c.tag[len(ns) :] for c in root], ["image_session_ID", "series_description"]
        )


if __name__ == "__main__":
    sys.exit(unittest.main())
