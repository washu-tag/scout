"""git credential helper for Scout's Forgejo in notebooks: sends the user's Scout
token from JupyterHub as the password, which Forgejo's git gate checks (ADR 0051).

The user name is always `scout`: Traefik sends a Basic credential to the git gate only
when it starts with `scout:` and a JWT, and the gate names the user from the token.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.parse
import urllib.request

USERNAME = "scout"


def _expiry(token: str) -> int:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
    except (IndexError, ValueError):
        return 0
    return int(exp) if isinstance(exp, (int, float)) else 0


def _get_json(request: urllib.request.Request) -> dict:
    if urllib.parse.urlsplit(request.full_url).scheme not in ("http", "https"):
        raise RuntimeError(
            f"refusing a non-HTTP JupyterHub API URL: {request.full_url}"
        )
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def hub_token() -> str:
    api_url = os.environ["JUPYTERHUB_API_URL"].rstrip("/")
    user = urllib.parse.quote(os.environ["JUPYTERHUB_USER"], safe="")
    request = urllib.request.Request(
        f"{api_url}/users/{user}",
        headers={"Authorization": f"token {os.environ['JUPYTERHUB_API_TOKEN']}"},
    )
    token = (_get_json(request).get("auth_state") or {}).get("access_token")
    if not token:
        raise RuntimeError("JupyterHub returned no access token for this user")
    return token


def _read_request() -> dict:
    fields = {}
    for line in sys.stdin:
        line = line.rstrip("\n")
        if not line:
            break
        key, _, value = line.partition("=")
        fields[key] = value
    return fields


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="git-credential-scout")
    parser.add_argument("action", choices=["get", "store", "erase"])
    args = parser.parse_args(argv)

    request = _read_request()
    if args.action != "get" or request.get("protocol") != "https":
        return 0
    if "JUPYTERHUB_API_TOKEN" not in os.environ:
        print("git-credential-scout: works only in a Scout notebook", file=sys.stderr)
        return 0

    try:
        token = hub_token()
    except Exception as error:  # noqa: BLE001 - any failure must stop git, not prompt
        print(
            f"git-credential-scout: no Scout token ({error}); sign in to Scout again",
            file=sys.stderr,
        )
        print("quit=1")
        return 0
    print(f"username={USERNAME}")
    print(f"password={token}")
    if _expiry(token):
        print(f"password_expiry_utc={_expiry(token)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
