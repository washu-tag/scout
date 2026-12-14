#!/usr/bin/env bash
# Build the image with command.json as its org.nrg.commands label, then check that the
# label reads back as the same JSON.
#
# Install routes: on Docker or Swarm, XNAT pulls the image and reads this label
# (POST /xapi/docker/pull). On Kubernetes it can't; an admin posts command.json to
# POST /xapi/commands and the cluster pulls the image at launch. The label is written either
# way: it proves the image and the JSON match.
#
#   ./build.sh <repo/name:tag> [extra docker build args]
#   ./build.sh registry.example.org/lab/trident-features:1.0.0 --secret id=hf_token,env=HF_TOKEN
#
# PLATFORM defaults to linux/amd64: an image built on Apple Silicon without it fails on
# x86 nodes with "exec format error".
set -euo pipefail
cd "$(dirname "$0")"

image="${1:?usage: ./build.sh <repo/name:tag> [extra docker build args]}"
shift
platform="${PLATFORM:-linux/amd64}"

command -v jq >/dev/null || { echo "build.sh needs jq" >&2; exit 1; }

# command.json may be one command object or an array of them; the label is always an array.
commands=$(jq -c 'if type=="array" then . else [.] end' command.json)
mismatched=$(jq -r --arg image "$image" '[.[] | .image // empty | select(. != $image)] | first // empty' <<<"$commands")
if [[ -n "$mismatched" ]]; then
    echo "command.json says image \"$mismatched\" but you are building \"$image\"." >&2
    echo "Make every command's image match so the installed commands point at this image." >&2
    exit 1
fi

# --load: with a docker-container buildx driver the image isn't loaded otherwise.
docker build \
    --load \
    --platform "$platform" \
    --label "org.nrg.commands=$commands" \
    -t "$image" "$@" .

if diff <(jq -S . <<<"$commands") \
        <(docker image inspect "$image" --format '{{ index .Config.Labels "org.nrg.commands" }}' | jq -S .) \
        >/dev/null; then
    echo "OK: $image carries command.json in org.nrg.commands"
else
    echo "The org.nrg.commands label on $image differs from command.json" >&2
    exit 1
fi
