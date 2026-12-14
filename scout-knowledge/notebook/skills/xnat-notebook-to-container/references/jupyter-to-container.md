# From the Jupyter environment to the container

## What differs

| | XNAT JupyterHub | Container Service |
|---|---|---|
| Data | `XNAT_DATA=/data`; read-only views such as `/data/projects/<p>/experiments/<label>/SCANS/<scan>/<resource>/...` and `/data/projects/<p>/resources/...` | Only the directories that wrapper inputs mount, at the mount paths in `command.json` |
| Writable space | `/workspace/<username>` (persistent, `JUPYTERHUB_ROOT_DIR`); also `XDG_CONFIG_HOME` | Output mounts (uploaded after exit) and `/tmp` |
| User | `jovyan` (UID 1000) in docker-stacks images | The image's user (root, from the template) unless the site sets a container user (Docker `--user`, Kubernetes `runAsUser`), which may not exist in `/etc/passwd` |
| Credentials | `XNAT_HOST`, `XNAT_USER`, `XNAT_PASS` (a token issued at server start) | The same names, with a token issued per launch |
| Extra env | Set on the Jupyter environment and hardware in Administer > Plugin Settings > JupyterHub > Jupyter Environments | Only what `command.json` sets |
| Entry point | `start-notebook.py` under `tini` | `/bin/sh -c "<command-line>"` with `override-entrypoint: true` |

Anything the notebook reads from `/workspace` (model weights, a cloned repo, a config
file, a conda environment) is not in the container. Bake it into the image or make it an
XNAT input.

## Settings cell (notebook mode)

The first code cell defines every path and setting from the environment, with the value
the builder used in Jupyter as the default, so the notebook still runs in Jupyter:

```python
import os
from pathlib import Path

def setting(name, default):
    # An optional input that resolved to nothing arrives as "#name#": treat it as unset.
    value = os.environ.get(name, "")
    return default if not value or (value.startswith("#") and value.endswith("#")) else value

INPUT_DIR = Path(setting("INPUT_DIR", "/data/projects/DEMO/resources/SVS/files"))
OUTPUT_DIR = Path(setting("OUTPUT_DIR", "/workspace/demo-user/trident_out"))
PATCH_ENCODER = setting("PATCH_ENCODER", "conch_v15")
MAG = float(setting("MAG", "20"))
REMOVE_HOLES = setting("REMOVE_HOLES", "false").lower() == "true"
```

Write the builder's real Jupyter values, not these, except subject or session labels,
user names, and home or workspace paths: replace those with a neutral value. Every later
reference to a path or setting uses these names.

Order of edits: the original `.ipynb` is never edited or read directly (it can hold
outputs). First run `scripts/clean_notebook.py` into `app/notebook.ipynb`. Then edit only
that copy, with a script that changes cell sources. Show the builder the change as a diff
of `notebook_digest.py` output for the original and for the edited copy.

## Failure policy in notebook mode

Papermill exits non-zero on any cell error, and Container Service then discards every
output. To skip bad items, wrap the per-item loop body in `try/except`, collect the
failures, write `failures.txt` to the output folder, and raise only if every item failed:

```python
if not items:
    raise FileNotFoundError(f"No *.svs files under {INPUT_DIR}")
failures = []
for item in items:
    try:
        process(item)
    except Exception as exc:
        failures.append(f"{item}\t{type(exc).__name__}: {exc}")
(OUTPUT_DIR / "failures.txt").write_text("\n".join(failures) + ("\n" if failures else ""))
if len(failures) == len(items):
    raise RuntimeError("every item failed; see failures.txt")
```

With zero matching inputs, stop with a clear error before the loop, for example
`raise FileNotFoundError("No *.svs files under /input")`. This matches `templates/run.py`,
which logs an error and exits 2. Don't let the notebook crash later (for example on
`rows[0]` when building CSV headers) or succeed with an empty CSV: a run that finds no
inputs must fail, so Container Service doesn't upload empty results.

## Choosing the base image

1. **Same Jupyter image** (recommended). `FROM` the exact image and tag the report shows
   (`JUPYTER_IMAGE_SPEC` or `JUPYTER_IMAGE`; if missing, the admin can read it from the
   Jupyter Environments settings). The packages match the notebook exactly. Pin it by
   digest: the report has only the tag, and a tag can move. The admin can read the digest
   the Jupyter nodes run (`docker image inspect --format '{{index .RepoDigests 0}}' <tag>`
   on a node, or the Jupyter pod's `imageID` on Kubernetes). Otherwise use the digest the
   registry serves now, and check that its Python version matches the report. Costs: these
   images are large (CUDA PyTorch images run to several GB), and they carry JupyterLab.
2. **Slim runtime image.** For example `pytorch/pytorch:<version>-cuda<x>-cudnn<y>-runtime`
   or `python:3.11-slim`, plus pinned packages from the report. Smaller and faster to pull
   on compute nodes. Costs: you must find every system library the code needs (OpenSlide,
   libvips, OpenCV's libGL), and test it fully.

Use option 1 unless image size is a real problem for the builder.

## Custom kernels and editable installs

The report's `kernel_name` and `python.prefix` show whether the notebook runs in the
image's own environment or a custom one. `kernel_name` must match the notebook's
kernelspec in the digest; if it doesn't, the report came from another kernel. A report
from a terminal run (scripts) has no `kernel_name`; its `python.executable` must match the
environment the builder named.

- **Image environment plus `%pip install` cells.** `FROM` the image, then install the
  extra packages (see "Requirements").
- **Conda or venv kernel in `/workspace`.** Rebuild that environment in the image from the
  report's `conda_export` (`conda list --export` format) or `packages` list, under
  `/opt/env`, and put its `bin` first on `PATH`. Keep only what the code imports plus their
  dependencies if the list is huge.
- **Editable install** (`pip install -e`, shown in `editable`). If it's clean and its
  commit is on a remote branch (`on_remote_branches` isn't empty), install from git at
  that commit (`pip install "git+https://github.com/org/repo@<commit>"`). Otherwise ask the
  builder to push the changes to a fork or branch, or vendor the clone into the build
  directory and `pip install /src/<name>`. Never build from an unpinned branch.

## Requirements

1. List what the base image already has:
   `docker run --rm --entrypoint '' <base@digest> python -m pip list --format freeze`.
2. `requirements.txt` holds only packages the code needs that the base lacks or has at a
   different version, pinned to the report's `packages` versions.
3. Editable and git installs (`editable`, `direct_references`) go in as
   `name @ git+https://...@<commit>`, never as `name==version`: the name on PyPI can be an
   unrelated project (PyPI's `trident` is an astrophysics package).
4. Resolve the set before building, against the base's Python:
   `uv pip compile --python-version <x.y> requirements.txt`. Without uv, resolve inside
   the base image:
   `docker run --rm -v "$PWD/requirements.txt:/tmp/r.txt:ro" --entrypoint '' <base> pip install --dry-run -r /tmp/r.txt`.
   A notebook environment can hold conflicting versions that pip installed anyway (for
   example `numpy==1.26.4` next to an `opencv-python` that needs numpy 2). Move the conflicting pin to the nearest
   version that resolves, and record the change in the contract.

**No environment report** (only `requirements.txt` or `environment.yml`): pin from that
file instead of the report's `packages`, and mark every such pin "unverified" in the
contract's Decisions. If the file has no versions, install it in the base image
(`pip install -r requirements.txt && pip freeze`), pin the direct packages to what
resolved, and tell the builder results may differ from their original run. Before the `docker run` test, check the image imports cleanly:
`docker run --rm --entrypoint '' <image> python -c "import <each top-level import>"`.

## Helper modules and chained notebooks

- A module the notebook imports from its own folder (`import helpers`) is not in the
  image. Copy it into `app/` at the same relative path; `--cwd` or `WORKDIR` must let the
  import resolve (papermill's `--cwd /tmp` does not: set `PYTHONPATH=/app`).
- Notebooks that hand files to each other: digest each, find the files that pass between
  them, and make that folder a `/tmp` path both read. Run them in order with papermill
  in one command line, each executed copy saved under `/output/report/`, or merge them
  into one `run.py`. Merge when the chain is stable.

## Dockerfile essentials

From `templates/Dockerfile`:

- `USER root` for every step, and no switch back: the image runs as root whatever the
  base's default user, the usual Container Service convention.
- `ENV HOME=/tmp` and caches under `/tmp` (`XDG_CACHE_HOME`, `MPLCONFIGDIR`,
  `TORCH_HOME` unless weights are baked, `NUMBA_CACHE_DIR`) so an arbitrary UID can write.
- Baked model weights in `/opt/models`, with `chmod -R a+rX` in the same `RUN` as the
  download (a separate chmod layer copies every file again). The fetch script is copied
  before the rest of the code, so a code change doesn't download the weights again. A
  `RUN --network=none` step loads every model to prove the image works offline. Then
  `HF_HUB_OFFLINE=1`.
- Build-time secrets only through BuildKit (`RUN --mount=type=secret,id=hf_token ...`).
  Never `ARG` or `ENV` for tokens: they stay in the image history.
- `ENTRYPOINT []` and `CMD []`, matching `override-entrypoint: true`.
- `COPY` code to `/app`, readable by everyone.

## Checks before building

- Every import in the digest resolves to a package in the requirements or the base image.
- No path under `/data` or `/workspace` remains outside the settings cell.
- No `XNAT_PASS` on a command line or in a shell cell.
- Display-only cells won't fail without a display (matplotlib uses the Agg backend when
  `MPLBACKEND=Agg`).
