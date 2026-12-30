# ADR 0051: Forgejo for Code and Image Builds

**Date:** 2026-11
**Status:** Proposed.
**Decision Owner:** TAG Team

## Context

Users want to turn their own code into container images inside Scout, for example
an XNAT Container Service command or an analysis environment, with Claude helping
from a notebook. Scout had no git host, no registry for user images and no CI.
Notebooks currently don't run Docker, and air-gapped sites can't reach GitHub or Docker Hub.

Requirements:

1. Works on on-prem and air-gapped sites, not only on AWS-mode sites (ADR 0035).
2. Users sign in with Scout. No separate accounts or personal access tokens.
3. A user, and Claude working in their notebook, can push code and read build status
   and logs.
4. Builds need no privileged containers, and notebooks get no Docker.
5. Builds get packages only through Scout's package proxies (ADR 0017).
6. XNAT Container Service can run the images that come out.
7. Ships as its own charts, installed as a Pluggable App.

## Decision

### Forgejo as a Pluggable App

- `helm/forgejo` wraps the upstream forgejo-helm chart, and `helm/forgejo-runner`
  runs the build runners. Both install as Pluggable Apps.
- Forgejo answers at `git.<domain>`, because its container registry needs the root
  of a host.
- Everything but the git repos is stored in a MinIO bucket: images and other
  packages, LFS objects, attachments, build logs and artifacts, and archives. Forgejo's
  volume keeps only the repos and Forgejo's own files, so it grows with code alone.
- Forgejo's Keycloak client ships as a realm fragment (ADR 0037).
- Both charts limit egress for every pod in their namespaces, and their
  `pluggable_apps` entries set `own_egress_policy`, so an air-gapped site's staging
  guard doesn't widen their policies.

### Auth

- **Web UI.** Behind Scout's oauth2-proxy like every other service (ADR 0003). The
  login page redirects straight to Scout sign-in, and Forgejo's own password login
  is off. A Forgejo user is created on first sign-in, for members of `forgejo-user`.
  Members of `forgejo-admin` are Forgejo admins.
- **Usernames.** Forgejo usernames can't hold `@`, and Microsoft sign-in makes the
  Scout username an email address. A Scout Keycloak mapper issues the Forgejo
  username, with `@` replaced by `-` (`jdoe@wustl.edu` becomes `jdoe-wustl.edu`),
  which Forgejo's sign-in and the git gate both use. A GitHub login is unchanged.
  The Forgejo client links that mapper's scope, so the fragment reconciler turns
  on token exchange for it; an exchanged token is still addressed only to Forgejo.
  Forgejo takes the name as the account, so the mapper issues it only to the
  Forgejo and JupyterHub clients and runs after Keycloak's own mappers, which
  leaves any other client's token, even one that links the scope, with no
  `nickname`. Different Scout usernames can map to one name, so the first user
  to get a name keeps it in a `forgejo_username` attribute, which also holds it
  if their email changes. A user whose name is taken, reserved or not valid in
  Forgejo can't use Forgejo until an admin sets that attribute.
- **Only the web UI from outside.** Everything on the public listener is behind
  oauth2-proxy. git, the registry, the runner API and package uploads are served
  only on Traefik's internal listener, which the load balancer doesn't publish. No
  git remote, Docker login or Forgejo token works from a laptop.
- **Notebook git and read-only API with a Scout token.** Notebooks (JupyterLab,
  VS Code and their terminals) pin Forgejo's host to the internal listener's Service
  and may reach it through their egress policy. A request whose credential is a
  Scout token, as a Bearer or as the Basic password after the user name `scout`, goes
  to a git-gate sidecar, an oauth2-proxy that checks the token and names the user in
  a header. Forgejo trusts that header (reverse-proxy auth). The route covers git,
  `GET` on the API and build-log downloads, so Claude in a notebook can push and
  read builds. Writes through the API are refused. Forgejo trusts the header from
  any source, so every other route strips the username headers after its auth
  middlewares. The admin account's name is reserved in
  Keycloak, and Forgejo never links a sign-in to an existing account.
- **What the gate checks.** The token must carry audience `forgejo` and be in one
  of the groups whose tier roles grant `forgejo-user` (a `scout_groups` claim from
  the `forgejo-audience` scope; group membership needs no scope mappings). Then a
  second Traefik forwardAuth sends it to Keycloak's userinfo endpoint, which refuses
  it once its sign-in session has ended. Signing out of Scout, an admin ending the
  session or disabling the user therefore cuts git off on the next request, not at
  token expiry. Groups are read from the token, so removal from them applies within
  minutes, at the next token refresh. Every git request costs one userinfo call.
- **`git-credential-scout`**, in the scout SDK, gives git the user's Scout token
  from JupyterHub, which keeps it refreshed (ADR 0024). The jupyter role sets it as
  the only credential helper for Forgejo's host (`jupyter_forgejo_url`), so nothing
  is stored in the notebook. After sign-out JupyterHub refuses to hand out the token,
  and the helper then stops git rather than letting it prompt for a password.
- **The git challenge.** git asks for credentials only after a 401 offering Basic
  auth. A git request with no credentials, or with any credential that isn't a
  Scout token, goes to Forgejo's machine route, where Forgejo checks it itself.
- **Machine clients inside the cluster.** Runners and nodes pulling images use the
  internal listener too. Forgejo's machine route (registry, runner API, package
  uploads, git with Forgejo tokens) exists only there. Runners pin Forgejo's host to
  the listener's Service, and the traefik role points each node's `/etc/hosts` at
  it.
- **Image push.** Forgejo's built-in Actions token can't push packages, an upstream
  limit still present in the newest release. A loop gives every user a personal
  `REGISTRY_TOKEN` Actions secret instead, made fresh each time the loop restarts
  and made again if a user deletes the secret or the token. See Build tokens under
  Open Questions.
- **Publishing to XNAT** uses the user's own XNAT token, so XNAT's permission checks
  apply.
- **Claude** uses the REST API directly with the user's token. There is no Scout
  Claude skill for builds. Claude may use the token, but it must not end up in
  transcripts.

### Builds

- **Runners.** Each job runs in a fresh pod with rootless BuildKit, with no
  privileged containers. A NetworkPolicy limits egress to DNS, Traefik's internal
  listener and the listed proxy addresses. No Docker-in-Docker in Jupyter.
- **One shared workflow** in a public `scout/ci` repo that each user repo calls.
  Users can also write their own workflows. It builds the repo's root Dockerfile,
  or uses repo2docker when there is none.
- **Shell steps only.** Job steps run in the BuildKit image, which has no Node, and
  actions resolve only from this Forgejo, so JavaScript actions such as
  `actions/checkout` and `actions/upload-artifact` don't run. Artifacts aren't
  supported, and their API isn't routed on the internal listener.
- **Tags.** A push to `main` builds `:main`, and a `v*` tag builds `:vX`. Every build is
  also tagged with its commit SHA. Forgejo cancels a branch's unfinished runs when a
  newer push starts one, and the branch tag moves only if the commit is still the
  branch tip once its image is pushed, so a slow build of an older commit that finishes
  anyway can't replace a newer image.
- **Packages** come only through the Nexus proxies, passed to builds as build args.
  That includes new Ubuntu apt proxies. Nothing is added to the Squid allowlist for
  builds. A user's own Dockerfile has to opt in to the proxies. R and Julia are out
  of scope.
- **Layer cache** travels inline in the pushed image, and builds import it from the
  image and from `:main`. Exporting the cache to the registry raced the image push
  inside Forgejo's registry: two concurrent uploads of one blob hit a unique-key
  error and a panic.
- **XNAT commands** go in the image's `org.nrg.commands` label.
- **Checks before the push.** The shared workflow checks the repo before building and
  the built image before pushing it, each in a BuildKit stage, since the job image has
  no Python. The image is built into a local OCI layout, checked, then pushed from
  BuildKit's cache, and the build fails if the pushed digest isn't the checked one.
  Errors fail the build:
  - an `xnat-command.json` that XNAT would reject or whose references can't work;
  - files that look like patient data (DICOM, HL7, NIfTI and other medical images,
    data tables over 1 MB, compressed or not), in the repo or added to the image by
    the build;
  - files holding secrets (private keys, cloud and API keys, JWTs), and image `ENV`
    values that look like secrets. The log names the file and line, never the
    value.

  A repo lists files that are safe in `.scout-build-allow`, such as synthetic test
  data. In the image, a pattern also matches the same path wherever the build copied
  it. Image `ENV` secrets can't be allowed. The image check leaves out files that are
  the same in the final stage's base image, which it reads from the Dockerfile, so
  atlases and samples in an FSL or FreeSurfer base don't fail a build; installing such
  a toolkit in the build itself does, until its folder is allowed. It also skips
  system and package folders, which ship their own test keys and DICOMs, and checks
  `/etc` for secrets only. Warnings that don't fail the
  build: a root default user, an image over 5 GB, an `ENV` named like a credential,
  large archives, and notebooks with saved outputs.
- **Bring your own image.** Public images come through Harbor's pull-through
  (ADR 0002). Private ones are pushed to Forgejo.
- **Visibility.** Any signed-in user can pull any image, as Forgejo does by default.

### Code from GitHub

- **Imports and pull mirrors, from GitHub only.** `ALLOWED_DOMAINS` lists the GitHub
  hosts, and `ALLOW_LOCALNETWORKS` stays off, so neither can reach in-cluster or
  internal addresses. An imported repo is an ordinary repo, and its builds run.
- **Pull mirrors keep upstream code current**, such as a model's GitHub repo that
  keeps releasing. Forgejo fetches on its mirror interval or when a user presses
  Synchronize now. A mirror is read-only and comes with Actions off, so it can't
  build: a user forks it to change or build it, and brings later upstream changes
  into the fork. Forgejo won't fork into the mirror's own owner, so the fork goes
  to an organization. Until the fork has its own `.forgejo/workflows/`, Forgejo
  runs the project's `.github/workflows/`, whose `ubuntu-latest` jobs wait forever
  for a runner Scout doesn't have.
- **Nothing is pushed out.** Push mirrors are off (`DISABLE_NEW_PUSH`), and since
  their API still created them with mirrors on, Traefik refuses that API on every
  listener. The settings page offers no push-mirror form. Webhooks are off, and runners can't reach GitHub. Squid can't tell a
  fetch from a push inside HTTPS, so this rests on nothing that can reach the
  Forgejo port ever pushing.
- **The import page** shows only the Git and GitHub sources. A CSS rule in Forgejo's
  header template hides the rest. It only changes the page; the allowlist does the
  blocking.
- **Imports leave by one route a site opens.** The Forgejo pod's egress policy allows
  DNS, its database, package storage, Keycloak through Traefik, and nothing outside
  the cluster. An air-gapped site sends imports and mirror syncs through Squid's
  Forgejo port, which allows only `squid_forgejo_domains`. A connected site lists the
  addresses they may reach. With neither, imports and syncs fail.

### Launchpad

Forgejo opens framed beside the rail with deep links (ADR 0042).

### Monitoring

Forgejo and its runners follow ADR 0038: Prometheus scrapes Forgejo's `/metrics`, and
the chart ships a Grafana dashboard. Forgejo trusts the username header on its web
port, so Prometheus scrapes a proxy container in the Forgejo pod instead, which passes
only `GET /metrics` and no request headers. Traefik refuses `/metrics` on every
listener. Forgejo's metrics are only counts (users, repositories,
mirrors), so the dashboard takes requests and git gate decisions from the logs, and
runner activity from the cluster's Job metrics. The runner has no metrics of its own.

## Consequences

- Forgejo is GPLv3 and the forgejo-helm chart is MIT. Scout ships Forgejo's images
  unmodified, so obligations arise only when a bundle is redistributed (ADR 0033),
  as with MinIO's AGPL.
- The per-user token loop is a workaround for an upstream gap. It runs every minute
  and holds a push token for every user.
- Images are readable by every Scout user, so nothing private belongs in them yet.
  The build checks catch common cases by file type, header and pattern, not every
  case: they read only the commit being built, not earlier history, and only the
  first 1 MB of a file for secrets. A repo that fails a check still holds the files
  in Forgejo; only its image isn't pushed. A build whose second run differs from the
  checked one fails, but its commit tag has already been pushed by then.
- The image check keeps a second copy of the image's layers and unpacks them again,
  so a build needs two to three times its image's size in the runner's
  ephemeral storage.
- Nothing cleans up old images and packages, so the MinIO bucket only grows.
- The inline cache covers only the final build stage, so multi-stage builds rebuild
  their earlier stages.
- Forgejo upgrades have to recheck the header template, the CSS rule, the
  reverse-proxy settings and whether push mirrors have gained another way in.
- Changing the header template or the git gate's settings changes only a ConfigMap,
  and the Forgejo pod doesn't restart for that: the upstream chart's pod annotations
  aren't templated, so no checksum can be added. A deploy that changes them needs a
  `kubectl rollout restart`.
- A site running Forgejo turns on Traefik's internal listener, which changes Scout's
  core Traefik setup and every node's `/etc/hosts`. Runners, nodes and notebooks
  reach Forgejo's host on that listener, not the public address.
- People can't use git or Docker against Forgejo from their own machines. Code comes
  in through notebooks, imports and mirrors.
- Pull mirrors make regular requests to GitHub, and a mirror whose upstream is
  compromised pulls the bad commits in on its next sync.
- Settings removed from the chart can stay live in `app.ini` on Forgejo's volume,
  and stale keys can stay in Secrets written with `stringData`. A removed setting
  has to be checked on a running site.

## Alternatives Considered

- **GitHub with a cloud registry** (GHCR or ECR). Not reachable from air-gapped
  sites. An AWS-mode site could still use it, since only the push target changes.
- **Docker-in-Docker in notebooks.** Needs privileged containers. We could 
  consider Docker-in-Docker support.
- **A shared org that holds the push token.** Users would have to publish through
  it. The per-user token keeps their own namespaces.
- **Registry cache export.** Raced the image push in Forgejo's registry (see
  Builds).
- **One-time imports only.** Users would have to import a repo again to pick up
  upstream changes. Pull mirrors are on instead, with the push-mirror API blocked.
- **A Claude skill for builds.** Not needed. Claude can use the REST API directly.
- **git from laptops with a Scout token.** Built and tested on dev02 in December
  2026, then deferred: the team chose to keep git inside the cluster for now. What
  was tested:
  - *A token page* on Forgejo's host, behind oauth2-proxy, issuing a short Keycloak
    token (public client, PKCE, no refresh token, audience `forgejo` only) to paste
    as git's password. Clone and push worked; the git gate's group check, revoking a
    single token, and Scout sign-out all cut git off on the next request.
  - *macOS* takes at most 1024 bytes at a terminal prompt, and a token is about
    1066, so the page gave Mac users a command that saved the token from the
    clipboard with `git credential approve`. Dropping unneeded claims or signing with
    ES256 could bring a token under the limit.
  - *`git-credential-scout` on a laptop* signing in through the browser (loopback
    redirect) and refreshing on its own. Works, but needs an install on every laptop.
  - *git-credential-oauth* with Forgejo's own OAuth2 provider. Not chosen: after a
    Scout sign-in, Forgejo issues its own token, which skips Scout's checks.

## Open Questions

These are left for follow-up work. Nothing here changes the decisions above.

- **Tracing a token.** The gate can log the user but not the token's session ID,
  and Keycloak doesn't save userinfo events by default.
- **Sites whose DNS answers Keycloak's host from outside the cluster** need the
  `upstream.global.hostAliases` setting in the chart's values, or Forgejo can't
  start.
- **Forgejo tokens inside the cluster.** The internal listener is reachable from any
  pod, and its machine route takes Forgejo's own tokens, so a notebook could use a
  personal access token there. Such a token skips the git gate's session and group
  checks: it keeps working after its owner signs out of Scout or leaves Scout's
  groups, until it is deleted. Builds depend on these tokens (`REGISTRY_TOKEN`), so
  turning them off needs another way to push images first. A NetworkPolicy on
  Traefik limiting the machine route to runners and nodes would narrow it.
- **Build tokens.** `REGISTRY_TOKEN` is a long-lived user token that every workflow
  in the user's repos receives, so anyone who can push a workflow to one of them can
  read it. Organizations get none, so their repos, including forks of mirrors, can't
  push images. The planned fix is a broker that gives each build a short-lived
  token for the repo's owner and deletes it afterwards, perhaps later a registry
  proxy that checks each push's target so jobs hold no token at all.
- **Node pull credentials.** With `REQUIRE_SIGNIN_VIEW`, Forgejo refuses anonymous
  pulls, so nodes can't pull users' images without credentials (tested on a node:
  the route and TLS work, the anonymous token request gets 401). Users' personal
  tokens shouldn't fill that gap. A read-only pull account that Scout owns and
  rotates, in K3s `registries.yaml` or a pull Secret, is the likely shape; it would
  let anything on a node pull any image.
- **The mirror interval.** Forgejo's default is eight hours. A site may want it
  longer, so that most updates come from Synchronize now.
- **Coding agents, the Container Service and HuggingFace** (issue #1124). Claude in a
  notebook's VS Code uses the notebook's git and API route; the Container Service and
  HuggingFace aren't settled.
- **A user removed from Scout's groups** keeps their Forgejo account, though git
  and sign-in stop working for them.
- **git-gate logging.** What it logs per request, and whether to trim it before
  production.
- **GitHub imports and mirrors on air-gapped sites.** Squid tells clients apart only
  by node address, so pods' egress policies decide which reach Forgejo's port.
- **Images.** Visibility beyond "any signed-in user", cleanup rules, and more
  flexible tag and branch rules.
- **More build checks.** CVE scanning of built images, as CI's `scan-images` does
  for Scout's own, and a check on pushes rather than builds, so files that look like
  patient data can't reach Forgejo at all.
- **Publishing the charts.** `helm/forgejo` and `helm/forgejo-runner` aren't in CI's
  chart catalog yet, so they're deployed from the repo, not published.
- **Docker-in-Docker** as an option.
- **A starter repo** and Scout base images with the proxies preset.
- **The staging CA** in place of `PIP_TRUSTED_HOST`.
- **The registry race** between two different builds pushing the same base layer
  hasn't been tested.
- **XNAT.** Turning on Container Service, its pull credentials (above), a
  NetworkPolicy for its pods, a publish step in the SDK, an end-to-end test, and
  XNAT's own launchpad chip.
- **Notebooks.** Opening repos in Scout's VS Code, and starting a notebook from a
  built image.

## Related

- ADR 0002 K3s air-gapped deployment (Harbor pull-through)
- ADR 0003 oauth2-proxy
- ADR 0017 Package proxy (Nexus)
- ADR 0018 Squid
- ADR 0033 Build lane bundling
- ADR 0037 Keycloak realm fragments
- ADR 0042 Launchpad shell
