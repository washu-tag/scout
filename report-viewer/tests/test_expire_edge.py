"""POST /_scout/expire-edge: expiring the AWS load balancer's login cookies for this host."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from scout_report_viewer.app import create_app
from scout_report_viewer.config import settings

_FWD = "X-Amzn-Oidc-Accesstoken"
_ALB_COOKIES = [f"AWSELBAuthSessionCookie-{i}" for i in range(4)]


@pytest.mark.parametrize(
    "header, site, status",
    [
        (_FWD, "same-origin", 204),
        (_FWD, None, 204),
        (_FWD, "same-site", 403),
        (_FWD, "cross-site", 403),
        (_FWD, "none", 403),
        ("", "same-origin", 404),
        ("", None, 404),
        ("", "cross-site", 404),
    ],
    ids=[
        "header_set-sec_fetch_site_same_origin",
        "header_set-sec_fetch_site_absent",
        "header_set-sec_fetch_site_same_site",
        "header_set-sec_fetch_site_cross_site",
        "header_set-sec_fetch_site_none",
        "header_empty-sec_fetch_site_same_origin",
        "header_empty-sec_fetch_site_absent",
        "header_empty-sec_fetch_site_cross_site",
    ],
)
def test_expire_edge_answers_by_mode(monkeypatch, header, site, status):
    monkeypatch.setattr(settings, "forwarded_token_header", header)
    # Without a `with` block the app's lifespan (database pool) does not start; the route
    # needs none of it.
    client = TestClient(create_app(), base_url="https://report-viewer.example.test")
    for name in _ALB_COOKIES:
        client.cookies.set(name, "shard")
    headers = {"sec-fetch-site": site} if site else {}
    response = client.post("/_scout/expire-edge", headers=headers)
    assert response.status_code == status
    cookies = response.headers.get_list("set-cookie")
    if status != 204:
        assert cookies == []
        return
    assert response.content == b""
    assert sorted(c.split("=", 1)[0] for c in cookies) == _ALB_COOKIES
    for cookie in cookies:
        attributes = [a.strip() for a in cookie.split(";")]
        assert attributes[0].endswith('=""')
        assert "Max-Age=0" in attributes and "Path=/" in attributes
        assert "Secure" in attributes
        assert not any(a.lower().startswith("domain=") for a in attributes)
