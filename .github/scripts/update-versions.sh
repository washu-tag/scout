#!/usr/bin/env bash
#
# Update version files for Scout releases.
#
# Usage:
#   ./update-versions.sh 2.1.0   # Set release version
#   ./update-versions.sh dev     # Reset to dev versions
#
set -euo pipefail

VERSION="${1:?Usage: $0 <version|dev>}"

# Dev version values
DEV_DOCKER_TAG="latest"
DEV_HELM_VERSION="0.0.0-dev"
DEV_PYTHON_VERSION="0.0.dev0"

# Determine mode and set target versions
if [[ "$VERSION" == "dev" ]]; then
    DOCKER_TAG="$DEV_DOCKER_TAG"
    HELM_VERSION="$DEV_HELM_VERSION"
    PYTHON_VERSION="$DEV_PYTHON_VERSION"
    # A dev reset is idempotent: a file already at its dev value is expected (e.g. a
    # component that was never stamped, or re-running the reset), so a no-op is fine.
    ALLOW_NOOP=true
    echo "Resetting to dev versions..."
else
    # Validate release version format
    if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "Error: Invalid version format. Expected X.Y.Z (e.g., 2.1.0) or 'dev'"
        exit 1
    fi
    DOCKER_TAG="$VERSION"
    HELM_VERSION="$VERSION"
    PYTHON_VERSION="$VERSION"
    # During a real stamp a no-op means the pattern did not match (e.g. a renamed
    # variable) and must fail loudly, so no-ops are NOT tolerated here.
    ALLOW_NOOP=false
    echo "Updating version files to $VERSION..."
fi

# Change to repository root
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

# Helper function to update a file and verify the change
update_file() {
    local file="$1"
    local pattern="$2"
    local replacement="$3"
    local description="$4"

    if [[ ! -f "$file" ]]; then
        echo "  ERROR: File not found: $file"
        exit 1
    fi

    # BSD sed (macOS) requires a backup extension with -i; GNU sed (Linux) doesn't.
    # Using -i.bak creates a backup we can compare against to verify the change.
    sed -i.bak -E "s|$pattern|$replacement|" "$file"

    # sed made no change. In a dev reset that just means the file is already at its
    # dev value (tolerated, keeps the reset idempotent). During a stamp it means the
    # pattern did not match, which must fail.
    if cmp -s "$file" "${file}.bak"; then
        rm -f "${file}.bak"
        if [[ "${ALLOW_NOOP:-false}" == "true" ]]; then
            echo "  - $description: $file (already at target)"
            return 0
        fi
        echo "  ERROR: No changes made to $file for $description"
        echo "         Pattern may not have matched: $pattern"
        exit 1
    fi

    rm -f "${file}.bak"
    echo "  - $description: $file"
}

echo ""
echo "Ansible role defaults (Docker image tags)..."
update_file "ansible/roles/scout_common/defaults/main.yaml" \
    "^(scout_notebook_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "scout_notebook_image_tag"

update_file "ansible/roles/extractor/defaults/main.yaml" \
    "^(hl7log_extractor_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "hl7log_extractor_image_tag"

update_file "ansible/roles/extractor/defaults/main.yaml" \
    "^(hl7_transformer_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "hl7_transformer_image_tag"

update_file "ansible/roles/launchpad/defaults/main.yaml" \
    "^(launchpad_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "launchpad_image_tag"

update_file "ansible/roles/report_viewer/defaults/main.yaml" \
    "^(report_viewer_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "report_viewer_image_tag"

update_file "ansible/roles/hl7-listener/defaults/main.yaml" \
    "^(hl7_listener_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "hl7_listener_image_tag"

update_file "ansible/roles/keycloak_fragment_reconciler/defaults/main.yaml" \
    "^(keycloak_fragment_reconciler_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "keycloak_fragment_reconciler_image_tag"

update_file "ansible/roles/xnat_role_reconciler/defaults/main.yaml" \
    "^(xnat_role_reconciler_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "xnat_role_reconciler_image_tag"

update_file "ansible/roles/jupyter_server_lifetime/defaults/main.yaml" \
    "^(jupyter_server_lifetime_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "jupyter_server_lifetime_image_tag"

update_file "ansible/roles/data_explorer/defaults/main.yaml" \
    "^(data_explorer_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "data_explorer_image_tag"
update_file "ansible/roles/hive/defaults/main.yaml" \
    "^(hive_metastore_image_tag:) .+$" \
    "\\1 $DOCKER_TAG" \
    "hive_metastore_image_tag"

echo ""
echo "Python packages..."
update_file "extractor/hl7-transformer/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

update_file "report-viewer/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

update_file "keycloak-fragment-reconciler/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

update_file "xnat-role-reconciler/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

update_file "jupyter-server-lifetime/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

update_file "data-explorer/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

update_file "examples/xnat-explore-poc/pyproject.toml" \
    '^(version = ")[^"]+(")'  \
    "\\1$PYTHON_VERSION\\2" \
    "pyproject.toml version"

echo "$DOCKER_TAG" > "extractor/hl7-transformer/VERSION"
echo "  - VERSION file: extractor/hl7-transformer/VERSION"

echo "$DOCKER_TAG" > "report-viewer/VERSION"
echo "  - VERSION file: report-viewer/VERSION"

echo "$DOCKER_TAG" > "keycloak-fragment-reconciler/VERSION"
echo "  - VERSION file: keycloak-fragment-reconciler/VERSION"

echo "$DOCKER_TAG" > "xnat-role-reconciler/VERSION"
echo "  - VERSION file: xnat-role-reconciler/VERSION"

echo "$DOCKER_TAG" > "jupyter-server-lifetime/VERSION"
echo "  - VERSION file: jupyter-server-lifetime/VERSION"

echo "$DOCKER_TAG" > "data-explorer/VERSION"
echo "  - VERSION file: data-explorer/VERSION"
echo "$DOCKER_TAG" > "hive-metastore/VERSION"
echo "  - VERSION file: hive-metastore/VERSION"

echo "$DOCKER_TAG" > "examples/xnat-explore-poc/VERSION"
echo "  - VERSION file: examples/xnat-explore-poc/VERSION"

echo ""
echo "Gradle build files..."
update_file "extractor/hl7log-extractor/build.gradle" \
    "^(version = ')[^']+(')" \
    "\\1$DOCKER_TAG\\2" \
    "hl7log-extractor version"

update_file "hl7-listener/build.gradle" \
    "^(version = ')[^']+(')" \
    "\\1$DOCKER_TAG\\2" \
    "hl7-listener version"

update_file "keycloak/event-listener/build.gradle" \
    "^(version = ')[^']+(')" \
    "\\1$DOCKER_TAG\\2" \
    "keycloak event-listener version"

update_file "tests/ingest/build.gradle" \
    "^(version = ')[^']+(')" \
    "\\1$DOCKER_TAG\\2" \
    "tests version"

echo ""
echo "npm packages..."
update_file "launchpad/package.json" \
    '("version": ")[^"]+(")'  \
    "\\1$DOCKER_TAG\\2" \
    "package.json version"

update_file "tests/auth/package.json" \
    '("version": ")[^"]+(")'  \
    "\\1$DOCKER_TAG\\2" \
    "auth tests package.json version"

# Chart.yaml is NOT stamped: `helm package --version` (all charts) and
# --app-version (Scout-image and upstream-wrapping charts, from chart-app-version.sh)
# set both at publish time in ci.yaml and release.yaml, so the placeholders never
# ship. launchpad and report-viewer fall through to .Chart.AppVersion for their
# image tag.

echo ""
echo "VERSION files..."
echo "$DOCKER_TAG" > "helm/scout-notebook/VERSION"
echo "  - VERSION file: helm/scout-notebook/VERSION"

echo ""
echo "Version update complete!"
