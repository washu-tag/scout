"""Scout's checks on a Forgejo build.

`check.py repo <dir>` runs before the image builds, and
`check.py image <rootfs> <meta> <base rootfs>` after it builds and before it's pushed;
meta holds the OCI layout's index.json, its small blobs under blobs/, and the repo's
.scout-build-allow.

Errors fail the build; warnings are printed and the build goes on. The XNAT command
errors are the ones XNAT's own validation raises, plus references that can't work.
A file that looks like patient data or holds a secret fails the build unless a pattern
in the repo's .scout-build-allow matches its path; in the image, a pattern may match any
trailing part of the path, so a repo path stays allowed wherever the build copies it.
The image check reports only files the build added or changed, not ones that are the
same in the base image.
"""

import filecmp
import fnmatch
import json
import os
import re
import sys
from pathlib import Path

ALLOW_FILE = ".scout-build-allow"
READ_LIMIT = 1024 * 1024
TABLE_LIMIT = 1024 * 1024
ARCHIVE_LIMIT = 1024 * 1024
TABLES = (
    ".csv",
    ".tsv",
    ".parquet",
    ".xlsx",
    ".xls",
    ".feather",
    ".arrow",
    ".sas7bdat",
    ".sav",
    ".dta",
)
COMPRESSIONS = (".gz", ".bz2", ".xz", ".zst", ".lz4")
ARCHIVES = (".zip", ".tar", ".tgz", ".7z", ".rar") + COMPRESSIONS
IMAGE_SIZE_LIMIT = 5 * 1024**3
SECRETS_ONLY_DIRS = ("etc/",)
GENERATED_KEYS = ("etc/ssh/ssh_host_", "etc/ssl/private/ssl-cert-snakeoil.key")
SYSTEM_DIRS = (
    "bin/",
    "sbin/",
    "lib/",
    "lib32/",
    "lib64/",
    "dev/",
    "proc/",
    "sys/",
    "run/",
    "var/lib/",
    "var/cache/",
    "var/log/",
    "usr/bin/",
    "usr/sbin/",
    "usr/lib/",
    "usr/lib64/",
    "usr/libexec/",
    "usr/include/",
    "usr/share/",
    "usr/local/bin/",
    "usr/local/lib/",
    "usr/local/include/",
    "usr/local/share/",
    "opt/conda/",
    "srv/conda/",
)
PACKAGE_DIRS = {
    "site-packages",
    "dist-packages",
    "node_modules",
    ".cache",
    ".git",
    ".npm",
}
CREDENTIAL_NAME = re.compile(
    r"PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY", re.IGNORECASE
)
LEAK_PATTERNS = [
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")),
    ("an AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "a GitHub token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})"),
    ),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("an Anthropic or OpenAI key", re.compile(r"\bsk-(?:ant|proj)-[A-Za-z0-9_-]{20,}")),
    (
        "a signed-in token (JWT)",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
        ),
    ),
]

COMMAND_TYPES = {"docker", "docker-setup", "docker-wrapup"}
NOT_IN_SETUP = [
    "mounts",
    "inputs",
    "outputs",
    "xnat",
    "environment-variables",
    "ports",
    "secrets",
]
VISIBILITIES = {"public", "private", "protected"}
INPUT_NAME = re.compile(r"[A-Za-z0-9_-]+")
TOKEN = re.compile(r"#[A-Za-z0-9_-]+#")


class Findings:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.allowable = False

    def error(self, message, allowable=False):
        self.errors.append(message)
        self.allowable = self.allowable or allowable

    def add(self, other):
        self.errors += other.errors
        self.warnings += other.warnings
        self.allowable = self.allowable or other.allowable

    def warn(self, message):
        self.warnings.append(message)


def listed(parent, key, where, found):
    items = parent.get(key)
    if items is None:
        return []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        found.error(f"{where}: {key} must be a list of objects")
        return []
    return items


def named(items, kind, where, found):
    names = []
    for item in items:
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            found.error(f"{where}: a {kind} has no name")
        elif name in names:
            found.error(f'{where}: {kind} name "{name}" is not unique')
        else:
            names.append(name)
    return names


def check_xnat_command(path, found):
    try:
        data = json.loads(path.read_text())
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        found.error(f"{path.name} is not valid JSON: {e}")
        return
    commands = data if isinstance(data, list) else [data]
    if not commands or not all(isinstance(command, dict) for command in commands):
        found.error(f"{path.name} must hold a command object or a list of them")
        return
    for number, command in enumerate(commands, 1):
        name = command.get("name")
        where = (
            f'{path.name}: command "{name}"'
            if name
            else f"{path.name}: command {number}"
        )
        check_command(command, where, found)


def check_command(command, where, found):
    name = command.get("name")
    if not isinstance(name, str) or not name.strip():
        found.error(f"{where} has no name")
    kind = command.get("type", "docker")
    if kind not in COMMAND_TYPES:
        found.error(
            f'{where}: type "{kind}" is not one of {", ".join(sorted(COMMAND_TYPES))}'
        )
    if "visibility" in command and command["visibility"] not in VISIBILITIES:
        found.error(
            f'{where}: visibility "{command["visibility"]}" is not one of {", ".join(sorted(VISIBILITIES))}'
        )
    if kind != "docker":
        for key in NOT_IN_SETUP:
            if command.get(key):
                found.error(f"{where}: {kind} commands can't declare {key}")
        return

    mounts = listed(command, "mounts", where, found)
    mount_names = named(mounts, "mount", where, found)
    for mount in mounts:
        if mount.get("name") and not mount.get("path"):
            found.error(f'{where}: mount "{mount["name"]}" has no path')

    inputs = listed(command, "inputs", where, found)
    input_names = named(inputs, "input", where, found)
    for input_name in input_names:
        if not INPUT_NAME.fullmatch(input_name):
            found.error(
                f'{where}: input "{input_name}" may hold only letters, digits, _ and -'
            )

    outputs = listed(command, "outputs", where, found)
    output_names = named(outputs, "output", where, found)
    for output in outputs:
        if output.get("name") and output.get("mount") not in mount_names:
            found.error(
                f'{where}: output "{output["name"]}" uses unknown mount "{output.get("mount")}"'
            )

    keys = {
        item.get("replacement-key") or f"#{item['name']}#"
        for item in inputs
        if item.get("name")
    }
    command_line = command.get("command-line") or ""
    for token in sorted(set(TOKEN.findall(command_line)) - keys):
        found.warn(f"{where}: command-line has {token}, which no input replaces")

    wrappers = listed(command, "xnat", where, found)
    named(wrappers, "wrapper", where, found)
    for wrapper in wrappers:
        wrapper_where = f'{where}: wrapper "{wrapper.get("name")}"'
        check_wrapper(
            wrapper, wrapper_where, input_names, mount_names, output_names, found
        )


def check_wrapper(wrapper, where, input_names, mount_names, output_names, found):
    external = listed(wrapper, "external-inputs", where, found)
    derived = listed(wrapper, "derived-inputs", where, found)
    wrapper_inputs = named(external + derived, "wrapper input", where, found)

    earlier = [item.get("name") for item in external]
    for item in derived:
        source = item.get("derived-from-wrapper-input")
        if source == item.get("name"):
            found.error(
                f'{where}: derived input "{item.get("name")}" is derived from itself'
            )
        elif source not in earlier:
            found.error(
                f'{where}: derived input "{item.get("name")}" is derived from "{source}",'
                " which isn't an external input or an earlier derived input"
            )
        earlier.append(item.get("name"))

    for item in external + derived:
        target = item.get("provides-value-for-command-input")
        if target is not None and target not in input_names:
            found.error(
                f'{where}: input "{item.get("name")}" provides a value for unknown command input "{target}"'
            )
        mount = item.get("provides-files-for-command-mount")
        if mount is not None and mount not in mount_names:
            found.error(
                f'{where}: input "{item.get("name")}" provides files for unknown mount "{mount}"'
            )

    handlers = listed(wrapper, "output-handlers", where, found)
    handler_names = named(handlers, "output handler", where, found)
    handled = set()
    for handler in handlers:
        output = handler.get("accepts-command-output")
        if output in output_names:
            handled.add(output)
        else:
            found.error(
                f'{where}: output handler "{handler.get("name")}" accepts unknown command output "{output}"'
            )
        parent = handler.get(
            "as-a-child-of", handler.get("as-a-child-of-wrapper-input")
        )
        if parent not in wrapper_inputs and parent not in handler_names:
            found.error(
                f'{where}: output handler "{handler.get("name")}" is a child of unknown "{parent}"'
            )
    for output in output_names:
        if output not in handled:
            found.error(f'{where}: command output "{output}" has no output handler')


def load_allow(path):
    if not path.is_file():
        return []
    patterns = []
    for line in path.read_text(errors="replace").splitlines():
        pattern = line.split("#", 1)[0].strip().lstrip("/")
        if pattern:
            patterns.append(pattern)
    return patterns


def allowed(rel, patterns):
    return any(
        fnmatch.fnmatchcase(rel, pattern) or rel.startswith(pattern.rstrip("/") + "/")
        for pattern in patterns
    )


def allowed_anywhere(rel, patterns):
    parts = rel.split("/")
    return any(allowed("/".join(parts[i:]), patterns) for i in range(len(parts)))


def walk(root, skip):
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath).relative_to(root).as_posix()
        base = "" if base == "." else base + "/"
        dirnames[:] = sorted(d for d in dirnames if not skip(f"{base}{d}/", d))
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if path.is_file() and not path.is_symlink():
                yield path, base + filename


def repo_skip(rel, name):
    return name == ".git"


def image_skip(rel, name):
    return name in PACKAGE_DIRS or rel.startswith(SYSTEM_DIRS)


def megabytes(size):
    return f"{size / 1024 / 1024:.1f} MB"


def data_kind(name, head):
    if head[128:132] == b"DICM" or name.endswith((".dcm", ".dicom")):
        return "a DICOM file"
    if head.lstrip(b"\xef\xbb\xbf\x0b").startswith(b"MSH|") or name.endswith(".hl7"):
        return "an HL7 message"
    if name.endswith((".nii", ".nii.gz")) or head[344:348] in (b"n+1\0", b"ni1\0"):
        return "a NIfTI image"
    if name.endswith((".nrrd", ".mha", ".mhd")):
        return "a medical image"
    return None


def has_outputs(content):
    try:
        notebook = json.loads(content)
    except ValueError:
        return False
    cells = notebook.get("cells") if isinstance(notebook, dict) else None
    return isinstance(cells, list) and any(
        isinstance(cell, dict) and cell.get("outputs") for cell in cells
    )


def uncompressed(name):
    for suffix in COMPRESSIONS:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def check_file(path, rel, found, notebooks=True, data=True):
    name = rel.lower()
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(READ_LIMIT)

    kind = data_kind(name, head) if data else None
    if kind:
        found.error(f"{rel} looks like {kind}, which may hold patient data", True)
    elif data and uncompressed(name).endswith(TABLES) and size > TABLE_LIMIT:
        found.error(
            f"{rel} is a {megabytes(size)} data table, which may hold patient data",
            True,
        )
    elif data and name.endswith(ARCHIVES) and size > ARCHIVE_LIMIT:
        found.warn(f"{rel} is a {megabytes(size)} archive; what's in it isn't checked")

    if b"\0" in head[:8192]:
        return
    text = head.decode("utf-8", errors="replace")
    for label, pattern in LEAK_PATTERNS:
        match = pattern.search(text)
        if match:
            line = text.count("\n", 0, match.start()) + 1
            found.error(f"{rel}:{line} has what looks like {label}", True)
    if notebooks and name.endswith(".ipynb") and has_outputs(path.read_bytes()):
        found.warn(
            f"{rel} has saved cell outputs, which can hold query results;"
            " clear them before committing"
        )


def check_repo(root, found):
    command = root / "xnat-command.json"
    if command.is_file():
        check_xnat_command(command, found)
    patterns = load_allow(root / ALLOW_FILE)
    for path, rel in walk(root, repo_skip):
        if rel != ALLOW_FILE and not allowed(rel, patterns):
            check_file(path, rel, found)


def read_blob(meta, digest):
    return json.loads((meta / "blobs" / digest.split(":", 1)[-1]).read_text())


def image_manifest(meta):
    manifest = json.loads((meta / "index.json").read_text())
    while "manifests" in manifest:
        descriptors = [
            d
            for d in manifest["manifests"]
            if d.get("platform", {}).get("os") != "unknown"
        ]
        manifest = read_blob(meta, descriptors[0]["digest"])
    return manifest


def same_in_base(path, base_path):
    return (
        base_path.is_file()
        and not base_path.is_symlink()
        and filecmp.cmp(path, base_path, shallow=False)
    )


def check_image(rootfs, meta, base, found):
    manifest = image_manifest(meta)
    config = read_blob(meta, manifest["config"]["digest"]).get("config") or {}

    user = str(config.get("User") or "").split(":")[0].strip()
    if user in ("", "root", "0"):
        found.warn(
            "the image runs as root by default; add a USER line to the Dockerfile"
        )
    size = sum(layer.get("size", 0) for layer in manifest.get("layers", []))
    if size > IMAGE_SIZE_LIMIT:
        found.warn(
            f"the image is {size / 1024**3:.1f} GB to pull, which makes every"
            " first run on a node slow"
        )

    for entry in config.get("Env") or []:
        name, _, value = entry.partition("=")
        label = next((lb for lb, p in LEAK_PATTERNS if p.search(value)), None)
        if label:
            found.error(
                f"ENV {name} holds what looks like {label}; pass it when the"
                " container runs instead"
            )
        elif value and CREDENTIAL_NAME.search(name):
            found.warn(
                f"ENV {name} is set in the image; if it's a credential, pass it when"
                " the container runs instead"
            )

    patterns = load_allow(meta / ALLOW_FILE)
    for path, rel in walk(rootfs, image_skip):
        if allowed_anywhere(rel, patterns) or rel.startswith(GENERATED_KEYS):
            continue
        file_found = Findings()
        data = not rel.startswith(SECRETS_ONLY_DIRS)
        check_file(path, f"image:/{rel}", file_found, notebooks=False, data=data)
        if file_found.errors or file_found.warnings:
            if not same_in_base(path, base / rel):
                found.add(file_found)


def main(argv):
    found = Findings()
    if len(argv) == 3 and argv[1] == "repo":
        check_repo(Path(argv[2]), found)
    elif len(argv) == 5 and argv[1] == "image":
        check_image(Path(argv[2]), Path(argv[3]), Path(argv[4]), found)
    else:
        print(
            "usage: check.py repo <dir> | image <rootfs> <meta> <base rootfs>",
            file=sys.stderr,
        )
        return 2
    for message in found.warnings:
        print(f"warning: {message}")
    for message in found.errors:
        print(f"error: {message}")
    if found.allowable:
        print(
            "If a file flagged above holds no patient data or real secret, add its path"
            f" to {ALLOW_FILE} at the repo root (one path or pattern per line)."
        )
    if found.errors:
        print(f"{len(found.errors)} check(s) failed")
        return 1
    print("checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
