"""Container entry point for <command name>, extracted from <notebook>.

Settings come from environment variables that command.json sets from the launch inputs.
Each default is the value the notebook used in Jupyter.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("run")

INPUT_EXTENSIONS = {
    ".svs"
}  # Mounted resources also hold *_catalog.xml; select by extension.


def setting(name: str, default: str = "") -> str:
    """An input from command.json. An optional input that resolved to nothing arrives as its
    literal replacement key ("#name#"), so treat that as unset."""
    value = os.environ.get(name, "")
    return (
        default
        if not value or (value.startswith("#") and value.endswith("#"))
        else value
    )


def setting_bool(name: str, default: bool) -> bool:
    value = setting(name)
    return default if value == "" else value.strip().lower() in {"true", "1", "yes"}


# One line per command input:
# PATCH_ENCODER = setting("PATCH_ENCODER", "conch_v15")
# MAG = float(setting("MAG", "20"))
INPUT_DIR = Path(setting("INPUT_DIR", "/input"))
OUTPUT_DIR = Path(setting("OUTPUT_DIR", "/output"))


def find_inputs() -> list[Path]:
    return sorted(
        p
        for p in INPUT_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() in INPUT_EXTENSIONS
    )


def process(path: Path) -> None:
    """The notebook's logic for one input file. Write results under OUTPUT_DIR."""
    raise NotImplementedError


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    inputs = find_inputs()
    if not inputs:
        log.error("No %s files under %s", sorted(INPUT_EXTENSIONS), INPUT_DIR)
        return 2
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    log.info("%d input files", len(inputs))

    # Failure policy from the contract. This one skips a failed item and lists it, because
    # Container Service uploads no outputs at all from a container that exits non-zero.
    # To fail on any error instead, drop the try/except.
    failures = []
    for path in inputs:
        try:
            process(path)
        except Exception:
            log.exception("Failed: %s", path.name)
            failures.append(path.name)
    if failures:
        (OUTPUT_DIR / "failures.txt").write_text("\n".join(failures) + "\n")
        log.warning(
            "%d of %d items failed; see failures.txt", len(failures), len(inputs)
        )
    if len(failures) == len(inputs):
        return 1

    # XNAT REST, only if the contract needs it (one session; see xnat_client.py):
    # from xnat_client import xnat_session
    # with xnat_session() as session:
    #     ...

    return 0


if __name__ == "__main__":
    sys.exit(main())
