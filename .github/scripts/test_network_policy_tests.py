"""The NetworkPolicy test script must report every check, also one whose pod left no result."""

import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tests/network/network-policy-tests.sh"
ALLOWED = "trino-apps-labelled"
BLOCKED = "trino-apps-unlabelled"

# Answers as kubectl v1.37 gives them: `run` without --attach prints only the
# pod's creation, `wait` exits 1 at its timeout, and `logs` holds what the
# container printed.
FAKE_KUBECTL = """#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_KUBECTL_CALLS"], "a") as calls:
    calls.write(" ".join(args) + "\\n")
with open(os.environ["FAKE_KUBECTL_PODS"]) as f:
    pods = json.load(f)
verb, name = args[0], args[1].removeprefix("pod/")
pod = pods.get(name, {})
if verb == "run":
    if pod.get("exists"):
        sys.exit(f'Error from server (AlreadyExists): pods "{name}" already exists')
    print(f"pod/{name} created")
elif verb == "wait":
    if pod.get("running"):
        sys.exit(f"error: timed out waiting for the condition on pods/{name}")
    print(f"pod/{name} condition met")
elif verb == "logs":
    print(pod.get("log", ""))
"""


def run_script(tmp_path, pods, include="trino-apps"):
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    (tmp_path / "pods.json").write_text(json.dumps(pods))
    result = subprocess.run(
        ["bash", str(SCRIPT), "--include", include],
        env={
            **os.environ,
            "KUBECTL": str(kubectl),
            "FAKE_KUBECTL_CALLS": str(calls),
            "FAKE_KUBECTL_PODS": str(tmp_path / "pods.json"),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
    return result.returncode, output, calls.read_text().splitlines()


def test_each_result_is_read_from_the_log_of_the_ended_pod(tmp_path):
    code, output, calls = run_script(
        tmp_path, {ALLOWED: {"log": "RESULT=200"}, BLOCKED: {"log": "RESULT=000"}}
    )
    assert code == 0, output
    assert f"PASS {ALLOWED} (got RESULT=200)" in output
    assert f"PASS {BLOCKED} (got RESULT=000)" in output
    for name in (ALLOWED, BLOCKED):
        ours = [c for c in calls if re.search(rf"^(run|wait|logs) (pod/)?{name} ", c)]
        assert [c.split()[0] for c in ours] == ["run", "wait", "logs"]
        assert any(c.startswith(f"delete pod {name} ") for c in calls)


def test_a_missing_result_fails_the_check_by_name(tmp_path):
    code, output, _ = run_script(
        tmp_path, {ALLOWED: {"log": ""}, BLOCKED: {"log": "RESULT=000"}}
    )
    assert code == 1
    assert f"FAIL {ALLOWED} (got RESULT=no-result, expected RESULT=200)" in output
    assert f"PASS {BLOCKED} (got RESULT=000)" in output
    assert f"Failed tests: {ALLOWED}" in output


def test_a_wrong_result_fails_the_check_with_both_codes(tmp_path):
    code, output, _ = run_script(
        tmp_path, {ALLOWED: {"log": "RESULT=000"}, BLOCKED: {"log": "RESULT=000"}}
    )
    assert code == 1
    assert f"FAIL {ALLOWED} (got RESULT=000, expected RESULT=200)" in output


def test_a_pod_that_never_ends_fails_the_check_with_the_wait_error(tmp_path):
    code, output, _ = run_script(
        tmp_path, {ALLOWED: {"running": True}, BLOCKED: {"log": "RESULT=000"}}
    )
    assert code == 1
    assert f"FAIL {ALLOWED} (got RESULT=no-result, expected RESULT=200)" in output
    assert f"timed out waiting for the condition on pods/{ALLOWED}" in output


def test_a_pod_the_script_did_not_create_is_not_read(tmp_path):
    code, output, calls = run_script(
        tmp_path,
        {
            ALLOWED: {"exists": True, "log": "RESULT=200"},
            BLOCKED: {"log": "RESULT=000"},
        },
    )
    assert code == 1
    assert f"FAIL {ALLOWED} (got RESULT=no-result, expected RESULT=200)" in output
    assert f'pods "{ALLOWED}" already exists' in output
    assert not [c for c in calls if re.search(rf"^(wait|logs) (pod/)?{ALLOWED} ", c)]
    assert any(c.startswith(f"delete pod {ALLOWED} ") for c in calls)


def test_a_denied_egress_from_a_new_pod_is_checked_after_its_policies_apply(tmp_path):
    _, _, calls = run_script(tmp_path, {}, include="staging-guard")
    runs = {c.split()[1]: c for c in calls if c.startswith("run ")}
    assert "guard-scout-core" in runs and "guard-kube-system" in runs
    assert "sleep 15" in runs["guard-scout-core"]
    assert "sleep 15" in runs["guard-core-3131"]
    assert "sleep 0" in runs["guard-core-elsewhere"]
