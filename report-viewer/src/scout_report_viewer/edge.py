"""POST /_scout/expire-edge: ends the AWS load balancer's login for this host.

On AWS an Application Load Balancer (ALB) signs the browser in before any request reaches
this app, and keeps that login in the ALB's own cookies `AWSELBAuthSessionCookie-0` to `-3`
(an ALB feature: one cookie split into up to four parts). Scout's sign-out page calls this
REST endpoint from the app's own host, and the app answers with those four cookies expired,
so the browser's next request to this host asks for a new sign-in.

The setting `forwarded_token_header` is set only behind such a load balancer, so the
endpoint answers 404 when it is empty (on-prem, where oauth2-proxy holds the login).

The route has no `get_current_user` dependency: a browser whose token has already expired
must still be able to drop its cookies, and the answer carries no data.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from .config import settings

# The ALB's session cookie, as the ALB splits it.
ALB_SESSION_COOKIES = tuple(f"AWSELBAuthSessionCookie-{i}" for i in range(4))

router = APIRouter()


@router.post("/_scout/expire-edge", include_in_schema=False)
def expire_edge(request: Request) -> Response:
    if not settings.forwarded_token_header:
        raise HTTPException(status_code=404, detail="Not Found")
    # A browser names where a request comes from in Sec-Fetch-Site; only a page of this
    # app's own origin may end the login.
    site = request.headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        raise HTTPException(
            status_code=403,
            detail="Sign-out is accepted only from this app's own pages.",
        )
    response = Response(status_code=204)
    for name in ALB_SESSION_COOKIES:
        # No Domain attribute: the ALB sets its cookies for this host only.
        response.delete_cookie(name, path="/", secure=True, httponly=True)
    return response
