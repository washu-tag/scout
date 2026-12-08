"""Tests for the xnat-notebook-to-container skill's scripts and templates. Standard library
only; synthetic data only. They live outside the skill so they aren't mounted into notebooks.

    python3 -B -m unittest discover -s scout-knowledge/tests -v
"""

import contextlib
import importlib.util
import io
import json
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
capture_env = load("scripts/capture_env.py")
xnat_xml = load("templates/xnat_xml.py")


def reference_example():
    text = (SKILL / "references/command-json.md").read_text()
    return json.loads(
        text.split("## Minimal session wrapper example")[1]
        .split("```json")[1]
        .split("```")[0]
    )


def checked(cmd):
    report = check_command.Report()
    check_command.check(cmd, report)
    return report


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

    def test_resolve_matches_container_service(self):
        cmd = {
            "command-line": "run #FLAG# #NAME# #EMPTY#",
            "environment-variables": {"FLAG": "#FLAG#", "NAME": "#NAME#"},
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
        self.assertEqual(line, "run --flag=yes --name a b #EMPTY#")
        self.assertEqual(env, {"FLAG": "yes", "NAME": "a b"})
        line, _ = check_command.resolve(cmd, {"flag": "false", "name": "", "empty": ""})
        self.assertEqual(line, "run --flag=no  ")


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
            json.dumps(
                {
                    "nbformat": 4,
                    "nbformat_minor": 5,
                    "cells": cells,
                    "metadata": {"kernelspec": {"name": "python3"}},
                }
            )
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


class CaptureEnvTest(unittest.TestCase):
    def test_scrub_url(self):
        self.assertEqual(
            capture_env.scrub_url("https://user:tok@github.com/o/r.git"),
            "https://github.com/o/r.git",
        )

    def test_packages_lists_this_interpreter(self):
        packages, _, _ = capture_env.packages()
        self.assertTrue(all("==" in p for p in packages))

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
