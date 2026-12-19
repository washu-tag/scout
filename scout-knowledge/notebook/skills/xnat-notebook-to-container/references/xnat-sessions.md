# XNAT auth and HTTP sessions in containers

## What the container gets

Container Service sets these environment variables on every container it launches:

| Variable | Value |
|---|---|
| `XNAT_HOST` | The site's processing URL if set, else the site URL |
| `XNAT_USER` | Alias of a token issued for the launching user at launch |
| `XNAT_PASS` | Secret of that token |
| `XNAT_WORKFLOW_ID`, `XNAT_EVENT_ID` | The launch's workflow and event IDs |

The token acts as the launching user, with that user's permissions. Container Service
invalidates it when it finalizes the container. Alias tokens also expire after the site's
alias token timeout (2 days by default), so a job that runs longer loses REST access.

XNAT's JupyterHub sets `XNAT_HOST`, `XNAT_USER`, and `XNAT_PASS` the same way when it
starts a server, plus `XNAT_DATA=/data`, `XNAT_XSI_TYPE`, `XNAT_ITEM_ID`, and
`JUPYTERHUB_ROOT_DIR=/workspace/<username>`, so code that reads the three standard
variables works in both places. Other notebook servers, Scout's among them, set none of
them: code written there gets its XNAT URL and credentials some other way (a config file,
a prompt, a literal). In the container, replace that with the three variables.

## Why sessions proliferate

XNAT authenticates a basic-auth request that carries no `JSESSIONID` cookie from scratch
and creates a new HTTP session for it. Each session belongs to the launching user and
lives until it times out (15 minutes idle by default).

Measured on a local XNAT with an alias token: 10 GETs with `auth=` and no shared
session opened 10 sessions. 10 GETs through `rest_session()` opened 1, and xnatpy 0.4.3
through `xnat_session()` opened 1. Both closed theirs on exit.

XNAT caps concurrent sessions per user (`concurrentMaxSessions`, default 1000) and, at
the cap, refuses new logins instead of expiring old sessions. A container that makes
every request with fresh basic auth uses up the user's sessions. 50 containers making
20 such calls each fill the default cap. After that, the user can't log in to the web
UI, and their other containers and notebooks fail authentication, until sessions time
out.

## The rule

At most one XNAT HTTP session per container, opened when first needed and closed at the
end. Prefer no session at all:

1. Inputs come from mounts, not REST downloads. Container Service mounts the archive
   directory of the object an input provides files for.
2. Outputs leave through output handlers, not REST uploads. Container Service uploads
   files from the output mount after the container exits successfully, as the launching
   user.
3. Only what those can't do (reading metadata, creating an assessor, setting a field) goes
   through REST, on one session.

## Patterns

xnatpy (any version from 0.4.3 on): `xnat.connect()` logs in once with basic auth, keeps
the `JSESSIONID`, and sends only the cookie afterward. A background thread keeps the
session alive. `disconnect()`, also called on leaving a `with` block, sends
`DELETE /data/JSESSION` to end the session on the server. Use `templates/xnat_client.py`.

```python
from xnat_client import xnat_session

with xnat_session() as session:          # one login
    exp = session.experiments[experiment_id]
    ...                                  # every call reuses the cookie
                                         # leaving the block logs out
```

requests only: one `requests.Session`, one basic-auth call to `/data/JSESSION`, then cookie
only. `xnat_client.rest_session()` does this.

Shell (curl): one login to `/data/JSESSION`, then the cookie, then a logout. NRG's
`protocolcheck` container in NrgXnat/docker-images works this way, without the logout.

```bash
jsession=$(curl -sf -u "$XNAT_USER:$XNAT_PASS" -X POST "$XNAT_HOST/data/JSESSION")
trap 'curl -s --cookie "JSESSIONID=$jsession" -X DELETE "$XNAT_HOST/data/JSESSION" >/dev/null' EXIT
curl -sf --cookie "JSESSIONID=$jsession" "$XNAT_HOST/data/experiments/$SESSION_ID?format=xml" -o session.xml
```

pyxnat: one `Interface` per container, created once and passed around. Verify with the
session count below before relying on it.

## Anti-patterns to remove

| Pattern | Problem | Fix |
|---|---|---|
| `requests.get(url, auth=(user, pw))` per call | New session per call | One `requests.Session`, or xnatpy |
| `xnat.connect(...)` inside a loop or helper called per item | New session per call; never closed if not disconnected | Connect once, pass the session in |
| `connect()` without `with` or `disconnect()` | Session lives until timeout | `with` block, or `finally: session.disconnect()` |
| `!curl -u $XNAT_USER:$XNAT_PASS ...` in a cell | New session per call, secret in the process list | Python with one session, or no REST |
| `$XNAT_PASS` in `command-line` | Secret in the process list and the container record | Read it from the environment in code |
| REST download of files that a mount could provide | Slow, many requests | Mount the resource |
| REST upload at the end of a long job | The idle session can time out first | Output handler; or connect only at upload time |
| Login at startup, hours of compute, then upload | Same timeout problem; holds a session for hours | Connect when first needed |
| Parallel workers each logging in | One session per worker | Do REST work in the parent only |

## Checking session counts on a development XNAT

Admin credentials are needed for `/xapi/users/active`. Use a development XNAT with
synthetic data only.

```bash
# As the test user: issue a token for the test run.
curl -s -u "$TEST_USER" "$XNAT/data/services/tokens/issue"      # prints alias and secret

# As an admin, before, during, and after the run:
curl -s -u "$ADMIN" "$XNAT/xapi/users/active" | jq --arg u "<test-user>" '.[$u].count // 0'

# Run the container with the token.
docker run --rm -e XNAT_HOST="$XNAT" -e XNAT_USER="<alias>" -e XNAT_PASS="<secret>" ...
```

Expected: the count rises by at most one while the container runs and returns to the
starting value after it exits. A count that keeps rising during the run means a
per-request login. A count that stays up after the run means a missing logout (it clears
after the session timeout).

Each `curl -u` call opens a session of its own: the token-issue call adds one for the test
user, and the checks add admin sessions. Take the baseline after issuing the token.
