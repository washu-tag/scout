#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
# ///
"""Print a notebook's code and markdown, with findings, and without outputs.

    uv run notebook_digest.py notebook.ipynb > digest.md
    uv run notebook_digest.py --code-only notebook.ipynb > digest.md

Outputs and attachments are never printed (they can hold patient data); only their
counts are. Embedded `data:` URIs are removed. Code and markdown are printed as
written, except that literal credential values are masked (see mask). Use --code-only
to leave out markdown and raw cells when their text might hold identifiers. Findings are regex heuristics with cell and line references: read the
code before acting on them.
"""
import json
import re
import sys
from collections import defaultdict

# A data: URI with a media type. Quoted (an HTML src) it runs to the closing quote, across
# lines; unquoted it stops at whitespace, a quote, ")" or ">". Same as clean_notebook.py.
DATA_URI = re.compile(
    r"""(?s)(["'])data:[\w.+-]+/[\w.+-]+[;,](?:(?!\1).)*\1"""
    r"""|data:[\w.+-]+/[\w.+-]+(?:;[\w.-]+=[^;,\s"')>]*)*(?:;base64)?,[^\s"')>]*"""
)


def drop_data_uris(text):
    """Return text with data: URIs replaced, and the number replaced."""
    return DATA_URI.subn(lambda m: f"{m[1] or ''}data:(removed){m[1] or ''}", text)


# Literal credential values, masked wherever text is printed. The name is kept, so the
# reader still sees that a secret is hardcoded. Heuristics: a secret under another name is
# printed as written, so never print what the code holds.
REDACTED = "<redacted>"
# A name that ends in a secret word: hf_token, XNAT_PASS, apiKey; not tokenizer, token_url.
SECRET_NAME = r"(?i:\w*?(?:password|passwd|pwd|token|secret|api_?key|access_?key)|(?:\w*_)?(?:pass|pw))"
QUOTED = r"""(['"])((?:(?!\2)[^\\\n]|\\.)+)\2"""
UNQUOTED = r"""()((?!\$)[^\s'"]+)"""
# Each pattern's groups: (kept prefix)(quote, may be empty)(value).
CREDENTIALS = [
    re.compile(pattern)
    for pattern in (
        # name = "v", name: str = "v", "name": "v", os.environ["NAME"] = "v"
        rf"""(\b{SECRET_NAME}['"]?\]?\s*(?::\s*[\w.\[\], ]+?\s*)?[:=]\s*[rRbBuU]{{0,2}}){QUOTED}""",
        # %env NAME=v, export NAME=v
        rf"""((?:%env|\bexport)\s+{SECRET_NAME}(?:=|\s+)){UNQUOTED}""",
        # auth=(user, "v"), HTTPBasicAuth(user, "v")
        rf"""(\b(?:auth\s*=\s*|HTTP(?:Basic|Digest)Auth\s*)\(\s*[^,()\n]+,\s*){QUOTED}""",
        # xnat.connect(host, user, "v"), Interface(host, user, "v")
        rf"""(\b(?:xnat\.connect|Interface)\s*\(\s*[^,()\n]+,\s*[^,()\n]+,\s*){QUOTED}""",
        # curl -u user:v, curl -uuser:v, curl --user user:v
        rf"""(\bcurl\b[^\n]*?\s(?:-u\s*|--user[=\s]+)['"]?[^\s:'"]+:){UNQUOTED}""",
        # scheme://user:v@host
        r"""(\b[a-z][\w+.-]*://[^/@\s:'"]+:)()([^/@\s'"]+)(?=@)""",
        # os.getenv("XNAT_PASS", "v"), os.environ.get("HF_TOKEN", "v")
        rf"""(\b(?:getenv|environ\.get)\s*\(\s*['"]{SECRET_NAME}['"]\s*,\s*){QUOTED}""",
        # Authorization: Bearer v
        r"""(\bBearer\s+)()([\w.~+/=-]{8,})""",
        # Authorization: Basic v (not "Basic authentication" in prose)
        r"""(\bAuthorization['"]?\s*[:=]\s*['"]?Basic\s+)()([A-Za-z0-9+/]{8,}={0,2})""",
        # JSESSIONID=v, "JSESSIONID": "v"
        r"""(\bJSESSIONID['"]?\s*[:=]\s*['"]?)()([0-9A-Fa-f]{16,})""",
        r"""()()\b(hf_[A-Za-z0-9]{30,}|A[SK]IA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{36}|github_pat_\w{20,})\b""",
    )
]


def mask(text):
    """Return text with literal credential values replaced, and the number replaced."""
    total = 0
    for pattern in CREDENTIALS:
        text, count = pattern.subn(rf"\1\2{REDACTED}\2", text)
        total += count
    return text, total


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
            shown, secrets = mask(line.strip())
            if secrets:
                findings["Auth and sessions"].append(
                    f"{where}: literal credential, value masked: `{shown[:160]}`"
                )
            for section, pattern, note in RULES:
                if pattern.search(line):
                    extra = (
                        " (indented: inside a loop or a function called per item?)"
                        if indented
                        and section == "Auth and sessions"
                        and "connect" in note
                        else ""
                    )
                    findings[section].append(f"{where}: {note}{extra}: `{shown[:160]}`")
            # "import cv2  # opencv", "import torch; import timm"
            for statement in line.split("#", 1)[0].split(";"):
                match = IMPORT.match(statement)
                if match:
                    names = (
                        [match.group(1)]
                        if match.group(1)
                        else match.group(2).split(",")
                    )
                    imports.update(
                        n.strip().split(" ")[0].split(".")[0]
                        for n in names
                        if n.strip()
                    )
            if MAGIC.match(line):
                magics.append(f"{where}: `{shown[:160]}`")

    dump, masked = [], 0
    for index, cell in enumerate(cells, 1):
        kind = cell.get("cell_type", "?")
        if code_only and kind != "code":
            dump.extend([f"### Cell {index} [{kind}] (not shown: --code-only)", ""])
            continue
        tags = cell.get("metadata", {}).get("tags", [])
        dump.append(
            f"### Cell {index} [{kind}]" + (f" tags: {', '.join(tags)}" if tags else "")
        )
        text, count = mask(drop_data_uris(source(cell))[0].rstrip())
        masked += count
        fence = "python" if kind == "code" else ""
        dump.extend([f"```{fence}", text, "```", ""])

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
    out.extend(dump)
    print("\n".join(out))


if __name__ == "__main__":
    args = sys.argv[1:]
    code_only = "--code-only" in args
    args = [a for a in args if a != "--code-only"]
    if len(args) != 1:
        sys.exit("usage: notebook_digest.py [--code-only] <notebook.ipynb>")
    main(args[0], code_only)
