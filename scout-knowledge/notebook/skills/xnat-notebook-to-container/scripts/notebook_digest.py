#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Print a notebook's code and markdown, with findings, and without outputs.

    uv run notebook_digest.py notebook.ipynb > digest.md
    uv run notebook_digest.py --code-only notebook.ipynb > digest.md

Outputs and attachments are never printed (they can hold patient data); only their
counts are. Inline base64 images in markdown are removed. Code and markdown are
printed as written, except literal credential values, which are masked (see mask):
use --code-only to leave out markdown and raw cells when their text might hold
identifiers. Findings are regex heuristics with cell and line references: read the
code before acting on them.
"""
import json
import re
import sys
from collections import defaultdict

DATA_URI = re.compile(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=\s]+")

# Literal credential values, masked wherever text is printed. The name is kept, so the
# reader still sees that a secret is hardcoded. These are heuristics: a secret under
# another name is printed as written, so never print what the code holds.
REDACTED = "<redacted>"
SECRET_ASSIGNMENT = re.compile(
    r"""(\b\w*(?:password|passwd|pwd|token|secret|api_?key|access_?key)\w*['"]?\]?"""
    r"""\s*[:=]\s*[rbuf]{0,2})(['"])([^'"\n]+)(\2)""",
    re.IGNORECASE,
)
BASIC_AUTH = re.compile(
    r"""(\bauth\s*=\s*\(\s*(['"])[^'"\n]*\2\s*,\s*)(['"])([^'"\n]+)(\3)"""
)
CURL_USER = re.compile(r"""((?:\s-u|--user)[=\s]+['"]?[^\s:'"]+:)([^\s'"]+)""")
TOKEN_SHAPES = re.compile(
    r"\b(?:hf_[A-Za-z0-9]{30,}|A[SK]IA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{36}|github_pat_\w{20,})\b"
)


def mask(text):
    """Return text with literal credential values replaced, and the number replaced."""
    text, a = SECRET_ASSIGNMENT.subn(lambda m: m[1] + m[2] + REDACTED + m[4], text)
    text, b = BASIC_AUTH.subn(lambda m: m[1] + m[3] + REDACTED + m[5], text)
    text, c = CURL_USER.subn(lambda m: m[1] + REDACTED, text)
    text, d = TOKEN_SHAPES.subn(REDACTED, text)
    return text, a + b + c + d


# (section, pattern, note). A line can match several sections.
RULES = [
    (
        "Auth and sessions",
        r"\bxnat\.connect\s*\(",
        "xnat.connect: one per container, in a with block",
    ),
    ("Auth and sessions", r"\bInterface\s*\(", "pyxnat Interface: create once, reuse"),
    (
        "Auth and sessions",
        r"\brequests\.(get|post|put|delete|patch|head|request)\s*\(.*\bauth\s*=",
        "per-call basic auth: opens a new XNAT session each call",
    ),
    (
        "Auth and sessions",
        r"\bHTTPBasicAuth\b|\bauth\s*=\s*\(",
        "basic auth: check it is sent once, then the cookie",
    ),
    (
        "Auth and sessions",
        r"\bcurl\b.*(\s-u\s|--user\b)",
        "curl -u: new session per call, secret in process list",
    ),
    ("Auth and sessions", r"XNAT_(USER|PASS|HOST)\b", "XNAT credential variables"),
    ("Auth and sessions", r"/data/JSESSION|JSESSIONID", "manual JSESSION handling"),
    (
        "Auth and sessions",
        r"\.disconnect\s*\(|\bwith\s+xnat\.connect\b",
        "session closed",
    ),
    (
        "Auth and sessions",
        r"(password|passwd|token|secret)\s*=\s*['\"][^'\"]+['\"]",
        "literal credential?",
    ),
    (
        "XNAT data access",
        r"""(?<![\w}])['"]?/(data|workspace)/|/home/jovyan\b""",
        "path or REST URL under /data or /workspace",
    ),
    (
        "XNAT data access",
        r"\bXNAT_(DATA|ITEM_ID|XSI_TYPE)\b|JUPYTERHUB_ROOT_DIR",
        "Jupyter-only variable",
    ),
    (
        "XNAT data access",
        r"""\.(projects|subjects|experiments|scans|resources|assessors)\s*\[\s*['"]""",
        "XNAT object looked up by a literal ID or label: make it an input",
    ),
    (
        "XNAT data access",
        r"\.download(_dir)?\s*\(|\.files\b",
        "REST download: could a mount provide it?",
    ),
    (
        "XNAT data access",
        r"\.upload(_dir)?\s*\(|\.create_resource|\.put\s*\(|requests\.put\b|"
        r"\bcurl\b.*(-X\s*(PUT|POST)|\s-T\s)",
        "REST upload: could an output handler do it?",
    ),
    (
        "XNAT data access",
        r"os\.listdir|os\.scandir|\bglob\(|\.r?glob\(|\.iterdir\(",
        "lists a directory: mounted resources also hold *_catalog.xml",
    ),
    (
        "Installs",
        r"^\s*[!%]\s*(pip|conda|mamba|micromamba|apt|apt-get|uv)\b|pip\s+install",
        "install in the notebook",
    ),
    (
        "Other files",
        r"^\s*%run\b|sys\.path\.(append|insert)|\bimportlib\b",
        "depends on files outside the notebook",
    ),
    (
        "GPU",
        r"\bcuda\b|nvidia-smi|CUDA_VISIBLE_DEVICES|--gpus?\b|\.to\(\s*['\"]cuda",
        "GPU use",
    ),
    (
        "Models and downloads",
        r"hugging_?face|hf_hub|snapshot_download|from_pretrained|hf[-_]hub:|HF_TOKEN|HF_HOME|\blogin\s*\(|"
        r"timm\.create_model|torch\.hub|encoder_factory|segmentation_model_factory|\bwget\b|urlretrieve|"
        r"requests\.get\s*\(\s*['\"]https?://",
        "model or network download",
    ),
    (
        "Writes",
        r"open\([^)]*['\"][wax]b?\+?['\"]|\.to_(csv|parquet|json|excel|hdf)\s*\(|savefig\s*\(|"
        r"\bnp\.save|\btorch\.save|h5py\.File\([^)]*['\"][wa]|makedirs\s*\(|\.mkdir\s*\(|shutil\.(copy|move)",
        "writes a file",
    ),
    (
        "Writes",
        r"\b(job_dir|save_\w+|out(put)?_?(dir|path|file))\s*=",
        "output location argument",
    ),
    (
        "Interactive",
        r"\binput\s*\(|ipywidgets|\binteract\s*\(|\bdisplay\s*\(|plt\.show|%matplotlib|"
        r"tqdm\.notebook|IPython\.display",
        "display or interaction",
    ),
    ("Environment variables", r"os\.environ|os\.getenv", "reads the environment"),
]
RULES = [
    (
        section,
        re.compile(pattern, re.IGNORECASE if section == "Models and downloads" else 0),
        note,
    )
    for section, pattern, note in RULES
]
IMPORT = re.compile(
    r"^\s*(?:from\s+([\w.]+)\s+import\b|import\s+([\w., ]+?)(?:\s+as\s+\w+)?\s*$)"
)
MAGIC = re.compile(r"^\s*[!%]")


def source(cell):
    text = cell.get("source", "")
    return "".join(text) if isinstance(text, list) else text


def main(path, code_only=False):
    with open(path, encoding="utf-8") as handle:
        nb = json.load(handle)
    cells = nb.get("cells", [])
    meta = nb.get("metadata", {})
    kernel = meta.get("kernelspec", {})
    lang = meta.get("language_info", {})

    counts = defaultdict(int)
    with_outputs = sum(1 for c in cells if c.get("outputs"))
    with_attachments = sum(1 for c in cells if c.get("attachments"))
    params_cells = [
        i
        for i, c in enumerate(cells, 1)
        if "parameters" in c.get("metadata", {}).get("tags", [])
    ]
    findings = defaultdict(list)
    imports = set()
    magics = []

    for index, cell in enumerate(cells, 1):
        counts[cell.get("cell_type", "?")] += 1
        if cell.get("cell_type") != "code":
            continue
        for number, line in enumerate(source(cell).splitlines(), 1):
            where = f"cell {index} line {number}"
            indented = line[:1] in (" ", "\t")
            for section, pattern, note in RULES:
                if pattern.search(line):
                    extra = (
                        " (indented: inside a loop or a function called per item?)"
                        if indented
                        and section == "Auth and sessions"
                        and "connect" in note
                        else ""
                    )
                    findings[section].append(
                        f"{where}: {note}{extra}: `{mask(line.strip())[0][:160]}`"
                    )
            match = IMPORT.match(line)
            if match:
                names = (
                    [match.group(1)] if match.group(1) else match.group(2).split(",")
                )
                imports.update(
                    n.strip().split(" ")[0].split(".")[0] for n in names if n.strip()
                )
            if MAGIC.match(line):
                magics.append(f"{where}: `{mask(line.strip())[0][:160]}`")

    out = [f"# Notebook digest: {path}", ""]
    out.append(
        f"- kernelspec: name=`{kernel.get('name')}` display=`{kernel.get('display_name')}` "
        f"language=`{kernel.get('language') or lang.get('name')}` version=`{lang.get('version')}`"
    )
    out.append(
        f"- cells: {counts['code']} code, {counts['markdown']} markdown, {counts['raw']} raw"
    )
    out.append(
        f"- not shown: outputs in {with_outputs} cells, attachments in {with_attachments} cells"
    )
    out.append(
        f"- papermill `parameters` cell: {', '.join(map(str, params_cells)) or 'none'}"
    )
    out.append(f"- top-level imports: {', '.join(sorted(imports)) or 'none'}")
    shown = [c for c in cells if c.get("cell_type") == "code" or not code_only]
    masked = sum(mask(source(c))[1] for c in shown)
    out.append(
        f"- literal credential values masked: {masked} (names kept; a secret under "
        "another name is printed as written)"
    )
    code = "\n".join(source(c) for c in cells if c.get("cell_type") == "code")
    connects = len(re.findall(r"xnat\.connect\s*\(", code))
    in_with = len(re.findall(r"with\s+xnat\.connect\s*\(", code))
    disconnects = len(re.findall(r"\.disconnect\s*\(", code))
    out.append(
        f"- xnat.connect calls: {connects}, in `with`: {in_with}, `.disconnect()` calls: "
        f"{disconnects} (every connect needs a `with` or a disconnect)"
    )
    out.append("")
    out.append("## Findings")
    for section, _, _ in RULES:
        if section in findings:
            out.append(f"### {section}")
            out.extend(f"- {item}" for item in dict.fromkeys(findings.pop(section)))
            out.append("")
    if magics:
        out.append("### Shell commands and magics")
        out.extend(f"- {m}" for m in magics)
        out.append("")
    out.append("## Cells")
    for index, cell in enumerate(cells, 1):
        kind = cell.get("cell_type", "?")
        if code_only and kind != "code":
            out.extend([f"### Cell {index} [{kind}] (not shown: --code-only)", ""])
            continue
        tags = cell.get("metadata", {}).get("tags", [])
        out.append(
            f"### Cell {index} [{kind}]" + (f" tags: {', '.join(tags)}" if tags else "")
        )
        text = mask(DATA_URI.sub("data:(removed)", source(cell)).rstrip())[0]
        fence = "python" if kind == "code" else ""
        out.extend([f"```{fence}", text, "```", ""])
    print("\n".join(out))


if __name__ == "__main__":
    args = sys.argv[1:]
    code_only = "--code-only" in args
    args = [a for a in args if a != "--code-only"]
    if len(args) != 1:
        sys.exit("usage: notebook_digest.py [--code-only] <notebook.ipynb>")
    main(args[0], code_only)
