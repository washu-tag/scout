#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Write a copy of a notebook that is safe to bake into an image.

    uv run clean_notebook.py IN.ipynb OUT.ipynb

The copy has every cell's outputs emptied, execution counts set to null, attachments
removed, embedded `data:` URIs in markdown and raw cells replaced, and widget state and
run metadata (papermill's parameter values, execution timings) removed. Code and
markdown are otherwise unchanged. nbformat 3 is refused. Cell contents are never
printed; only counts of what was removed are.
"""
import argparse
import json
import os
import re
import sys
import tempfile

# A data: URI with a media type. Quoted (an HTML src) it runs to the closing quote, across
# lines; unquoted it stops at whitespace, a quote, ")" or ">". Same as notebook_digest.py.
DATA_URI = re.compile(
    r"""(?s)(["'])data:[\w.+-]+/[\w.+-]+[;,](?:(?!\1).)*\1"""
    r"""|data:[\w.+-]+/[\w.+-]+(?:;[\w.-]+=[^;,\s"')>]*)*(?:;base64)?,[^\s"')>]*"""
)
CONVERT_HINT = "convert it first: jupyter nbconvert --to notebook --nbformat 4"


def clean(nb):
    """Clean `nb` in place; return counts of what was removed."""
    counts = dict.fromkeys(
        ("outputs", "execution counts", "attachments", "data URIs", "run metadata"), 0
    )
    for cell in nb.get("cells", []):
        for key in ("papermill", "execution"):
            if cell.get("metadata", {}).pop(key, None) is not None:
                counts["run metadata"] += 1
        if cell.get("outputs"):
            counts["outputs"] += len(cell["outputs"])
        if "outputs" in cell:
            cell["outputs"] = []
        if cell.get("execution_count") is not None:
            counts["execution counts"] += 1
        if "execution_count" in cell:
            cell["execution_count"] = None
        if cell.pop("attachments", None):
            counts["attachments"] += 1
        if cell.get("cell_type") in ("markdown", "raw"):
            text = cell.get("source", "")
            joined = "".join(text) if isinstance(text, list) else text
            joined, found = DATA_URI.subn(
                lambda m: f"{m[1] or ''}data:(removed){m[1] or ''}", joined
            )
            if found:
                counts["data URIs"] += found
                cell["source"] = (
                    re.findall(r"[^\n]*\n|[^\n]+", joined)
                    if isinstance(text, list)
                    else joined
                )
    meta = nb.get("metadata", {})
    counts["widget state"] = 1 if meta.pop("widgets", None) else 0
    if meta.pop("papermill", None) is not None:
        counts["run metadata"] += 1
    return counts


def validate(nb):
    """Exit with a message unless `nb` is a nbformat 4+ notebook object."""
    if not isinstance(nb, dict):
        sys.exit("not a notebook: the JSON is not an object")
    if not isinstance(nb.get("cells"), list) or not all(
        isinstance(cell, dict) for cell in nb["cells"]
    ):
        sys.exit("not a notebook: no `cells` list of objects")
    version = nb.get("nbformat")
    if not isinstance(version, int) or isinstance(version, bool) or version < 4:
        sys.exit(f"nbformat {version!r} is not supported; {CONVERT_HINT}")


def assert_clean(nb):
    for cell in nb["cells"]:
        if (
            cell.get("outputs")
            or cell.get("attachments")
            or cell.get("execution_count") is not None
        ):
            sys.exit(
                "internal error: a cell still has outputs, attachments or an execution count"
            )


def main(src, dest):
    with open(src, encoding="utf-8") as handle:
        nb = json.load(handle)
    validate(nb)
    counts = clean(nb)
    assert_clean(nb)
    # Write beside dest, then rename: a failed write never leaves a half-written dest, and
    # src == dest is safe.
    fd, tmp = tempfile.mkstemp(
        dir=os.path.dirname(os.path.abspath(dest)), prefix=".clean-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(nb, handle, indent=1, ensure_ascii=False)
            handle.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print("removed: " + ", ".join(f"{k} {v}" for k, v in counts.items()))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="clean_notebook.py",
        description="Write a copy of a notebook with outputs, attachments, embedded "
        "images and widget state removed. Cell contents are never printed.",
    )
    parser.add_argument("src", metavar="IN.ipynb", help="notebook to read")
    parser.add_argument("dest", metavar="OUT.ipynb", help="cleaned copy to write")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    main(args.src, args.dest)
