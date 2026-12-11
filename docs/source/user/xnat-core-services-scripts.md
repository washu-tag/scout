# Scripting XNAT Core Services

XNAT Core Services holds Scout's imaging data; your site may show it on the launchpad under another
name. You can call its REST API from a script on your own computer, signed in as yourself. The script
opens your browser to sign in to Scout, then calls XNAT Core Services with the access token it gets
back. It uses your permissions there: it can do whatever you can do in its web interface, and
nothing more.

This page covers imaging data only. For report data, query the data lake from a notebook with the
`scout` package; see [Notebooks](quickstart.md#notebooks) in the quickstart.

## Before You Start

- **You need access to XNAT Core Services.** If you can open it from the launchpad, you have it.
- **Open XNAT Core Services in your browser once first.** It creates your account the first time you
  open it, and turns scripts away until then.
- **Run the script on a computer with a web browser,** such as your laptop. Sign-in comes back to
  the computer the script runs on, so the script doesn't work in a Scout notebook.
- **Python 3.10 or later, with `requests`** (`pip install requests`).

Its address is `xnat.` followed by your Scout address: if Scout is at `https://scout.example.edu`,
XNAT Core Services is at `https://xnat.scout.example.edu`.

## How Sign-In Works

XNAT Core Services publishes where to sign in at `/.well-known/oauth-protected-resource`, for example
`https://xnat.scout.example.edu/.well-known/oauth-protected-resource`. The script reads that, opens
your browser at Scout's sign-in page, and receives the result on a temporary address on your own
computer (`http://127.0.0.1` with a free port). If you're already signed in to Scout in that browser,
this takes a moment and needs nothing from you.

## Example Script

Save this as `xnat_session.py` and set `XNAT` to your site's XNAT Core Services address:

```python
"""Sign in to XNAT through Scout in your browser, then call XNAT's REST API."""

import base64
import hashlib
import http.server
import json
import secrets
import threading
import time
import urllib.parse
import webbrowser

import requests

XNAT = "https://xnat.scout.example.edu"


def check_audience(access_token, xnat_url):
    """Refuse a token whose audience names a server other than XNAT."""
    payload = access_token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    audience = claims.get("aud", [])
    for value in [audience] if isinstance(audience, str) else audience:
        if value.startswith(("https://", "http://")) and value.rstrip("/") != xnat_url:
            raise RuntimeError(f"Scout issued this sign-in for {value}, not {xnat_url}")


class XnatSession(requests.Session):
    """A requests session for XNAT's API. It sends your access token only to XNAT and
    renews the token before it expires.

    Paths such as "/data/projects" are relative to XNAT's address.
    """

    def __init__(self, base_url, client_id, token_url, tokens):
        super().__init__()
        self.base_url = base_url
        self._client_id = client_id
        self._token_url = token_url
        self._store(tokens)

    def _store(self, tokens):
        check_audience(tokens["access_token"], self.base_url)
        self._access_token = tokens["access_token"]
        self._refresh_token = tokens["refresh_token"]
        self._expires_at = time.time() + tokens["expires_in"]

    def _renew(self):
        response = requests.post(self._token_url, timeout=30, data={
            "grant_type": "refresh_token",
            "client_id": self._client_id,
            "refresh_token": self._refresh_token,
        })
        if response.status_code == 400 and response.json().get("error") == "invalid_grant":
            raise RuntimeError("Your Scout session has ended. Run the script again to sign in.")
        response.raise_for_status()
        self._store(response.json())

    def _add_token(self, request):
        request.headers["Authorization"] = f"Bearer {self._access_token}"
        return request

    def request(self, method, url, *args, **kwargs):
        if url.startswith("/"):
            url = self.base_url + url
        if not url.startswith(self.base_url + "/"):
            raise ValueError(f"This session only calls {self.base_url}, not {url}")
        if time.time() > self._expires_at - 60:
            self._renew()
        # Passing the token as auth also stops a ~/.netrc entry from replacing it.
        kwargs["auth"] = self._add_token
        kwargs.setdefault("timeout", 60)
        return super().request(method, url, *args, **kwargs)

    def rebuild_auth(self, prepared_request, response):
        # On a redirect, send the token only to XNAT, and never a ~/.netrc entry instead.
        prepared_request.headers.pop("Authorization", None)
        if prepared_request.url.startswith(self.base_url + "/"):
            self._add_token(prepared_request)


def sign_in(xnat_url):
    """Open the browser to sign in, and return an XnatSession once you have."""
    xnat_url = xnat_url.rstrip("/")
    response = requests.get(f"{xnat_url}/.well-known/oauth-protected-resource", timeout=30)
    response.raise_for_status()
    discovery = response.json()
    if discovery["resource"].rstrip("/") != xnat_url:
        raise RuntimeError(f"{xnat_url} describes sign-in for {discovery['resource']} instead")
    issuer = discovery["authorization_servers"][0]
    client_id = discovery["xnat_clients"]["default"]["client_id"]
    response = requests.get(f"{issuer}/.well-known/openid-configuration", timeout=30)
    response.raise_for_status()
    endpoints = response.json()
    if endpoints["issuer"] != issuer:
        raise RuntimeError(f"The sign-in server calls itself {endpoints['issuer']}, not {issuer}")

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result = {}
    done = threading.Event()

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            params = {k: v[0] for k, v in query.items()}
            # Ignore anything but this sign-in's answer, such as an old tab reloading.
            repeated = any(len(query.get(k, [])) > 1 for k in ("state", "code", "iss"))
            if parsed.path != "/callback" or repeated or params.get("state") != state:
                self.send_response(404)
                self.end_headers()
                return
            result.update(params)
            done.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"You can close this tab and go back to your script.")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Callback)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
    sign_in_url = endpoints["authorization_endpoint"] + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "scope": "openid",
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        print("Sign in to Scout in your browser. If no browser window opened, open this address:")
        print(sign_in_url)
        webbrowser.open(sign_in_url)
        done.wait(timeout=600)
    finally:
        server.shutdown()
        server.server_close()
    if "code" not in result:
        reason = result.get("error_description") or result.get("error") or "no answer within 10 minutes"
        raise RuntimeError(f"Sign-in failed: {reason}")
    # Scout's sign-in server names itself in its answer (RFC 9207).
    if result.get("iss") != issuer:
        raise RuntimeError(f"The sign-in answer came from {result.get('iss') or 'an unnamed server'}, not {issuer}")

    response = requests.post(endpoints["token_endpoint"], timeout=30, data={
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": result["code"],
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    })
    response.raise_for_status()
    return XnatSession(xnat_url, client_id, endpoints["token_endpoint"], response.json())


if __name__ == "__main__":
    xnat = sign_in(XNAT)
    response = xnat.get("/data/projects", params={"format": "json"})
    response.raise_for_status()
    for project in response.json()["ResultSet"]["Result"]:
        print(project["ID"], project["name"])
```

Run it with `python xnat_session.py`. It lists the projects you can see.

To use another OAuth library instead, set it up for the authorization code flow with PKCE (S256)
and no client secret. Take the authorization server from `authorization_servers` and the client ID
from `xnat_clients.default.client_id` in the document above, ask for scope `openid`, and redirect to
`http://127.0.0.1:<port>/callback` on any free port. Scout refuses other redirect addresses, which
may mean changing the library's default. Also have it refuse a sign-in answer whose `iss` isn't the
authorization server, and an access token whose `aud` names an address other than XNAT Core
Services', as the example script does.

## Using the Session

`sign_in` returns a [requests](https://requests.readthedocs.io/) session, so you call XNAT Core
Services the way you would call any web API. Only its API paths work, those starting with `/data/`,
`/REST/` or `/xapi/`; pages you open in the browser, such as `/app/...`, don't.

For example, to download one scan's DICOM files as a zip into the current folder:

```python
from xnat_session import XNAT, sign_in

xnat = sign_in(XNAT)
experiment, scan = "XNAT_E00012", "1"
url = f"/data/experiments/{experiment}/scans/{scan}/resources/DICOM/files"
with xnat.get(url, params={"format": "zip"}, stream=True) as response:
    response.raise_for_status()
    with open(f"{experiment}-{scan}.zip", "wb") as out:
        for chunk in response.iter_content(chunk_size=1 << 20):
            out.write(chunk)
```

Replace `XNAT_E00012` with the experiment's ID (not its label) and `"1"` with the scan's ID within
that experiment. XNAT's [REST API Directory](https://wiki.xnat.org/xnat-api/xnat-rest-api-directory)
lists the calls it supports, including ones that list a project's experiments and an experiment's
scans.

## Limits

- **Your session.** The script renews its access token every few minutes on its own. It can keep
  doing so until your Scout session ends: at most 8 hours after you signed in to Scout (not when the
  script started), or when you sign out of Scout. A token the script already holds keeps working for
  a few minutes after you sign out. Run the script again to sign in again.
- **Your permissions.** The script sees and changes only what you can in the XNAT Core Services web
  interface.
- **Don't send a browser User-Agent.** XNAT Core Services can turn away an API request whose
  User-Agent looks like a web browser (status 500, `InvalidCsrfException`). The `requests` default
  is fine.
