<!-- Agent: use this when the builder lacks the Container Manager role (or is unsure).
Copy everything after this comment into <build-dir>/HANDOFF.md. Fill every <placeholder>
from the build directory, or write "unknown". Never write secret values. -->

# Install request: <command label>

## What you receive

- Image: `<repository>:<tag>`, digest `<sha256:...>`
- Registry: `<registry host>`
- `command.json`: attached
- GPU: <yes/no>
- Memory: reserve `<value>`, limit `<value>`
- Secrets (names only): <`HF_TOKEN`, or none>
- Container Service: <the last line of `check_command.py`>

## What to run

Needs the Container Manager role. Project steps also work for a project Owner.

1. Install, for the site's backend:
   - Standalone Docker or Swarm: `POST /xapi/docker/pull?image=<repository>:<tag>`
     pulls the image through XNAT's Docker server and reads its `org.nrg.commands` label
     (or Administer > Plugin Settings > Container Service > Images & Commands).
   - Kubernetes: that endpoint doesn't pull into the cluster, and reading the label
     fails. Post each command in the attached `command.json` as the body of its own
     `POST /xapi/commands` (it takes one command object, not an array); the cluster pulls
     the image at launch.
2. Enable for the site: `PUT /xapi/commands/{id}/wrappers/{name}/enabled`
3. Enable for the project:
   `PUT /xapi/projects/<project>/commands/{id}/wrappers/{name}/enabled`
4. Preview without launching:
   `GET /xapi/projects/<project>/wrappers/{wrapperId}/launch?<external-input>=<uri>`

## Site facts we need back

- Only if the site runs an older Container Service than the one named above: its version
- Backend: standalone Docker, Swarm or Kubernetes
- GPU commands only:
  - the GPU vendor setting
  - Kubernetes: whether the server's tolerations let jobs onto GPU nodes
  - Swarm: the generic-resource name the nodes advertise for GPUs (the builder rebuilds
    with it in place of `gpu`)
  - Standalone Docker: nothing more; the builder rebuilds with the Dockerfile's
    `NVIDIA_VISIBLE_DEVICES` line uncommented, unless the base image sets it
- Whether the nodes (Kubernetes: the namespace's default service account) can pull from
  `<registry host>`
- One Java system property (`-D` on XNAT's JVM) per secret: <names, or none>

## Checks the builder couldn't run

- <Session count (needs the Administrator role): count the builder's HTTP sessions with
  `GET /xapi/users/active` before, during and after one launch. It may rise by one during
  the run and must return to the start value after. Or none.>
- <Anything else not tested, from the report.>
