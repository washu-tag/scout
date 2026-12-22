import re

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
