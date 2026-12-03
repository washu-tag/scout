#!/usr/bin/env bash
# Brings the stack up from nothing, runs the tests in the loader's image, and takes the stack down.
#   ./run.sh          run, then remove the stack
#   ./run.sh --keep   run, and leave the stack up to look at
set -euo pipefail
cd "$(dirname "$0")"

if [ "${1:-}" != "--keep" ]; then
  trap 'docker compose down --volumes' EXIT
fi

docker compose down --volumes
docker compose build tests
docker compose up --detach --wait
docker compose run --rm tests sh -c \
  'pip install --user --quiet --no-warn-script-location pytest && exec python -m pytest -v -p no:cacheprovider'
