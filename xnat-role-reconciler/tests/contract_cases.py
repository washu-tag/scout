"""XNAT REST answers recorded from a real XNAT 1.10.2.1 and 1.10.1, and Keycloak
Admin REST answers recorded from a real Keycloak 26.8.2; the account-sync block
at the end holds answers expected from source, which the CONTRACT_REAL=1 run binds.

`test_contract.py` asserts them against `FakeXnat` and `FakeKeycloak`, so the
fakes answer as the real services did. Each XNAT case: (id, setup, method, path
template, expected status, body rule). Body rules: "empty" (no bytes),
"json-list", "json-empty-list", "raw-login" (JSON content type, unquoted text),
"local-auth" (one localdb row with no authMethodId), "keycloak-link" (the
localdb row plus one openid/keycloak row), "site-roles" (a list of entries whose
`groups` hold the defined roles as `isRole` true and `id` "role:<name>"), "any".
Every auth-detail row carries a non-empty authUser and the xdatUsername of the
account it belongs to. A login ending in .json or .xml loses that ending unless the
path ends with a slash.
"""

from dataclasses import dataclass

from scout_xnat_role_reconciler.xnat import create_body

XNAT_CASES = [
    ("roles-unknown-login", "none", "GET", "/xapi/users/{missing}/roles", 200, "empty"),
    ("account-unknown-login", "none", "GET", "/xapi/users/{missing}", 500, "any"),
    (
        "authdetails-unknown-login",
        "none",
        "GET",
        "/xapi/users/authDetails/{missing}",
        200,
        "json-empty-list",
    ),
    (
        "authdetails-local-account",
        "account",
        "GET",
        "/xapi/users/authDetails/{login}",
        200,
        "local-auth",
    ),
    (
        "authdetails-linked-account",
        "account+link",
        "GET",
        "/xapi/users/authDetails/{login}",
        200,
        "keycloak-link",
    ),
    (
        "authdetails-linked-account-trailing-slash",
        "account+link",
        "GET",
        "/xapi/users/authDetails/{login}/",
        200,
        "keycloak-link",
    ),
    (
        "authdetails-json-ending-dropped",
        "account+link",
        "GET",
        "/xapi/users/authDetails/{login}.json",
        200,
        "keycloak-link",
    ),
    (
        "authdetails-xml-ending-dropped",
        "account+link",
        "GET",
        "/xapi/users/authDetails/{login}.xml",
        200,
        "keycloak-link",
    ),
    (
        "authdetails-trailing-slash-keeps-the-ending",
        "account+link",
        "GET",
        "/xapi/users/authDetails/{login}.json/",
        200,
        "json-empty-list",
    ),
    (
        "authdetails-bad-login-digit",
        "none",
        "GET",
        "/xapi/users/authDetails/1abc",
        400,
        "any",
    ),
    (
        "authdetails-bad-login-at",
        "none",
        "GET",
        "/xapi/users/authDetails/j%40d",
        400,
        "any",
    ),
    (
        "put-role-defined",
        "account",
        "PUT",
        "/xapi/users/{login}/roles/CustomFormManager",
        200,
        "empty",
    ),
    (
        "put-role-repeat",
        "account+role",
        "PUT",
        "/xapi/users/{login}/roles/CustomFormManager",
        200,
        "empty",
    ),
    (
        "put-role-undefined",
        "account",
        "PUT",
        "/xapi/users/{login}/roles/RrcContractNoSuchRole",
        200,
        "empty",
    ),
    (
        "delete-role",
        "account+role",
        "DELETE",
        "/xapi/users/{login}/roles/CustomFormManager",
        200,
        "empty",
    ),
    (
        "delete-role-absent",
        "account",
        "DELETE",
        "/xapi/users/{login}/roles/CustomFormManager",
        200,
        "empty",
    ),
    (
        "holders-never-granted",
        "none",
        "GET",
        "/xapi/users/roles/RrcContractNeverGranted",
        200,
        "json-empty-list",
    ),
    (
        "site-setting-primary-admin",
        "none",
        "GET",
        "/xapi/siteConfig/primaryAdminUsername",
        200,
        "raw-login",
    ),
    (
        "site-setting-received-file-user",
        "none",
        "GET",
        "/xapi/siteConfig/receivedFileUser",
        200,
        "raw-login",
    ),
    ("logins", "none", "GET", "/xapi/users", 200, "json-list"),
    (
        "put-role-unknown-login",
        "none",
        "PUT",
        "/xapi/users/{missing}/roles/CustomFormManager",
        404,
        "any",
    ),
    (
        "delete-role-unknown-login",
        "none",
        "DELETE",
        "/xapi/users/{missing}/roles/CustomFormManager",
        404,
        "any",
    ),
    (
        "site-roles",
        "roles",
        "GET",
        "/data/services/features?type=admin",
        200,
        "site-roles",
    ),
]

# Keycloak user search: (id, search value, exact, usernames that answer). The
# realm holds the users t-contract-ann and t-contract-joann.
KC_SEARCH_CASES = [
    ("exact-ignores-case", "T-CONTRACT-ANN", True, ["t-contract-ann"]),
    ("exact-no-substring", "contract-an", True, []),
    ("not-exact-substring", "contract-an", False, ["t-contract-ann"]),
]
# Fields of a brief user row (`/users`) and a brief member row (`/members`).
KC_BRIEF_USER_FIELDS = {"id", "username", "enabled"}
KC_BRIEF_MEMBER_FIELDS = {"id", "username", "enabled"}

SESSION_CASES = [
    ("bogus-session-cookie", "0123456789ABCDEF0123456789ABCDEF", 401),
    ("no-session-no-basic", None, 401),
]


# --- account sync (ADR 0049) ---------------------------------------------
#
# The answers below are expected from the XNAT 1.10.2.1 and openid plugin
# 2.0.0 source and the Keycloak 26.8.2 Admin REST API; the CONTRACT_REAL=1
# run against a real XNAT and Keycloak binds them.
#
# A sequence case runs its setup, then its steps in order, one second apart.
# Paths and JSON bodies name the case's accounts through placeholders:
# {login}, {login2}, {login3} (XNAT logins), {login_recased} ({login} in
# upper case), {user}, {user2} (Keycloak
# usernames of their auth links) and {missing} (a login no account has). Each
# placeholder has a random suffix against the real services.
#
# Setups: "none"; "linked" (an account at {login} created with the create
# body of `xnat.create_body`, linked to {user}); "disabled", "unverified"
# ("linked", then that flag cleared); "three" ({login} linked, {login2}
# disabled, {login3} unverified); "no-auth-row" ("linked", then every auth row
# of {login} deleted with SQL); "null-enabled" ("linked", then
# xdat_user.enabled of {login} set to NULL with SQL).
#
# Body rules: "any", "empty", "json-empty-list", "keycloak-link-only" (exactly
# one auth row: openid/keycloak naming {user}), "account-flags" ({login},
# enabled, verified), "profiles-three" (the rows of "three" with their flags),
# "profiles-login-disabled" ({login}'s row: enabled false, verified true),
# "profiles-omit-login" (no row for {login}), "caller-profile" (on 200, the
# profile of the signed-in account), "no-keycloak-link" (no openid/keycloak
# auth row).
#
# A step with `real_unverified` has a status taken from source reading only:
# the fake must answer it, and the real run records the real answer as a
# warning instead of failing.


@dataclass(frozen=True)
class Step:
    method: str
    path: str
    status: int | tuple[int, ...]
    body: str = "any"
    json: dict | None = None
    real_unverified: bool = False


@dataclass(frozen=True)
class SequenceCase:
    name: str
    setup: str
    steps: tuple[Step, ...]
    real_only: bool = False


def create(login="{login2}", user="{user2}", method_id="keycloak", **names) -> dict:
    """A create body; `names` replaces `first_name`, `last_name` or `email`."""
    profile = {"first_name": "Pat", "last_name": "Doe", "email": f"{user}@example.org"}
    body = create_body(login, user, **{**profile, **names})
    body["authorization"]["authMethodId"] = method_id
    return body


def read(body: str = "any", path: str = "/xapi/users/{login}/"):
    return Step("GET", path, 200, body)


def put(path: str) -> Step:
    return Step("PUT", path, 200, "empty")


def flag(name: str, value: str) -> Step:
    return put(f"/xapi/users/{{login}}/{name}/{value}")


def post(status: int, body: dict) -> Step:
    return Step("POST", "/xapi/users", status, json=body)


XNAT_SEQUENCE_CASES = [
    SequenceCase(
        "profiles-list",
        "three",
        (read(body="profiles-three", path="/xapi/users/profiles"),),
    ),
    SequenceCase(
        "account-flags-trailing-slash", "linked", (read(body="account-flags"),)
    ),
    SequenceCase(
        "account-json-ending-kept-with-slash",
        "linked",
        (Step("GET", "/xapi/users/{login}.json/", 500),),
    ),
    SequenceCase(
        "account-unknown-login-trailing-slash",
        "none",
        (Step("GET", "/xapi/users/{missing}/", 500),),
    ),
    SequenceCase(
        "account-fixed-path-login",
        "none",
        (Step("GET", "/xapi/users/profile/", (200, 500), "caller-profile"),),
        real_only=True,
    ),
    SequenceCase("create-existing-login", "linked", (post(409, create("{login}")),)),
    SequenceCase(
        "create-existing-login-bad-name",
        "linked",
        (post(400, create("{login}", first_name="a<b")),),
    ),
    *(
        SequenceCase(
            f"create-invalid-name-{case}", "none", (post(400, create(first_name=v)),)
        )
        for case, v in (
            ("lt", "a<b"),
            ("gt", "a>b"),
            ("amp", "a&b"),
            ("quote", 'a"b'),
            ("slash", "a/b"),
        )
    ),
    SequenceCase("create-blank-name", "none", (post(400, create(last_name="  ")),)),
    SequenceCase(
        "create-invalid-email", "none", (post(400, create(email="no-at-sign")),)
    ),
    SequenceCase(
        "create-unknown-provider",
        "none",
        (post(400, create(method_id="no-such-provider")),),
    ),
    SequenceCase(
        "create-duplicate-email",
        "linked",
        (post(201, create(email="{user}@example.org")),),
    ),
    SequenceCase("enabled-false", "linked", (flag("enabled", "false"),)),
    SequenceCase("enabled-true", "disabled", (flag("enabled", "true"),)),
    SequenceCase("verified-true", "unverified", (flag("verified", "true"),)),
    SequenceCase(
        "create-openid-no-password",
        "none",
        (
            post(201, create("{login}", "{user}")),
            read(body="keycloak-link-only", path="/xapi/users/authDetails/{login}/"),
        ),
    ),
    # XNAT 1.10.2.x compares logins case-sensitively (ADR 0049): a login in
    # another letter case makes a second account and leaves the first one's
    # auth link alone.
    SequenceCase(
        "create-login-case-differs",
        "linked",
        (
            post(201, create("{login_recased}")),
            read(body="keycloak-link-only", path="/xapi/users/authDetails/{login}/"),
        ),
    ),
    # XNAT 1.10.2.x saves the account before the openid plugin 2.0.0 auth
    # link (ADR 0049); a Keycloak username already linked on another account
    # is expected to fail the link save, leaving the account without an auth
    # row. The fake answers 500; the real status is unverified.
    SequenceCase(
        "create-link-on-another-account",
        "linked",
        (
            Step(
                "POST",
                "/xapi/users",
                500,
                json=create("{login2}", "{user}"),
                real_unverified=True,
            ),
            read(body="no-keycloak-link", path="/xapi/users/authDetails/{login2}/"),
            read(path="/xapi/users/{login2}/"),
        ),
    ),
    SequenceCase(
        "profiles-show-disable",
        "linked",
        (
            flag("enabled", "false"),
            read(body="profiles-login-disabled", path="/xapi/users/profiles"),
        ),
    ),
    SequenceCase(
        "account-without-auth-row",
        "no-auth-row",
        (
            read(body="json-empty-list", path="/xapi/users/authDetails/{login}/"),
            read(),
            read(body="profiles-omit-login", path="/xapi/users/profiles"),
        ),
    ),
    # XNAT's single-account read turns a NULL enabled into true
    # (XDATUser.isEnabled), the profile list into false (getInt == 1).
    SequenceCase(
        "null-enabled-reads-disagree",
        "null-enabled",
        (
            read(body="account-flags"),
            read(body="profiles-login-disabled", path="/xapi/users/profiles"),
        ),
        real_only=True,
    ),
]

# Keycloak cases: (id, setup, request, real_only). Setups: "names" (user
# {user} with first name, last name and email, in group {group}): {user}'s row
# has all three values; "no-last-name" (the same without a last name): the row
# has a first name and no lastName key. Requests: "members" (the group's brief member
# list), "user" (the brief exact search for {user}), "rename" (PUT the user
# with another username, as the realm administrator: 400, and the user keeps
# its id).
KC_ACCOUNT_CASES = [
    ("members-brief-has-names", "names", "members", False),
    ("members-brief-omits-empty-names", "no-last-name", "members", False),
    ("user-exact-brief-has-names", "names", "user", False),
    ("admin-rename-refused", "names", "rename", True),
]
