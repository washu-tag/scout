---
name: xnat-notebook-to-container
description: Convert a Jupyter notebook, in this Jupyter server or from XNAT's JupyterHub, into an XNAT Container Service docker image and command.json. Interviews the builder about launch context, inputs, and outputs; rebuilds the notebook's environment from its Jupyter image or custom kernel; keeps XNAT REST use to one HTTP session per container. Use when someone wants to run a notebook as a container, batch a notebook over XNAT scans, sessions, subjects, or projects, or write a command.json for notebook code (for example TRIDENT whole-slide pipelines).
---

# XNAT notebook to Container Service

The result is a build directory the builder owns:

```
<build-dir>/
  README.md          the contract: inputs, outputs, environment, decisions
  Dockerfile
  command.json       one command, one or more wrappers
  build.sh           builds the image with command.json as its org.nrg.commands label
  requirements.txt   pinned from the builder's environment
  app/               copied to /app in the image
    notebook.ipynb   notebook mode, run with papermill    } one of
    run.py           script mode                          }
    run_batch.py     script mode, whole-folder tool       }
    helpers.py       modules the code imports from its own folder, same relative path
    xnat_xml.py      only if results become an assessor or a scan
    xnat_client.py   only if the container calls the XNAT REST API
    fetch_weights.py only if model weights are baked in (TRIDENT: copied from
                     templates/trident_fetch_weights.py)
  HANDOFF.md         only when the builder lacks the Container Manager role
```

Paths to `scripts/`, `templates/`, and `references/` are relative to this skill's
directory. The scripts need only the Python standard library: run them with
`uv run <skill-dir>/scripts/<name>.py`, or `python3` where uv is missing.

## Safety rules

- Notebook outputs and attachments can hold patient data. Never read the `.ipynb` file
  directly (no `cat`, `Read`, or `jq` on it). Read it only through
  `scripts/notebook_digest.py`, which drops outputs and attachments and masks literal
  credential values, but otherwise prints code and markdown as written; a secret under
  another name still shows. Add `--code-only` when the XNAT holds real patient data:
  markdown notes can hold case lists. Copy it only with `scripts/clean_notebook.py`.
- Never list, open, or copy files under `/data`, `/workspace`, or an XNAT archive, except
  the notebook (through the digest) and `env-report.json`. Never print the values of
  environment variables. Names are fine; values of `XNAT_PASS`,
  `HF_TOKEN`, and similar are not.
- Hardcoded subject or session labels in the code can be identifiers. Turn them into
  inputs; don't copy them into `README.md`, defaults, or examples.
- Test runs use synthetic or public sample files and a development XNAT only. If the
  target XNAT holds real patient data, or you can't tell, give the builder the commands
  to run and ask for scrubbed output.
- Ask before pushing an image, or installing or enabling a command on any XNAT (roles:
  step 7). Never create data types or custom forms; an XNAT administrator does that. In
  text for the builder, call whoever installs and enables commands their site admin
  (someone with the Container Manager role).

## Talking to the builder

The builder is usually a researcher, not an XNAT or server administrator. The notes in
this skill are for you, not for them. Write every message and question in plain English,
about their own work: what the code reads, what it produces, what it needs to run. Leave
out server terms (JVM property, Job spec, compute node, Kubernetes, backend, mount,
output handler, derived input, kernelspec): decide those yourself, or put them in
`HANDOFF.md` for the site admin. If a researcher would have to ask someone to answer,
don't ask: take your proposed answer and list it in the contract. For example, instead of
"Run-time download needs compute nodes that reach huggingface.co and an admin-set JVM
property delivered as `HF_TOKEN`; is that confirmed with your site admin?", ask "Your
model needs a Hugging Face login. I'll put the model into the image when it's built, so
it runs without your token or internet access. Does your Hugging Face account have access
to it?"

## Workflow

### 1. Collect

If the notebook is in this Jupyter server, collect everything yourself: use the notebook
where it is, through the digest; write the environment report from the notebook's
folder, in a fresh kernel of its kernelspec (named in the digest); and for item 3 below,
check each editable install's clone. The safety rules still apply.

```bash
cd <notebook-folder> && jupyter run --kernel <kernelspec> <skill-dir>/scripts/capture_env.py
```

Move `env-report.json` from that folder into the working folder (step 2).

If the notebook's kernelspec isn't installed here (`jupyter kernelspec list`), it came
from another server and its environment isn't here. Don't send the builder anywhere to run
anything: tell them in one sentence that you'll rebuild the environment from the files
with the notebook, and follow "No report" below.

Otherwise, when you run on the builder's own machine (for example with a notebook
downloaded from XNAT's JupyterHub), ask the builder for:

1. The notebook, downloaded from JupyterLab (right-click > Download).
2. An environment report. If `env-report.json` came with the notebook, use it. If not,
   recommend that the builder run `scripts/capture_env.py` in their Jupyter environment:
   it records the image and the exact package versions the notebook ran with. It must
   come from the notebook's own kernel, which you can't reach from here, so copy
   `scripts/capture_env.py` into the working directory and give the builder these steps:
   1. In JupyterLab's file browser, open the folder that holds the notebook and drag
      `capture_env.py` into it (or use the Upload button).
   2. Open the notebook, add a cell at the end, and run `%run capture_env.py`.
   3. Right-click the new `env-report.json` > Download, and send it.
   4. Delete the cell, `capture_env.py`, and `env-report.json` from Jupyter.

   If uploads are blocked, they can paste the script's contents into a cell instead.
   The report holds package versions, the image name, and environment variable names,
   never values. If its `kernel_name` differs from the notebook's kernelspec (in the
   digest), it came from another kernel: ask for a rerun. If the builder would rather not
   run it, go on without it ("No report" below).
3. For each editable install that is `dirty` or has empty `on_remote_branches`: the
   source, as a commit pushed to a fork or branch, or `git diff` output from the clone.
4. Modules the code imports from its own folder (for example `import helpers`). They are
   code: read them directly.

**Scripts, no notebook.** Plain `.py` files hold no cell outputs, so read them directly;
any data paths in them still follow the safety rules. Use script mode (step 5). Ask
which Python environment runs them; the builder runs `<that python> capture_env.py` in a
terminal in the scripts' folder and sends `env-report.json`. It has no `kernel_name`: if
its `python.executable` isn't that environment's interpreter, ask for a rerun.

**No report** (the builder didn't run `capture_env.py`, the kernel is gone, or it isn't on
this server): follow "No environment report" in `references/jupyter-to-container.md`.

### 2. Analyze

```bash
mkdir -p /tmp/<name>-nb2c
uv run <skill-dir>/scripts/notebook_digest.py notebook.ipynb > /tmp/<name>-nb2c/digest.md
```

Keep `digest.md`, `env-report.json` and other working files in that folder, outside any
git repo. Delete the folder after step 6.

Read `digest.md` and `env-report.json` (for scripts, the scripts themselves). Work out,
with cell references:

- Inputs: files it reads (Jupyter mount paths under `/data/projects/...`, REST downloads),
  tunable constants, and XNAT identifiers.
- Outputs: files it writes, REST uploads, figures worth keeping.
- Environment: kernel, base image, `%pip` lines, editable installs, GPU use, model
  downloads, and gated models.
- Session hazards: every finding in the digest's auth section.
  See `references/xnat-sessions.md`.
- Interactive-only cells: widgets, `input()`, plots shown but not saved.
- Dead code: cells or helpers whose results nothing uses. Leave them out of the
  container, and say so in the contract.

Chained notebooks (one writes files the next reads): digest each one.

If the notebook imports `trident`, read `references/trident.md` now: it adds interview
questions and facts about gated models.

### 3. Interview the builder

Ask every question the analysis didn't settle, and no others. For each, put your
proposed answer first, with the reason from the analysis.

Go in the order below, since early answers change later questions (the unit of work
decides the inputs); requests left over from step 1 come first. Don't ask which XNAT or
Container Service version the site runs: step 6 works out the oldest release the command
needs, and whoever installs it checks that. Use a structured question tool if you have
one, over several calls if it caps how many fit in one; otherwise ask numbered questions
in plain text and wait for answers. Don't generate files while an answer that changes
`command.json` is open, unless the builder tells you to go ahead; then take the smallest
option and list it in the contract as a decision they still owe.

1. **Unit of work.** One container processes one scan, session, subject, or project? Where
   do the input files live (resource label, on which object type, and which scans, by
   type or other matcher)? If the layout is uncertain, the builder can launch NRG's debug
   command with `ls -laR /input` on one item (see `references/command-json.md`). A
   subject-level container mounts a derived `Session` or `Resource`, because a `Subject`
   input can't provide files. Will they bulk-launch it? GPU models with a slow load favor
   a session or project per container over a scan per container.
2. **Inputs.** Show a table of proposed launch-time inputs (name, type, default, choices)
   and the values you plan to fix in the image. XNAT IDs and labels come from derived
   inputs, never from the user typing them. Container Service refuses to launch when any
   input value contains `;`, `&&`, `||`, a backtick, or `(`: warn the builder when a
   default, or a likely value (a session label, a free-text field), could contain one.
   `check_command.py` errors on such a default.
3. **Outputs and failures.** What goes back to XNAT? Results are stored in XNAT through
   output handlers, not left on a workspace. Propose files as a resource (on which object,
   with what label): it needs no site setup. Propose an assessor or a derived scan only
   when the builder asks for one or the code already writes one; see
   `references/assessor-and-scan-xml.md`. An assessor needs its data type on the site
   first: does one exist, or will an XNAT administrator create a dynamic data type (XNAT
   1.10+) with a custom form for the values? Should a rerun update the assessor or add
   one? Don't assume a later step that combines every item's results or feeds another
   tool unless the builder describes one. What is dropped? On a rerun, Container
   Service reuses the resource with the same label: files at the same path are
   replaced, other old files stay. Is that acceptable, or do outputs need a
   run-specific subfolder? Container Service uploads
   outputs only when the container succeeds, so a non-zero exit discards every item's
   results. Every run starts with empty output folders: a tool that skips finished items
   won't resume from an earlier run unless it reads those outputs through an input mount.
   Should one bad item fail the container, or be skipped, logged, and listed in a
   failures file while the container exits 0? Either way, a run where every item fails
   exits non-zero, so it isn't mistaken for success.
4. **Mode.** Notebook mode runs the notebook with papermill and saves the executed copy
   as a report; the notebook stays the source of truth. Script mode extracts `run.py`.
   Recommend notebook mode if the builder will keep editing the notebook. Recommend script
   mode if it is stable, or if much of it is exploration, plotting, or dead code that the
   container shouldn't run. In notebook mode: upload the executed copy from
   `/output/report/`? It can hold per-item results, which can be identifying; if yes,
   declare `report` as an output with its own resource.
5. **Environment.** Build from the same Jupyter image (recommended: exact match), or a
   slimmer runtime image? A custom kernel (conda or venv in `/workspace`) is rebuilt from
   the report. Local changes to an editable install are vendored at a pinned commit.
   See `references/jupyter-to-container.md`.
6. **Compute.** GPU required? Memory reserve and limit? PyTorch data loaders with workers
   need `shm-size` above the 64 MB default; on Kubernetes `/dev/shm` is memory-backed and
   counts toward the memory limit.
7. **Models.** Which models need a Hugging Face login (gated), and does the builder's
   account have access? Bake the weights in at build time: the container then needs
   neither the internet nor a token at run time. Use run-time download only if the
   builder asks for it (for example, the weights are too large to bake) or a model can't
   load from a baked copy (`references/trident.md` lists TRIDENT's). It needs compute
   nodes that reach the internet and a Container Service secret the site admin sets on the
   server, and on Kubernetes anyone who can read the Job spec can read the token: put those
   in `HANDOFF.md`, not in a question. Baked gated weights go to anyone who can pull the
   image: tell the builder to check the model's licence terms.
8. **REST.** Does the container need the XNAT REST API at all? Inputs come from mounts;
   files, assessors, and derived scans go out through output handlers. If it still
   does, which calls?
9. **Naming.** Image repository and tag, command name and label, and registry. Use a
   new tag for every build: nodes cache images by tag, so a rebuilt tag can keep running
   the old image. Record the git commit each tag was built from. A private registry is
   required if gated model weights are baked in; pull access from it goes in the site
   requirements (see "Embedding the command in the image" in `references/command-json.md`).

### 4. Write the contract

Fill `README.md` from `templates/README.md`: the interface tables, environment, and
decisions with their reasons. Show it to the builder and get a yes before generating
anything else. On a later iteration (a new notebook version), read the existing
`README.md` first and ask only about what changed.

### 5. Generate

Start from `templates/` and `references/command-json.md`. Rules:

- **Mounts.** Input mounts are read-only at `/input` (or `/input/<name>` for several);
  output mounts are at `/output` (or `/output/<name>`). Mounted resource directories also
  hold XNAT's `*_catalog.xml`, so select input files by extension, not `*`.
- **Inputs as environment variables.** Every command input reaches the code through
  `environment-variables` (`"PATCH_ENCODER": "#patch_encoder#"`) and the command line
  stays fixed. Container Service substitutes values into the command line unquoted, so
  a label with a space or a quote breaks it. An input with no value arrives as `""` or
  as its literal replacement key (`#prior_id#`); the code treats both as unset (see
  "Command inputs" in `references/command-json.md`). Defaults: in notebook mode, as
  "Settings cell" in `references/jupyter-to-container.md` says; in script mode, the
  container paths and launch defaults.
- **Entry point.** Set `"override-entrypoint": true` (Container Service then runs
  `/bin/sh -c "<command-line>"` on every backend) and `ENTRYPOINT []` in the Dockerfile so
  a local `docker run` behaves the same.
- **Notebook mode.** Put the notebook into `app/` only through
  `scripts/clean_notebook.py IN.ipynb app/notebook.ipynb`, which strips outputs,
  attachments, embedded images, widget state and run metadata. Never edit the original,
  and read it only through the digest. Edit only the cleaned copy, with a script that
  changes cell sources:
  - add a first code cell that reads every setting from the environment;
  - apply the failure policy (see "Failure policy in notebook mode" in
    `references/jupyter-to-container.md`);
  - replace each literal credential the digest flags with an environment read;
  - remove `%pip` / `!pip` cells (their packages go in `requirements.txt`: at run time
    they fail for an arbitrary UID or without network);
  - remove display-only cells, or make them save to the output folder.

  Record the removals in the contract, then show the builder a diff of
  `notebook_digest.py` output for the original and the edited copy. The command line is
  `mkdir -p /output/report && papermill /app/notebook.ipynb /output/report/<name>.ipynb --log-output -k python3 --cwd /tmp`
  (papermill doesn't create the output folder). Pass `-k` with a kernel that exists in
  the image; a custom kernel name from Jupyter usually doesn't. Add `papermill` to the
  requirements.
  Slim images have neither `ipykernel` nor a registered `python3` kernel: add `ipykernel`
  to the requirements and uncomment the two kernel lines in the Dockerfile template (install
  and build-time `kernelspec list` check).
- **Script mode.** `run.py` from the template: settings from the environment, and the
  contract's failure policy. The template skips a failed item and lists it in
  `failures.txt`, and exits non-zero only when every item failed. Remove the `try` if the
  builder chose to fail on any error. When results are combined across items (one CSV),
  have `process` return its row and write the file after the loop. Drop display-only
  cells; save figures worth keeping to the output mount. Use `run_batch.py` instead when
  the tool takes a folder in one call, runs its own worker pool or GPU batching, or loads
  a model once for all files: you fill `run_tool` and `failed_items`. The contract records which template was used.
- **Helper modules and chained notebooks.** Follow "Helper modules and chained notebooks"
  in `references/jupyter-to-container.md`.
- **Auth.** Follow `references/xnat-sessions.md`: no REST if mounts and output handlers
  (resources, assessors, scans) are enough; otherwise one session per container
  through `templates/xnat_client.py`, opened in a `with` block when first needed. Never put `XNAT_USER`, `XNAT_PASS`, or
  any token on the command line, in `command.json`, or in the image.
- **Assessors and scans.** Write their XML with `templates/xnat_xml.py` and follow
  `references/assessor-and-scan-xml.md`: `ID=""` so XNAT assigns the assessor ID (or
  the existing assessor's ID from an optional derived input, to update it on a rerun),
  values in the type's custom form fields, a derived-scan ID that can't collide with
  acquired scans, and session and project from derived inputs only.
- **Users and caches.** Keep the template's user setup: it runs as root, the usual
  Container Service convention, and keeps code, weights and caches usable by any UID a
  site sets. Don't ask the builder about UIDs. Bake model weights into a world-readable
  path and set
  `HF_HUB_OFFLINE=1` (TRIDENT also needs `local_ckpts.json` entries; see
  `references/trident.md`).
- **Pins.** Follow "Requirements" in `references/jupyter-to-container.md`: list only what
  the base image lacks, pin to the report's versions, resolve the set before building, and
  install editable or git packages from git at a commit, never by name.
- **GPU.** When a GPU is needed, set both `"runtime": "nvidia"` and
  `"generic-resources": {"gpu": "1"}`, never `NVIDIA_VISIBLE_DEVICES`, in `command.json`
  (see "GPU" in `references/command-json.md`). Keep the Dockerfile's
  `NVIDIA_VISIBLE_DEVICES` line commented and fill the README's standalone Docker
  placeholder.

For TRIDENT, bake weights with `templates/trident_fetch_weights.py` as
`references/trident.md` describes.

### 6. Check, build, and test locally

```bash
uv run <skill-dir>/scripts/check_command.py command.json     # fix every ERROR
bash build.sh <repo/name:tag> [--secret id=hf_token,env=HF_TOKEN]  # builds, checks the label
docker run --rm --entrypoint '' <repo/name:tag> python -c "import <each top-level import>"  # imports resolve
uv run <skill-dir>/scripts/check_command.py command.json --docker <repo/name:tag> \
    --mount <input-mount>=./sample --mount <output-mount>=./out \
    --set <input>=<value> ...                                 # prints a docker run line
```

`check_command.py` needs no Docker. Its last line is the oldest Container Service release
the command needs, from the fields it uses: copy it into the contract's site requirements
and into `HANDOFF.md` when there is one. With `--cs-version <X.Y.Z>` (the site's
release, when known; step 7) it errors on fields that release predates.

If there is no Docker here (Scout notebook servers have none), run the two
`check_command.py` lines, then package the build directory, from its parent folder, so
the builder can build on a machine with Docker:

```bash
tar czf <name>-build.tar.gz <build-dir-name>
```

Tell the builder to download the archive from JupyterLab's file browser (right-click >
Download), unpack it on the Docker machine (`tar xzf <name>-build.tar.gz`), and run
`bash build.sh`, the import check, and the printed `docker run` line there, from the build
directory, with sample data at the relative `--mount` paths. Then delete the
archive from the notebook server. The archive holds only the build directory; working
files and sample data stay out of it.

Run the printed `docker run` line on synthetic or public sample data. It runs as your own
UID to catch writes an arbitrary UID can't make. It includes `--gpus all` when the
command requests a GPU; on a host without one, test on a GPU host or with the code's CPU
path. Confirm the outputs land where the output handlers expect them, and that a
run with `XNAT_HOST` unset never touches XNAT when the contract says no REST.

If the container uses REST, test against a development XNAT with a fresh alias token
(`GET /data/services/tokens/issue`) and count the user's HTTP sessions before, during,
and after the run with `GET /xapi/users/active` (Administrator role). The count may rise
by one during the run and must drop back after it. Steps are in `references/xnat-sessions.md`.
If the builder lacks the Administrator role, report this check as not tested, and list it
in `HANDOFF.md` when one is written (step 7).

### 7. Install and launch once

Installing a command and enabling it for the site need the Container Manager role
(Container Service 3.7.0 and later; XNAT's Administrator role alone doesn't grant it).
Before 3.7.0 they need the Administrator role. Enabling on a project needs Container
Manager or project Owner. Previewing and launching need read access on the project and
its inputs; launching also needs edit access on the output targets.

Ask the builder whether they can install and enable commands on that XNAT themselves.
If they're unsure, treat it as no.

**No:** fill `references/admin-handoff.md` into `<build-dir>/HANDOFF.md`, tell the
builder to send it to their site admin (someone with the Container Manager role), and
stop. Attempt no install or enable. Once the site admin has installed and site-enabled
the command, a project Owner without the role can still enable it for the project and
make the test launch (item 3 below).

**Yes:** with the builder's go-ahead, and on a development XNAT first:

1. If the site's Container Service release can be read (Administer > Plugin Settings, or
   `GET /xapi/plugins`), rerun `check_command.py --cs-version` with it and stop on any
   ERROR; if it can't, say so in the report. Then push the image.
2. Install for the site's backend, enable for the site and the project, and preview, as
   "What to run" in `references/admin-handoff.md` lists. Don't ask the builder which
   backend: try `POST /xapi/docker/pull`, and if it fails because the server has no
   Docker daemon, the site runs Kubernetes, so post `command.json` instead.
3. Launch on one item, read the container's stdout and stderr in the UI, and check the
   output resource. Then bulk-launch. If a GPU command logs that it found no GPU, cancel
   it. If the pull worked and `GET /xapi/docker/server` shows `"swarm-mode": false`,
   uncomment the Dockerfile's `NVIDIA_VISIBLE_DEVICES` line, rebuild with a new tag, and
   install that tag. Otherwise (Swarm, or the call is refused) don't rebuild: report it,
   since Swarm needs the GPU resource name from the site admin.

On an XNAT with real patient data, give the builder these steps instead of running them.

## Report back

Tell the builder what was generated, what was tested and how, what wasn't tested, and
every decision they still owe (for example the registry, how the server gets
`HF_TOKEN`, or a data type and custom form an XNAT administrator must create). If you
wrote `HANDOFF.md`, say that the install and enable steps are there and nothing was
installed.
