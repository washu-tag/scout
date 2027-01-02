# xnat-notebook-to-container

An agent skill that turns a Jupyter notebook into an XNAT Container Service image and
`command.json`. The agent interviews the notebook's author about launch context, inputs
and outputs, rebuilds the notebook's environment from its Jupyter image or kernel, and
writes a build directory (contract, `Dockerfile`, `command.json`, `build.sh`, `app/`).

## Install

- Scout notebook servers already have it, as described in Scout's `ansible/README.md`.
  They have no Docker, so run the image build and `docker run` on a machine with Docker.
- On a laptop, copy this folder to `~/.claude/skills/xnat-notebook-to-container/` for
  Claude Code (other agents: their skills folder), then start a new session.
- Needs Docker with BuildKit, `jq`, and Python 3.8+. `uv` is optional.

The agent's instructions are in `SKILL.md`.
