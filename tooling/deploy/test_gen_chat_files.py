import os
import re
import subprocess

import pytest
import yaml

import ansible_render as ar
import gen_chat_files as gen

FILES = ar.REPO / "deploy" / "base" / "chat"


@pytest.fixture(scope="module")
def outputs():
    return gen.outputs()


def values(outputs, name):
    return yaml.safe_load(outputs["{}/{}.yaml".format(gen.OUT, name)])


def test_committed_copies_are_current():
    assert gen.main(["--check"]) == 0


def test_every_ansible_var_is_a_flux_value(outputs):
    text = "".join(v for k, v in outputs.items() if k.endswith(".yaml"))
    assert "{{" not in text
    assert set(re.findall(r"\$\{(\w+)\}", text)) <= {
        "dq",
        "keycloak_realm_url",
        "oauth2_proxy_namespace",
        "oauth2_proxy_subdomain",
        "oauth_provider_name",
        "prometheus_namespace",
        "scout_analytics_namespace",
        "server_hostname",
    }


def test_the_site_values_and_the_wiring_split_the_role_values(outputs):
    defaults = values(outputs, "open-webui-defaults")
    wiring = values(outputs, "open-webui-wiring")
    assert not set(defaults["extraEnvVars"]) & set(wiring["extraEnvVars"])
    assert not set(defaults["ollama"]) & set(wiring["ollama"]) - {"ollama"}
    assert (
        "kube-system-oauth2-proxy" not in outputs[gen.OUT + "/open-webui-wiring.yaml"]
    )
    # The model pull runs in the background, so the hook doesn't hold Ollama's start.
    hook = defaults["ollama"]["lifecycle"]["postStart"]["exec"]["command"][2]
    assert hook.rstrip().endswith("> /proc/1/fd/1 2>&1 &")
    # Only a missing model, so a restart needs no registry; tries as the Job's backoff.
    assert "ollama show gemma4:31b > /dev/null 2>&1 || ollama pull gemma4:31b" in hook
    assert "for attempt in 1 2 3 4; do" in hook


FAKE_OLLAMA = """#!/bin/sh
echo "ollama $*" >> "$STATE/calls"
case "$1" in
  list) [ ! -f "$STATE/created" ] || echo "gemma4-31b-long:latest" ;;
  show) [ -f "$STATE/present" ] ;;
  pull)
    n=$(cat "$STATE/fails")
    if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$STATE/fails"; exit 1; fi
    touch "$STATE/present" ;;
  create) touch "$STATE/created" ;;
esac
"""


def run_hook(outputs, tmp_path, present, fails):
    """Run the postStart hook as Flux renders it ($$ is a literal $), in the
    foreground, with a fake ollama and sleep that log their calls."""
    hook = values(outputs, "open-webui-defaults")["ollama"]["lifecycle"]["postStart"][
        "exec"
    ]["command"][2]
    state, bin_dir = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    bin_dir.mkdir()
    (state / "fails").write_text(str(fails))
    (state / "calls").write_text("")
    if present:
        (state / "present").touch()
    for name, body in {
        "ollama": FAKE_OLLAMA,
        "sleep": '#!/bin/sh\necho "sleep $*" >> "$STATE/calls"\n',
    }.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    hook = hook.replace("$$", "$").replace(
        "/tmp/Modelfile", str(tmp_path / "Modelfile")
    )
    hook = hook.rstrip().removesuffix("> /proc/1/fd/1 2>&1 &") + '> "$STATE/log" 2>&1\n'
    env = {"PATH": "{}:{}".format(bin_dir, os.environ["PATH"]), "STATE": str(state)}
    subprocess.run(["/bin/sh", "-c", hook], env=env, check=True, timeout=60)
    calls = (state / "calls").read_text().splitlines()
    return calls, (state / "log").read_text(), (state / "created").exists()


def test_model_hook_skips_a_pull_when_the_model_is_present(outputs, tmp_path):
    calls, log, created = run_hook(outputs, tmp_path, present=True, fails=0)
    assert created
    assert not [c for c in calls if c.startswith(("ollama pull", "sleep"))]
    assert "attempt" not in log


def test_model_hook_retries_a_failed_pull(outputs, tmp_path):
    calls, log, created = run_hook(outputs, tmp_path, present=False, fails=1)
    assert created
    assert calls.count("ollama pull gemma4:31b") == 2
    assert calls.count("sleep 300") == 1
    assert "scout model setup failed, attempt 1 of 4" in log


def test_model_hook_stops_after_four_attempts(outputs, tmp_path):
    calls, log, created = run_hook(outputs, tmp_path, present=False, fails=99)
    assert not created
    assert calls.count("ollama pull gemma4:31b") == 4
    assert calls.count("sleep 300") == 3
    assert "scout model setup failed, attempt 4 of 4" in log


def test_the_bootstrap_job_reruns_on_new_knowledge(outputs):
    # Defaults, so a site can point the bootstrap at its own knowledge ConfigMap.
    knowledge = values(outputs, "open-webui-bootstrap-defaults")["knowledge"]
    assert knowledge["configMap"] == gen.KNOWLEDGE_CM
    assert re.fullmatch(r"[0-9a-f]{64}", knowledge["checksum"])
    assert gen.OUT + "/knowledge/owui-system-prompt.md" in outputs


def test_open_webui_secrets_has_the_roles_keys():
    tasks = yaml.safe_load((gen.ROLE / "tasks" / "create_secret.yaml").read_text())
    role = tasks[0]["kubernetes.core.k8s"]["definition"]
    ours = next(
        d
        for d in yaml.safe_load_all((FILES / "secrets" / "chat.yaml").read_text())
        if d["metadata"]["name"] == role["metadata"]["name"]
    )
    assert set(ours["stringData"]) == set(role["stringData"])
