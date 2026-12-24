"""The debug step of smoke-test shows why k3s exited, also when the API server is down."""

import os
from pathlib import Path
import re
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


def side(name):
    return next(
        s for s in SMOKE_TEST["strategy"]["matrix"]["include"] if s["side"] == name
    )


def step(name):
    return next(s["run"] for s in SMOKE_TEST["steps"] if s.get("name") == name)


def test_the_two_user_spec_runs_with_clearing_on():
    inventory = yaml.safe_load(
        (ROOT / ".github/ci_resources/inventory.yaml").read_text()
    )
    assert inventory["k3s_cluster"]["vars"]["launchpad_clear_app_logins"] is True
    assert "app-login-follows-sign-in.spec.ts" in step("Auth playwright tests")


def test_only_the_side_with_jupyterhub_clears_it():
    """A hub that a side does not install would fail to clear at every sign-in."""
    assert "jupyter" not in side("analytics")["playbooks"]
    assert (
        'if [ "$SIDE" = analytics ]; then\n'
        "  yq -i '.k3s_cluster.vars.launchpad_jupyter_hubs = []'"
    ) in step("Prepare inventory.yaml")


def test_the_browser_tests_can_reach_their_users_notebook_hosts():
    users = side("notebooks")["notebook_users"].split(",")
    helper = (ROOT / "tests/auth/helpers/two-users.ts").read_text()
    assert set(re.findall(r"'(app-login-[a-z]+)'", helper)) < set(users)
    playwright = next(
        s for s in SMOKE_TEST["steps"] if s.get("name") == "Auth playwright tests"
    )
    assert playwright["env"]["AUTHORIZED_USER_USERNAME"] in users


def tiles(name):
    """Subdomains of the launchpad tiles on a side: the chart's own, and one per installed role."""
    chip = re.compile(r"link: \{ subdomain: ([a-z-]+)")
    found = set(
        chip.findall(
            (ROOT / "helm/launchpad/templates/configmap-catalog.yaml").read_text()
        )
    )
    for playbook in re.split(r"[ +]", side(name)["playbooks"]):
        text = (ROOT / "ansible/playbooks" / f"{playbook}.yaml").read_text()
        for role in re.findall(r"role: ([a-z0-9_-]+)", text):
            for tasks in (ROOT / "ansible/roles" / role / "tasks").glob("*.yaml"):
                found |= set(chip.findall(tasks.read_text()))
    return found


def hosts_file(tmp_path, name):
    """What the smoke test appends to /etc/hosts on a side."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool in ("mkdir", "openssl"):
        (fake_bin / tool).write_text("#!/bin/sh\n")
    (fake_bin / "sudo").write_text(
        f'#!/bin/sh\ncase "$1" in tee) cat >"{tmp_path}/hosts" ;; esac\n'
    )
    for tool in fake_bin.iterdir():
        tool.chmod(0o755)
    matrix = side(name)
    hosts = next(s for s in SMOKE_TEST["steps"] if "/etc/hosts" in s.get("name", ""))
    env = {
        key: re.sub(r"\$\{\{ matrix\.(\w+) \}\}", lambda m: matrix[m[1]], value)
        for key, value in hosts["env"].items()
    }
    subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", hosts["run"]],
        env={**env, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        check=True,
        capture_output=True,
    )
    return (tmp_path / "hosts").read_text().split()


@pytest.mark.parametrize("name", ["analytics", "notebooks"])
def test_the_launchpad_can_reach_the_host_of_every_tile(tmp_path, name):
    """A host that does not resolve cannot be cleared, so every sign-in would retry it."""
    assert tiles(name) >= {"superset", "jupyter", "minio"}
    resolved = hosts_file(tmp_path, name)
    assert [
        f"{t}.scout.test"
        for t in sorted(tiles(name))
        if f"{t}.scout.test" not in resolved
    ] == []


@pytest.mark.parametrize("name", ["analytics", "notebooks"])
def test_no_app_test_runs_against_a_host_that_only_clears(name):
    assert not set(side(name)["clear_hosts"].split(",")) & set(
        side(name)["subdomains"].split(",")
    )
