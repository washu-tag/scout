import base64
import io
import json
import time
import urllib.error

import pytest

from scout import git_credential


def _jwt(exp, **claims):
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp, **claims}).encode())
    return f"eyJh.{payload.rstrip(b'=').decode()}.s"


def _run(monkeypatch, capsys, argv, request="protocol=https\nhost=git.example.org\n\n"):
    monkeypatch.setattr("sys.stdin", io.StringIO(request))
    assert git_credential.main(argv) == 0
    return dict(
        line.split("=", 1) for line in capsys.readouterr().out.splitlines() if line
    )


def test_get_returns_the_hub_token_as_the_password_for_user_scout(monkeypatch, capsys):
    token = _jwt(time.time() + 300, preferred_username="alice")
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "hub")
    monkeypatch.setattr(git_credential, "hub_token", lambda: token)

    out = _run(monkeypatch, capsys, ["get"])

    assert out["username"] == "scout"
    assert out["password"] == token
    assert out["password_expiry_utc"] == str(git_credential._expiry(token))


def test_basic_credential_starts_with_the_prefix_traefik_routes_to_the_gate():
    credential = base64.b64encode(f"scout:{_jwt(1)}".encode()).decode()

    assert credential.startswith("c2NvdXQ6ZXlK")


def test_get_answers_nothing_for_plain_http(monkeypatch, capsys):
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "hub")
    monkeypatch.setattr(git_credential, "hub_token", pytest.fail)

    assert _run(monkeypatch, capsys, ["get"], "protocol=http\nhost=x\n\n") == {}


def test_get_answers_nothing_outside_a_notebook(monkeypatch, capsys):
    monkeypatch.delenv("JUPYTERHUB_API_TOKEN", raising=False)

    assert _run(monkeypatch, capsys, ["get"]) == {}


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.HTTPError("http://hub", 403, "Forbidden", None, None),
        urllib.error.URLError("unreachable"),
        RuntimeError("no access token"),
        json.JSONDecodeError("Expecting value", "<html>", 0),
        KeyError("JUPYTERHUB_API_URL"),
    ],
)
def test_get_stops_git_without_a_prompt_when_the_hub_refuses(
    monkeypatch, capsys, error
):
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "hub")

    def refuse():
        raise error

    monkeypatch.setattr(git_credential, "hub_token", refuse)

    assert _run(monkeypatch, capsys, ["get"]) == {"quit": "1"}


@pytest.mark.parametrize("action", ["store", "erase"])
def test_store_and_erase_do_nothing(monkeypatch, capsys, action):
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "hub")
    monkeypatch.setattr(git_credential, "hub_token", pytest.fail)

    assert _run(monkeypatch, capsys, [action]) == {}


def test_hub_token_reads_the_users_auth_state(monkeypatch):
    monkeypatch.setenv("JUPYTERHUB_API_URL", "http://hub/hub/api/")
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "hub-token")
    monkeypatch.setenv("JUPYTERHUB_USER", "alice")
    seen = {}

    def fake_get_json(request):
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        return {"auth_state": {"access_token": "kc"}}

    monkeypatch.setattr(git_credential, "_get_json", fake_get_json)

    assert git_credential.hub_token() == "kc"
    assert seen == {"url": "http://hub/hub/api/users/alice", "auth": "token hub-token"}


def test_hub_token_refuses_a_non_http_api_url(monkeypatch):
    monkeypatch.setenv("JUPYTERHUB_API_URL", "file:///etc")
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "t")
    monkeypatch.setenv("JUPYTERHUB_USER", "alice")

    with pytest.raises(RuntimeError, match="non-HTTP"):
        git_credential.hub_token()


def test_hub_token_fails_without_auth_state(monkeypatch):
    monkeypatch.setenv("JUPYTERHUB_API_URL", "http://hub/hub/api")
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "t")
    monkeypatch.setenv("JUPYTERHUB_USER", "alice")
    monkeypatch.setattr(git_credential, "_get_json", lambda r: {"auth_state": None})

    with pytest.raises(RuntimeError):
        git_credential.hub_token()
