# CI Security Scanning

Scout's CI pipeline includes several layers of automated security scanning. This document describes each tool, what it does, how findings surface, and how to tune the configuration when scanners are too noisy or too quiet.

## Overview

| Tool | What it scans | Workflow file | Blocks PRs? | Findings visible in |
|---|---|---|---|---|
| **CodeQL** (`security-extended`) | Source code (JS/TS, Python, Java, Actions) | `codeql.yml` | Yes | Security tab > Code scanning |
| **Trivy image scan** | Container images built in CI | `ci.yaml` (scan-images job) | Yes (configurable per image via `allow-failure`) | Security tab > Code scanning |
| **Semgrep** | K8s, YAML, Dockerfiles, secrets, OWASP | `security.yaml` | Yes (new findings only, via Require code scanning results) | Security tab, PR annotations |
| **Dependency review** | New dependencies introduced in a PR | `dependency-review.yaml` | Yes (critical vulns only) | PR comment |
| **Dependabot** | Application deps (npm, pip, gradle, Docker) via GitHub UI; GitHub Actions via `dependabot.yml` | GitHub UI + `dependabot.yml` | N/A (security-only PRs; version updates for Actions only) | Pull requests |
| **Renovate** | `versions.yaml` — Helm charts, Docker images, GitHub releases; application deps (npm, pip, gradle) and Dockerfile base images | `renovate.yaml` | N/A (auto PRs for CVEs; manual approval for others) | Pull requests, Dependency Dashboard issue |

## Files

```
.github/
├── actions/
│   └── trivy-scan-image/
│       └── action.yaml          # Composite action: download artifact → Trivy scan → SARIF upload → gate
├── workflows/
│   ├── ci.yaml                  # build-and-upload + scan-images matrices, publish gated on scans
│   ├── codeql.yml               # CodeQL with security-extended queries
│   ├── dependency-review.yaml   # GitHub-native dependency diff on PRs
│   ├── security.yaml            # Semgrep
│   └── renovate.yaml            # Self-hosted Renovate
└── dependabot.yml               # Dependabot: GitHub Actions version updates only
renovate.json5                     # Renovate config
.semgrepignore                     # Excluded paths for Semgrep
```

## Prerequisites

### CodeQL: disable default setup

The `codeql.yml` workflow is an "advanced setup". If the repository also has CodeQL's **default setup** enabled in the GitHub UI, SARIF uploads will fail with: _"CodeQL analyses from advanced configurations cannot be processed when the default setup is enabled"_.

To fix: **Settings > Security > Advanced Security > Code scanning > CodeQL analysis** — switch from "Default" to "Not set".

### GitHub Advanced Security (private repos)

Third-party SARIF uploads (Trivy, Semgrep) require **GitHub Advanced Security** to be enabled for private repos. Without it, uploads succeed silently but findings don't appear in the Security tab. CodeQL is exempt since it's GitHub-native.

Check: **Settings > Security > Advanced Security**.

### Rulesets: require status checks

The repository ruleset for `main` (**Settings > Rules > Rulesets**):

Under **Require status checks to pass**, add the workflow job names:

| Check name | Source | What it catches |
|---|---|---|
| `deploy-and-test` | `ci.yaml` | Build/test failures (already present) |
| `CodeQL` | `codeql.yml` | CodeQL analysis failures (already present) |
| `Security Scanning / semgrep` | `security.yaml` | Semgrep job crash or config error |
| `scan-images` | `ci.yaml` | Trivy image scan job failures |
| `Dependency Review / dependency-review` | `dependency-review.yaml` | Dependency review failure (also gates via exit-code on critical vulns) |

Additionally, under **Require code scanning results**, add Semgrep to block PRs that introduce new findings:

| Tool | Security alerts | Alerts |
|---|---|---|
| **CodeQL** | High or higher | Errors |
| **Semgrep** | High or higher | Errors |

This provides diff-aware gating — only findings *new* in a PR block the merge, not pre-existing ones. Tools appear in the dropdown after their first SARIF upload to the repository.

Trivy image scan also uploads SARIF but does not need to be added here — it gates via its own exit-code check in the status checks above.

## How each scanner works

### CodeQL (`security-extended`)

CodeQL runs GitHub's static analysis on push to `main`, PRs to `main`, and weekly. The `security-extended` query pack adds ~135 security queries covering 35 additional CWEs beyond the default set, with minimal false positives. It covers JavaScript/TypeScript, Python, Java/Kotlin, and GitHub Actions.

**Configuration**: `.github/workflows/codeql.yml`, line with `queries: security-extended`.

### Trivy image scanning

A separate `scan-images` matrix job in `ci.yaml` runs **in parallel** with `deploy-and-test`, both triggered after `build-and-upload` completes. This keeps scanning off the critical path.

```
build-and-upload (20m) ──→ scan-images (~2m, parallel) ──→ publish
                        └──→ deploy-and-test (20m)      ──┘
```

Each matrix entry attempts to download the image tarball artifact. If the image wasn't rebuilt (no file changes and the derived tag is already in the registry) there is no artifact, and the `scan-published` input decides what happens:

- **Off (default)** — the image is skipped, so a CVE in an image a PR never touched cannot fail that PR.
- **On (the release PR only)** — the published tag is pulled from GHCR and scanned, resolved to a digest first so the log and SARIF name an immutable build.

The release PR is the one place the skip is dangerous: it changes no image source, so every image would skip and the first real scan would be the version-stamp commit's — after `main` is stamped. That is how 4.3.0 failed. `ci.yaml`'s `changes` job identifies the release PR by a paths filter on `.release-please-manifest.json`, the same signal `release-dispatch.yaml` uses.

A CVE published between the release PR's last run and its merge is still missed; the stamped commit's scan is the backstop.

The composite action (`.github/actions/trivy-scan-image/action.yaml`) does a single Trivy invocation per image:

1. **Configure** — checks the subproject directory for a per-image `.trivyignore.yaml` (individual CVE suppressions) and `.trivyignore.rego` (package-level ignore-policy) and generates a Trivy config referencing whichever are present.
2. **Single JSON scan** — Trivy scans once, outputting JSON. The Trivy DB is cached automatically by the trivy-action.
3. **SARIF conversion** — `trivy convert` produces SARIF from the JSON. The SARIF is post-processed with `jq` to tag the tool name and alert messages with the image name (e.g., "Trivy (launchpad)", "[launchpad] CVE description...") so findings are identifiable in the Security tab. The tagged SARIF is uploaded to GitHub.
4. **Gate check** — a shell step parses the JSON for fixable vulnerabilities and fails the job if any exist at CRITICAL or HIGH severity. Images with `allow-failure: true` in the matrix still scan and report but don't block the build.

The `publish` and `publish-demo` jobs require `scan-images` in their `needs:` array, so a failed or cancelled scan blocks publishing.

All actions referenced with `uses:` — first-party (`actions/*`, `github/codeql-action`) and third-party alike — are pinned to full commit SHAs (not tags) across every workflow and composite action, to prevent supply-chain attacks. (The sole exception is the internal `washu-tag/.github` reusable workflow, referenced by `@main` by design.) Dependabot's `github-actions` ecosystem in `dependabot.yml` keeps these pins current.

**Images scanned** (the `&image-matrix` anchor in `ci.yaml`, shared by `build-and-upload` and `scan-images`): `hl7log-extractor`, `hl7-transformer`, `hl7-listener`, `hive-metastore`, `scout-notebook`, `launchpad`, `superset`, `keycloak`, `report-viewer`.

#### Temporary upstream dependency exceptions

Fix dependencies Scout controls using published releases. For libraries bundled
inside upstream Spark jars or pip, or pinned by an end-of-life client with no fixed
release that fits, use the per-image `.trivyignore.yaml` with the advisory ID,
affected jar path or package version, rationale and expiration date.
Do not repackage Hadoop/Parquet jars or maintain a Scout build of pip solely to
clear the scan. Suppression accepts the stated risk; it does not patch the image.

These exceptions expire on January 31, 2027:

- **Transformer Jackson:** five newer parser/deserialization DoS findings are
  limited to the shipped Spark 4.2.0, Hadoop and Parquet jar paths. Scout reads
  HL7 as text and does not configure the advisories' async/DataInput parsers,
  polymorphic fallback or identity-enabled mappings directly. This is not proof
  that every transitive path is unreachable, so ingestion DoS remains a residual
  risk. Remove the exceptions when a supported Spark/Delta combination includes
  fixed Jackson copies, including the shaded copies, and passes ingestion tests.
- **Transformer Hive client:** the Hive 3.1.3 metastore client under
  `opt/spark/hive-3.1.3/` needs libthrift 0.9.x: Hive 3 is end of life and its
  Thrift code is generated for it. The client talks plain Thrift only to
  Scout's in-cluster metastore. Remove the exceptions when every site runs a
  Hive 4 metastore and the transformer moves to a Hive 4 client. Three more
  libthrift findings share Spark's libthrift entries, which don't expire.
- **Hive metastore base:** `hive-metastore` is Apache's `apache/hive`
  standalone-metastore image with Scout's jars (`opt/hive/auxlib/`) and config
  added. The exceptions name only jar paths under `opt/hive/lib/` and
  `opt/hadoop/`, which Apache's build bundles and only a new `apache/hive` tag
  fixes; Scout's jars and the OS packages have none. The metastore serves Thrift
  inside the cluster only. Drop each exception when a later tag fixes it.
- **Notebook pip:** pip 26.2.2 still vendors urllib3 2.7.0. The main environment
  uses urllib3 >=2.8.0. The TLS advisory concerns HTTPS forwarding-proxy settings,
  unlike Scout's HTTPS package-index URL; custom user proxy settings remain a risk.
  The chunk-parser finding can exhaust pip when downloading from a malicious
  server, so use trusted package indexes. Remove these exceptions when a released
  pip bundles urllib3 >=2.8.0. Trivy reports the vendor from pip's embedded SBOM
  without a path, so the exceptions match its exact package version. Keep the
  Dockerfile's separate urllib3 floor to prevent an application copy regressing.

As checked on October 7, 2026, [Delta 4.4.1](https://pypi.org/project/delta-spark/4.4.1/)
supports PySpark 4.2.0, and the official
`spark:4.2.0-scala2.13-java21-python3-ubuntu` image is available. A full scan of that upstream image
still reports all five Jackson findings above: it bundles Jackson 2.21.2 directly
and older copies inside Hadoop and Parquet jars. The transformer now uses this
pair; the upgrade does not remove these exceptions. Remove them only when a
candidate fixes the relevant copies and passes ingestion tests; keep Hadoop/S3A
and the ingestion test dependencies aligned with future upgrades.

As checked on December 1, 2026, Spark 4.2.1 and 4.3.0 still bundle Jackson
2.21.2, Guava 33.6.0-jre, snappy-java 1.1.10.8 and Hadoop 3.5.0, and Keycloak
26.8.2 still bundles Guava 33.6.0-jre, so the transformer and Keycloak
exceptions were renewed unchanged.

Expiration makes these findings block CI again if upstream fixes have not been
adopted. Reassess the affected paths and upstream releases before renewing an
exception. Full image scans still report other packages and new advisory IDs.

### Semgrep

Runs in the `security.yaml` workflow inside the official `semgrep/semgrep` container (version-pinned to avoid unexpected breakage from `latest`). Current rule packs:

- `p/default` — general security rules
- `p/secrets` — hardcoded credentials, API keys
- `p/docker` — Dockerfile best practices
- `p/kubernetes` — Kubernetes manifest rules
- `p/owasp-top-ten` — OWASP Top 10 coverage

Semgrep runs once in SARIF mode (`--sarif --output semgrep.sarif`). A follow-up step parses the SARIF with `jq` to print a human-readable summary of findings to the workflow log. The SARIF is uploaded to GitHub's Security tab, which handles diff-aware reporting — new findings in a PR appear as inline annotations, while pre-existing findings are tracked in the Security tab.

Intentional findings are suppressed in-code with a `# nosemgrep: <rule-id>` comment plus a rationale (see [Suppressing a Semgrep finding](#suppressing-a-semgrep-finding)). Because GitHub code scanning ignores the SARIF `suppressions` property, a workflow step strips suppressed results from the SARIF before upload — otherwise `nosemgrep`'d findings would linger as open alerts.

### Dependency review

The `dependency-review.yaml` workflow uses GitHub's first-party `actions/dependency-review-action`. On every PR, it diffs the dependency graph between the base and head commits and blocks the PR if any new dependency introduces a known critical vulnerability. It posts a summary comment on every PR (`comment-summary-in-pr: always`).

License checking is disabled (`license-check: false`) because the action's license detection relies on GitHub's dependency graph metadata, which has poor coverage for Python packages and GitHub Actions (most show as "Unknown License"). A dedicated license compliance tool would be more reliable for this.

This only reviews **newly added or changed** dependencies — existing dependencies are not flagged.

### Dependabot

Dependabot handles two concerns:

1. **Application dependency CVEs** — configured via GitHub UI settings (not `dependabot.yml`). Dependabot automatically detects manifest files, builds the dependency graph, and opens PRs for dependencies with known CVEs.
2. **GitHub Actions version updates** — configured in `.github/dependabot.yml`. Actions pinned to commit hashes aren't tracked by the Advisory Database, so version updates are needed to keep them current. This is the only ecosystem with version-update PRs enabled. A `cooldown` (`default-days: 7`) holds each freshly published version for a week before Dependabot proposes it, to reduce exposure to a compromised release; cooldown applies to version updates only, so security updates are unaffected.

**Required GitHub settings** (**Settings > Security > Advanced Security**):

1. **Dependency graph** — must be enabled. GitHub automatically detects manifest files (`package.json`, `pyproject.toml`, `requirements.txt`, `Dockerfile`, etc.) and builds the dependency graph. This is the foundation for all Dependabot features.
2. **Automatic dependency submission** — must be enabled (**Settings > Code security > Dependency graph > Automatic dependency submission**). Gradle cannot be statically parsed like npm or pip, so GitHub runs the `gradle/actions/dependency-submission` action automatically on each push to the default branch to resolve and submit the full dependency tree. Without this, Dependabot has no visibility into Gradle dependencies.
3. **Dependabot alerts** — must be enabled. Matches the dependency graph against the GitHub Advisory Database and creates alerts for known CVEs.
4. **Dependabot security updates** — enable this to have Dependabot automatically open PRs to fix every alert with an available patch. For more granular control (e.g., auto-dismiss low-severity alerts, target specific ecosystems), leave this disabled and configure **Dependabot rules** instead (**Settings > Security > Advanced Security > Dependabot rules**).

Dependabot does **not** monitor `ansible/group_vars/all/versions.yaml` — that file uses custom YAML keys that no standard package ecosystem can parse, so it is handled by Renovate (see below).

### Renovate

Configured in `renovate.json5` and runs as a self-hosted GitHub Action (`.github/workflows/renovate.yaml`) weekly on Mondays at 06:00 UTC.

Renovate monitors `ansible/group_vars/all/versions.yaml` for infrastructure dependencies: Helm charts, Docker images, and GitHub releases (~40 pinned versions). It uses a custom regex manager that reads `# renovate:` annotation comments above each version line to determine the datasource, package name, and registry URL.

Renovate also proposes version updates for application dependencies (`package.json`, `pyproject.toml`, `build.gradle`, Gradle wrappers) and Dockerfile base images through its built-in managers, which need no annotations. Dependabot keeps GitHub Actions version updates and all application-dependency security PRs.

CVE PRs are created automatically. All other available updates are listed on the Dependency Dashboard (a single GitHub issue updated on each run) but require manual approval before a PR is created.

**Key configuration:**
- `dependencyDashboardApproval: true` — all available updates listed on dashboard; PRs require manual approval (check the box on the dashboard issue)
- `vulnerabilityAlerts.enabled: true` + `dependencyDashboardApproval: false` — CVE PRs bypass approval and are created automatically via OSV.dev
- `dependencyDashboard: true` — creates a "Dependency Dashboard" GitHub issue listing all detected dependencies, available updates, and OSV vulnerability summary
- `prConcurrentLimit: 5` — limits concurrent open PRs
- `automerge: false` — all updates require human review
- `enabledManagers` — the custom regex managers (`versions.yaml` and the files that mirror it) plus `dockerfile`, `gradle`, `gradle-wrapper`, `npm` and `pep621`; GitHub Actions is left to Dependabot

**Authentication:** Uses a dedicated GitHub App (`scout-renovate`) via `RENOVATE_APP_ID` and `RENOVATE_APP_PRIVATE_KEY` repository secrets. The app needs Contents (R/W), Issues (R/W), Pull requests (R/W), and Metadata (R) permissions.

**Adding a new dependency to `versions.yaml`:** Add a `# renovate:` comment above the version line:

```yaml
# renovate: datasource=helm registryUrl=https://example.com/charts depName=my-chart
my_chart_version: ~1.2.0
```

**Mirrors in `deploy/`:** the GitOps bases keep third-party versions as literals, so a pin that also appears under `deploy/` needs the same `# renovate:` comment directly above its `version:`, `tag:`, `image:` or `imageName:` line. Renovate groups updates by `depName`, so `versions.yaml` and its `deploy/` copies bump in one PR.

**Keeping copies in sync:** the `tooling/versions` check in CI fails when copies of a pinned version disagree, so a hand edit to one copy (as in #706) is caught at review.

See `renovate.json5` for the full regex pattern and ADR 0015 for the design decision.

## Reviewing findings

### On the pull request

Source-code scanners (CodeQL, Semgrep) post **inline annotations** on the PR diff for new findings, showing the rule ID, severity, and description directly on the affected lines. These appear in the "Files changed" tab. Trivy image scan findings appear in the Security tab but not as inline annotations since they reference container packages, not source lines.

### In the GitHub Security tab

All SARIF-based scanners (CodeQL, Trivy, Semgrep) also report to **Security tab > Code scanning alerts**, filterable by tool name.

**Important**: The Security tab defaults to showing findings for the `main` branch. To see findings from a PR branch, use the branch dropdown filter.

Useful filters in the code scanning alerts view:

- `is:open` — all open findings (default)
- `tool:semgrep` — findings from Semgrep only
- `tool:trivy` — findings from Trivy only
- `pr:123` — findings introduced in a specific PR
- `is:open tool:semgrep pr:123` — combine filters to narrow results

To dismiss a finding, click into it and select **Dismiss alert** with a reason (false positive, won't fix, or used in tests). Dismissals persist across future runs.

### In workflow logs

Each scanner also prints findings directly in the GitHub Actions workflow log:

- **Trivy image scan**: When gating is enabled, the gate step prints a table of fixable vulnerabilities (severity, CVE ID, package, installed vs. fixed version), prefixed with the image name.
- **Semgrep**: A `jq` step prints each finding's level, file:line, rule ID, and message excerpt.
- **CodeQL**: Findings appear in the "Perform CodeQL Analysis" step output.

To view: go to the workflow run in the **Actions tab**, click the relevant job, and expand the step.

## Triaging findings

When scanners are first enabled, expect a large initial set of findings from pre-existing code. These are not regressions — the scanners are making existing issues visible.

**Recommended approach:**

1. **Triage by rule, not by file** — sort by rule ID in the Security tab. A handful of rules typically produce most findings. Fixing the pattern is faster than fixing files individually.
2. **Prioritize by severity** — fix CRITICAL/HIGH first, track MEDIUM in the backlog.
3. **Dismiss false positives** — use "Dismiss" with a reason in the Security tab. This persists across runs.
4. **Don't block the initial merge** — the PR-level checks prevent regressions. The existing findings are tracked in the Security tab and can be addressed over time.

## Tuning and common modifications

### Picking up a fixed OS package

Several Dockerfiles upgrade named OS packages that lag a published fix in their base image (`apt-get install --only-upgrade` or `apk add --upgrade`). When Trivy flags an OS package that has a fixed version:

1. If the package is not in that image's upgrade step, add it. Changing the step's text rebuilds it.
2. If it is, the build reused the step from the layer cache. Each image keeps its own cache and reuses a step until its text or base image changes. Run **Post-Commit Tasks** on `main` with **rebuild_images** checked. It rebuilds every image without reading the cache, publishes them once the tests pass, and writes the fresh layers to each image's cache.
3. Then use **Re-run all jobs** or push a commit on an open PR. **Re-run failed jobs** keeps the run's frozen plan and image archives, so it scans the same images again.

### Suppressing a Trivy CVE

Each subproject can have its own `.trivyignore.yaml` alongside its `Dockerfile`. The composite action automatically detects and uses it if present. For example:

```
helm/scout-notebook/
├── Dockerfile
├── .trivyignore.yaml    # individual CVE suppressions for this image
└── .trivyignore.rego    # package-level ignore-policy for this image
```

Example ignore file:

```yaml
vulnerabilities:
  - id: CVE-2025-32434
    statement: "torch pinned at 2.0.1; upgrade to 2.6.0 pending validation"
```

Images without a `.trivyignore.yaml` in their subproject directory run with no suppressions.

### Suppressing a whole package family (Rego ignore-policy)

Some packages produce recurring, non-actionable findings that can't be pinned to a short list of CVE IDs — most notably `linux-libc-dev`, onto which Trivy maps the entire upstream Linux **kernel** CVE stream. That package ships only C headers (no runtime code) and containers run on the host kernel, so those CVEs aren't exploitable in the image, but new batches publish constantly and each re-appears as a fresh alert. Enumerating them by ID in `.trivyignore.yaml` is endless churn.

For these, add a `.trivyignore.rego` next to the `Dockerfile`. It's a Trivy [Rego ignore policy](https://trivy.dev/latest/docs/configuration/filtering/): the composite action wires it in as `ignore-policy` (alongside `ignorefile`) whenever the file is present, so one rule suppresses **every** finding for that package, current and future:

```rego
package trivy

default ignore = false

ignore {
	input.PkgName == "linux-libc-dev"
}
```

`input` is one Trivy `DetectedVulnerability` (`PkgName`, `VulnerabilityID`, `Severity`, `InstalledVersion`, …); returning `true` from `ignore` drops it. Keep `.trivyignore.yaml` for individual CVEs that have per-item rationale (bundled jars, base-OS packages awaiting a rebuild); reach for `.trivyignore.rego` only when suppressing by package name is justified for every CVE that package will ever carry.

Reproduce a scan locally with both suppressions applied:

```bash
trivy image --ignorefile helm/scout-notebook/.trivyignore.yaml \
  --ignore-policy helm/scout-notebook/.trivyignore.rego \
  <image>
```

### Changing Trivy severity thresholds

In the composite action (`.github/actions/trivy-scan-image/action.yaml`), the default severity is `CRITICAL,HIGH`. To scan only for CRITICAL:

```yaml
- uses: ./.github/actions/trivy-scan-image
  with:
    image-name: my-image
    severity: 'CRITICAL'
```

### Adding or removing Semgrep rule packs

Edit the `semgrep scan` command in `.github/workflows/security.yaml`:

```bash
semgrep scan --config p/default --config p/secrets --config p/docker --config p/kubernetes --config p/owasp-top-ten --sarif --output semgrep.sarif
```

Add `--config p/<pack>` for each new pack. After adding a pack, review findings in a test branch before merging to `main` to assess noise.

### Suppressing a Semgrep finding

For an intentional pattern Semgrep flags (accepted risk or not applicable), add a `# nosemgrep: <rule-id>` comment on — or directly above — the flagged line, with a short rationale:

```yaml
# insecure-skip-tls-verify is required: the k3s cert isn't valid for the API address we must use
# nosemgrep: yaml.kubernetes.security.skip-tls-verify-cluster.skip-tls-verify-cluster
cluster:
```

`semgrep scan --sarif` keeps suppressed findings in the SARIF (tagged `suppressions`), but GitHub code scanning ignores that property, so the `security.yaml` workflow strips suppressed results from the SARIF before upload — the suppression then resolves the alert instead of leaving it open. The rationale comment is the audit trail. To exclude an entire path instead, use `.semgrepignore` (below).

### Excluding paths from Semgrep

Edit `.semgrepignore` (gitignore syntax):

```
tests/
docs/
*.md
```

### Making dependency review block on HIGH severity (not just CRITICAL)

In `.github/workflows/dependency-review.yaml`:

```yaml
- uses: actions/dependency-review-action@<sha>  # keep the existing SHA pin
  with:
    fail-on-severity: high  # was 'critical'
```

### Adding a new container image to scanning

Add an entry to the `build-and-upload` matrix in `.github/workflows/ci.yaml`. The `scan-images` job reuses the same matrix via YAML anchor (`*image-matrix`), so no second edit is needed:

```yaml
strategy:
  matrix:
    include: &image-matrix
      # ... existing entries ...
      - image-name: new-image
        subproject: path/to/new-image
```

To allow an image to fail scanning without blocking the build (scan and report only), add `allow-failure: true`:

```yaml
      - image-name: new-image
        subproject: path/to/new-image
        allow-failure: true
```

### Upgrading CodeQL query pack

In `.github/workflows/codeql.yml`, the `queries` field controls the query pack. Options:

- `security-extended` (current) — default + ~135 additional security queries
- `security-and-quality` — all security queries + code quality rules (significantly noisier)

## Scheduled scans

- **CodeQL**: Tuesdays at 01:36 UTC (configured in `codeql.yml`)
- **Semgrep**: Mondays at 06:00 UTC (configured in `security.yaml`)
- **Renovate**: Mondays at 06:00 UTC (configured in `renovate.yaml`)
- **Dependabot security updates**: Run continuously as new advisories are published (managed by GitHub)
- **Dependabot version updates**: Weekly for GitHub Actions only (configured in `dependabot.yml`)

Scheduled scans catch newly disclosed CVEs and rule updates between code changes.
