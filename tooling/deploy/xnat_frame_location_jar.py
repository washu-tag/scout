"""Build the XNAT plugin jar that loads the launchpad frame-location script (ADR 0042).

The jar holds one header template, which XNAT includes in every page's <head>. It
is the same for every site: the script finds the launchpad one label above XNAT's
own host, so Ansible and GitOps deployments install the same bytes.

Usage: xnat_frame_location_jar.py OUTPUT.jar
       xnat_frame_location_jar.py --check JAR RELEASE.yaml
  --check fails unless JAR holds what OUTPUT.jar would, and RELEASE.yaml carries
  checksum/frame-location: '<sha256 of the template>' for it.
"""

import hashlib
import sys
import zipfile
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "deploy/base/launchpad-frame-location/frame-location.js"
)
PLACEHOLDER = "'https://${server_hostname}'"
LAUNCHPAD = (
    "window.location.protocol + '//' + window.location.host.replace(/^[^.]+\\./, '')"
)
ENTRY = "META-INF/resources/templates/screens/header/scout-frame-location.vm"
# A form's result page sits at the action URL, which must not become a link.
TEMPLATE = "#if($data.request.method == 'GET')\n<script>\n{script}</script>\n#end\n"


def template() -> str:
    script = SCRIPT.read_text()
    if script.count(PLACEHOLDER) != 1:
        raise SystemExit(f"{SCRIPT}: expected one {PLACEHOLDER}")
    return TEMPLATE.format(script=script.replace(PLACEHOLDER, LAUNCHPAD))


def entries() -> list:
    """(name, mode, content) of each jar entry. XNAT finds templates by classpath
    wildcard, which needs the directory entries."""
    parts = ENTRY.split("/")[:-1]
    dirs = ["/".join(parts[:depth]) + "/" for depth in range(1, len(parts) + 1)]
    return [(d, 0o40755, "") for d in dirs] + [(ENTRY, 0o100644, template())]


def digest() -> str:
    """The pod annotation that restarts XNAT when the template changes."""
    return hashlib.sha256(template().encode()).hexdigest()


def build(output: Path) -> None:
    # Fixed timestamps, so the same template always gives the same jar bytes.
    def entry(name: str, mode: int) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.external_attr = mode << 16
        return info

    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as jar:
        for name, mode, content in entries():
            jar.writestr(entry(name, mode), content)


def check(jar: Path, release: Path) -> list:
    """Problems with a committed jar and its release's checksum. Compares entries, not
    bytes: another zlib may compress the same entries differently."""
    with zipfile.ZipFile(jar) as built:
        got = [(i.filename, built.read(i).decode()) for i in built.infolist()]
    problems = []
    if got != [(name, content) for name, _, content in entries()]:
        problems.append("{} is stale".format(jar))
    if "checksum/frame-location: '{}'".format(digest()) not in release.read_text():
        problems.append(
            "{} lacks checksum/frame-location: '{}'".format(release, digest())
        )
    return problems


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--check":
        problems = check(Path(sys.argv[2]), Path(sys.argv[3]))
        for p in problems:
            print("::error::{}; rebuild it with {} OUTPUT.jar".format(p, sys.argv[0]))
        sys.exit(1 if problems else 0)
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    build(Path(sys.argv[1]))
