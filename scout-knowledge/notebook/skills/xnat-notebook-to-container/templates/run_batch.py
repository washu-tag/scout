"""Container entry point for <command name>, for a tool that processes a whole folder in one call.

Settings come from environment variables that command.json sets from the launch inputs.
Use run.py instead when the code handles one file at a time.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("run")

# The input format(s), lower case, for example {".csv"}. Mounted resources also hold
# *_catalog.xml, so select by extension.
INPUT_EXTENSIONS = {"<.ext>"}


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
# MAG = float(setting("MAG", "20"))
INPUT_DIR = Path(setting("INPUT_DIR", "/input"))
OUTPUT_DIR = Path(setting("OUTPUT_DIR", "/output"))


def find_inputs() -> list[Path]:
    return sorted(
        p
        for p in INPUT_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() in INPUT_EXTENSIONS
    )


def run_tool(input_dir: Path, output_dir: Path) -> int:
    """One call for the whole folder: a subprocess or a library call. Return its exit code."""
    raise NotImplementedError  # e.g. subprocess.run(["tool", "--in", str(input_dir), ...]).returncode


def failed_items(inputs: list[Path], exit_code: int) -> list[str]:
    """Names of the inputs that failed, from the tool's per-item results: its log lines, or
    the expected output missing under OUTPUT_DIR."""
    raise NotImplementedError  # e.g. [str(p.relative_to(INPUT_DIR)) for p in inputs if not (OUTPUT_DIR / p.stem).exists()]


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

    exit_code = run_tool(INPUT_DIR, OUTPUT_DIR)
    if exit_code:
        log.warning("Tool exited %d", exit_code)

    # Contract's failure policy: exit non-zero only if nothing succeeded (Container Service
    # uploads nothing then). To fail on any error, return exit_code.
    failures = failed_items(inputs, exit_code)
    if exit_code and not failures:
        # The tool failed but no item can be blamed: don't upload outputs that may be partial.
        log.error("Tool exited %d and no failed item was identified", exit_code)
        return 1
    if failures:
        (OUTPUT_DIR / "failures.txt").write_text("\n".join(failures) + "\n")
        log.warning(
            "%d of %d items failed; see failures.txt", len(failures), len(inputs)
        )
    if len(failures) == len(inputs):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
