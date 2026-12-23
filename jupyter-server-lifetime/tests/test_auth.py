import time

import pytest

from conftest import ISSUER, OTHER_KEY, token
from scout_jupyter_server_lifetime.auth import Unauthorized


def bearer(value: str) -> str:
    return f"Bearer {value}"


def test_the_caller_is_preferred_username(verifier):
    assert verifier.username(bearer(token(preferred_username="bob"))) == "bob"


def test_a_single_string_audience_is_accepted(verifier):
    assert verifier.username(bearer(token(aud="jupyter-server-lifetime"))) == "alice"


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        token(),
        bearer(token(aud=["launchpad", "scout-users-api"])),
        bearer(token(aud=None)),
        bearer(token(exp=int(time.time()) - 120)),
        bearer(token(key=OTHER_KEY)),
        bearer(token(iss=ISSUER + "-other")),
        bearer(token(typ="ID")),
        bearer(
            token(client_id="launchpad", preferred_username="service-account-launchpad")
        ),
        bearer(token(preferred_username="")),
        bearer(token(preferred_username=None)),
    ],
    ids=[
        "no header",
        "empty header",
        "no Bearer prefix",
        "other audience",
        "no audience",
        "expired",
        "bad signature",
        "other issuer",
        "id token",
        "service account",
        "empty username",
        "no username",
    ],
)
def test_refused(verifier, authorization):
    with pytest.raises(Unauthorized):
        verifier.username(authorization)
