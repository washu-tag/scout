"""Gives research servers an XNAT alias token for their user, revoked when the server stops.

Without an XNAT account or a reachable XNAT, the server starts without one.
"""

import json
import re
from urllib.parse import quote, urlencode

TOKEN_ALIAS = "xnat_token_alias"
# A token lasts a little past its server's stop time, so a slow stop never cuts it short.
TOKEN_MARGIN = 600
_DURATION = re.compile(r"^([0-9]+)([mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}


def _tornado_fetch(url, **kwargs):
    from tornado.httpclient import AsyncHTTPClient

    return AsyncHTTPClient().fetch(url, raise_error=False, **kwargs)


def lifetime_seconds(user_options):
    match = _DURATION.match(str(user_options.get("stop_after") or ""))
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)] if match else None


def _set_option(spawner, key, value):
    options = {k: v for k, v in spawner.user_options.items() if k != key}
    if value is not None:
        options[key] = value
    # Reassigned, not changed in place: the database saves user_options only on assignment.
    spawner.user_options = options
    spawner.orm_spawner.user_options = options


class XnatHooks:
    def __init__(self, xnat_url, fetch=_tornado_fetch):
        self.xnat_url = xnat_url
        self.fetch = fetch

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
        if token:
            await self._issue_token(spawner, token)

    async def post_stop(self, spawner):
        alias = spawner.user_options.get(TOKEN_ALIAS)
        if not alias:
            return
        try:
            token = await self._token(spawner)
            if token:
                await self._tokens("invalidate/" + quote(alias, safe=""), token)
        except Exception:
            spawner.log.exception(
                "Revoking the XNAT token for %s failed", spawner.user.name
            )
        _set_option(spawner, TOKEN_ALIAS, None)


def install(c, xnat_url):
    hooks = XnatHooks(xnat_url)
    c.KubeSpawner.pre_spawn_hook = hooks.pre_spawn
    c.KubeSpawner.post_stop_hook = hooks.post_stop
