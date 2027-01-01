"""Gives research servers an XNAT alias token for their user, revoked when the server stops,
and mounts the XNAT projects the user can read, as listed by the XNAT JupyterHub plugin.

Without an XNAT account or a reachable XNAT, the server starts without them.
"""

import json
import os.path
import re
from urllib.parse import quote, urlencode

TOKEN_ALIAS = "xnat_token_alias"
# A token lasts a little past its server's stop time, so a slow stop never cuts it short.
TOKEN_MARGIN = 600
_DURATION = re.compile(r"^([0-9]+)([mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}
PROJECT_COUNT = "scout_research_projects"
XNAT_DATA = "/data"
PROJECTS = XNAT_DATA + "/projects"
WORKSPACE = "/tmp/XNAT.code-workspace"
VOLUME = "xnat-archive"


def _tornado_fetch(url, **kwargs):
    from tornado.httpclient import AsyncHTTPClient

    return AsyncHTTPClient().fetch(url, raise_error=False, **kwargs)


def lifetime_seconds(user_options):
    match = _DURATION.match(str(user_options.get("stop_after") or ""))
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)] if match else None


def mounts_path(username, servername):
    path = "/xapi/jupyterhub/users/" + quote(username, safe="") + "/mounts"
    return path + "/" + quote(servername, safe="") if servername else path


def volume_mounts(mounts, archive):
    result = []
    for mount in mounts:
        sub_path = os.path.relpath(
            os.path.normpath(os.path.join(archive, mount["source"])), archive
        )
        target = os.path.normpath(mount["target"])
        if (
            sub_path == "."
            or sub_path.startswith("..")
            or not target.startswith(PROJECTS + "/")
        ):
            continue
        result.append(
            {"name": VOLUME, "mountPath": target, "subPath": sub_path, "readOnly": True}
        )
    return result


def _with(existing, items, key):
    # KubeSpawner takes these as a list or as a dict keyed by any unique name.
    if isinstance(existing, dict):
        return {**existing, **{item[key]: item for item in items}}
    return [*existing, *items]


def _set_option(spawner, key, value):
    options = {k: v for k, v in spawner.user_options.items() if k != key}
    if value is not None:
        options[key] = value
    # Reassigned, not changed in place: the database saves user_options only on assignment.
    spawner.user_options = options
    spawner.orm_spawner.user_options = options


class XnatHooks:
    def __init__(
        self, xnat_url, archive="", claim="", profiles=(), fetch=_tornado_fetch
    ):
        self.xnat_url = xnat_url
        self.archive = archive
        self.claim = claim
        self.profiles = set(profiles)
        self.fetch = fetch

    def _mounts(self, spawner):
        if not self.claim:
            return False
        return not self.profiles or spawner.user_options.get("profile") in self.profiles

    async def _token(self, spawner):
        # Access tokens are short-lived, and a stop can come long after the last refresh.
        refreshed = await spawner.authenticator.refresh_user(spawner.user)
        if isinstance(refreshed, dict) and refreshed.get("auth_state"):
            await spawner.user.save_auth_state(refreshed["auth_state"])
        auth_state = await spawner.user.get_auth_state()
        if not auth_state or not auth_state.get("access_token"):
            return None
        authenticator = spawner.authenticator
        response = await self.fetch(
            authenticator.token_url,
            method="POST",
            auth_username=authenticator.client_id,
            auth_password=authenticator.client_secret,
            body=urlencode(
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                    "subject_token": auth_state["access_token"],
                    "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
                    "scope": "xnat-audience",
                    "audience": "xnat",
                }
            ),
        )
        if response.code != 200:
            spawner.log.warning(
                "XNAT token exchange for %s failed: %s",
                spawner.user.name,
                response.code,
            )
            return None
        return json.loads(response.body)["access_token"]

    def _xnat(self, method, spawner, token):
        return self.fetch(
            self.xnat_url + mounts_path(spawner.user.name, spawner.name),
            method=method,
            headers={"Authorization": "Bearer " + token},
            body="" if method == "PUT" else None,
            request_timeout=120,
        )

    def _tokens(self, operation, token):
        return self.fetch(
            self.xnat_url + "/data/services/tokens/" + operation,
            headers={"Authorization": "Bearer " + token},
            request_timeout=30,
        )

    def _lifetime_token(self, spawner, token, seconds):
        path = "/xapi/jupyterhub/users/" + quote(spawner.user.name, safe="")
        return self.fetch(
            self.xnat_url + path + "/tokens/xnat?expiresIn=" + str(seconds),
            method="POST",
            headers={"Authorization": "Bearer " + token},
            body="",
            request_timeout=30,
        )

    async def _issue_token(self, spawner, token):
        try:
            seconds = lifetime_seconds(spawner.user_options)
            response = None
            if seconds:
                response = await self._lifetime_token(
                    spawner, token, seconds + TOKEN_MARGIN
                )
            # An XNAT JupyterHub plugin without the endpoint: XNAT's own, with the site's lifetime.
            if response is None or response.code == 404:
                response = await self._tokens("issue", token)
            if response.code != 200:
                spawner.log.warning(
                    "XNAT token for %s failed: %s", spawner.user.name, response.code
                )
                return
            issued = json.loads(response.body)
            alias, secret = issued["alias"], issued["secret"]
        except Exception:
            spawner.log.exception("XNAT token for %s failed", spawner.user.name)
            return
        _set_option(spawner, TOKEN_ALIAS, alias)
        spawner.environment = {
            **spawner.environment,
            "XNAT_USER": alias,
            "XNAT_PASS": secret,
        }

    async def pre_spawn(self, spawner):
        if spawner.user_options.get("zone", "research") != "research":
            return
        try:
            token = await self._token(spawner)
        except Exception:
            spawner.log.exception(
                "XNAT token exchange for %s failed", spawner.user.name
            )
            return
        if not token:
            return
        await self._issue_token(spawner, token)
        if self._mounts(spawner):
            await self._mount(spawner, token)

    async def _mount(self, spawner, token):
        try:
            # A put reuses links left by an earlier server, so clear them for current access.
            await self._xnat("DELETE", spawner, token)
            response = await self._xnat("PUT", spawner, token)
            if response.code != 200:
                spawner.log.warning(
                    "XNAT mounts for %s failed: %s", spawner.user.name, response.code
                )
                return
            mounts = volume_mounts(json.loads(response.body), self.archive)
        except Exception:
            spawner.log.exception("XNAT mounts for %s failed", spawner.user.name)
            return
        _set_option(spawner, PROJECT_COUNT, len(mounts))
        if not mounts:
            return
        spawner.volumes = _with(
            spawner.volumes,
            [
                {
                    "name": VOLUME,
                    "persistentVolumeClaim": {
                        "claimName": self.claim,
                        "readOnly": True,
                    },
                }
            ],
            "name",
        )
        spawner.volume_mounts = _with(spawner.volume_mounts, mounts, "mountPath")
        spawner.environment = {
            **spawner.environment,
            "XNAT_DATA": XNAT_DATA,
            "CODE_WORKINGDIR": WORKSPACE,
        }

    async def post_stop(self, spawner):
        alias = spawner.user_options.get(TOKEN_ALIAS)
        mounted = self._mounts(spawner)
        if not alias and not mounted:
            return
        try:
            token = await self._token(spawner)
            if token and alias:
                await self._tokens("invalidate/" + quote(alias, safe=""), token)
            if token and mounted:
                await self._xnat("DELETE", spawner, token)
        except Exception:
            spawner.log.exception("XNAT cleanup for %s failed", spawner.user.name)
        if alias:
            _set_option(spawner, TOKEN_ALIAS, None)


def install(c, xnat_url, archive="", claim="", profiles=()):
    hooks = XnatHooks(xnat_url, archive, claim, profiles)
    c.KubeSpawner.pre_spawn_hook = hooks.pre_spawn
    c.KubeSpawner.post_stop_hook = hooks.post_stop
