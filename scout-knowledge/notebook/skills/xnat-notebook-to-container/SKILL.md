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
- Ask before pushing an image, or installing or enabling a command on any XNAT. Adding a
  command (`POST /xapi/commands`) and enabling a wrapper site-wide need the Container
  Manager role (Container Service 3.7.0 and later; earlier versions need XNAT's
  Administrator role). The Administrator role alone doesn't grant it. Enabling on a
  project needs Container Manager or project Owner. Previewing and launching need read
  access on the project. Never create data types or custom forms; an XNAT administrator
  does that. In text for the builder, call whoever installs and enables commands their
  site admin (someone with the Container Manager role).

## Workflow

### 1. Collect

If the notebook is in this Jupyter server, collect everything yourself: use the notebook
where it is, through the digest; write the environment report from the notebook's
folder, in a fresh kernel of its kernelspec (named in the digest); and for item 3 below,
check each editable install's clone. The safety rules still apply.

```bash
cd <notebook-folder> && jupyter run --kernel <kernelspec> <skill-dir>/scripts/capture_env.py
```

Delete `env-report.json` from that folder when you're done with it.

Otherwise, for example for a notebook in XNAT's JupyterHub, ask the builder for:

1. The notebook, downloaded from JupyterLab (right-click > Download).
2. An environment report, which must come from the notebook's own kernel in their
   Jupyter server. You can't reach that kernel from here, so copy
   `scripts/capture_env.py` into the working directory and give the builder these steps:
   1. In JupyterLab's file browser, open the folder that holds the notebook and drag
      `capture_env.py` into it (or use the Upload button).
   2. Open the notebook, add a cell at the end, and run `%run capture_env.py`.
   3. Right-click the new `env-report.json` > Download, and send it.
   4. Delete the cell, `capture_env.py`, and `env-report.json` from Jupyter.

   If uploads are blocked, they can paste the script's contents into a cell instead.
   The report holds package versions, the image name, and environment variable names,
   never values. If its `kernel_name` differs from the notebook's kernelspec (in the
   digest), it came from another kernel: ask for a rerun.
3. For each editable install that is `dirty` or has empty `on_remote_branches`: the
   source, as a commit pushed to a fork or branch, or `git diff` output from the clone.
4. Modules the code imports from its own folder (for example `import helpers`). They are
   code: read them directly.

**Scripts, no notebook.** Plain `.py` files hold no cell outputs, so read them directly;
any data paths in them still follow the safety rules. Use script mode (step 5). The
report comes from the interpreter of the environment that runs them: the builder runs
`<that python> capture_env.py` in a terminal in the scripts' folder, and sends
`env-report.json`. It has no `kernel_name`; compare `python.executable` with the
environment the builder named; if it differs, ask for a rerun.

**No report** (only `requirements.txt` or `environment.yml`, for example the kernel is
gone): pin from that file and mark those pins "unverified" in the contract's Decisions.
If the file has no versions, resolve it in the base image, pin what resolves, and tell the
builder results may differ from their original run. See "Requirements" in
`references/jupyter-to-container.md`.

### 2. Analyze

```bash
mkdir -p /tmp/<name>-nb2c
uv run <skill-dir>/scripts/notebook_digest.py notebook.ipynb > /tmp/<name>-nb2c/digest.md
```

Keep `digest.md`, `env-report.json` and other working files in that folder, outside any
git repo. Delete it once the builder approves the contract.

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
proposed answer first, with the reason from the analysis. Go in the order below, since
early answers change later questions (the unit of work decides the inputs); requests
left over from step 1 come first. Use a structured question tool if you have one, over
several calls if it caps how many fit in one; otherwise ask numbered questions in plain
text and wait for answers. Don't generate files while an answer that changes
`command.json` is open, unless the builder tells you
to go ahead; then take the smallest option and list it in the contract as a decision
they still owe.

1. **Site versions.** Which XNAT and Container Service versions does the target site
   run? The answer limits which `command.json` fields you may use (`check_command.py
   --cs-version`, step 6). If the builder doesn't know, the contract says unknown and the
   builder asks their site admin (through `HANDOFF.md` when one is written).
2. **Unit of work.** One container processes one scan, session, subject, or project? Where
   do the input files live (resource label, on which object type, and which scans, by
   type or other matcher)? If the layout is uncertain, the builder can launch NRG's debug
   command with `ls -laR /input` on one item (see `references/command-json.md`). A
   subject-level container mounts a derived `Session` or `Resource`, because a `Subject`
   input can't provide files. Will they bulk-launch it? GPU models with a slow load favor
   a session or project per container over a scan per container.
3. **Inputs.** Show a table of proposed launch-time inputs (name, type, default, choices)
   and the values you plan to fix in the image. XNAT IDs and labels come from derived
   inputs, never from the user typing them. Container Service refuses to launch when any
   input value contains `;`, `&&`, `||`, a backtick, or `(`: warn the builder when a
   default, or a likely value (a session label, a free-text field), could contain one.
   `check_command.py` errors on such a default.
4. **Outputs and failures.** What goes back to XNAT? Results are stored in XNAT through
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
   exits non-zero, so it isn't mistaken for success. In notebook mode, papermill saves the
   executed notebook to `/output/report/`: upload it? If yes, declare `report` as an
   output with its own resource. It may hold results for each item, which can be
   identifying.
5. **Mode.** Notebook mode runs the notebook with papermill and saves the executed copy
   as a report; the notebook stays the source of truth. Script mode extracts `run.py`.
   Recommend notebook mode if the builder will keep editing the notebook. Recommend script
   mode if it is stable, or if much of it is exploration, plotting, or dead code that the
   container shouldn't run.
6. **Environment.** Build from the same Jupyter image (recommended: exact match), or a
   slimmer runtime image? A custom kernel (conda or venv in `/workspace`) is rebuilt from
   the report. Local changes to an editable install are vendored at a pinned commit.
   See `references/jupyter-to-container.md`.
7. **Compute.** GPU required? Memory reserve and limit? PyTorch data loaders with workers
   need `shm-size` above the 64 MB default; on Kubernetes `/dev/shm` is memory-backed and
   counts toward the memory limit.
8. **Models and network.** Do compute nodes reach the internet? Which models are gated
   (need `HF_TOKEN`)? Bake weights in at build time (recommended) or download at run time
   with a Container Service secret? On Kubernetes a runtime secret is readable in the Job
   spec, so baking is recommended and a secret needs the site admin's agreement. Baked
   gated weights go to anyone who can pull the image: check the model's licence terms.
9. **REST.** Does the container need the XNAT REST API at all? Inputs come from mounts;
   files, assessors, and derived scans go out through output handlers. If it still
   does, which calls?
10. **Naming.** Image repository and tag, command name and label, and registry. Use a
   new tag for every build: nodes cache images by tag, so a rebuilt tag can keep running
   the old image. Record the git commit each tag was built from. A private registry is
   required if gated model weights are baked in. Pull credentials depend on the backend.
   Kubernetes: none, so the nodes or the namespace's `default` service account must be
   able to pull. Swarm: Container Service uses the Docker Hub entry whose URL matches the
   registry host, else the XNAT host's Docker config. Standalone Docker: it pulls a
   missing image with no credentials, so install a private image beforehand with
   `/xapi/docker/pull`.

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
  a label with a space or a quote breaks it. An optional input that resolves to nothing
  arrives as its literal replacement key (`#prior_id#`), so the code treats `#...#` as
  unset. Defaults: in notebook mode, the value the
  builder used in Jupyter, so the notebook still runs there (with subject or session
  labels, user names, and home or workspace paths such as `/workspace/<username>/...`
  replaced by a neutral value); in script mode, the container paths and launch
  defaults.
- **Entry point.** Set `"override-entrypoint": true` (Container Service then runs
  `/bin/sh -c "<command-line>"` on every backend) and `ENTRYPOINT []` in the Dockerfile so
  a local `docker run` behaves the same.
- **Notebook mode.** Put the notebook into `app/` only through
  `scripts/clean_notebook.py IN.ipynb app/notebook.ipynb`, which strips outputs,
  attachments, embedded images and widget state. Then edit only that cleaned copy, with a
  script that changes cell sources: add a first code cell that reads every setting from
  the environment, and apply the failure policy (see "Failure policy in notebook mode" in
  `references/jupyter-to-container.md`). Never edit or read the original. Show the builder
  the change as a diff of `notebook_digest.py` output for the original and for the edited
  copy. Remove `%pip` / `!pip` cells from the copy (their packages go in
  `requirements.txt`: at run time they fail for an arbitrary UID or without network), and
  remove display-only cells or make them save to the output folder; record both in the
  contract. The command line is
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
- **Helper modules.** Copy modules imported from the notebook's own folder into `app/` at
  the same relative path. The Dockerfile sets `PYTHONPATH=/app`, which `--cwd /tmp` needs
  for `import helpers`.
- **Chained notebooks.** Either run them one after another with papermill in the same
  container (one command line joining the papermill calls with `&&`, each executed copy
  saved under `/output/report/`), or merge them into one `run.py`. Recommend merging when
  the chain is stable.
- **Auth.** Follow `references/xnat-sessions.md`: no REST if mounts and output handlers
  (resources, assessors, scans) are enough; otherwise one session per container
  through `templates/xnat_client.py`, opened in a `with` block when first needed. Never put `XNAT_USER`, `XNAT_PASS`, or
  any token on the command line, in `command.json`, or in the image.
- **Assessors and scans.** Write their XML with `templates/xnat_xml.py` and follow
  `references/assessor-and-scan-xml.md`: `ID=""` so XNAT assigns the assessor ID (or
  the existing assessor's ID from an optional derived input, to update it on a rerun),
  values in the type's custom form fields, a derived-scan ID that can't collide with
  acquired scans, and session and project from derived inputs only.
- **Users and caches.** The image runs as root, the usual Container Service convention:
  the Dockerfile template installs as root and never switches user, whatever the base
  image's default. Don't ask the builder about UIDs. A site can still run it as another
  UID (the server's container user setting, or Kubernetes `runAsUser`), so the template
  keeps code and weights world-readable and sets `WORKDIR`, `HOME`, and caches to `/tmp`. Bake model weights into a world-readable path and set
  `HF_HUB_OFFLINE=1` (TRIDENT also needs `local_ckpts.json` entries; see
  `references/trident.md`).
- **Pins.** Follow "Requirements" in `references/jupyter-to-container.md`: list only what
  the base image lacks, pin to the report's versions, resolve the set before building, and
  install editable or git packages from git at a commit, never by name.
- **GPU.** When a GPU is needed, set both `"runtime": "nvidia"` and
  `"generic-resources": {"gpu": "1"}`. Each backend ignores the other's field, so one
  `command.json` works on standalone Docker and Kubernetes. On Swarm, the admin replaces
  the `gpu` key with the resource name the nodes advertise. Never set
  `NVIDIA_VISIBLE_DEVICES` in `command.json` (see `references/command-json.md`).

For TRIDENT, bake weights with `templates/trident_fetch_weights.py` as
`references/trident.md` describes.

### 6. Check, build, and test locally

```bash
uv run <skill-dir>/scripts/check_command.py command.json     # fix every ERROR
./build.sh <repo/name:tag> [--secret id=hf_token,env=HF_TOKEN]  # builds, checks the label
uv run <skill-dir>/scripts/check_command.py command.json --docker <repo/name:tag> \
    --mount <input-mount>=./sample --mount <output-mount>=./out \
    --set <input>=<value> ...                                 # prints a docker run line
```

Add `--cs-version <X.Y.Z>` when the site's Container Service version is known: it errors
on fields that version predates. `check_command.py` needs no Docker.

If there is no Docker here (Scout notebook servers have none), run the two
`check_command.py` lines, then package the build directory, from its parent folder, so
the builder can build on a machine with Docker:

```bash
tar czf <name>-build.tar.gz <build-dir-name>
```

Tell the builder to download the archive from JupyterLab's file browser (right-click >
Download), unpack it on the Docker machine (`tar xzf <name>-build.tar.gz`), and run
`build.sh`, the import check, and the printed `docker run` line there, from the build
directory, with sample data at the relative `--mount` paths. Then delete the
archive from the notebook server. The archive holds only the build directory; working
files and sample data stay out of it.

After `build.sh`, check the image imports cleanly:
`docker run --rm --entrypoint '' <repo/name:tag> python -c "import <each top-level import>"`.

Run the printed `docker run` line on synthetic or public sample data. It runs as your own
UID to catch writes an arbitrary UID can't make. It includes `--gpus all` when the
command requests a GPU; on a host without one, test on a GPU host or with the code's CPU
path. Confirm the outputs land where the output handlers expect them, and that a
run with `XNAT_HOST` unset never touches XNAT when the contract says no REST.

If the container uses REST, test against a development XNAT with a fresh alias token
(`GET /data/services/tokens/issue`) and count the user's HTTP sessions before, during,
and after the run with `GET /xapi/users/active` (Administrator role). The count may rise
by one during the run and must drop back after it. Steps are in `references/xnat-sessions.md`.
A builder without the Administrator role lists this check as not tested and adds it to
`HANDOFF.md` (step 7).

### 7. Install and launch once

Ask the builder whether they hold the Container Manager role on the target XNAT. If
they're unsure, treat it as no.

**No:** fill `references/admin-handoff.md` into `<build-dir>/HANDOFF.md`, tell the
builder to send it to their site admin (someone with the Container Manager role), and
stop. Attempt no install or enable. A project Owner without the role can still do the
project enable and the test launch (items 2 and 4) once the site admin has installed and
site-enabled the command.

**Yes:** with the builder's go-ahead, and on a development XNAT first:

1. Push the image, then install it:
   - Standalone Docker or Swarm: `POST /xapi/docker/pull?image=<repo/name:tag>` pulls the
     image through XNAT's Docker server and reads its `org.nrg.commands` label (or use
     Administer > Plugin Settings > Container Service > Images & Commands).
   - Kubernetes: there is no Docker daemon. That endpoint doesn't pull into the cluster
     and reading the label fails. Post each command in `command.json` as the body of its
     own `POST /xapi/commands` (one object, not an array); the cluster pulls the image at
     launch.
2. Enable the wrapper for the site
   (`PUT /xapi/commands/{id}/wrappers/{name}/enabled`) and the project
   (`PUT /xapi/projects/{project}/commands/{id}/wrappers/{name}/enabled`).
3. Preview resolution without launching:
   `GET /xapi/projects/{project}/wrappers/{wrapperId}/launch?<external-input>=<uri>`.
4. Launch on one item, read the container's stdout and stderr in the UI, and check the
   output resource. Then bulk-launch.

On an XNAT with real patient data, give the builder these steps instead of running them.
Launching also needs read access on the inputs and edit access on the output targets.

## Report back

Tell the builder what was generated, what was tested and how, what wasn't tested, and
every decision they still owe (for example the registry, how the server gets
`HF_TOKEN`, or a data type and custom form an XNAT administrator must create). If you
wrote `HANDOFF.md`, say that the install and enable steps are there and nothing was
installed.
