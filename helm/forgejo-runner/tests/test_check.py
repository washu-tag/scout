import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import check


def valid_command():
    return {
        "name": "segment",
        "type": "docker",
        "command-line": "segment #IN# #OUT# #THRESHOLD#",
        "mounts": [
            {"name": "in", "path": "/input"},
            {"name": "out", "path": "/output", "writable": True},
        ],
        "inputs": [
            {"name": "IN", "type": "string"},
            {"name": "OUT", "type": "string", "default-value": "/output"},
            {"name": "threshold", "replacement-key": "#THRESHOLD#", "type": "number"},
        ],
        "outputs": [{"name": "masks", "mount": "out"}],
        "xnat": [
            {
                "name": "segment-scan",
                "contexts": ["xnat:imageScanData"],
                "external-inputs": [
                    {
                        "name": "scan",
                        "type": "Scan",
                        "provides-files-for-command-mount": "in",
                    }
                ],
                "derived-inputs": [
                    {
                        "name": "scan-id",
                        "derived-from-wrapper-input": "scan",
                        "provides-value-for-command-input": "IN",
                    }
                ],
                "output-handlers": [
                    {
                        "name": "masks-resource",
                        "accepts-command-output": "masks",
                        "as-a-child-of": "scan",
                        "type": "Resource",
                        "label": "MASKS",
                    }
                ],
            }
        ],
    }


def run(tmp_path, content):
    (tmp_path / "xnat-command.json").write_text(
        content if isinstance(content, str) else json.dumps(content)
    )
    found = check.Findings()
    check.check_repo(tmp_path, found)
    return found


def test_valid_command_passes(tmp_path):
    found = run(tmp_path, valid_command())
    assert found.errors == []
    assert found.warnings == []


def test_list_of_commands_passes(tmp_path):
    setup = {"name": "setup", "type": "docker-setup"}
    assert run(tmp_path, [valid_command(), setup]).errors == []


def test_no_command_file_passes(tmp_path):
    found = check.Findings()
    check.check_repo(tmp_path, found)
    assert found.errors == [] and found.warnings == []


def test_invalid_json_fails(tmp_path):
    found = run(tmp_path, '{"name": "segment",}')
    assert len(found.errors) == 1
    assert "is not valid JSON" in found.errors[0]


@pytest.mark.parametrize("content", ["[]", '"segment"', "[1, 2]"])
def test_not_commands_fails(tmp_path, content):
    assert run(tmp_path, content).errors == [
        "xnat-command.json must hold a command object or a list of them"
    ]


def test_blank_name_and_unknown_type_fail(tmp_path):
    command = valid_command()
    command["name"] = " "
    command["type"] = "singularity"
    errors = run(tmp_path, command).errors
    assert any("has no name" in e for e in errors)
    assert any('type "singularity"' in e for e in errors)


def test_unknown_visibility_fails(tmp_path):
    command = valid_command() | {"visibility": "everyone"}
    assert any('visibility "everyone"' in e for e in run(tmp_path, command).errors)


def test_setup_command_with_inputs_fails(tmp_path):
    command = {"name": "setup", "type": "docker-setup", "inputs": [{"name": "x"}]}
    assert run(tmp_path, command).errors == [
        'xnat-command.json: command "setup": docker-setup commands can\'t declare inputs'
    ]


def test_duplicate_and_badly_named_inputs_fail(tmp_path):
    command = valid_command()
    command["inputs"] += [{"name": "IN"}, {"name": "bad name"}]
    errors = run(tmp_path, command).errors
    assert any('input name "IN" is not unique' in e for e in errors)
    assert any('input "bad name" may hold only' in e for e in errors)


def test_mount_without_path_fails(tmp_path):
    command = valid_command()
    del command["mounts"][0]["path"]
    assert any('mount "in" has no path' in e for e in run(tmp_path, command).errors)


def test_output_with_unknown_mount_fails(tmp_path):
    command = valid_command()
    command["outputs"][0]["mount"] = "results"
    assert any(
        'output "masks" uses unknown mount "results"' in e
        for e in run(tmp_path, command).errors
    )


def test_unreplaced_token_warns(tmp_path):
    command = valid_command()
    command["command-line"] += " #OUTDIR#"
    found = run(tmp_path, command)
    assert found.errors == []
    assert found.warnings == [
        'xnat-command.json: command "segment": command-line has #OUTDIR#, which no input replaces'
    ]


def test_wrapper_references_fail(tmp_path):
    command = valid_command()
    wrapper = command["xnat"][0]
    wrapper["external-inputs"][0]["provides-files-for-command-mount"] = "input"
    wrapper["derived-inputs"][0]["provides-value-for-command-input"] = "SCAN"
    wrapper["derived-inputs"].append(
        {"name": "loop", "derived-from-wrapper-input": "loop"}
    )
    wrapper["derived-inputs"].append(
        {"name": "later", "derived-from-wrapper-input": "missing"}
    )
    errors = run(tmp_path, command).errors
    assert any('provides files for unknown mount "input"' in e for e in errors)
    assert any('provides a value for unknown command input "SCAN"' in e for e in errors)
    assert any('"loop" is derived from itself' in e for e in errors)
    assert any('"later" is derived from "missing"' in e for e in errors)


def test_derived_input_from_a_later_input_fails(tmp_path):
    command = valid_command()
    command["xnat"][0]["derived-inputs"] = [
        {"name": "first", "derived-from-wrapper-input": "second"},
        {"name": "second", "derived-from-wrapper-input": "scan"},
    ]
    errors = run(tmp_path, command).errors
    assert any('"first" is derived from "second"' in e for e in errors)


def test_output_handler_references_fail(tmp_path):
    command = valid_command()
    handler = command["xnat"][0]["output-handlers"][0]
    handler["accepts-command-output"] = "mask"
    handler["as-a-child-of"] = "session"
    errors = run(tmp_path, command).errors
    assert any('accepts unknown command output "mask"' in e for e in errors)
    assert any('is a child of unknown "session"' in e for e in errors)
    assert any('command output "masks" has no output handler' in e for e in errors)


def test_child_of_wrapper_input_key_and_handler_parent_pass(tmp_path):
    command = valid_command()
    command["outputs"].append({"name": "log", "mount": "out"})
    handlers = command["xnat"][0]["output-handlers"]
    handlers[0]["as-a-child-of-wrapper-input"] = handlers[0].pop("as-a-child-of")
    handlers.append(
        {
            "name": "log-resource",
            "accepts-command-output": "log",
            "as-a-child-of": "masks-resource",
        }
    )
    assert run(tmp_path, command).errors == []


def scan(tmp_path, files):
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            path.write_text(content)
        else:
            path.write_bytes(content)
    found = check.Findings()
    check.check_repo(tmp_path, found)
    return found


DICOM = b"\0" * 128 + b"DICM" + b"\x02\0" * 20
NIFTI = b"\x5c\x01\0\0" + b"\0" * 340 + b"n+1\0"
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0LXVzZXIifQ.c2lnbmF0dXJlLXZhbHVl"
# Split so the detect-private-key pre-commit hook doesn't flag these fixtures.
PEM_KEY = "-----BEGIN " + "PRIVATE KEY-----"
SSH_KEY = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"


def test_ordinary_repo_passes(tmp_path):
    found = scan(
        tmp_path,
        {
            "README.md": "# segment\n",
            "src/main.py": "print('hello')\n",
            "data/thresholds.csv": "name,value\nlow,0.2\n",
            ".git/objects/ab/cd": DICOM,
        },
    )
    assert found.errors == [] and found.warnings == []
    assert not found.allowable


@pytest.mark.parametrize(
    "rel, content, kind",
    [
        ("scans/IM0001", DICOM, "a DICOM file"),
        ("scans/slice.dcm", b"anything", "a DICOM file"),
        ("feeds/report.txt", "MSH|^~\\&|EPIC|\r", "an HL7 message"),
        ("feeds/report.hl7", "anything", "an HL7 message"),
        ("brain.nii.gz", b"\x1f\x8b", "a NIfTI image"),
        ("brain.hdr", NIFTI, "a NIfTI image"),
        ("vessels.nrrd", b"NRRD0004", "a medical image"),
    ],
)
def test_patient_data_files_fail(tmp_path, rel, content, kind):
    found = scan(tmp_path, {rel: content})
    assert found.errors == [f"{rel} looks like {kind}, which may hold patient data"]
    assert found.allowable


def test_large_table_fails_and_small_one_passes(tmp_path):
    found = scan(
        tmp_path,
        {"cohort.csv": "a,b\n" * 300_000, "codes.parquet": b"PAR1" + b"\0" * 100},
    )
    assert found.errors == [
        "cohort.csv is a 1.1 MB data table, which may hold patient data"
    ]


def test_large_archive_warns(tmp_path):
    found = scan(tmp_path, {"scans.zip": b"PK" + b"\0" * (2 * 1024 * 1024)})
    assert found.errors == []
    assert found.warnings == [
        "scans.zip is a 2.0 MB archive; what's in it isn't checked"
    ]


@pytest.mark.parametrize(
    "content, label",
    [
        (f"{SSH_KEY}\nb3Blbn\n", "a private key"),
        ("aws_access_key_id = AKIAIOSFODNN7EXAMPLE\n", "an AWS access key"),
        ("token = 'ghp_" + "a" * 36 + "'\n", "a GitHub token"),
        ("ANTHROPIC_API_KEY=sk-ant-" + "b" * 30 + "\n", "an Anthropic or OpenAI key"),
        (f'"Authorization: Bearer {JWT}"\n', "a signed-in token (JWT)"),
    ],
)
def test_secrets_fail_with_line_number_and_no_value(tmp_path, content, label):
    found = scan(tmp_path, {"config/settings.py": "# settings\n" + content})
    assert found.errors == [f"config/settings.py:2 has what looks like {label}"]
    for value in ("b3Blbn", "AKIAIOSFODNN7EXAMPLE", "ghp_", "sk-ant-", JWT):
        assert value not in found.errors[0]
    assert found.allowable


def test_secret_in_binary_file_is_not_reported(tmp_path):
    found = scan(tmp_path, {"model.bin": b"\0\0AKIAIOSFODNN7EXAMPLE"})
    assert found.errors == []


def test_notebook_with_outputs_warns(tmp_path):
    cell = {"cell_type": "code", "source": "scout.query(...)", "outputs": []}
    shown = cell | {"outputs": [{"output_type": "execute_result"}]}
    found = scan(
        tmp_path,
        {
            "clean.ipynb": json.dumps({"cells": [cell]}),
            "run.ipynb": json.dumps({"cells": [cell, shown]}),
        },
    )
    assert found.errors == []
    assert found.warnings == [
        "run.ipynb has saved cell outputs, which can hold query results;"
        " clear them before committing"
    ]


def test_allow_file_skips_matching_paths(tmp_path):
    found = scan(
        tmp_path,
        {
            check.ALLOW_FILE: "# synthetic test data\n/tests/fixtures/\n*.dcm  # phantoms\n",
            "tests/fixtures/report.hl7": "MSH|",
            "tests/fixtures/deep/key.pem": PEM_KEY,
            "phantom/head.dcm": DICOM,
            "real/IM0001": DICOM,
        },
    )
    assert found.errors == [
        "real/IM0001 looks like a DICOM file, which may hold patient data"
    ]


def test_allow_file_does_not_cover_xnat_errors(tmp_path):
    found = scan(
        tmp_path,
        {check.ALLOW_FILE: "xnat-command.json\n", "xnat-command.json": "{"},
    )
    assert len(found.errors) == 1 and not found.allowable


def test_main_prints_the_allow_file_hint(tmp_path, capsys):
    (tmp_path / "IM0001").write_bytes(DICOM)
    assert check.main(["check.py", "repo", str(tmp_path)]) == 1
    assert check.ALLOW_FILE in capsys.readouterr().out


def write_blob(meta, content):
    data = json.dumps(content)
    digest = hashlib.sha256(data.encode()).hexdigest()
    (meta / "blobs" / digest).write_text(data)
    return f"sha256:{digest}"


def write_files(root, files):
    root.mkdir()
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


def image(
    tmp_path,
    files=None,
    user="jovyan",
    env=(),
    layer_size=1000,
    allow=None,
    base=None,
):
    rootfs, meta = tmp_path / "rootfs", tmp_path / "meta"
    write_files(rootfs, files or {})
    write_files(tmp_path / "base", base or {})
    (meta / "blobs").mkdir(parents=True)
    if allow is not None:
        (meta / check.ALLOW_FILE).write_text(allow)
    config = write_blob(meta, {"config": {"User": user, "Env": list(env)}})
    manifest = write_blob(
        meta, {"config": {"digest": config}, "layers": [{"size": layer_size}]}
    )
    attestation = write_blob(meta, {"layers": []})
    index = write_blob(
        meta,
        {
            "manifests": [
                {"digest": attestation, "platform": {"os": "unknown"}},
                {"digest": manifest, "platform": {"os": "linux"}},
            ]
        },
    )
    (meta / "index.json").write_text(json.dumps({"manifests": [{"digest": index}]}))
    found = check.Findings()
    check.check_image(rootfs, meta, tmp_path / "base", found)
    return found


def test_ordinary_image_passes(tmp_path):
    found = image(
        tmp_path,
        {
            "home/jovyan/analysis.py": "print('hi')",
            "usr/lib/python3/test/keycert.pem": PEM_KEY,
            "opt/venv/lib/python3.12/site-packages/pydicom/data/CT_small.dcm": DICOM,
            "etc/ssh/ssh_host_rsa_key": SSH_KEY,
        },
        env=["PATH=/usr/bin", "JUPYTER_TOKEN="],
    )
    assert found.errors == [] and found.warnings == []


@pytest.mark.parametrize("user", ["", "root", "0", "0:0"])
def test_root_user_warns(tmp_path, user):
    assert image(tmp_path, user=user).warnings == [
        "the image runs as root by default; add a USER line to the Dockerfile"
    ]


def test_large_image_warns(tmp_path):
    found = image(tmp_path, layer_size=6 * 1024**3)
    assert found.warnings == [
        "the image is 6.0 GB to pull, which makes every first run on a node slow"
    ]


def test_secret_in_env_fails_and_credential_name_warns(tmp_path):
    found = image(
        tmp_path,
        env=["AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE", "DB_PASSWORD=hunter2"],
    )
    assert found.errors == [
        "ENV AWS_ACCESS_KEY_ID holds what looks like an AWS access key;"
        " pass it when the container runs instead"
    ]
    assert found.warnings == [
        "ENV DB_PASSWORD is set in the image; if it's a credential, pass it when"
        " the container runs instead"
    ]
    assert not found.allowable


def test_data_downloaded_into_the_image_fails(tmp_path):
    found = image(
        tmp_path,
        {
            "data/cohort/IM0001": DICOM,
            "tmp/feed.txt": "MSH|^~\\&|",
            "root/.aws/credentials": "aws_access_key_id = AKIAIOSFODNN7EXAMPLE",
        },
    )
    assert found.errors == [
        "image:/data/cohort/IM0001 looks like a DICOM file, which may hold patient data",
        "image:/root/.aws/credentials:1 has what looks like an AWS access key",
        "image:/tmp/feed.txt looks like an HL7 message, which may hold patient data",
    ]
    assert found.allowable


def test_repo_allow_patterns_follow_files_into_the_image(tmp_path):
    found = image(
        tmp_path,
        {
            "home/jovyan/tests/fixtures/report.hl7": "MSH|",
            "app/tests/fixtures/report.hl7": "MSH|",
            "app/phantom.dcm": DICOM,
            "data/IM0001": DICOM,
        },
        allow="tests/fixtures/\n*.dcm\n",
    )
    assert found.errors == [
        "image:/data/IM0001 looks like a DICOM file, which may hold patient data"
    ]


def test_image_skips_notebook_outputs(tmp_path):
    notebook = {"cells": [{"outputs": [{"output_type": "stream"}]}]}
    found = image(tmp_path, {"home/jovyan/run.ipynb": json.dumps(notebook)})
    assert found.warnings == []


def test_files_the_same_in_the_base_image_are_left_out(tmp_path):
    atlas = b"\x1f\x8b" + b"MNI152" * 100
    found = image(
        tmp_path,
        {
            "opt/fsl/data/standard/MNI152_T1_1mm.nii.gz": atlas,
            "opt/fsl/data/standard/changed.nii.gz": atlas + b"!",
            "opt/fsl/data/standard/added.nii.gz": atlas,
        },
        base={
            "opt/fsl/data/standard/MNI152_T1_1mm.nii.gz": atlas,
            "opt/fsl/data/standard/changed.nii.gz": atlas,
        },
    )
    assert found.errors == [
        "image:/opt/fsl/data/standard/added.nii.gz looks like a NIfTI image,"
        " which may hold patient data",
        "image:/opt/fsl/data/standard/changed.nii.gz looks like a NIfTI image,"
        " which may hold patient data",
    ]


def test_etc_is_checked_for_secrets_only(tmp_path):
    found = image(
        tmp_path,
        {
            "etc/app/token": f"Bearer {JWT}",
            "etc/ssl/private/client.key": PEM_KEY,
            "etc/ssh/ssh_host_ed25519_key": SSH_KEY,
            "etc/ssl/private/ssl-cert-snakeoil.key": PEM_KEY,
            "etc/sample.hl7": "MSH|",
        },
    )
    assert found.errors == [
        "image:/etc/app/token:1 has what looks like a signed-in token (JWT)",
        "image:/etc/ssl/private/client.key:1 has what looks like a private key",
    ]


def test_compressed_table_fails_and_compressed_file_warns(tmp_path):
    big = b"\0" * (2 * 1024 * 1024)
    found = scan(tmp_path, {"cohort.csv.gz": big, "weights.bin.zst": big})
    assert found.errors == [
        "cohort.csv.gz is a 2.0 MB data table, which may hold patient data"
    ]
    assert found.warnings == [
        "weights.bin.zst is a 2.0 MB archive; what's in it isn't checked"
    ]


BASE_AWK = Path(check.__file__).with_name("base.awk")


@pytest.mark.skipif(not shutil.which("awk"), reason="needs awk")
@pytest.mark.parametrize(
    "dockerfile, base",
    [
        ("FROM python:3.12-slim\nRUN pip install x\n", "python:3.12-slim"),
        (
            "ARG BASE=ubuntu:22.04\n"
            "FROM --platform=$BUILDPLATFORM golang:1.22 AS build\n"
            "FROM ${BASE} as Final\n"
            "FROM final\n"
            "COPY --from=build /app /app\n",
            "ubuntu:22.04",
        ),
        (
            "# syntax\nFROM \\\n  docker.io/library/buildpack-deps:jammy\n",
            "docker.io/library/buildpack-deps:jammy",
        ),
        ("FROM scratch\nCOPY app /\n", ""),
        ("ARG V\nFROM python:$V\n", ""),
        ("FROM python:${V:-3.12}\n", ""),
    ],
)
def test_base_awk_finds_the_last_stage_base(tmp_path, dockerfile, base):
    (tmp_path / "Dockerfile").write_text(dockerfile)
    out = subprocess.run(
        ["awk", "-f", str(BASE_AWK), str(tmp_path / "Dockerfile")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out == base


def test_main_exit_codes(tmp_path, capsys):
    assert check.main(["check.py", "repo", str(tmp_path)]) == 0
    (tmp_path / "xnat-command.json").write_text("{")
    assert check.main(["check.py", "repo", str(tmp_path)]) == 1
    assert "1 check(s) failed" in capsys.readouterr().out
    assert check.main(["check.py"]) == 2
