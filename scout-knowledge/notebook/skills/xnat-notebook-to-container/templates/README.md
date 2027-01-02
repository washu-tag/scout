# <Command label>

Runs `<notebook file>` in XNAT Container Service. Generated with the
xnat-notebook-to-container skill on <date>; edit this file when the contract changes.

<One paragraph: what the container does to each unit of work.>

## Launch

| | |
|---|---|
| Wrapper context | `<xnat:imageSessionData>` |
| One container per | <session> |
| Input files | <resource `SVS` on the session, `*.svs`> |
| Bulk launch | <yes/no> |

## Inputs

| Input | Type | Default | Choices | Env var | Set by |
|---|---|---|---|---|---|
| <patch_encoder> | string | <conch_v15> | <conch_v15, uni_v2> | `PATCH_ENCODER` | user |
| <session_label> | string | | | `SESSION_LABEL` | derived from the session |

## Outputs

| Output | Path in container | Saved to XNAT as | On rerun |
|---|---|---|---|
| <features> | `/output/trident` | resource `<TRIDENT>` on the session | <same paths replaced; other old files stay> |

On a failed item: <skip it, list it in `failures.txt`, exit 0 / fail the container (Container Service then uploads nothing)>.

## Environment

| | |
|---|---|
| Mode | <notebook (papermill) / script> |
| Base image | `<image@sha256:...>` |
| Extra packages | `requirements.txt` |
| Source code from | <git URL at commit> |
| GPU | <yes/no> |
| Model weights | <baked at build / downloaded at run time> |
| XNAT REST | <none / what and why> |

## Site requirements

- XNAT: needs <a minimum, such as 1.10 for a dynamic data type, or none>.
- Container Service: <the last line of `check_command.py`>
- GPU commands only: the server's GPU vendor setting (`nvidia` or `amd`) is set, and on
  Kubernetes its tolerations let jobs onto GPU nodes. Standalone Docker: <the base image
  sets `NVIDIA_VISIBLE_DEVICES`, or: rebuild with the Dockerfile's `NVIDIA_VISIBLE_DEVICES`
  line uncommented>.
- Pull access to `<registry host>` from the nodes.
- Secrets as Java system properties on the XNAT JVM: <names, or none>.
- Data types or custom forms an XNAT administrator must create: <none, or which>.

## Decisions

- <Decision, with its reason.>

## Still owed by the builder

- <Open item, and the default used until it's settled.>

## Build, test, install

```bash
bash build.sh <repo/name:tag>
```

<The local test command and the data it used. The install and enable steps, or "see
`HANDOFF.md`" if the builder lacks the Container Manager role and an admin installs it.>
