"""smoke-test must not fail on a slow datastore compaction, a stuck step or one failed download."""

import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SMOKE_TEST = yaml.safe_load((ROOT / ".github/workflows/ci.yaml").read_text())["jobs"][
    "smoke-test"
]
JOURNAL = """\
Dec 08 22:01:02.100000 runner k3s[9]: level=info msg="COMPACT compactRev=5000 targetCompactRev=6000 currentRev=22193"
Dec 08 22:01:05.200000 runner k3s[9]: level=info msg="Slow SQL: INSERT INTO kine(name) SELECT '/registry/secrets/a'"
Dec 08 22:01:07.300000 runner k3s[9]: level=fatal msg="Transaction commit failed: sql: transaction has already been committed or rolled back"
Dec 08 22:01:07.400000 runner systemd[1]: k3s.service: Main process exited, code=exited, status=1/FAILURE
"""


def test_the_ci_cluster_gets_no_compaction_requests():
    inventory = yaml.safe_load(
        (ROOT / ".github/ci_resources/inventory.yaml").read_text()
    )
    args = inventory["k3s_cluster"]["vars"]["k3s_extra_args"].split()
    assert "--kube-apiserver-arg=etcd-compaction-interval=0" in args


def test_smoke_test_has_a_time_limit():
    assert SMOKE_TEST["timeout-minutes"] == 60


def run_debug_step(tmp_path, journal, failing="no command"):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (tmp_path / "journal").write_text(journal)
    sudo = fake_bin / "sudo"
    sudo.write_text(
        "#!/bin/sh\n"
        f'case "$*" in *"{failing}"*) exit 1 ;; esac\n'
        'case "$*" in\n'
        f'  *"journalctl -u k3s"*) cat "{tmp_path}/journal" ;;\n'
        '  *"systemctl show k3s"*) echo NRestarts=1 ;;\n'
        "esac\n"
    )
    sudo.chmod(0o755)
    step = next(s for s in SMOKE_TEST["steps"] if s.get("name") == "Debug - pod status")
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )


def test_the_debug_step_shows_why_k3s_exited(tmp_path):
    result = run_debug_step(tmp_path, JOURNAL)
    assert result.returncode == 0, result.stderr
    assert "NRestarts=1" in result.stdout
    assert "COMPACT compactRev=5000" in result.stdout
    assert "Transaction commit failed" in result.stdout
    assert "Main process exited" in result.stdout
    assert "Slow SQL lines in the k3s journal: 1" in result.stdout
    assert "INSERT INTO" not in result.stdout


def test_the_debug_step_passes_when_the_journal_has_nothing_to_show(tmp_path):
    result = run_debug_step(tmp_path, "")
    assert result.returncode == 0, result.stderr
    assert "Slow SQL lines in the k3s journal: 0" in result.stdout


def test_the_debug_step_shows_k3s_when_the_api_server_is_down(tmp_path):
    result = run_debug_step(tmp_path, JOURNAL, failing="kubectl")
    assert "Transaction commit failed" in result.stdout


def test_the_debug_step_does_not_count_a_journal_it_could_not_read(tmp_path):
    result = run_debug_step(tmp_path, JOURNAL, failing="journalctl -u k3s")
    assert result.returncode == 0, result.stderr
    assert "Slow SQL lines in the k3s journal: unknown" in result.stdout


def find_task(tasks, name):
    for task in tasks:
        if task.get("name") == name:
            return task
        found = find_task(task.get("block", []), name)
        if found:
            return found
    return None


@pytest.mark.parametrize(
    "path, name",
    [
        (
            "keycloak/tasks/deploy.yaml",
            "Read the Keycloak Operator release's file list",
        ),
        ("keycloak/tasks/deploy.yaml", "Apply Keycloak CRDs"),
        ("keycloak/tasks/deploy.yaml", "Apply Keycloak Operator"),
        ("k3s/tasks/server.yaml", "Install k3s server"),
        (
            "k3s/tasks/prepare_k3s_binaries.yaml",
            "Download K3s installation script (online mode)",
        ),
        (
            "scout_common/tasks/ensure_packages.yaml",
            "Install {{ package_type }} packages",
        ),
    ],
)
def test_a_download_is_tried_again(path, name):
    tasks = yaml.safe_load((ROOT / "ansible/roles" / path).read_text())
    task = find_task(tasks, name)
    assert task["until"]
    assert (task["retries"], task["delay"]) == (3, 15)
