# Open WebUI Role

Deploys Open WebUI with Ollama for AI-powered chat interface in Scout.

## Overview

Open WebUI provides a user-friendly interface for interacting with language models via Ollama. In Scout, it's configured with:
- **Keycloak OAuth** for authentication and role-based access control
- **Scout report-viewer tool** (in-image Python tool) for cohort-shaped natural-language querying of radiology reports
- **Valkey** for distributed websocket coordination

## Deployment

```bash
cd ansible
make install-chat
```

The role automatically:
- Creates PostgreSQL database and Valkey instance for Open WebUI
- Deploys Ollama and Open WebUI via Helm
- Pulls configured Ollama models
- Creates each entry in `scout_models` as a Modelfile-derived variant with extended-context parameters baked in. Default ships one: `gemma4-31b-long` (preload, default + task model)
- Mints an admin JWT via the in-cluster Service and uses it to seed filter functions, custom Scout Explorer models, and other OWUI resources via the REST API on every deploy (see [Bootstrap & Migration](#bootstrap--migration) and [Post-Deployment Configuration](#post-deployment-configuration))

### Air-Gapped Deployment

In air-gapped environments (`air_gapped: true`), both model pulling and Scout model creation run on the staging node:

- Models are downloaded to shared NFS storage (`ollama_nfs_path`)
- The air-gapped cluster mounts this NFS read-only
- Scout custom model creation also runs on staging with NFS storage

**Required for air-gapped:**
- `ollama_nfs_path`: Shared NFS path accessible by both staging and cluster

### Read-only model storage

The model store must contain `blobs`, `manifests`, and `manifests-v2` before
Ollama starts with a read-only mount. Ollama 0.40.16 tries to create
`manifests-v2` even when listing older models. If it is missing, `/api/tags`
returns HTTP 500 and the NFS-aware liveness check restarts the server.

`make install-chat` creates the three directories on the storage writer before
installing the application chart. Keep the production model mount read-only;
the asynchronous model-pull Job runs too late to prepare it. Both the production
server and staging pull Job set `OLLAMA_NOPRUNE=true`, because writer startup
pruning can remove the empty `manifests-v2` directory. Unused model layers remain
until explicit storage maintenance.

**Timing — staging pull Job vs production pod start:**

The Ollama pod's `lifecycle.postStart` hook preloads `preload: true` models into memory on every pod start. If the staging cluster's pull Job hasn't finished writing models to NFS by the time the air-gapped production Ollama pod first starts, those models won't appear in `ollama list` yet and the hook will skip them — the next user request triggers a cold start, or restart the Ollama pod after the pull Job completes to trigger preload.

Watch the staging pull Job:
```bash
# On the staging cluster:
kubectl get jobs -n scout-analytics -l app=ollama-pull-models -w
```

`preload: false` models always cold-load on first request (intentional — see Multi-model VRAM management below).

### Required Configuration

See `defaults/main.yaml` for all available variables. Key requirements in `inventory.yaml`:

**Required Secrets** (use Ansible Vault):
- `open_webui_postgres_password`
- `open_webui_secret_key` — backs OWUI session signing
- `open_webui_bootstrap_password` — bootstrap admin user's password
- `open_webui_redis_password`
- `keycloak_open_webui_client_secret`

**Optional Overrides:**
- `scout_models`: List of derived Scout model variants (each with `base`, `name`, `num_ctx`, `num_keep`, `num_predict`, `preload`). Bases are pulled automatically. See `defaults/main.yaml` for schema.
- `ollama_models`: List of additional models to pull (beyond `scout_models` bases)
- `scout_model_create`: Set to `false` to skip Scout model creation entirely (default: `true`)
- `ollama_storage_class` / `open_webui_storage_class`: Custom storage class (uses cluster default if not specified)
- `ollama_storage_size` / `open_webui_storage_size`: PVC storage sizes (defaults: 5Gi / 2Gi)
- Resource limits, etc.

**Multi-model VRAM management:**

Ollama's runtime default `num_ctx` is 4096 regardless of the model's native max — that's why each Scout model bakes its `num_ctx` into a Modelfile-derived variant. With multiple `scout_models`, total resident weights + KV cache may exceed GPU memory if all models are kept hot. Set `preload: false` on entries that should cold-load on demand; the bootstrap Job derives each model's `keep_alive` from `preload` (`-1` for resident, `5m` for cold-load) so cold-load models unload when idle and free VRAM for the resident set. Override per-entry via `ui.keep_alive` if needed.

See `inventory.example.yaml` for configuration examples

## Bootstrap & Migration

Admin user creation, filter functions, custom models, and PersistentConfig re-push all run as a Kubernetes Job deployed via a separate Helm chart at [`helm/open-webui-bootstrap/`](../../../helm/open-webui-bootstrap/). The Job is hooked as `helm.sh/hook: post-install,post-upgrade` so it runs after the OWUI chart finishes installing/upgrading, and re-runs on every `make install-chat` (its manifest carries a `checksum/config` annotation over the rendered ConfigMap).

The bootstrap user is `scout-deploy@scout-deploy.local` (configurable via `open_webui_bootstrap_email`).

### How it works

- **The Job uses OWUI's own container image** so the password-migration step can `import open_webui.internal.db` / `open_webui.models.auths` (same modules the app uses), and bcrypt versions match. The image tag is **discovered at deploy time** from the running OWUI Pod, not pinned separately — Renovate bumps `open_webui_helm_chart_version` in `versions.yaml`, the chart's `appVersion` determines the image that runs, and `configure_admin.yaml` reads it back via `kubernetes.core.k8s_info` before installing the bootstrap chart. One pin, no drift.
- **Password comes from `open_webui_bootstrap_password`** in inventory (vault-encrypted), mounted into the Job via `secretKeyRef` from the `open-webui-secrets` Secret. Rotate by updating inventory and re-running `make install-chat`.
- **`ENABLE_INITIAL_ADMIN_SIGNUP=true`** (set on the OWUI deployment via extraEnvVars) lets `/signup` create the very first user as admin even with `ENABLE_SIGNUP=false`. Once any user exists, OWUI's `has_users` short-circuit blocks `/signup` permanently — so the env var is safe to leave on.
- **Migration step (idempotent)** runs on every Job execution. It rewrites the `scout-deploy@scout-deploy.local` bcrypt hash to match the current `open_webui_bootstrap_password`. No-op on a clean DB; on an existing cluster it ensures `/signin` works after a password rotation.
- **Inputs to the Job come from a ConfigMap** the chart renders from inventory: filter function source code, full Scout Explorer model payloads (system prompt inlined, capability flags, suggestion prompts, tool refs), and the PersistentConfig field values. Edit inventory, `make install-chat`, Helm replaces the ConfigMap+Job and the new state takes effect — no SQL surgery.

The full script lives at `helm/open-webui-bootstrap/files/bootstrap.py`. Watch a deploy in real time:

```bash
kubectl logs -n scout-analytics -l app.kubernetes.io/name=open-webui-bootstrap -f
```

### Migration steps for existing OWUI deployments

**A) Fresh cluster (empty DB).** No action needed. `/signup` runs on the first `make install-chat` and creates `scout-deploy@scout-deploy.local` as admin.

**B) Existing OWUI cluster with other users but no `scout-deploy@scout-deploy.local`.** The only case requiring manual action — OWUI's `has_users` check blocks `/signup` once any user exists, so a fresh signup attempt returns `ACCESS_PROHIBITED`. The bootstrap Job will exit non-zero with a diagnostic pointing at this section. **One-time manual step**, signed in as an existing admin:

1. **Admin Panel → Users → Create new user**
2. Email: `scout-deploy@scout-deploy.local` (or whatever `open_webui_bootstrap_email` is set to)
3. Name: `Scout Deploy Bot`
4. Password: any value — the migration step rewrites it on the next deploy
5. Role: `admin`
6. Re-run `make install-chat`

**Rotating `open_webui_bootstrap_password`.** Update inventory, re-run `make install-chat`. The migration step rewrites the bcrypt hash to match the new password before attempting `/signin`. No other intervention required.

### Disabling the bootstrap Job entirely

Set `open_webui_admin_setup_enabled: false` in inventory. The OWUI Helm deploy still runs; the role skips the `open-webui-bootstrap` chart entirely (no Job, no ConfigMap). Useful for environments where the operator wants to manage post-deploy state out of band.

## Reference & Verification

The bootstrap Job leaves OWUI fully configured — there are no manual UI steps on a normal deploy. This section covers what gets set, what's overridable in inventory, and how to verify.

### Smoke test

1. Open the Chat UI → select **Scout Explorer (Gemma 4 31B)**.
2. Ask: *"How many radiology reports are in the database?"*
3. Expect: a `scout_find_reports` tool call and an embedded report-viewer iframe.

If something looks wrong, check the bootstrap Job logs:

```bash
kubectl logs -n scout-analytics -l app.kubernetes.io/name=open-webui-bootstrap --tail=200
```

### What gets configured automatically

**Scout Explorer models** — per `scout_models` entry with a `ui:` block: display name, description, system prompt (from `scout-knowledge/`, ADR 0047), Scout report-viewer tool reference (`scout_report_viewer_tool`), suggestion prompts, profile image, capability flags (`vision` / `web_search` / `code_interpreter` / `terminal` / `image_generation` / `file_context` / `citations` disabled), and advanced params (`function_calling: native`, `reasoning_effort: high`, `keep_alive` derived from `preload`). The raw Ollama tag (e.g. `gemma4:31b`) is hidden from the picker.

**Filter Functions** — installed, configured with valves, and toggled global on every deploy:
- **Link Sanitizer** ([ADR 0010](../../../docs/internal/adr/0010-open-webui-link-exfiltration-filter.md))

**Event Functions** — installed and enabled on every deploy:
- **Scout UI Defaults** — pins per-user OWUI interface settings on account creation and as a deploy-time backfill. **Required**, no opt-out: the report-viewer iframe-sandbox flags ([ADR 0029](../../../docs/internal/adr/0029-report-viewer.md)), which the viewer breaks without. **Optional**, opt out per cluster: `showChangelog` (`open_webui_show_release_notes`) and `showUpdateToast` (`open_webui_enable_version_update_check`).

**PersistentConfig** — re-POSTed on every deploy: `tool_server_connections`, `DEFAULT_MODELS` (from `open_webui_default_model_id`), `SYSTEM_MODEL` (from `open_webui_task_model_id`), `SYSTEM_MODEL_EXTERNAL` (from `open_webui_task_model_external_id`, when set), `ENABLE_TAGS_GENERATION` and `ENABLE_FOLLOW_UP_GENERATION` (off by default), `BROWSER_SESSION_MAX_AGE` (`4w`, chat's own sign-in; the ingress sign-in in front of chat still lasts `keycloak_token_lifespan`). Chat sharing off (`user.permissions.chat.share`, issue #506) is also re-asserted as a fixed policy. `rag.bypass_embedding_and_retrieval` is turned on later, after the models (see [File attachments and RAG](#file-attachments-and-rag)).

**Other** — Arena Model evaluation off (`ENABLE_EVALUATION_ARENA_MODELS=false`); native context compaction on (`ENABLE_CONTEXT_COMPACTION`, replacing the former context_summarization filter); OWUI's own release notes off (`open_webui_show_release_notes`, `open_webui_enable_version_update_check`); admins follow item sharing like other users (`open_webui_bypass_admin_access_control: false`), so an admin's chat can't edit Scout's site-wide skills inadvertently. The chat column widens from Open WebUI's 58rem to 75% of the chat pane on wide screens (`files/custom.css`, served as `/static/custom.css`); users with widescreen mode on get the full pane. `files/viewer-fill.js`, which the role appends to Open WebUI's `/static/loader.js`, lets the report viewer cover chat's page when its expander is clicked; where chat's layout prevents that, the viewer goes full screen instead.

### Common inventory overrides

```yaml
# inventory.yaml

open_webui_task_model_id: 'gemma4-31b-long:latest'

# Link Sanitizer allowlist (defaults to server_hostname)
open_webui_link_sanitizer_internal_domains: 'example.com,trusted.partner.com'

# How long chat waits for one report-viewer call, such as a search's scan (10 to 600 s)
open_webui_report_viewer_timeout_seconds: 600

# Customize a Scout Explorer model
scout_models:
  - base: gemma4:31b
    name: gemma4-31b-long:latest
    preload: true
    ui:
      id: gemma4-31b-long:latest  # defaults to `name`
      name: 'Scout Explorer'
      description: 'Intelligent data exploration'
      # tool_ids:, suggestion_prompts:, capabilities:, function_calling:, keep_alive: ...

# Skip the bootstrap Job entirely
open_webui_admin_setup_enabled: false
```

### Editing the system prompt and skills

The system prompt and skills come from `scout_knowledge_dir` (default `scout-knowledge/` in the repo, ADR 0047). The system prompt is `owui/owui.md` followed by `core.md`, and each folder under `skills/` and `owui/skills/` becomes an Open WebUI skill that Scout models load when a question matches its description. Edit, re-run `make install-chat`; the bootstrap Job updates the models and skills. A site with its own data points `scout_knowledge_dir` at its own copy of the whole directory. `docs/source/dataschema.md` remains the canonical schema reference; `core.md` is a query-focused subset.

### PersistentConfig — note for the curious

OWUI stores tool servers, default/task model IDs, etc. in its Postgres `config` table as PersistentConfig — env-var changes after first launch are silent no-ops. The bootstrap Job side-steps this by re-POSTing the declarative fields via REST on every deploy. `RAG_TEMPLATE` is intentionally not pushed, because Scout Explorer models inject no RAG context and schema docs are inlined into the system prompt instead.

### File attachments and RAG

Native function calling skips OWUI's knowledge injection but **not** its attachment handling: the files handler runs whenever a model's `file_context` capability is on. Scout Explorer models therefore set `file_context: false`: the model passes an uploaded file's id (for example an ID list for a cohort search) to the report-viewer tool, which reads the file itself, so its text never enters the prompt. The bootstrap Job also turns on `rag.bypass_embedding_and_retrieval`, so an upload is stored as extracted text and never embedded.

The two settings only work together. Bypass alone would put each attachment's full text into the prompt, and `file_context: false` alone still makes a failing embedding call on every upload. A per-model `ui.capabilities` override changes only the keys it lists, so `file_context: false` still applies unless the override sets it.

Bypass applies to every model on the instance, so the Job turns `file_context` off on all of them, and turns bypass on only once that has succeeded:

- **Models the chart knows of** but doesn't configure (the base tags of Scout Explorer models, `scout_models` entries without `ui:`, connection models without `ui:`) get a row with `file_context: false`. A new row has no access grants, so users still don't see the model in the picker. If the row already exists, the Job changes only `file_context` and whether the model is hidden, and keeps any other edits and its access settings.
- **Every other stored model**, including workspace models users create, is swept on each deploy: the Job turns `file_context` off wherever it's on, overriding whoever set it. A model created after the deploy stays as its creator set it until the next one.

Models with no stored row at all, such as an Ollama model pulled outside `scout_models`, use OWUI's default (`file_context` on), so an attachment's full text goes into their prompt. Untick **File Context** on them in the admin UI; that creates a row, which later sweeps keep off.

The Job likewise re-asserts `chat.share=false` in the default user permissions on every deploy, keeping per-chat sharing disabled platform-wide (issue #506 — a shared chat's report-viewer iframe re-runs its saved search under the recipient's identity, but searches are owner-scoped). Unlike the fields above this is a fixed safety policy, not an inventory knob. It only gates non-admins: OWUI exempts admins from the `chat.share` check, so an admin can still create a share link.

Genuinely seed-only knobs (`WEBUI_URL`, `ENABLE_SIGNUP`, `ENABLE_LOGIN_FORM`, `ENABLE_COMMUNITY_SHARING`) are set via Helm extraEnvVars and only take effect at first launch. To flip one post-launch: `DELETE FROM config WHERE key = '<KEY>'`, restart the OWUI pod, env re-seeds. OAuth fields (`OAUTH_*`, `OPENID_*`) are env-only because `ENABLE_OAUTH_PERSISTENT_CONFIG=false` skips loading them from the config table.

### Example queries

1. `How many CT reports are there?`
2. `How many reports from 2024?`
3. `Find chest X-ray reports with pneumonia diagnosis`
4. `What's the age distribution of patients in the database?`
5. `Show me the top 5 most common modalities by report count`

## Troubleshooting

### Check Deployment Status

```bash
# Check pods
kubectl get pods -n scout-analytics

# Check logs
kubectl logs -n scout-analytics deploy/open-webui
kubectl logs -n scout-analytics deploy/ollama

# Verify Scout models were created (pull + Modelfile create run in one Job)
kubectl get jobs -n scout-analytics -l app=ollama-pull-models
kubectl exec -n scout-analytics deploy/ollama -- ollama list
```

### Common Issues

**Scout model not created:**
- Check pull/create job logs: `kubectl logs -n scout-analytics -l app=ollama-pull-models`
- Verify base model was pulled: `kubectl exec -n scout-analytics deploy/ollama -- ollama list`

**Bootstrap Job failed (filters / models / tool servers not configured):**
- Check Job logs: `kubectl logs -n scout-analytics -l app.kubernetes.io/name=open-webui-bootstrap`
- Common cause: existing OWUI cluster with other users but no `scout-deploy@scout-deploy.local` row — see Migration steps case B above.

**Report-viewer tool not working:**
- Verify report-viewer is running: `kubectl get pods -n scout-analytics -l app.kubernetes.io/name=report-viewer`
- Test connectivity from OWUI: `kubectl exec -n scout-analytics deploy/open-webui -- curl http://report-viewer.scout-analytics:8000/healthz`
- Confirm the tool function is registered: `kubectl exec -n scout-analytics open-webui-0 -- curl -s http://localhost:8080/api/v1/tools | jq '.[].id'` (the tool is installed declaratively from `open_webui_tool_functions` in inventory).

**Authentication issues:**
- Users must have Keycloak roles: `open-webui-user` or `open-webui-admin`

**Chat reports an expired sign-in:**
- OWUI resolves the user's token once per chat turn, so it goes stale in two ways: a turn that runs longer than the 5-minute access token (multi-query answers), and an OWUI session whose refresh token belongs to an SSO session that already ended (OWUI re-runs OIDC only once its own cookie expires, so signing back in elsewhere does not refresh it). `scout_report_viewer_tool` retries a rejected or missing token once: it re-reads OWUI's session, which refreshes an expired token, and only if that fails renews the session in a hidden frame through `/oauth/oidc/login`. It prompts for an interactive sign-in only when Keycloak's own session is gone too.
- report-viewer logs `bearer rejected: token expired` for the first case; OWUI logs `Token refresh failed ... deleting session` for the second.

## Related Documentation

- **Main Scout Docs**: https://washu-scout.readthedocs.io/
- **Open WebUI Docs**: https://docs.openwebui.com/
- **Scout knowledge (system prompt and skills)**: `scout-knowledge/`
- **Link Sanitizer Filter**: `helm/open-webui-bootstrap/files/payloads/link_sanitizer_filter.py`
- **Scout UI Defaults (Event function)**: `helm/open-webui-bootstrap/files/payloads/scout_ui_defaults_event.py`
- **ADRs**:
  - [ADR 0009: Content Security Policy](../../../docs/internal/adr/0009-open-webui-content-security-policy.md)
  - [ADR 0010: Link Exfiltration Filter](../../../docs/internal/adr/0010-open-webui-link-exfiltration-filter.md)
  - [ADR 0014: Context Summarization Filter (superseded by OWUI 0.10 native compaction)](../../../docs/internal/adr/0014-open-webui-context-summarization-filter.md)
