"""Sign-in and the session's tokens: the access-token checks, refresh and rotation, the code
flow's callback, and what each answer does to the session cookie."""

from data_explorer_app import xnat
from data_explorer_app.app import create_app
from data_explorer_app.auth import User
from data_explorer_app.oidc import SESSION_COOKIE
from data_explorer_app.settings import Settings
from fastapi.responses import Response
from fastapi.testclient import TestClient


def test_a_renewed_refresh_token_is_kept_on_a_route_that_answers_itself(monkeypatch):
    app = create_app(Settings(session_secret="s" * 32, client_secret="c" * 32))

    async def access_token(refresh_token):
        assert refresh_token == "old"
        return "access", "renewed"

    async def exchange_for(access_token, scope, refused):
        return "for-xnat"

    async def get(settings, token, path, params):
        assert token == "for-xnat"
        return Response(b"{}", media_type="application/json")

    monkeypatch.setattr(app.state.oidc, "access_token", access_token)
    monkeypatch.setattr(app.state.oidc, "exchange_for", exchange_for)
    monkeypatch.setattr(app.state.verifier, "verify", lambda t: User("jsmith", t))
    monkeypatch.setattr(xnat, "get", get)
    client = TestClient(app)
    client.cookies.set(
        SESSION_COOKIE, app.state.cookies.seal({"rt": "old", "name": "J"})
    )
    response = client.get("/api/xnat/data/projects")
    assert response.status_code == 200
    sealed = response.cookies.get(SESSION_COOKIE).strip('"')
    assert app.state.cookies.open(sealed, 60) == {"rt": "renewed", "name": "J"}
