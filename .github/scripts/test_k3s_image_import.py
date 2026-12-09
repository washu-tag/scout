"""Ansible reruns must not replace a scheduled build with a published image."""

import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTION = yaml.safe_load(
    (ROOT / ".github/actions/k3s-image-import-or-pull/action.yaml").read_text()
)


@pytest.mark.parametrize("required", ["true", "", "unexpected"])
def test_missing_or_unknown_build_cannot_pull_published_image(tmp_path, required):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    sudo = fake_bin / "sudo"
    sudo.write_text('#!/bin/sh\necho called >> "$RUNNER_TEMP/commands"\n')
    sudo.chmod(0o755)
    step = ACTION["runs"]["steps"][-1]
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "VERSION": "latest",
            "RAW_VERSION": "latest",
            "IMAGE_NAME": "hl7-transformer",
            "REGISTRY": "ghcr.io",
            "NAMESPACE": "washu-tag",
            "ARTIFACT_REQUIRED": required,
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not (tmp_path / "commands").exists()
    if required == "true":
        assert "rerun all jobs" in result.stdout


def test_required_download_failure_stops_the_job():
    download = next(
        step
        for step in ACTION["runs"]["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    assert not download.get("continue-on-error", False)
    assert download["with"]["artifact-ids"] == "${{ inputs.artifact-id || '0' }}"
    assert ACTION["inputs"]["artifact-required"]["default"] == "true"


def test_every_import_gets_the_image_build_decision():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yaml").read_text())
    callers = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses") == "./.github/actions/k3s-image-import-or-pull"
    ]
    assert callers
    for step in callers:
        name = step["with"]["image-name"]
        assert step["with"]["artifact-required"] == (
            "${{ needs.changes.outputs['" + name + "'] }}"
        )

        assert step["with"]["artifact-id"] == (
            "${{ needs.build-and-upload.outputs['" + name + "'] }}"
        )


def pull_published_image(tmp_path, failed_pulls):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    sudo = fake_bin / "sudo"
    sudo.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$RUNNER_TEMP/commands"\n'
        'case "$*" in *"images pull"*)\n'
        '  [ "$(grep -c "images pull" "$RUNNER_TEMP/commands")" -gt "$FAILED_PULLS" ] || exit 1 ;;\n'
        "esac\n"
    )
    sleep = fake_bin / "sleep"
    sleep.write_text('#!/bin/sh\necho "sleep $*" >> "$RUNNER_TEMP/commands"\n')
    for fake in (sudo, sleep):
        fake.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", ACTION["runs"]["steps"][-1]["run"]],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "FAILED_PULLS": str(failed_pulls),
            "VERSION": "latest",
            "RAW_VERSION": "latest",
            "IMAGE_NAME": "hl7-transformer",
            "REGISTRY": "ghcr.io",
            "NAMESPACE": "washu-tag",
            "ARTIFACT_REQUIRED": "false",
        },
        capture_output=True,
        text=True,
    )
    commands = (tmp_path / "commands").read_text().splitlines()
    return result.returncode, [
        "sleep 15" if c == "sleep 15" else c.split()[5] for c in commands
    ]


def test_a_failed_pull_is_tried_again(tmp_path):
    code, commands = pull_published_image(tmp_path, failed_pulls=2)
    assert code == 0
    assert commands == ["pull", "sleep 15", "pull", "sleep 15", "pull", "tag", "label"]


def test_a_pull_that_keeps_failing_stops_the_job_after_four_attempts(tmp_path):
    code, commands = pull_published_image(tmp_path, failed_pulls=4)
    assert code != 0
    assert commands == ["pull", "sleep 15"] * 3 + ["pull"]
