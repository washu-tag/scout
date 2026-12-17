#!/usr/bin/env python3
"""Bootstrap script for Open WebUI declarative config.

Runs as a Job under Helm post-install/post-upgrade hooks (see
helm/open-webui-bootstrap/templates/job.yaml). Replaces what used to be a
chain of Ansible tasks doing kubectl-exec'd curls.

Phases:
1. Password migration. Rewrite the bootstrap user's bcrypt hash to match
   the configured password (no-op on a clean DB; recovers signin on any
   cluster where `open_webui_bootstrap_password` was rotated).
2. Signin or signup. Mint an admin JWT against OWUI's in-cluster Service.
   Falls through to /signup on a truly empty DB (gated by ENABLE_INITIAL_ADMIN_SIGNUP).
3. PersistentConfig re-push. Tool servers (full overwrite); DEFAULT_MODELS
   + TASK_MODEL + JWT_EXPIRES_IN + DEFAULT_INTERFACE_SETTINGS (GET-merge-POST
   to preserve siblings). RAG template is not pushed — Scout Explorer models
   inject no RAG context (native function calling skips knowledge; capability
   file_context: false skips attachments). Also force-disables chat sharing
   (chat.share) platform-wide (issue #506).
4. Filter functions, then 5. event functions. Both seed via
   /api/v1/functions: idempotent GET-create-or-update, set valves, toggle.
6. Prune functions not in the seeded set (config-authoritative).
7. Python tools. Idempotent GET-create-or-update against /api/v1/tools;
   `content_file` inlined as source, public-read grant so users can attach.
8. Prune tools not in the seeded set.
9. Skills from the Scout knowledge ConfigMap, public-read and active, then
   prune skills the bootstrap user owns that are no longer in it.
10. Custom models. Idempotent GET-create-or-update one per scout_models[].ui
   and openai_connections[].models[].ui entry, plus a plain file_context:
   false row for each other model the chart knows of (hidden when
   hideBaseModels, no access grants when created). An existing plain row
   keeps its other settings.
11. Sweep: file_context off on every other stored model.
12. rag.bypass_embedding_and_retrieval on, so uploads skip embedding (issue
   #1051). Only after steps 10 and 11, since with file_context on the bypass
   pastes each attachment's full text into the prompt.
13. OpenAI-compatible connections. Replaces OWUI's connection list when any
   are configured, minting OAuth2 client-credentials keys where set. Last, so
   a failed token request does not skip the steps above.

With --refresh-connections, runs only step 13 (the token-refresh CronJob).

Inputs (from env, set by the Job spec):
  OWUI_BASE_URL          — e.g., http://open-webui:80
  BOOTSTRAP_EMAIL        — primary key for the bootstrap admin user
  BOOTSTRAP_NAME         — display name
  BOOTSTRAP_PASSWORD     — bootstrap admin password (from a Secret)

Inputs (from /app/config/, mounted from a ConfigMap the chart renders):
  persistent_config.json — dict with tool_server_connections / default_model_id
                           / task_model_id / task_model_external_id
                           / enable_tags_generation / enable_follow_up_generation
                           / jwt_expires_in (any subset)
  filters.json           — list of filter-function specs; each entry's
                           `content_file` names a sibling file in /app/config/
                           whose contents are inlined as the filter `content`.
  events.json            — event-function specs; same shape as filters.json.
  tools.json             — list of Python-tool specs; same `content_file`
                           inline pattern as filters.json.
  models.json            — list of ModelForm payloads; each entry's
                           `params.system_file` names a sibling file whose
                           contents are inlined as `params.system`.
  openai_connections.json — list of connections; secrets are named by env var
                           (headersFromEnv, apiKeyEnv, oauth2.client*Env).

Inputs (from /app/knowledge/, the optional Scout knowledge ConfigMap):
  owui-system-prompt.md  — a params.system_file not found in /app/config/
  skills__<skill>__<path> — one key per shared skill file, / written as __;
  owui-skills__…          Open WebUI-only skills, same shape (notebook-skills__
                           keys are skipped)
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG_DIR = "/app/config"
KNOWLEDGE_DIR = "/app/knowledge"
SKILL_PREFIXES = ("skills__", "owui-skills__")
HTTP_TIMEOUT = 30
SIGNIN_RETRIES = 20
SIGNIN_RETRY_DELAY_SEC = 3

OWUI_BASE = os.environ["OWUI_BASE_URL"]
BOOTSTRAP_EMAIL = os.environ["BOOTSTRAP_EMAIL"]
BOOTSTRAP_NAME = os.environ["BOOTSTRAP_NAME"]
BOOTSTRAP_PASSWORD = os.environ["BOOTSTRAP_PASSWORD"]


def http(method, path, body=None, token=None):
    """Call OWUI and return (status_code, response_body_text)."""
    url = f"{OWUI_BASE}{path}"
    # urllib.urlopen accepts file://, ftp://, etc. by default; allowlist HTTP(S) only.
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Refusing to call non-HTTP(S) URL: {url}")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:  # noqa: S310
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except urllib.error.URLError as e:
        return 0, str(e)


def http_or_raise(method, path, body=None, token=None):
    """http() that raises on non-2xx. Returns response body text."""
    code, response = http(method, path, body=body, token=token)
    if not 200 <= code < 300:
        raise RuntimeError(f"{method} {path} failed: HTTP {code} {response}")
    return response


def get_merge_post(get_path, post_path, key, value, token):
    """OWUI's models/tasks config handlers unconditionally assign every form
    field — partial POSTs would clobber siblings. Read current, set one key,
    write back."""
    current = json.loads(http_or_raise("GET", get_path, token=token))
    current[key] = value
    http_or_raise("POST", post_path, current, token)


def load_config(filename):
    """Read /app/config/<filename> as JSON, or None if it's missing."""
    path = os.path.join(CONFIG_DIR, filename)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_text(filename):
    """Read <filename> from /app/config/, else /app/knowledge/, as raw text.

    Used to resolve filter `content_file` and model `params.system_file`
    references in the JSON payloads — bootstrap.py inlines these as `content`
    / `params.system` before POSTing to OWUI. Missing file is fatal: the
    payload references it explicitly, so silent skip would mask a bug.
    """
    for directory in (CONFIG_DIR, KNOWLEDGE_DIR):
        path = os.path.join(directory, filename)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f.read()
    raise FileNotFoundError(f"{filename} not in {CONFIG_DIR} or {KNOWLEDGE_DIR}")


def migrate_password():
    """Set the bootstrap user's bcrypt hash via OWUI's own DB session.

    Idempotent: rows that don't exist (clean DB) get a no-op; rows that exist
    get rehashed with a fresh salt. Lets signin succeed on the next attempt
    after a bootstrap-password rotation.
    """
    import bcrypt  # noqa: PLC0415  (kept lazy to give a cleaner error if missing)
    from open_webui.internal.db import get_db  # noqa: PLC0415
    from open_webui.models.auths import Auth  # noqa: PLC0415

    hashed = bcrypt.hashpw(BOOTSTRAP_PASSWORD.encode("utf-8"), bcrypt.gensalt()).decode(
        "utf-8"
    )
    with get_db() as db:
        row = db.query(Auth).filter(Auth.email == BOOTSTRAP_EMAIL).first()
        if row is not None:
            row.password = hashed
            db.commit()
            print(f"  migrated existing bcrypt hash for {BOOTSTRAP_EMAIL}")
        else:
            print(f"  no-op (no {BOOTSTRAP_EMAIL} row yet — fresh DB)")


def mint_admin_jwt(allow_signup=True):
    """Try signin first; fall back to signup on 400 (no such user / fresh DB).

    Retries the initial signin call to absorb pod-not-quite-ready races: OWUI's
    readiness probe can flip Ready before the Python process is bound to :8080.
    """
    signin_payload = {"email": BOOTSTRAP_EMAIL, "password": BOOTSTRAP_PASSWORD}
    last_code, last_body = 0, ""

    for attempt in range(SIGNIN_RETRIES):
        last_code, last_body = http("POST", "/api/v1/auths/signin", signin_payload)
        if last_code == 200:
            return json.loads(last_body)["token"], "signin"
        if last_code == 400:
            # Pydantic / auth-level rejection — won't fix itself on retry.
            break
        print(
            f"  signin attempt {attempt + 1}: HTTP {last_code}; retrying in {SIGNIN_RETRY_DELAY_SEC}s",
            file=sys.stderr,
        )
        time.sleep(SIGNIN_RETRY_DELAY_SEC)

    if not allow_signup:
        raise RuntimeError(
            f"Signin as {BOOTSTRAP_EMAIL} failed: HTTP {last_code} {last_body}"
        )

    signup_payload = {
        "name": BOOTSTRAP_NAME,
        "email": BOOTSTRAP_EMAIL,
        "password": BOOTSTRAP_PASSWORD,
    }
    signup_code, signup_body = http("POST", "/api/v1/auths/signup", signup_payload)
    if signup_code == 200:
        return json.loads(signup_body)["token"], "signup"

    raise RuntimeError(
        f"Bootstrap failed.\n"
        f"  signin: HTTP {last_code} {last_body}\n"
        f"  signup: HTTP {signup_code} {signup_body}\n"
        f"Diagnostic checklist:\n"
        f"  - Is ENABLE_INITIAL_ADMIN_SIGNUP=true in the OWUI pod env?\n"
        f"  - Did the OWUI pod restart after Helm picked up the env vars?\n"
        f"  - On a non-clean cluster where {BOOTSTRAP_EMAIL} was deleted but\n"
        f"    other users exist, /signup will fail with ACCESS_PROHIBITED —\n"
        f"    re-create the row manually (see the role README)."
    )


def push_persistent_config(token):
    cfg = load_config("persistent_config.json") or {}

    # Tool servers — full overwrite by design (handler unconditionally assigns).
    if cfg.get("tool_server_connections") is not None:
        http_or_raise(
            "POST",
            "/api/v1/configs/tool_servers",
            {"TOOL_SERVER_CONNECTIONS": cfg["tool_server_connections"]},
            token,
        )
        print(
            f'  tool_server_connections: pushed {len(cfg["tool_server_connections"])} entries'
        )

    if cfg.get("default_model_id"):
        get_merge_post(
            "/api/v1/configs/models",
            "/api/v1/configs/models",
            "DEFAULT_MODELS",
            cfg["default_model_id"],
            token,
        )
        print(f'  default_model_id: {cfg["default_model_id"]}')

    if cfg.get("task_model_id"):
        get_merge_post(
            "/api/v1/tasks/config",
            "/api/v1/tasks/config/update",
            "TASK_MODEL",
            cfg["task_model_id"],
            token,
        )
        print(f'  task_model_id: {cfg["task_model_id"]}')

    if cfg.get("task_model_external_id"):
        get_merge_post(
            "/api/v1/tasks/config",
            "/api/v1/tasks/config/update",
            "TASK_MODEL_EXTERNAL",
            cfg["task_model_external_id"],
            token,
        )
        print(f'  task_model_external_id: {cfg["task_model_external_id"]}')

    for key, owui_key in (
        ("enable_tags_generation", "ENABLE_TAGS_GENERATION"),
        ("enable_follow_up_generation", "ENABLE_FOLLOW_UP_GENERATION"),
    ):
        if cfg.get(key) is not None:
            get_merge_post(
                "/api/v1/tasks/config",
                "/api/v1/tasks/config/update",
                owui_key,
                bool(cfg[key]),
                token,
            )
            print(f"  {key}: {cfg[key]}")

    # Cap OWUI's session JWT to the Keycloak SSO lifetime.
    if cfg.get("jwt_expires_in"):
        get_merge_post(
            "/api/v1/auths/admin/config",
            "/api/v1/auths/admin/config",
            "JWT_EXPIRES_IN",
            cfg["jwt_expires_in"],
            token,
        )
        print(f'  jwt_expires_in: {cfg["jwt_expires_in"]}')

    # Keys merged into the defaults, so others set in the admin UI stay.
    if cfg.get("default_interface_settings"):
        current = json.loads(
            http_or_raise("GET", "/api/v1/auths/admin/config", token=token)
        )
        current["DEFAULT_INTERFACE_SETTINGS"] = {
            **(current.get("DEFAULT_INTERFACE_SETTINGS") or {}),
            **cfg["default_interface_settings"],
        }
        http_or_raise("POST", "/api/v1/auths/admin/config", current, token)
        print(
            f'  default_interface_settings: {json.dumps(cfg["default_interface_settings"])}'
        )

    # Force chat sharing off (issue #506). An OWUI shared chat re-runs its
    # report-viewer search live under the *recipient's* identity, but searches
    # are owner-scoped, so a shared chat's viewer 401s for anyone but the
    # author. user.permissions is seed-only PersistentConfig, so re-assert it
    # every deploy. The GET returns a complete UserPermissions object; flip the
    # one nested field and POST it back, preserving all sibling permissions.
    # (Only gates non-admins — OWUI exempts admins from the chat.share check.)
    perms = json.loads(
        http_or_raise("GET", "/api/v1/users/default/permissions", token=token)
    )
    if perms.get("chat", {}).get("share") is False:
        print("  chat.share: already disabled")
    else:
        perms.setdefault("chat", {})["share"] = False
        http_or_raise("POST", "/api/v1/users/default/permissions", perms, token)
        print("  chat.share: disabled (chat sharing off)")


def enable_rag_bypass(token):
    """Run only after push_models and sweep_file_context."""
    rag = json.loads(http_or_raise("GET", "/api/v1/retrieval/config", token=token))
    if rag.get("BYPASS_EMBEDDING_AND_RETRIEVAL") is True:
        print("  rag.bypass_embedding_and_retrieval: already enabled")
    else:
        http_or_raise(
            "POST",
            "/api/v1/retrieval/config/update",
            {"BYPASS_EMBEDDING_AND_RETRIEVAL": True},
            token,
        )
        rag = json.loads(http_or_raise("GET", "/api/v1/retrieval/config", token=token))
        if rag.get("BYPASS_EMBEDDING_AND_RETRIEVAL") is not True:
            raise RuntimeError("rag.bypass_embedding_and_retrieval did not turn on")
        print("  rag.bypass_embedding_and_retrieval: enabled")


def push_functions(token, config_file):
    """Upsert OWUI Functions (filter or event) from a config file. Both types
    live at /api/v1/functions and are seeded identically — create/update the
    content, set valves, and toggle global/active. Event functions ignore
    is_global (they dispatch on system events regardless), so their entries
    just leave enable_global at its default (false)."""
    for fn in load_config(config_file) or []:
        fn_id = fn["id"]
        fn_id_q = urllib.parse.quote(fn_id, safe="")
        payload = {
            "id": fn_id,
            "name": fn["name"],
            "content": load_text(fn["content_file"]),
            "meta": {"description": fn.get("description", "")},
        }

        exists_code, _ = http("GET", f"/api/v1/functions/id/{fn_id_q}", token=token)
        if exists_code == 200:
            http_or_raise(
                "POST", f"/api/v1/functions/id/{fn_id_q}/update", payload, token
            )
            print(f"  {fn_id}: updated")
        else:
            http_or_raise("POST", "/api/v1/functions/create", payload, token)
            print(f"  {fn_id}: created")

        if fn.get("valves"):
            http_or_raise(
                "POST",
                f"/api/v1/functions/id/{fn_id_q}/valves/update",
                fn["valves"],
                token,
            )

        current = json.loads(
            http_or_raise("GET", f"/api/v1/functions/id/{fn_id_q}", token=token)
        )

        desired_global = fn.get("enable_global", False)
        if current.get("is_global", False) != desired_global:
            http_or_raise(
                "POST", f"/api/v1/functions/id/{fn_id_q}/toggle/global", token=token
            )
            print(f"  {fn_id}: is_global → {desired_global}")

        desired_active = fn.get("enable_active", True)
        if current.get("is_active", False) != desired_active:
            http_or_raise("POST", f"/api/v1/functions/id/{fn_id_q}/toggle", token=token)
            print(f"  {fn_id}: is_active → {desired_active}")


def reconcile(token, list_path, delete_path, config_files, kind):
    """Delete objects at list_path not seeded from config_files. Skips when the
    desired set is empty so a failed config render can't wipe everything."""
    desired = {i["id"] for cf in config_files for i in (load_config(cf) or [])}
    if not desired:
        print(f"  skip: no managed {kind}s loaded")
        return
    for obj in json.loads(http_or_raise("GET", list_path, token=token)):
        obj_id = obj.get("id")
        if obj_id and obj_id not in desired:
            obj_id_q = urllib.parse.quote(obj_id, safe="")
            http_or_raise("DELETE", delete_path.format(id=obj_id_q), token=token)
            print(f"  pruned unmanaged {kind}: {obj_id}")


def push_tools(token):
    """Upsert Python tools against /api/v1/tools. Tools attach per-model
    via toolIds (no global/active toggles), so we push source, meta,
    valves, and re-assert public-read access grants."""
    public_read = [
        {"principal_type": "user", "principal_id": "*", "permission": "read"}
    ]
    for t in load_config("tools.json") or []:
        tool_id = t["id"]
        tool_id_q = urllib.parse.quote(tool_id, safe="")
        payload = {
            "id": tool_id,
            "name": t["name"],
            "content": load_text(t["content_file"]),
            "meta": {
                "description": t.get("description", ""),
                "manifest": t.get("manifest", {}),
            },
            "access_grants": public_read,
        }
        exists_code, _ = http("GET", f"/api/v1/tools/id/{tool_id_q}", token=token)
        if exists_code == 200:
            http_or_raise(
                "POST", f"/api/v1/tools/id/{tool_id_q}/update", payload, token
            )
            print(f"  {tool_id}: updated")
        else:
            http_or_raise("POST", "/api/v1/tools/create", payload, token)
            print(f"  {tool_id}: created")

        if t.get("valves"):
            http_or_raise(
                "POST",
                f"/api/v1/tools/id/{tool_id_q}/valves/update",
                t["valves"],
                token,
            )

        # Re-assert public-read access grants on every run via the dedicated
        # endpoint. The update payload's `access_grants` is only honored on
        # create, so this ensures the grant stays correct even if someone
        # edited it in the UI.
        http_or_raise(
            "POST",
            f"/api/v1/tools/id/{tool_id_q}/access/update",
            {"access_grants": public_read},
            token,
        )


def load_skills():
    """Group the knowledge ConfigMap's shared and Open WebUI skill keys by skill."""
    skills = {}
    if not os.path.isdir(KNOWLEDGE_DIR):
        return skills
    for key in sorted(os.listdir(KNOWLEDGE_DIR)):
        if not key.startswith(SKILL_PREFIXES):
            continue
        skill_id, _, path = key.split("__", 1)[1].partition("__")
        with open(os.path.join(KNOWLEDGE_DIR, key), encoding="utf-8") as f:
            skills.setdefault(skill_id, {})[path.replace("__", "/")] = f.read()
    return skills


def skill_frontmatter(text):
    meta = {}
    if text.startswith("---\n"):
        for line in text[4:].split("\n---", 1)[0].splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip()] = value.strip()
    return meta


def push_skills(token):
    """Upsert each skill, public-read and active, then prune removed skills the
    bootstrap user owns."""
    public_read = [
        {"principal_type": "user", "principal_id": "*", "permission": "read"}
    ]
    skills = load_skills()
    if not skills:
        print("  no skills in the knowledge ConfigMap")
    for skill_id, files in skills.items():
        meta = skill_frontmatter(files.get("SKILL.md", ""))
        payload = {
            "id": skill_id,
            "name": meta.get("name", skill_id),
            "description": meta.get("description", ""),
            "files": [{"path": p, "content": c} for p, c in sorted(files.items())],
            "is_active": True,
        }
        skill_id_q = urllib.parse.quote(skill_id, safe="")
        code, body = http("GET", f"/api/v1/skills/id/{skill_id_q}", token=token)
        if code == 200:
            payload["expected_version_id"] = json.loads(body).get("version_id")
            http_or_raise(
                "POST", f"/api/v1/skills/id/{skill_id_q}/update", payload, token
            )
            print(f"  {skill_id}: updated")
        else:
            http_or_raise("POST", "/api/v1/skills/create", payload, token)
            print(f"  {skill_id}: created")
        http_or_raise(
            "POST",
            f"/api/v1/skills/id/{skill_id_q}/access/update",
            {"access_grants": public_read},
            token,
        )

    owner = json.loads(http_or_raise("GET", "/api/v1/auths/", token=token))["id"]
    for skill in json.loads(http_or_raise("GET", "/api/v1/skills/", token=token)):
        if skill.get("user_id") == owner and skill["id"] not in skills:
            skill_id_q = urllib.parse.quote(skill["id"], safe="")
            http_or_raise(
                "DELETE", f"/api/v1/skills/id/{skill_id_q}/delete", token=token
            )
            print(f"  pruned removed skill: {skill['id']}")


def fetch_client_credentials_token(oauth2):
    form = {
        "grant_type": "client_credentials",
        "client_id": os.environ[oauth2["clientIdEnv"]],
        "client_secret": os.environ[oauth2["clientSecretEnv"]],
    }
    if oauth2.get("scope"):
        form["scope"] = oauth2["scope"]
    url = oauth2["tokenUrl"]
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS token URL: {url}")
    req = urllib.request.Request(
        url, data=urllib.parse.urlencode(form).encode("utf-8"), method="POST"
    )
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8"))["access_token"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {e.read().decode('utf-8')}") from e


def push_openai_connections(token):
    """Replace OWUI's OpenAI connections with the configured set. No-op when
    none are configured, so hand-managed connections are left alone. A failed
    token request keeps that connection's current key, saves the rest, then
    raises."""
    connections = load_config("openai_connections.json") or []
    if not connections:
        print("  skip: no connections configured")
        return

    current = json.loads(http_or_raise("GET", "/openai/config", token=token))
    current_urls = current.get("OPENAI_API_BASE_URLS") or []
    current_keys = current.get("OPENAI_API_KEYS") or []

    tokens, failures = {}, []
    urls, keys, configs = [], [], {}
    for i, c in enumerate(connections):
        key = ""
        if c.get("oauth2"):
            o = c["oauth2"]
            cache_key = (
                o["tokenUrl"],
                o.get("scope"),
                o["clientIdEnv"],
                o["clientSecretEnv"],
            )
            if cache_key not in tokens:
                try:
                    tokens[cache_key] = fetch_client_credentials_token(o)
                except (RuntimeError, OSError, KeyError, ValueError) as e:
                    tokens[cache_key] = None
                    failures.append(f'{o["tokenUrl"]}: {type(e).__name__}: {e}')
            key = tokens[cache_key]
            if key is None:
                same = i < len(current_urls) and current_urls[i] == c["url"]
                key = current_keys[i] if same and i < len(current_keys) else ""
        elif c.get("apiKeyEnv"):
            key = os.environ[c["apiKeyEnv"]]

        cfg = {
            "enable": True,
            "tags": [],
            "prefix_id": c.get("prefixId", ""),
            "model_ids": c.get("modelIds", []),
            "connection_type": "external",
            "auth_type": "bearer" if key else "none",
            "headers": {
                h: os.environ[env] for h, env in c.get("headersFromEnv", {}).items()
            },
        }
        if c.get("apiType") == "responses":
            cfg["api_type"] = "responses"

        urls.append(c["url"])
        keys.append(key)
        configs[str(i)] = cfg
        print(
            f'  {c["url"]} ({c.get("apiType", "chat_completions")}): {len(cfg["model_ids"])} models'
        )

    http_or_raise(
        "POST",
        "/openai/config/update",
        {
            "ENABLE_OPENAI_API": True,
            "OPENAI_API_BASE_URLS": urls,
            "OPENAI_API_KEYS": keys,
            "OPENAI_API_CONFIGS": configs,
        },
        token,
    )
    # Refresh OWUI's cached model list.
    http_or_raise("GET", "/api/models", token=token)
    if failures:
        raise RuntimeError("Token request failed:\n  " + "\n  ".join(failures))


def dedupe_models(models):
    """One payload per id. A Scout Explorer row beats a plain one, and an
    active plain row beats an inactive one, so a tag listed without ui stays
    visible when another entry names it as its base."""

    def rank(m):
        return (not m.get("plain"), m.get("is_active", True))

    chosen = {}
    for m in models:
        if not m.get("id"):
            raise RuntimeError(f"model payload missing id: {m}")
        kept = chosen.get(m["id"])
        if kept is None or rank(m) > rank(kept):
            chosen[m["id"]] = m
    return list(chosen.values())


def disable_file_context(existing, token, is_active=None):
    """Save an existing model back with only file_context (and is_active, when
    given) changed. The update leaves its owner and access grants alone."""
    form = {
        k: existing.get(k) for k in ("id", "base_model_id", "name", "meta", "params")
    }
    form["meta"] = dict(form["meta"] or {})
    form["meta"]["capabilities"] = {
        **(form["meta"].get("capabilities") or {}),
        "file_context": False,
    }
    if is_active is not None:
        form["is_active"] = is_active
    model_id_q = urllib.parse.quote(existing["id"], safe="")
    http_or_raise("POST", f"/api/v1/models/model/update?id={model_id_q}", form, token)


def file_context_off(model):
    return ((model.get("meta") or {}).get("capabilities") or {}).get(
        "file_context"
    ) is False


def push_models(token):
    for m in dedupe_models(load_config("models.json") or []):
        plain = m.pop("plain", False)
        # Inline the system prompt from its referenced file. Keeps the JSON
        # payload small and avoids duplicating ~24 KB of prompt across every
        # Scout Explorer entry. Plain rows leave `params` empty, so there's
        # nothing to inline for them.
        system_file = m.get("params", {}).pop("system_file", None)
        if system_file:
            m["params"]["system"] = load_text(system_file)

        # Helm sorts map keys, so options come as a list to keep picker order.
        for control in m.get("params", {}).get("model_controls", {}).values():
            if isinstance(control.get("options"), list):
                control["options"] = {
                    o["id"]: {k: v for k, v in o.items() if k != "id"}
                    for o in control["options"]
                }

        model_id_q = urllib.parse.quote(m["id"], safe="")
        exists_code, body = http(
            "GET", f"/api/v1/models/model?id={model_id_q}", token=token
        )
        existing = json.loads(body) if exists_code == 200 else None
        # A plain row the model already has keeps its admin edits and access.
        if plain and existing:
            same_state = existing.get("is_active") == m["is_active"]
            if file_context_off(existing) and same_state:
                print(f'  {m["id"]}: unchanged')
            else:
                disable_file_context(existing, token, is_active=m["is_active"])
                print(f'  {m["id"]}: file_context off')
            continue
        if existing:
            http_or_raise(
                "POST", f"/api/v1/models/model/update?id={model_id_q}", m, token
            )
            print(f'  {m["id"]}: updated')
        else:
            http_or_raise("POST", "/api/v1/models/create", m, token)
            print(f'  {m["id"]}: created')

        # Since OWUI 0.12.4 the update payload's access_grants are ignored, so
        # re-assert them through the dedicated endpoint, as push_tools does.
        if "access_grants" in m:
            http_or_raise(
                "POST",
                "/api/v1/models/model/access/update",
                {"id": m["id"], "access_grants": m["access_grants"]},
                token,
            )


def sweep_file_context(token):
    """Turn file_context off on every stored model models.json doesn't manage,
    such as workspace models users made. A model that fails to save is
    reported and skipped, so one bad row doesn't fail the deploy."""
    managed = {m.get("id") for m in load_config("models.json") or []}
    models = json.loads(http_or_raise("GET", "/api/v1/models/all", token=token))
    changed = 0
    for existing in models:
        if existing.get("id") in managed or file_context_off(existing):
            continue
        try:
            disable_file_context(existing, token)
        except RuntimeError as e:
            print(f'  WARNING: {existing.get("id")}: file_context left on: {e}')
            continue
        print(f'  {existing["id"]}: file_context off')
        changed += 1
    if not changed:
        print("  no changes")


def refresh_connections():
    print(
        f"Refreshing OpenAI-compatible connections on {OWUI_BASE} as {BOOTSTRAP_EMAIL}"
    )
    token, _ = mint_admin_jwt(allow_signup=False)
    push_openai_connections(token)
    print("Refresh complete.")


def main():
    print(f"Bootstrap against {OWUI_BASE} as {BOOTSTRAP_EMAIL}")

    print("Migrating bootstrap user password (idempotent)...")
    migrate_password()

    print("Minting admin JWT...")
    token, via = mint_admin_jwt()
    print(f"  JWT acquired via {via}")

    print("Pushing PersistentConfig...")
    push_persistent_config(token)

    print("Configuring filter functions...")
    push_functions(token, "filters.json")

    print("Configuring event functions...")
    push_functions(token, "events.json")

    print("Pruning unmanaged functions...")
    reconcile(
        token,
        "/api/v1/functions/",
        "/api/v1/functions/id/{id}/delete",
        ["filters.json", "events.json"],
        "function",
    )

    print("Configuring Python tools...")
    push_tools(token)

    print("Pruning unmanaged tools...")
    reconcile(
        token,
        "/api/v1/tools/",
        "/api/v1/tools/id/{id}/delete",
        ["tools.json"],
        "tool",
    )

    print("Configuring skills...")
    push_skills(token)

    print("Configuring custom models...")
    push_models(token)

    print("Turning off file_context on unmanaged models...")
    sweep_file_context(token)

    print("Turning on RAG bypass...")
    enable_rag_bypass(token)

    print("Configuring OpenAI-compatible connections...")
    push_openai_connections(token)

    print("Bootstrap complete.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--refresh-connections"]:
        refresh_connections()
    else:
        main()
