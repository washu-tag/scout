"""The Flux legs give k3s the CI registry mirror before k3s first starts."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/ci.yaml").read_text())
STEP = next(
    step
    for step in WORKFLOW["jobs"]["deploy-and-test-flux"]["steps"]
    if step.get("name") == "Install k3s"
)
REGISTRY = "10.1.2.3:5000"
HOSTS_TOML = "agent/etc/containerd/certs.d/ghcr.io/hosts.toml"

# Stands in for sudo, the k3s playbook and k3s: the playbook deletes registries.yaml,
# and k3s reads its registry file only when it starts. /etc paths go to $FAKE_ROOT.
FAKE_SUDO = """
    import os, subprocess, sys
    from pathlib import Path
    import yaml

    root = Path(os.environ["FAKE_ROOT"])
    k3s_etc = root / "etc/rancher/k3s"
    data_dir = Path(os.environ["K3S_DATA_DIR"])
    args = [a for a in sys.argv[1:] if a != "-E"]
    with open(root / "sudo.log", "a") as log:
        log.write(" ".join(args) + "\\n")

    def inside(path):
        return str(root) + path if path.startswith("/etc/") else path

    def start_k3s(event):
        with open(root / "k3s.log", "a") as log:
            log.write(event + "\\n")
        setting = "/etc/rancher/k3s/registries.yaml"
        for drop_in in sorted(k3s_etc.glob("config.yaml.d/*.yaml")):
            setting = yaml.safe_load(drop_in.read_text()).get("private-registry", setting)
        registry_file = Path(inside(setting))
        hosts = data_dir / "agent/etc/containerd/certs.d/ghcr.io/hosts.toml"
        hosts.unlink(missing_ok=True)
        mode = os.environ.get("FAKE_K3S", "")
        if mode == "no-mirror" or not registry_file.exists():
            return
        hosts.parent.mkdir(parents=True, exist_ok=True)
        lines = ['server = "https://ghcr.io/v2"']
        if mode != "default-endpoint-only":
            mirrors = yaml.safe_load(registry_file.read_text())["mirrors"]
            lines += [f'[host."{e}/v2"]' for e in mirrors["ghcr.io"]["endpoint"]]
        hosts.write_text("\\n".join(lines) + "\\n")

    if args[0].endswith("/ansible-playbook"):
        (k3s_etc / "registries.yaml").unlink(missing_ok=True)
        k3s_etc.mkdir(parents=True, exist_ok=True)
        (k3s_etc / "k3s.yaml").write_text("kubeconfig written by k3s\\n")
        start_k3s("start")
    elif args == ["systemctl", "restart", "k3s"]:
        start_k3s("restart")
    elif args[0] in ("mkdir", "tee", "cp", "chown", "grep"):
        raise SystemExit(subprocess.run([inside(a) for a in args]).returncode)
    else:
        raise SystemExit(f"fake sudo does not model: {' '.join(args)}")
"""

FAKE_KUBECTL = """
    import os, sys
    with open(os.environ["FAKE_ROOT"] + "/kubectl.log", "a") as log:
        log.write(os.environ.get("KUBECONFIG", "") + " " + " ".join(sys.argv[1:]) + "\\n")
"""


def install_k3s(tmp_path, fake_k3s=""):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name, body in {"sudo": FAKE_SUDO, "kubectl": FAKE_KUBECTL}.items():
        command = binaries / name
        command.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
        command.chmod(0o700)
    for directory in ("root", "home", "checkout/ansible", "k3s-data"):
        (tmp_path / directory).mkdir(parents=True)
    result = subprocess.run(
        ["bash", "-c", STEP["run"]],
        cwd=tmp_path / "checkout",
        env={
            **os.environ,
            **STEP["env"],
            "PATH": f"{binaries}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path / "home"),
            "GITHUB_ENV": str(tmp_path / "github-env"),
            "CI_REGISTRY": REGISTRY,
            "K3S_DATA_DIR": str(tmp_path / "k3s-data"),
            "FAKE_ROOT": str(tmp_path / "root"),
            "FAKE_K3S": fake_k3s,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


def test_k3s_has_the_mirror_at_its_first_start(tmp_path):
    result = install_k3s(tmp_path)
    assert result.returncode == 0, result.stderr
    k3s_etc = tmp_path / "root/etc/rancher/k3s"
    mirror_file = k3s_etc / "ci-registries.yaml"
    drop_in = k3s_etc / "config.yaml.d/ci-registry.yaml"
    assert mirror_file.exists() and drop_in.exists()
    assert yaml.safe_load(mirror_file.read_text()) == {
        "mirrors": {"ghcr.io": {"endpoint": [f"http://{REGISTRY}"]}}
    }
    assert yaml.safe_load(drop_in.read_text()) == {
        "private-registry": "/etc/rancher/k3s/ci-registries.yaml"
    }
    assert f'[host."http://{REGISTRY}/v2"]' in lines(tmp_path / "k3s-data" / HOSTS_TOML)


def test_k3s_starts_once_and_is_never_restarted(tmp_path):
    result = install_k3s(tmp_path)
    assert result.returncode == 0, result.stderr
    assert lines(tmp_path / "root/k3s.log") == ["start"]
    sudo_calls = lines(tmp_path / "root/sudo.log")
    assert not [call for call in sudo_calls if call.startswith("systemctl")]
    assert not [
        call for call in sudo_calls if "/etc/rancher/k3s/registries.yaml" in call
    ]


@pytest.mark.parametrize("fake_k3s", ["no-mirror", "default-endpoint-only"])
def test_step_fails_when_k3s_did_not_load_the_mirror(tmp_path, fake_k3s):
    result = install_k3s(tmp_path, fake_k3s)
    assert result.returncode != 0
    assert f"k3s did not load the ghcr.io mirror {REGISTRY}" in result.stdout
    assert lines(tmp_path / "root/k3s.log") == ["start"]
    assert not [
        call for call in lines(tmp_path / "root/kubectl.log") if "-o wide" in call
    ]


def test_later_steps_get_a_kubeconfig_they_can_read(tmp_path):
    result = install_k3s(tmp_path)
    assert result.returncode == 0, result.stderr
    kubeconfig = tmp_path / "home/.kube/config"
    assert kubeconfig.read_text() == "kubeconfig written by k3s\n"
    assert stat.S_IMODE(kubeconfig.stat().st_mode) == 0o600
    assert lines(tmp_path / "github-env") == [f"KUBECONFIG={kubeconfig}"]
    assert f"{kubeconfig} wait --for=condition=Ready nodes --all --timeout=5m" in lines(
        tmp_path / "root/kubectl.log"
    )
