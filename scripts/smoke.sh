#!/bin/sh
# Fresh deployment verification in a new, disposable project. Only its volumes are removed.
set -eu
project="envelope-smoke-$$"
compose() { docker compose -f compose.yaml -f compose.smoke.yaml -p "$project" "$@"; }
cleanup() { compose down --volumes --remove-orphans; }
trap cleanup EXIT HUP INT TERM
compose up --build --wait --wait-timeout 600 api
compose exec -T api python -c '
import importlib.util
import os
import shutil
import sys
assert sys.version_info[:2] == (3, 14)
assert os.getuid() != 0
assert shutil.which("gcc") is None
assert importlib.util.find_spec("pytest") is None
assert importlib.util.find_spec("ruff") is None
'
compose exec -T api python -c '
import json
import urllib.request
body = json.dumps({"title":"Smoke marker", "payload":{"secret":"synthetic-smoke"}}).encode()
request = urllib.request.Request("http://127.0.0.1:8000/notes", data=body,
    headers={"Content-Type":"application/json"})
with urllib.request.urlopen(request) as response:
    note = json.load(response)
with open("/tmp/smoke-note-id", "w") as marker:
    marker.write(note["id"])
'
# Restart all processes so a read requires persisted DB and KMS state.
compose stop api postgres floci
compose up --wait --wait-timeout 600 api
compose exec -T api python -c '
import json
import urllib.request
with open("/tmp/smoke-note-id") as marker:
    note_id = marker.read()
with urllib.request.urlopen("http://127.0.0.1:8000/notes/" + note_id) as response:
    assert json.load(response)["payload"] == {"secret":"synthetic-smoke"}
'
compose run --rm setup
compose exec -T api python -c '
import json
import urllib.request
with open("/tmp/smoke-note-id") as marker:
    note_id = marker.read()
with urllib.request.urlopen("http://127.0.0.1:8000/notes/" + note_id) as response:
    assert json.load(response)["payload"] == {"secret":"synthetic-smoke"}
'
compose --profile testing run --build --rm tests
