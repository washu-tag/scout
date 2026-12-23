import asyncio
import json
import logging
from types import SimpleNamespace

from xnat_hooks import XnatHooks

ARCHIVE = "/data/xnat/archive"
TOKEN_URL = "https://keycloak/token"
ISSUE = "http://xnat/data/services/tokens/issue"


class FakeHttp:
    def __init__(
        self,
        exchange_code=200,
        issue_code=200,
        plugin_code=200,
        put_code=200,
        put_body=None,
    ):
        self.calls = []
        self.exchange_code = exchange_code
        self.issue_code = issue_code
        self.plugin_code = plugin_code
        self.put_code = put_code
        self.put_body = put_body if put_body is not None else []

    async def __call__(self, url, method="GET", **kwargs):
        self.calls.append((method, url))
        if url == TOKEN_URL:
            return SimpleNamespace(
                code=self.exchange_code, body=json.dumps({"access_token": "xnat-token"})
            )
        if "/tokens/xnat?" in url:
            return SimpleNamespace(
                code=self.plugin_code,
                body=json.dumps({"alias": "alias-p", "secret": "secret-p"}),
            )
        if url == ISSUE:
            return SimpleNamespace(
                code=self.issue_code,
                body=json.dumps({"alias": "alias-1", "secret": "secret-1"}),
            )
        if method == "PUT":
            return SimpleNamespace(code=self.put_code, body=json.dumps(self.put_body))
        return SimpleNamespace(code=204, body="")


def spawner(zone=None, options=None, name="", volumes=None):
    async def refresh_user(user):
        return True

    async def get_auth_state():
        return {"access_token": "keycloak-token"}

    async def save_auth_state(state):
        pass

    return SimpleNamespace(
        name=name,
        user=SimpleNamespace(
            name="a.user@x",
            get_auth_state=get_auth_state,
            save_auth_state=save_auth_state,
        ),
        authenticator=SimpleNamespace(
            refresh_user=refresh_user,
            token_url=TOKEN_URL,
            client_id="jupyterhub",
            client_secret="s",
        ),
        user_options={**({"zone": zone} if zone else {}), **(options or {})},
        orm_spawner=SimpleNamespace(user_options=None),
        volumes=volumes if volumes is not None else [],
        volume_mounts=[],
        environment={"XNAT_HOST": "http://xnat"},
        log=logging.getLogger("test"),
    )


def run(http, sp, hook="pre_spawn", claim="", profiles=()):
    hooks = XnatHooks("http://xnat", ARCHIVE, claim, profiles, fetch=http)
    asyncio.run(getattr(hooks, hook)(sp))


def test_clinical_server_never_calls_xnat():
    http, sp = FakeHttp(), spawner(zone="clinical")
    run(http, sp)
    assert http.calls == []
    assert "XNAT_USER" not in sp.environment


def test_research_server_gets_an_xnat_token_and_saves_its_alias():
    http, sp = FakeHttp(), spawner(zone="research", options={"profile": "cpu"})
    run(http, sp)
    assert ("GET", ISSUE) in http.calls
    assert sp.environment["XNAT_USER"] == "alias-1"
    assert sp.environment["XNAT_PASS"] == "secret-1"
    saved = {"zone": "research", "profile": "cpu", "xnat_token_alias": "alias-1"}
    assert sp.user_options == saved and sp.orm_spawner.user_options == saved


def test_xnat_failures_start_the_server_without_a_token():
    for http in (FakeHttp(exchange_code=400), FakeHttp(issue_code=403)):
        sp = spawner()
        run(http, sp)
        assert "XNAT_USER" not in sp.environment
        assert "xnat_token_alias" not in sp.user_options


def test_stop_revokes_the_token_and_forgets_the_alias():
    http = FakeHttp()
    sp = spawner(options={"profile": "cpu", "xnat_token_alias": "alias-1"})
    run(http, sp, "post_stop")
    assert ("GET", "http://xnat/data/services/tokens/invalidate/alias-1") in http.calls
    assert sp.user_options == {"profile": "cpu"}
    assert sp.orm_spawner.user_options == {"profile": "cpu"}


def test_stop_without_a_token_calls_nothing():
    http, sp = FakeHttp(), spawner()
    run(http, sp, "post_stop")
    assert http.calls == []


PLUGIN = "http://xnat/xapi/jupyterhub/users/a.user%40x/tokens/xnat?expiresIn="


def test_the_token_expires_with_the_server():
    http, sp = FakeHttp(), spawner(zone="research", options={"stop_after": "8h"})
    run(http, sp)
    assert ("POST", PLUGIN + str(8 * 3600 + 600)) in http.calls
    assert ("GET", ISSUE) not in http.calls
    assert sp.environment["XNAT_USER"] == "alias-p"
    assert sp.user_options["xnat_token_alias"] == "alias-p"


def test_an_older_plugin_falls_back_to_the_site_lifetime():
    http, sp = FakeHttp(plugin_code=404), spawner(options={"stop_after": "8h"})
    run(http, sp)
    assert ("GET", ISSUE) in http.calls
    assert sp.environment["XNAT_USER"] == "alias-1"


def test_a_refused_lifetime_token_is_not_retried_as_a_site_token():
    http, sp = FakeHttp(plugin_code=403), spawner(options={"stop_after": "8h"})
    run(http, sp)
    assert ("GET", ISSUE) not in http.calls
    assert "XNAT_USER" not in sp.environment


def test_research_server_clears_links_then_mounts_read_only():
    http = FakeHttp(
        put_body=[{"source": "PROJA/arc001", "target": "/data/projects/PROJA"}]
    )
    sp = spawner(zone="research", name="gpu 1")
    run(http, sp, claim="xnat-archive")
    path = "http://xnat/xapi/jupyterhub/users/a.user%40x/mounts/gpu%201"
    assert http.calls[2:] == [("DELETE", path), ("PUT", path)]
    assert sp.volume_mounts == [
        {
            "name": "xnat-archive",
            "mountPath": "/data/projects/PROJA",
            "subPath": "PROJA/arc001",
            "readOnly": True,
        }
    ]
    assert sp.volumes[0]["persistentVolumeClaim"] == {
        "claimName": "xnat-archive",
        "readOnly": True,
    }
    assert sp.environment["XNAT_DATA"] == "/data"
    assert sp.orm_spawner.user_options["scout_research_projects"] == 1


def test_mounts_outside_the_archive_or_projects_are_dropped():
    http = FakeHttp(
        put_body=[
            {"source": "../../etc", "target": "/data/projects/A"},
            {"source": "/etc", "target": "/data/projects/B"},
            {"source": ".", "target": "/data/projects/C"},
            {"source": "D", "target": "/home/jovyan"},
            {"source": "E", "target": "/data/projects/../../home/jovyan"},
            {"source": "F", "target": "/data/projects/F"},
        ]
    )
    sp = spawner()
    run(http, sp, claim="xnat-archive")
    assert [m["mountPath"] for m in sp.volume_mounts] == ["/data/projects/F"]


def test_mount_failures_start_the_server_without_mounts():
    for http in (FakeHttp(put_code=500), FakeHttp(put_body={"not": "a list"})):
        sp = spawner()
        run(http, sp, claim="xnat-archive")
        assert sp.volume_mounts == [] and "XNAT_DATA" not in sp.environment
        assert "scout_research_projects" not in sp.user_options


def test_a_refused_token_still_mounts():
    http = FakeHttp(
        issue_code=403, put_body=[{"source": "A", "target": "/data/projects/A"}]
    )
    sp = spawner()
    run(http, sp, claim="xnat-archive")
    assert "XNAT_USER" not in sp.environment
    assert len(sp.volume_mounts) == 1


def test_dict_volumes_are_merged_by_key():
    http = FakeHttp(put_body=[{"source": "A", "target": "/data/projects/A"}])
    sp = spawner(volumes={"home": {"name": "home"}})
    run(http, sp, claim="xnat-archive")
    assert set(sp.volumes) == {"home", "xnat-archive"}


def test_only_listed_profiles_get_mounts_but_all_get_a_token():
    http = FakeHttp(put_body=[{"source": "A", "target": "/data/projects/A"}])
    sp = spawner(options={"profile": "gpu"})
    run(http, sp, claim="xnat-archive", profiles=["xnat-cpu"])
    assert [c for c in http.calls if "/mounts" in c[1]] == []
    assert sp.environment["XNAT_USER"] == "alias-1"
    sp = spawner(options={"profile": "xnat-cpu"})
    run(http, sp, claim="xnat-archive", profiles=["xnat-cpu"])
    assert len(sp.volume_mounts) == 1


def test_stop_revokes_the_token_and_removes_the_links():
    http = FakeHttp()
    sp = spawner(options={"xnat_token_alias": "alias-1"})
    run(http, sp, "post_stop", claim="xnat-archive")
    assert http.calls[-2:] == [
        ("GET", "http://xnat/data/services/tokens/invalidate/alias-1"),
        ("DELETE", "http://xnat/xapi/jupyterhub/users/a.user%40x/mounts"),
    ]
