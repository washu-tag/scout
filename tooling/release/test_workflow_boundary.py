"""Keep publication privilege and recovery serialization around the shared gate."""

from pathlib import Path
import json
import os
import re
import subprocess
import sys

import yaml
import pytest

from promote import CHARTS

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def test_flux_ingest_halves_match_promotion_jobs_and_e2e_runs_all_tests():
    import promote

    jobs = workflow("ci.yaml")["jobs"]
    flux = jobs["deploy-and-test-flux"]
    rows = flux["strategy"]["matrix"]["include"]
    assert flux["name"] == (
        "deploy-and-test-flux (${{ matrix.tests && format('{0}, {1}', matrix.leg,"
        " matrix.tests) || matrix.leg }})"
    )
    names = {
        (
            f"deploy-and-test-flux ({row['leg']}, {row['tests']})"
            if row.get("tests")
            else f"deploy-and-test-flux ({row['leg']})"
        )
        for row in rows
    }
    flux_jobs = {
        name for name in promote.TEST_JOBS if name.startswith("deploy-and-test-flux")
    }
    assert names == flux_jobs
    assert {row["tests"] for row in rows if row["leg"] == "ingest"} == {
        "queries",
        "status-db",
    }

    manifest = (ROOT / ".github/ci_resources/tests-job.yaml").read_text()
    assert "./gradlew test --offline -PingestTests=INGEST_TESTS" in manifest
    run_flux = next(s for s in flux["steps"] if s.get("name") == "Run ingest tests")
    assert run_flux["env"]["INGEST_TESTS"] == "${{ matrix.tests }}"
    assert "s:INGEST_TESTS:${INGEST_TESTS}:" in run_flux["run"]
    run_e2e = next(
        s for s in jobs["deploy-and-test-e2e"]["steps"] if s.get("name") == "Run tests"
    )
    assert "s:INGEST_TESTS:all:" in run_e2e["run"]

    gradle = (ROOT / "tests/ingest/build.gradle").read_text()
    for value in ("all", "queries", "status-db"):
        assert f"'{value}'" in gradle


def test_ingest_test_selection_names_existing_classes():
    # Gradle passes with zero tests when an include pattern matches no class, so a
    # renamed test class would silently empty the status-db job.
    gradle = (ROOT / "tests/ingest/build.gradle").read_text()
    patterns = re.findall(r"(?:include|exclude) '([^']+)\.class'", gradle)
    assert patterns
    sources = ROOT / "tests/ingest/src/test/java"
    for pattern in patterns:
        assert (sources / f"{pattern}.java").is_file(), pattern


def test_release_redispatch_uses_stamped_policy_and_serialized_chart_writes():
    release = workflow("release.yaml")
    assert not (ROOT / ".github/workflows/promote-release.yaml").exists()
    assert (
        "needs.validate.outputs.resume != 'true'"
        in release["jobs"]["version-bump"]["if"]
    )
    normal = release["jobs"]["release"]
    assert release["concurrency"]["group"] != normal["concurrency"]["group"]
    assert normal["concurrency"]["group"] not in str(workflow("ci.yaml")["concurrency"])
    assert "concurrency" not in release["jobs"]["wait-for-build"]
    assert {"validate", "wait-for-build"} <= set(normal["needs"])
    assert "needs.wait-for-build.result == 'success'" in normal["if"]
    checkout = next(
        s for s in normal["steps"] if "actions/checkout@" in s.get("uses", "")
    )
    assert checkout["with"]["ref"] == "${{ needs.wait-for-build.outputs.commit_sha }}"
    wait_checkout = next(
        s
        for s in release["jobs"]["wait-for-build"]["steps"]
        if "actions/checkout@" in s.get("uses", "")
    )
    assert "ref" not in wait_checkout["with"]
    wait_steps = release["jobs"]["wait-for-build"]["steps"]
    validation = next(i for i, s in enumerate(wait_steps) if s.get("id") == "source")
    stamped = next(
        i
        for i, s in enumerate(wait_steps)
        if s.get("name") == "Checkout the validated stamped source"
    )
    assert validation < stamped
    assert wait_steps[stamped]["with"]["ref"] == "${{ steps.source.outputs.sha }}"
    assert "--public-key cosign.pub" in str(release["jobs"]["validate"])
    steps = normal["steps"]
    package_index = next(
        i for i, s in enumerate(steps) if "helm push" in s.get("run", "")
    )
    promote_index = next(
        i for i, s in enumerate(steps) if "promote.py promote" in s.get("run", "")
    )
    assert package_index < promote_index
    assert 'promote.py charts --version "$VERSION"' in steps[package_index]["run"]
    assert "--resume" in steps[package_index]["run"]


def test_compatibility_chart_cli_uses_ci_catalog_from_any_working_directory(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "tooling/release/promote.py"), "charts"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
    )
    rows = [line.split() for line in result.stdout.splitlines()]
    expected = [
        [chart["chart-name"], chart["chart-dir"]]
        for chart in workflow("ci.yaml")["jobs"]["publish-charts"]["strategy"][
            "matrix"
        ]["include"]
    ]
    assert rows == expected
    assert dict(rows) == CHARTS
    for name, directory in rows:
        assert (
            yaml.safe_load((ROOT / directory / "Chart.yaml").read_text())["name"]
            == name
        )


def test_wait_is_read_only_and_main_promotion_keeps_exact_attempt_inputs():
    release = workflow("release.yaml")
    wait = release["jobs"]["wait-for-build"]
    assert release["permissions"] == {"contents": "read", "actions": "read"}
    assert "COSIGN_PRIVATE_KEY" not in str(wait)
    assert "create-github-app-token" not in str(wait)
    assert "--timeout 10800" in str(wait)
    assert wait["timeout-minutes"] == 185
    # The wait helper comes from the stamped source, which may predate generations.
    assert wait["outputs"]["ci_artifact_attempt"] == (
        "${{ steps.wait.outputs.artifact_attempt || steps.wait.outputs.run_attempt }}"
    )
    mutator = release["jobs"]["release"]
    assert mutator["permissions"] == {
        "contents": "read",
        "actions": "read",
        "packages": "write",
    }
    call = next(s for s in mutator["steps"] if "promote.py promote" in s.get("run", ""))
    assert call["if"] == "github.ref_name == 'main'"
    for arg in ("producer-run-id", "producer-run-attempt", "boundary-sha"):
        assert "--" + arg in call["run"]
    assert call["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert call["env"]["RELEASE_GH_TOKEN"] == "${{ steps.app_token.outputs.token }}"


def test_branch_releases_retain_exact_candidate_copy_and_attempt_downloads():
    release = workflow("release.yaml")
    steps = release["jobs"]["release"]["steps"]
    copy = next(s for s in steps if "--release-branch" in s.get("run", ""))
    assert copy["if"] == "github.ref_name != 'main'"
    assert "copy-flux-artifacts.py publish-images" in copy["run"]
    assert "GITHUB_RUN_ATTEMPT" in copy["run"]
    downloads = [s for s in steps if "actions/download-artifact@" in s.get("uses", "")]
    assert len(downloads) == 2
    for download in downloads:
        assert download["if"] == "github.ref_name != 'main'"
        artifact_id = download["with"]["artifact-ids"]
        assert artifact_id in (
            "${{ needs.wait-for-build.outputs.ci_candidate_artifact_id }}",
            "${{ needs.wait-for-build.outputs.ci_images_artifact_id }}",
        )
        assert artifact_id[4:-3] + " == ''" in download["with"]["name"]
        assert (
            "needs.wait-for-build.outputs.ci_artifact_attempt"
            in download["with"]["name"]
        )
        assert (
            download["with"]["run-id"]
            == "${{ needs.wait-for-build.outputs.ci_run_id }}"
        )
    publish = next(s for s in steps if "gh release create" in s.get("run", ""))
    assert publish["if"] == "github.ref_name != 'main'"
    assert steps.index(copy) < steps.index(publish)
    assert "force=false" in publish["run"]


@pytest.mark.parametrize(
    "current,allowed", [("1.2.3", True), ("2.0.0", False), ("dev", True)]
)
def test_recovered_release_reset_cannot_change_later_stamp(tmp_path, current, allowed):
    import os

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.com")
    (tmp_path / "VERSION").write_text("1.2.3\n")
    script = tmp_path / ".github/scripts/update-versions.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/bash\nprintf 'dev\\n' > VERSION\n")
    git("add", ".")
    git("commit", "-qm", "Update to version 1.2.3")
    stamped = git("rev-parse", "HEAD")
    if current != "1.2.3":
        (tmp_path / "VERSION").write_text(current + "\n")
        git("add", "VERSION")
        git(
            "commit",
            "-qm",
            "Update to version 2.0.0" if current != "dev" else "Reset to dev versions",
        )
    step = next(
        s
        for s in workflow("release.yaml")["jobs"]["reset-dev"]["steps"]
        if s.get("name") == "Reset to dev versions"
    )
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "STAMPED_SHA": stamped},
        capture_output=True,
    )
    assert (result.returncode == 0) is allowed


def test_ci_handoff_waits_for_all_jobs_and_preserves_generation():
    jobs = workflow("ci.yaml")["jobs"]
    assert jobs["config-artifact-publish"]["env"]["MANIFEST_DIGEST"] == (
        "${{ needs.publish-haul.outputs.manifest-digest }}"
    )
    handoff = jobs["record-ci-artifacts"]
    assert set(handoff["needs"]) == jobs.keys() - {"record-ci-artifacts"}
    assert "github.event_name != 'pull_request'" in handoff["if"]
    assert "!contains(needs.*.result, 'failure')" in handoff["if"]
    assert "!contains(needs.*.result, 'cancelled')" in handoff["if"]
    assert handoff["permissions"] == {"contents": "read"}
    assert jobs["changes"]["outputs"]["artifact-attempt"] == "${{ github.run_attempt }}"
    for name, job in jobs.items():
        if name == "changes":
            continue
        for step in job.get("steps", []):
            artifact = step.get("with", {}).get("name", "")
            pattern = step.get("with", {}).get("pattern", "")
            assert not pattern
            if artifact.startswith("producer-plan-"):
                assert "needs.changes.outputs.artifact-attempt" in artifact
                assert "changes" in job["needs"]
            if artifact.startswith("flux-"):
                assert step["uses"].startswith("actions/upload-artifact@")
                assert "github.run_attempt" in artifact
                assert step["with"].get("overwrite", False) is False
            artifact_ids = step.get("with", {}).get("artifact-ids", "")
            if "needs.prepare-flux-artifacts.outputs" in artifact_ids:
                assert "prepare-flux-artifacts" in job["needs"]
                assert "|| '0'" in artifact_ids
    uploads = [
        step
        for step in handoff["steps"]
        if "actions/upload-artifact@" in step.get("uses", "")
    ]
    assert uploads[0]["with"]["name"] == "scout-config-ref-${{ github.run_attempt }}"


def test_image_producer_outputs_and_consumers_cover_the_ci_catalog():
    jobs = workflow("ci.yaml")["jobs"]
    build = jobs["build-and-upload"]
    names = {row["image-name"] for row in build["strategy"]["matrix"]["include"]}
    assert build["outputs"].keys() == names
    for name, output in build["outputs"].items():
        assert output == (
            "${{ matrix.image-name == '"
            + name
            + "' && steps.build.outputs.artifact-id || '' }}"
        )
    actions = {"docker-push", "k3s-image-import-or-pull", "trivy-scan-image"}
    for job in jobs.values():
        for step in job.get("steps", []):
            if step.get("uses", "").removeprefix("./.github/actions/") not in actions:
                continue
            assert "build-and-upload" in job["needs"]
            name = step["with"]["image-name"]
            key = (
                "matrix.image-name"
                if name == "${{ matrix.image-name }}"
                else repr(name)
            )
            assert step["with"]["artifact-id"] == (
                "${{ needs.build-and-upload.outputs[" + key + "] }}"
            )
    for action in actions:
        data = yaml.safe_load(
            (ROOT / ".github/actions" / action / "action.yaml").read_text()
        )
        download = next(
            s
            for s in data["runs"]["steps"]
            if "actions/download-artifact@" in s.get("uses", "")
        )
        assert download["with"]["artifact-ids"] == "${{ inputs.artifact-id || '0' }}"
        assert not download.get("continue-on-error", False)


@pytest.mark.parametrize(
    "outputs,expected",
    [
        (
            {"a": "101", "b": "55", "skipped": ""},
            "101,55",
        ),
        ({}, ""),
        ({"a": ""}, ""),
        ({"a": "0"}, None),
        ({"a": "-1"}, None),
        ({"a": "123\nother=value"}, None),
    ],
)
def test_image_selection_uses_only_explicit_producer_ids(tmp_path, outputs, expected):
    job = workflow("ci.yaml")["jobs"]["prepare-flux-artifacts"]
    selector = next(s for s in job["steps"] if s.get("id") == "image-artifacts")
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-e", "-c", selector["run"]],
        env={
            **os.environ,
            "IMAGE_ARTIFACTS": json.dumps(outputs),
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
    )
    if expected is None:
        assert result.returncode != 0
        assert not output.exists()
    else:
        assert result.returncode == 0
        assert output.read_text() == f"ids={expected}\n"
    download = next(
        s
        for s in job["steps"]
        if s.get("with", {}).get("artifact-ids")
        == "${{ steps.image-artifacts.outputs.ids }}"
    )
    assert download["if"] == "steps.image-artifacts.outputs.ids != ''"
