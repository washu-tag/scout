# command.json reference

Checked against the Container Service source (`Command.java`, `CommandResolutionServiceImpl`,
`DockerControlApi`, `KubernetesClientImpl`) and the wiki pages "JSON Command Definition",
"Command Resolution", and "Making your Docker image XNAT-ready".

## Top level

| Field | Notes |
|---|---|
| `name`, `label`, `description`, `version` | `name` + `version` identify the command |
| `schema-version` | `"1.0"` |
| `type` | `"docker"` |
| `image` | `repo/name:tag`; filled in from the image when the label is read |
| `command-line` | Template; see "Command line" below |
| `override-entrypoint` | `true`: run `/bin/sh -c "<command-line>"` with the entrypoint cleared. `false`/absent: split the command line into words and pass them to the image's entrypoint, with no shell |
| `working-directory` | Templatable |
| `environment-variables` | Map; keys and values are templatable. `XNAT_HOST`, `XNAT_USER`, `XNAT_PASS` are reserved: Container Service sets them on every launch |
| `mounts` | `[{name, writable, path}]` |
| `inputs`, `outputs` | Command inputs and outputs |
| `xnat` | Wrappers |
| `reserve-memory`, `limit-memory` | MB |
| `limit-cpu` | Float |
| `shm-size` | Bytes. Container Service sets no default: unset, Docker uses its own (64 MB) and Kubernetes adds no `/dev/shm` volume. Set on Kubernetes, it becomes a memory-backed `/dev/shm` that counts toward the memory limit |
| `runtime` | `"nvidia"`: GPU on standalone Docker; other backends ignore it. See "GPU" |
| `generic-resources` | Map; GPU on Kubernetes and Swarm; standalone Docker ignores it. See "GPU" |
| `gpus` | Stored, but no backend applies it. Don't use |
| `secrets` | See "Secrets" |
| `ipc-mode`, `network`, `ulimits`, `container-labels`, `ports` | Rarely needed |
| `visibility` | `public` (default), `private`, `protected` |

## Command inputs

`name`, `label`, `description`, `type` (`string`, `boolean`, `number`, `select-one`,
`select-many`), `required`, `default-value`, `select-values` (choices shown in the launch
UI; only on a `select-one` or `select-many` input, or the command isn't installed),
`replacement-key`
(default `#name#`), `command-line-flag`, `command-line-separator` (default a space),
`true-value`, `false-value`, `sensitive`, `matcher`, `multiple-delimiter`.
`user-settable` belongs on wrapper inputs, not command inputs. `"sensitive": true` shows
the value as `*****` in the container record (API and UI); the container still gets the
real value.

How a value is substituted (from `CommandResolutionServiceImpl`):

- A boolean becomes `true-value` or `false-value` if they are set, else `true`/`false`.
- In the command line: a blank value becomes the empty string, flag included. Otherwise
  the result is `flag + separator + value`, or the bare value without a flag. Nothing is
  quoted.
- In `environment-variables` and output paths: the raw value, after the boolean mapping,
  with no flag.

- Rejected values: Container Service refuses to launch when any input value contains `;`,
  `&&`, `||`, a backtick, or `(`. That covers command inputs, wrapper external inputs,
  derived inputs, and values from `default-value`, and it applies even when the value only
  goes to an environment variable. The command line itself is not checked. A session label
  or free-text field can contain these, so don't use such a value as a default.
- An unresolved input:
  - A command input or wrapper external input with no value resolves to `""`.
  - A `required` wrapper or derived input that resolves to nothing fails the launch ("could
    not be resolved for this item").
  - An optional derived input that matches nothing adds no value: in
    `environment-variables` its replacement key stays (`#prior_id#`); in the command line
    it becomes `""`.
  - Code treats a `#...#` value as unset.

This skill passes every input through `environment-variables` and keeps the command
line fixed, so values with spaces or quotes can't break it.

## Mounts, outputs, and output handlers

- Mount: `{"name": "slides", "writable": false, "path": "/input"}`. A wrapper input
  supplies its files with `provides-files-for-command-mount`; only inputs of type `Project`,
  `ProjectAsset`, `SubjectAssessor`, `Session`, `Scan`, `Assessor`, `Resource` or `File` can.
  `Subject`, `Directory`, `File[]`, `Config`, `string`, `boolean` and `number` can't, and the
  launch fails ("I don't know how to provide files to a mount"). Container Service mounts the
  archive directory of that object (a resource directory includes XNAT's
  `*_catalog.xml`). A writable input mount gets a copy, not the archive. A mount no
  input provides is an empty writable directory: use those for outputs. Every container
  gets new, empty output folders.
- A `Project` input mounts the project's current archive folder, `<archive>/<project>/arc001`:
  one folder per session, each holding that session's scans and resources. Project-level
  and subject-level resources are not under it. For a shared project, Container Service
  mounts a hard-link folder built from the shared sessions. XNAT's Jupyter instead shows
  `/data/projects/<p>/experiments/<label>/...` and `/data/projects/<p>/resources/...`, so
  code that reads project resources there needs a `Resource` input.
- Output: `{"name": "features", "mount": "output", "path": "trident", "required": true}`.
  `path` is relative to the mount and templatable. Everything under `path` is uploaded,
  subdirectories included. `glob` is accepted but ignored (Container Service lists the
  directory), so write only the files you want under `path`. If the upload fails (for
  example, `path` is missing) and the output is required, the container is marked Failed.
- Outputs are uploaded only when the container succeeds. A non-zero exit, or an exit
  Container Service counts as failed, uploads nothing.
- Output handler, inside a wrapper:
  `{"name": "features-resource", "accepts-command-output": "features", "as-a-child-of": "session", "type": "Resource", "label": "TRIDENT", "format": "H5", "description": "...", "tags": []}`.
  `as-a-child-of` names a wrapper input of an XNAT object type, or an `Assessor` or `Scan`
  output handler of the same wrapper (to put a resource on the object it creates). The
  older `as-a-child-of-wrapper-input` is still accepted. The launching user needs edit
  permission on it. `type` is `Resource` (the default), `Assessor`, or `Scan`; the last
  two create the object from one XML file the container writes (see
  `assessor-and-scan-xml.md`). A `Resource` handler needs a `label`, and every command
  output needs a handler in each wrapper; otherwise Container Service won't install the
  command. If a resource
  with that label exists, the files are copied into it: files at the same path are
  replaced, and old files the rerun didn't write stay.

## Wrappers (`xnat`)

```json
{
  "name": "trident-session",
  "label": "TRIDENT features",
  "description": "...",
  "contexts": ["xnat:imageSessionData"],
  "external-inputs": [...],
  "derived-inputs": [...],
  "output-handlers": [...]
}
```

`contexts` are the XNAT types whose pages show the launch action:
`xnat:projectData`, `xnat:subjectData`, `xnat:imageSessionData` (any image session; or a
specific type such as `xnat:smSessionData` for slide microscopy), `xnat:imageScanData`
(or `xnat:smScanData`), `xnat:imageAssessorData`.

Wrapper input types: `Project`, `Subject`, `Session`, `Scan`, `Assessor`, `Resource`,
`string`, `boolean`, `number`, `Directory`, `File`, `File[]`, `Config`, plus
`ProjectAsset` and `SubjectAssessor` in recent versions.

External input fields: `name`, `description`, `type`, `required`, `matcher`,
`default-value`, `user-settable`, `provides-value-for-command-input`,
`provides-files-for-command-mount`, `load-children` (set `false` on `Project` inputs; loading
a whole project is slow).

Derived inputs add `derived-from-wrapper-input` (a parent input on the same wrapper) and,
for string values, `derived-from-xnat-object-property`. Container Service reads the
property as JSONPath `$.<property>` on the parent object's JSON, so any field of the
object works. Besides `id`, `label`, `xsiType`, `uri`, and `directory`:

| Parent type | More properties |
|---|---|
| Project | `running-title` |
| Subject | `project-id`, `group`, `source`, `initials` |
| Session | `project-id`, `subject-id`, `visit-id` |
| Scan | `integer-id`, `scan-type`, `series-description`, `project-id`, `session-id`, `scanner-manufacturer`, `scanner-model`, `start-time` |
| Assessor | `project-id`, `session-id` |
| Resource | `integer-id`, `parent-uri` |

Parent to child: Project > Subject > Session > Scan or Assessor > Resource.

Matchers are JSONPath filters on the candidate object:

```
"@.label == 'SVS'"                              resource label
"'SVS' in @.resources[*].label"                 scan with a resource labeled SVS
"@.scan-type in ['T1', 'MPRAGE']"               scan type
"@.xsiType == 'xnat:smScanData'"                object type
```

Every input must resolve to one value. If a derived input matches several (two scans with
an SVS resource, say), the user has to pick one at launch. To process all matching scans
in one container, mount the session and select inside the container.

## Setup and wrapup commands

Separate images Container Service runs around the main container. A setup command
(`"type": "docker-setup"`, just a name, image, and `command-line`) is named by an
input's `via-setup-command` (`"repo/image:tag:command-name"`): it gets that input's files
at `/input`, and what it writes to `/output` becomes the main container's mount. A
wrapup command (`"type": "docker-wrapup"`) is named by an output handler's
`via-wrapup-command`: it gets the main container's output at `/input`, and what it writes
to `/output` is uploaded. NrgXnat/docker-images has working examples (`xnat2bids` feeding
`bids-mriqc`, and `debug-setup-wrapup`). Use one when several commands need the same
input reshaping; a single notebook rarely does. Both images must be on the server too,
pinned by tag.

## Seeing what a wrapper mounts

NRG's debug command (`debug-command` in NrgXnat/docker-images, a busybox image) runs a
shell command you type, with each context's mounts in place. Launching it with
`ls -laR /input` on one item shows the exact layout the code will see, catalog XML
included. Never run `env` with it: that writes `XNAT_PASS` into the container log. On an
XNAT with patient data the listing can hold identifiers, so the builder runs it.

## Command line

With `"override-entrypoint": true`, the command line runs under `/bin/sh -c` on every
backend. Use absolute paths and a fixed line:

```
mkdir -p /output/report && papermill /app/notebook.ipynb /output/report/trident.ipynb --log-output -k python3 --cwd /tmp
python /app/run.py
```

Never put `$XNAT_USER`, `$XNAT_PASS`, or a token on it: the resolved command line is
stored with the container and visible in the process list.

## GPU

| Backend | Reads | Notes |
|---|---|---|
| Standalone Docker | `"runtime": "nvidia"` | Ignores `generic-resources`. The container sees the GPUs named by its `NVIDIA_VISIBLE_DEVICES`, none if unset; CUDA base images set `ENV NVIDIA_VISIBLE_DEVICES=all` |
| Kubernetes | `"generic-resources": {"gpu": "1"}` only | Becomes a `<vendor>.com/gpu` limit from the server's GPU vendor setting (`nvidia` or `amd`); the launch fails if the vendor is unset. Other keys and `runtime` are ignored |
| Swarm | each `generic-resources` key | Passed through as a reservation, so the key must be the resource name the nodes advertise (often `NVIDIA-GPU`). Ask the admin. Ignores `runtime` |

For a GPU command set both fields; each backend ignores the other's:

```json
"runtime": "nvidia",
"generic-resources": {"gpu": "1"}
```

One `command.json` then works on standalone Docker and Kubernetes. On Swarm, replace the
`gpu` key with the name the admin reports; `check_command.py`'s "keys other than gpu"
warning is then expected.

Never put `NVIDIA_VISIBLE_DEVICES` in `environment-variables`: on Kubernetes a command's
variables become plain env entries in the Job spec, where it can override the GPU device
plugin's assignment and expose every GPU on the node. Container Service sets no GPU variable
itself, so for standalone Docker a base image that lacks it sets it in the Dockerfile
(`templates/Dockerfile` has the line).

## Kubernetes backend

| Field or behaviour | What happens |
|---|---|
| Container user | The server's container-user setting becomes the container's `runAsUser` only, and must be an integer. No pod `securityContext`, `fsGroup` or `runAsGroup`. If the setting is empty, the image's `USER` applies |
| `ulimits`, `network` | Ignored (debug log only) |
| `ipc-mode` | Ignored, silently |
| Logs | stdout and stderr arrive merged in one log; Container Service saves only a stdout log |
| `limit-cpu` | A CPU limit, with no request |
| `reserve-memory`, `limit-memory` | Memory request and limit |
| Image pull | Job pods get no `imagePullPolicy`, `imagePullSecrets` or `serviceAccountName`. Kubernetes defaults apply, and the image is pulled as the namespace's `default` service account. Every image needs a tag |
| Tolerations | Only from the server's Kubernetes settings, applied to every job pod. Container Service adds no GPU toleration |
| Constraints | A Swarm-style constraint becomes a required node affinity |
| Secrets | Written as plain `env` values in the Job spec (see "Secrets") |

## Secrets

```json
"secrets": [{
  "source": {"type": "system-property", "identifier": "hf.token"},
  "destination": {"type": "environment-variable", "identifier": "HF_TOKEN"}
}]
```

- The only source is a Java system property on the XNAT JVM (an admin sets
  `-Dhf.token=...`); the only destination is an environment variable.
- If the property is missing, the launch fails with "Did not obtain value for secret".
- On Kubernetes the value is a plain `env` value in the Job spec, not a `secretKeyRef`.
  Anyone who can read Jobs or Pods in that namespace can read it.
- Setup and wrapup commands can't declare secrets.
- Recommended: bake model weights into the image in a private registry, with no runtime
  secret.
- Use a runtime secret only with the site admin's agreement. Record it in `HANDOFF.md` and
  in the contract.

## Embedding the command in the image

Container Service reads commands from the image label `org.nrg.commands`: a JSON array of
commands. `templates/build.sh` accepts `command.json` as one command or an array, always
writes the label as an array, and passes it at build time with `docker build --label`, so no
escaping is needed and `command.json` stays the single source. The equivalent Dockerfile line
(from the `command2label.py` approach in NrgXnat/docker-images) escapes `\`, `"`, and `$`:
`LABEL org.nrg.commands="[{\"name\": ...}]"`.

Installing on standalone Docker or Swarm: `POST /xapi/docker/pull?image=<repo/name:tag>`
pulls the image and saves the label's commands. On Kubernetes the server has no Docker
daemon, so that call fails: add each command with its own `POST /xapi/commands`, one
command object as the body, not an array (its `image` must name the pushed image), and the
cluster pulls the image at launch.
Pull credentials for a private registry:

- Kubernetes: Container Service sets none on the job; the nodes, or the namespace's
  `default` service account, must be able to pull.
- Swarm: it passes the credentials of a Docker Hub entry configured in Container Service
  whose URL matches the image's registry host, else those in the XNAT host's Docker config
  file.
- Standalone Docker: it pulls a missing image at launch with no credentials, so install a
  private image first with `/xapi/docker/pull` from a configured hub.

## Minimal session wrapper example

```json
{
  "name": "trident-features",
  "label": "TRIDENT features",
  "description": "Segment tissue, tile, and extract patch features from whole-slide images",
  "version": "1.0.0",
  "schema-version": "1.0",
  "type": "docker",
  "image": "registry.example.org/lab/trident-features:1.0.0",
  "command-line": "python /app/run.py",
  "override-entrypoint": true,
  "environment-variables": {
    "INPUT_DIR": "/input",
    "OUTPUT_DIR": "/output/trident",
    "PATCH_ENCODER": "#patch_encoder#",
    "MAG": "#mag#",
    "SESSION_LABEL": "#session_label#"
  },
  "mounts": [
    {"name": "slides", "writable": false, "path": "/input"},
    {"name": "output", "writable": true, "path": "/output"}
  ],
  "inputs": [
    {"name": "patch_encoder", "type": "select-one", "required": true, "default-value": "conch_v15",
     "select-values": ["conch_v15", "uni_v2"], "description": "Patch encoder"},
    {"name": "mag", "type": "number", "required": true, "default-value": "20",
     "description": "Magnification for patching"},
    {"name": "session_label", "type": "string", "required": true,
     "description": "Session label, for logs"}
  ],
  "outputs": [
    {"name": "features", "description": "TRIDENT job directory", "mount": "output", "path": "trident", "required": true}
  ],
  "shm-size": 2147483648,
  "runtime": "nvidia",
  "generic-resources": {"gpu": "1"},
  "xnat": [{
    "name": "trident-features-session",
    "label": "TRIDENT features",
    "description": "Run TRIDENT on the slides in a session's SVS resource",
    "contexts": ["xnat:imageSessionData"],
    "external-inputs": [
      {"name": "session", "type": "Session", "required": true, "load-children": true,
       "description": "Session with slides"}
    ],
    "derived-inputs": [
      {"name": "slides-resource", "type": "Resource", "required": true,
       "derived-from-wrapper-input": "session", "matcher": "@.label == 'SVS'",
       "provides-files-for-command-mount": "slides", "description": "SVS resource"},
      {"name": "label", "type": "string", "required": true, "user-settable": false,
       "derived-from-wrapper-input": "session", "derived-from-xnat-object-property": "label",
       "provides-value-for-command-input": "session_label"}
    ],
    "output-handlers": [
      {"name": "features-resource", "accepts-command-output": "features",
       "as-a-child-of": "session", "type": "Resource", "label": "TRIDENT"}
    ]
  }]
}
```

The `Resource` input here sits directly under the session, so it matches session-level
resources. Slides stored as scan resources need a derived `Scan` input in between, or a
mount of the whole session.
