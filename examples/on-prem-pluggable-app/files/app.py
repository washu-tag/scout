"""The whole service: one page, standard library only, no dependencies.

Replace this with your real app. The chart around it is the part worth copying.
"""

import html
import json
import logging
import os
import ssl
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))

# oauth2-proxy sets this at the ingress (ADR 0022). It is worth trusting only
# because the edge gate is the sole route to this pod.
USER_HEADER = "X-Auth-Request-Preferred-Username"

# Set only when the chart is installed with trino.enabled.
TRINO_URL = os.environ.get("TRINO_URL")
TOKEN_URL = os.environ.get("TOKEN_URL")
PRINCIPAL_CLIENT_ID = os.environ.get("PRINCIPAL_CLIENT_ID")
PRINCIPAL_CLIENT_SECRET = os.environ.get("PRINCIPAL_CLIENT_SECRET")
SCOUT_CA = "/etc/scout-ca/ca.crt"
APP_VIEW_SQL = "SELECT count(*) FROM delta.app_views.patient_id_links"

log = logging.getLogger("example-app")

page_views = 0
page_views_lock = threading.Lock()

PAGE = """<!doctype html>
<meta charset="utf-8"><title>Example Pluggable App</title>
<style>
body {{ font: 15px/1.7 ui-sans-serif, system-ui, sans-serif; max-width: 40rem;
       margin: 4rem auto; padding: 0 1rem; color: #222 }}
dt {{ font-weight: 600; margin-top: 1rem }}
code {{ background: #f2f2f2; padding: .1rem .3rem; border-radius: 3px }}
</style>
<h1>Example Pluggable App</h1>
<p>This app's Helm chart registered its own launchpad chip and its own Keycloak
client. Nothing in the Scout base realm mentions it.</p>
<dl>
  <dt>Signed in as</dt>
  <dd><code>{user}</code>, from the <code>{header}</code> header the
      oauth2-proxy edge gate put on this request</dd>
{trino}
</dl>
"""

TRINO_ITEM = """
  <dt>Rows in <code>patient_id_links</code>, read from Trino as the app itself</dt>
  <dd>{rows}</dd>
"""


def principal_token() -> str:
    """A token addressed to Trino, for the app's AppPrincipal."""
    body = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": PRINCIPAL_CLIENT_ID,
            "client_secret": PRINCIPAL_CLIENT_SECRET,
            "scope": "trino-audience",
        }
    ).encode()
    # The chart sets TOKEN_URL; no request can change it.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    with urllib.request.urlopen(TOKEN_URL, data=body, timeout=10) as response:
        return json.load(response)["access_token"]


def trino_rows(sql: str) -> list:
    """One query's rows, over Trino's HTTP protocol. A real app uses a Trino
    client library, which does the same: a bearer token, Scout's CA, no user."""
    context = ssl.create_default_context(cafile=SCOUT_CA)
    headers = {"Authorization": f"Bearer {principal_token()}"}
    request = urllib.request.Request(
        f"{TRINO_URL}/v1/statement", data=sql.encode(), headers=headers
    )
    rows = []
    while request is not None:
        # TRINO_URL comes from the chart, then nextUri from Trino, verified by
        # Scout's CA.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(request, context=context, timeout=30) as response:
            result = json.load(response)
        if "error" in result:
            raise RuntimeError(result["error"]["message"])
        rows += result.get("data", [])
        next_uri = result.get("nextUri")
        request = (
            urllib.request.Request(next_uri, headers=headers) if next_uri else None
        )
    return rows


def trino_item() -> str:
    if not TRINO_URL:
        return ""
    try:
        rows = str(trino_rows(APP_VIEW_SQL)[0][0])
    except Exception as exc:  # noqa: BLE001
        log.warning("reading the app view failed: %s", exc)
        rows = f"Unavailable: {exc}"
    return TRINO_ITEM.format(rows=html.escape(rows))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        global page_views
        if self.path == "/healthz":
            body, content_type = b"ok", "text/plain; charset=utf-8"
        elif self.path == "/metrics":
            body = (
                "# HELP example_app_page_views_total Pages served.\n"
                "# TYPE example_app_page_views_total counter\n"
                f"example_app_page_views_total {page_views}\n"
            ).encode()
            content_type = "text/plain; version=0.0.4; charset=utf-8"
        else:
            with page_views_lock:
                page_views += 1
            user = self.headers.get(USER_HEADER)
            if user is None:
                log.warning("%s requested without %s header", self.path, USER_HEADER)
            body = PAGE.format(
                user=html.escape(user or "(header absent)"),
                header=USER_HEADER,
                trino=trino_item(),
            ).encode()
            content_type = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        level = logging.DEBUG if self.path in ("/healthz", "/metrics") else logging.INFO
        user = self.headers.get(USER_HEADER, "-")
        log.log(level, '"%s" %s user=%s', self.requestline, code, user)

    def log_message(self, format, *args):  # noqa: A002
        log.warning("%s - %s", self.address_string(), format % args)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    log.info("listening on :%s", PORT)
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
