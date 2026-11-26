#!/bin/sh
# Regenerate Linux/Python 3.14 lock files using only Docker Compose.
set -eu
docker compose -f compose.yaml -f compose.lock.yaml run --rm --no-deps api
