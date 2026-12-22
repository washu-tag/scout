"""One XNAT HTTP session per container.

Container Service sets XNAT_HOST, XNAT_USER, and XNAT_PASS (a token for the launching
user). Every basic-auth request without the session cookie opens a new HTTP session
against that user's concurrent-session cap, so log in once, reuse the cookie, and log
out at the end.

Open the session when you first need it, not at startup: an idle session times out
(15 minutes by default), and a long computation between login and upload loses it.
"""

import contextlib
import os


@contextlib.contextmanager
def xnat_session(**connect_kwargs):
    """xnatpy session. Logs in once, keeps the JSESSIONID, logs out on exit."""
    import xnat

    with xnat.connect(
        os.environ["XNAT_HOST"],
        user=os.environ["XNAT_USER"],
        password=os.environ["XNAT_PASS"],
        **connect_kwargs,
    ) as session:
        yield session


@contextlib.contextmanager
def rest_session(timeout=60):
    """requests session for code without xnatpy.

    Yields (session, host). Call session.get(f"{host}/data/...") without auth=: the
    cookie from the single login authenticates every request. Keep requests' default
    User-Agent: the /data REST API skips its CSRF token check for non-browser clients,
    so a browser-like User-Agent makes cookie-authenticated PUT, POST, and DELETE fail.
    """
    import requests

    host = os.environ["XNAT_HOST"].rstrip("/")
    session = requests.Session()
    response = session.get(
        f"{host}/data/JSESSION",
        auth=(os.environ["XNAT_USER"], os.environ["XNAT_PASS"]),
        timeout=timeout,
    )
    response.raise_for_status()
    try:
        yield session, host
    finally:
        try:
            session.delete(f"{host}/data/JSESSION", timeout=timeout)
        finally:
            session.close()
