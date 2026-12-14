#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Write a copy of a notebook that is safe to bake into an image.

    uv run clean_notebook.py IN.ipynb OUT.ipynb

The copy has every cell's outputs emptied, execution counts set to null, attachments
removed, embedded base64 `data:` URIs in markdown replaced (as notebook_digest.py does),
and notebook-level `metadata.widgets` removed. Code and markdown are otherwise
unchanged. Cell contents are never printed; only counts of what was removed are.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notebook_digest import DATA_URI  # noqa: E402


def clean(nb):
    """Clean `nb` in place; return counts of what was removed."""
    counts = {"outputs": 0, "execution counts": 0, "attachments": 0, "data URIs": 0}
    for cell in nb.get("cells", []):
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
        if cell.get("cell_type") == "markdown":
            text = cell.get("source", "")
            joined = "".join(text) if isinstance(text, list) else text
            found = len(DATA_URI.findall(joined))
            if found:
                counts["data URIs"] += found
                joined = DATA_URI.sub("data:(removed)", joined)
                cell["source"] = (
                    joined.splitlines(keepends=True) if isinstance(text, list) else joined
                )
    widgets = nb.get("metadata", {}).pop("widgets", None)
    counts["widget state"] = 1 if widgets else 0
    return counts


def main(src, dest):
    with open(src, encoding="utf-8") as handle:
        nb = json.load(handle)
    counts = clean(nb)
    with open(dest, "w", encoding="utf-8") as handle:
        json.dump(nb, handle, indent=1, ensure_ascii=False)
        handle.write("\n")
    print("removed: " + ", ".join(f"{k} {v}" for k, v in counts.items()))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: clean_notebook.py IN.ipynb OUT.ipynb")
    main(sys.argv[1], sys.argv[2])
