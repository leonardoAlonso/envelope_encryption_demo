# Implementation evidence

The user approved `features/envelope_encryption.feature` on 2026-10-28.
The starting workspace contained only that contract and had no Git repository.

## Constraints and decisions

- Docker CLI is installed, but its socket is denied by the sandbox. The first
  test-first attempt, `docker compose --profile testing run --build --rm tests
  pytest tests/test_crypto.py -q`, failed before container creation with permission
  denied. No red/green test cycle has been observed; tests remain unverified.
- Host Python is not used. Application execution and test commands use Compose.
- The host uv 0.9.8 resolver panics in macOS system proxy configuration, and shell
  DNS cannot resolve PyPI. Exact dependency pins are supplied, but the dependency
  set must still pass `uv pip check` in both container build stages. Re-lock with
  the documented container-only command once Docker is accessible.
- Modules are grouped by responsibility: API/CLI entrypoints, note operations,
  envelope cryptography, KMS adapter, and PostgreSQL persistence. This is a small
  POC, without a pre-existing layered architecture to preserve.
- Rewrap scans bounded keyset pages and commits one locked row at a time. A run
  stops on failure; completed rows remain committed and reruns skip them.
- Active alias selection affects new writes; persisted concrete ARNs govern reads.

## Final review and follow-up

A separate reviewer inspected the full new workspace against the approved
contract and global C1–C8 scorecard. It returned CHANGES_REQUESTED for two code
issues. Both have source changes and targeted verification queued:

- Non-root test processes could not create Ruff's default cache under root-owned
  `/app`. The test image now puts Ruff and pytest caches under `/tmp`.
- A second cancellation could cancel a pending SDK task while its thread kept
  running, releasing its semaphore too soon. Worker completion callbacks now own
  slot release, caller awaits remain shielded, and shutdown drains in-flight
  workers. A double-cancellation regression test was added before that change;
  its execution attempt was denied before container creation.

The final review findings were addressed in source, but the runtime gate remains
open. C7 mutation testing was skipped because this project has not adopted it.
No commit was requested or created.

## Commands actually checked

- `ruff check app tests` (host Ruff 0.14.4): `All checks passed!`.
- `ruff format --check app tests`: `18 files already formatted`.
- `docker compose --profile testing config --quiet`: exit 0.
- `docker compose -f compose.yaml -f compose.smoke.yaml config --quiet`: exit 0.
- `docker compose -f compose.yaml -f compose.lock.yaml config --quiet`: exit 0.
- `sh -n scripts/smoke.sh scripts/lock.sh`: exit 0.
- `docker compose --profile testing run --build --rm tests`: exit 1 before
  container creation, permission denied connecting to the Docker socket.

Host Ruff was used as an authoring/static-check tool only. All application,
dependency installation, pytest execution, demonstrations, and deployment checks
are provided through Compose. The image carries the same Ruff 0.14.4 version.

## Remaining acceptance gate

Run the full Compose test command and `sh scripts/smoke.sh` with Docker access.
If dependency verification fails, run `sh scripts/lock.sh` (a separate tools
image, with no API-build prerequisite), then rebuild and rerun both commands.
This is not an approved or passing runtime build until those checks succeed.
