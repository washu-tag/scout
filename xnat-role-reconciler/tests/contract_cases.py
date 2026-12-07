"""XNAT REST answers recorded from a real XNAT 1.10.2.1 and 1.10.1, and Keycloak
Admin REST answers recorded from a real Keycloak 26.8.2.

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
