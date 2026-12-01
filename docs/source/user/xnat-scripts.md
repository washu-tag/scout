# Calling XNAT from a Script

You can call XNAT's REST API from a script on your own computer, signed in as yourself. The script
opens your browser to sign in to Scout, then calls XNAT with the access token it gets back. It can do
whatever you can do in XNAT's web interface, and nothing more.

## Before You Start

- **You need access to XNAT.** If you can open XNAT from the launchpad, you have it.
- **Open XNAT in your browser once first.** XNAT creates your account the first time you open it, and
  turns scripts away until then.
- **Run the script on a computer with a web browser,** such as your laptop. It doesn't work from a
  Scout notebook: notebooks can't reach XNAT, and sign-in returns to the computer the script runs on.
- **Python 3.10 or later, with `requests`** (`pip install requests`).

XNAT's address is `xnat.` followed by your Scout address. If Scout is at `https://scout.example.edu`,
XNAT is at `https://xnat.scout.example.edu`.

## How Sign-In Works

XNAT publishes where to sign in at `/.well-known/oauth-protected-resource`, for example
`https://xnat.scout.example.edu/.well-known/oauth-protected-resource`. The script reads that, opens
your browser at Scout's sign-in page, and receives the result on a temporary address on your own
computer (`http://127.0.0.1` with a free port). If you're already signed in to Scout in that browser,
this takes a moment and needs nothing from you.

This is the standard OAuth sign-in for desktop apps (the authorization code flow with PKCE and a
loopback redirect, RFC 8252). Any OAuth library that supports it works too: use the authorization
server and the `default` client ID from that document, with no client secret.

## Example Script

Save this as `xnat_session.py` and set `XNAT` to your site's XNAT address:

```python
"""Sign in to XNAT through Scout in your browser, then call XNAT's REST API."""

import base64
import hashlib
import http.server
import secrets
import threading
import time
import urllib.parse
import webbrowser

import requests

XNAT = "https://xnat.scout.example.edu"


class XnatSession(requests.Session):
    """A requests session that sends your access token and renews it before it expires.

    Paths such as "/data/projects" are relative to XNAT's address.
    """

    def __init__(self, base_url, client_id, token_url, tokens):
        super().__init__()
        self.base_url = base_url
        self._client_id = client_id
        self._token_url = token_url
        self._store(tokens)

    def _store(self, tokens):
        self._access_token = tokens["access_token"]
        self._refresh_token = tokens["refresh_token"]
        self._expires_at = time.time() + tokens["expires_in"]

    def request(self, method, url, *args, **kwargs):
        if time.time() > self._expires_at - 60:
            response = requests.post(self._token_url, timeout=30, data={
                "grant_type": "refresh_token",
                "client_id": self._client_id,
                "refresh_token": self._refresh_token,
            })
            if response.status_code != 200:
                raise RuntimeError("Your Scout session has ended. Run the script again to sign in.")
            self._store(response.json())
        self.headers["Authorization"] = f"Bearer {self._access_token}"
        if url.startswith("/"):
            url = self.base_url + url
        return super().request(method, url, *args, **kwargs)


def sign_in(xnat_url):
    """Open the browser to sign in, and return an XnatSession once you have."""
    discovery = requests.get(f"{xnat_url}/.well-known/oauth-protected-resource", timeout=30).json()
    issuer = discovery["authorization_servers"][0]
    client_id = discovery["xnat_clients"]["default"]["client_id"]
    endpoints = requests.get(f"{issuer}/.well-known/openid-configuration", timeout=30).json()

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result = {}
    done = threading.Event()

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            # Ignore anything but this sign-in's answer, such as an old tab reloading.
            if parsed.path != "/callback" or params.get("state") != state:
                self.send_response(404)
                self.end_headers()
                return
            result.update(params)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Signed in. You can close this tab.")
            done.set()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Callback)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    webbrowser.open(endpoints["authorization_endpoint"] + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "scope": "openid",
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }))
    print("Sign in to Scout in the browser window that opened.")
    finished = done.wait(timeout=600)
    server.shutdown()
    if not finished or "code" not in result:
        raise RuntimeError(f"Sign-in failed: {result.get('error_description') or result.get('error') or 'no response'}")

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
    projects = xnat.get("/data/projects", params={"format": "json"}).json()["ResultSet"]["Result"]
    for project in projects:
        print(project["ID"], project["name"])
```

Run it with `python xnat_session.py`. It lists the projects you can see.

## Using the Session

`sign_in` returns a [requests](https://requests.readthedocs.io/) session, so you call XNAT the way you
would call any web API. For example, to download one scan's DICOM files as a zip:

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

XNAT's [REST API Directory](https://wiki.xnat.org/xnat-api/xnat-rest-api-directory) lists the
calls XNAT supports.

## Limits

- **Your session.** The script renews its access token every few minutes on its own. Access ends
  when your Scout session does: usually 8 hours after you signed in, or as soon as you sign out of
  Scout. Run the script again to sign in again.
- **Your permissions.** The script sees and changes only what you can in XNAT's web interface.
- **Don't send a browser User-Agent.** XNAT turns away an API request whose User-Agent looks like a
  web browser (status 500, `InvalidCsrfException`). The `requests` default is fine.
- **Go easy on XNAT.** Everyone shares it. Download a few files at a time, not hundreds at once.
