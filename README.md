# Envelope encryption, one PostgreSQL row at a time

A synthetic private-notes learning POC using Python 3.14, FastAPI, asyncpg,
PostgreSQL 18, and Floci KMS. Each row has an independent AES-256 data key.
The application encrypts the JSON payload using AES-GCM; PostgreSQL stores only
its encrypted envelope and public metadata.

This is a localhost learning environment. There is no authentication, tenant
isolation, PostgreSQL Row-Level Security, or encrypted-field search. “Row level”
here means one envelope per row. Use synthetic content only.

## Start with Docker Compose

You need Docker with Compose 2.24.4 or later. No host Python, AWS account, AWS CLI,
or PostgreSQL client is required. The API uses port 8000; PostgreSQL and Floci
have no published host ports, so an existing Floci instance can keep running.

```sh
docker compose up --build --wait --wait-timeout 600 api
docker compose ps -a
docker compose exec api python -m app.cli check-kms
docker compose exec api python -m app.cli demo
```

`demo` creates a note through HTTP and prints its UUID, public title, synthetic
payload, and timestamps. Copy its UUID for the following experiments:

```sh
NOTE_ID=replace-with-the-created-uuid
docker compose exec api python -m app.cli demo --note "$NOTE_ID"
```

Open [Swagger](http://127.0.0.1:8000/docs) to create and read your own synthetic
notes. `POST /notes` takes `{"title":"Public title","payload":{"secret":"Synthetic"}}`
and returns 201. `GET /notes/{id}` returns the decrypted note. Validation returns
422, missing notes 404, dependency failures 503, and corrupt envelopes a generic
500. `/health` checks PostgreSQL; `check-kms` separately checks KMS operations.

Setup creates missing schema, enables pgcrypto, creates `alias/notes-v1` and
`alias/notes-v2` when absent, and probes required KMS behavior. It never drops
notes or repoints existing aliases. The API starts after setup succeeds. Database
startup and KMS provisioning each use at most 12 attempts; database connects and
queries have 5-second timeouts, and KMS uses 2-second connect/3-second read
SDK timeouts with at most 3 attempts per operation. Initial image downloads and
builds also depend on your network; the Compose wait above is capped at 600 seconds.

**Verification status:** the authoring sandbox denied Docker socket access.
Compose configuration and static lint checks passed, but image builds, dependency
compatibility, tests, and demonstrations have **not** been executed. Exact
transitive pins are supplied; both build stages run `uv pip check`. See
[verification details](docs/implementation-log.md) before treating this as working.

## Inspect the encrypted row

```sh
docker compose exec postgres psql -U notes -d notes -c '\dx'
docker compose exec -T postgres psql -U notes -d notes <<'SQL'
  SELECT id, title, version, key_arn, octet_length(ciphertext) AS ciphertext_bytes,
         octet_length(nonce) AS nonce_bytes,
         octet_length(wrapped_key) AS wrapped_key_bytes,
         encode(digest(ciphertext, 'sha256'), 'hex') AS payload_hash,
         encode(nonce, 'hex') AS nonce,
         encode(digest(wrapped_key, 'sha256'), 'hex') AS wrapped_key_hash,
         created_at, updated_at
  FROM notes ORDER BY created_at;
SQL
```

The public title remains readable. The JSON payload is ciphertext followed by
its 16-byte GCM authentication tag. The nonce is 12 bytes. The wrapped key is an
opaque KMS blob; its size and format depend on the KMS implementation.
There is no plaintext data-key or payload column. Record the two hashes, nonce,
and key ARN before rotation; rerun this query after each operation.

## Experiment 1: rewrap a data key

```sh
docker compose exec api python -m app.cli rewrap \
  --source alias/notes-v1 --destination alias/notes-v2 --batch-size 20
docker compose exec api python -m app.cli demo --note "$NOTE_ID"
docker compose exec api python -m app.cli rewrap \
  --source alias/notes-v1 --destination alias/notes-v2 --batch-size 20
```

The first command reports migrated rows. The second rewrap reports zero if no new
v1 notes were written. Stored key ARNs and wrapped-key hashes change; payload
hashes and nonces stay the same. KMS `ReEncrypt` unwraps and wraps the data key
inside KMS. This operation does not send a plaintext data key to the application.
See [the AWS ReEncrypt API](https://docs.aws.amazon.com/kms/latest/APIReference/API_ReEncrypt.html).

Each bounded page is scanned in UUID order. Each row has its own transaction and
`FOR UPDATE` lock; the source ARN is rechecked after locking. A failure stops the
command, preserving previous commits and rolling back the current row. Rerun the
same command to resume. You can demonstrate a controlled partial run by creating
several notes, using `--max-rows 1`, and then rerunning without that option.

Concurrent rewraps are safe, but a run is not a snapshot of concurrent new writes.
During migration, switch new writes to the destination key first and repeat the
scan until no source rows remain. Locks are held during the bounded KMS call;
rotation can temporarily delay another rotation on that row.

## Experiment 2: choose the key for new notes

```sh
ACTIVE_KMS_KEY=alias/notes-v2 docker compose up -d --no-deps --force-recreate api
docker compose exec api python -m app.cli demo
```

New notes record v2's concrete ARN. Existing notes read using their stored ARNs,
so alias changes do not make old rows unreadable. The setting is applied when the
API container is created. Supply the same environment setting on future Compose
commands that recreate it, or put `ACTIVE_KMS_KEY=alias/notes-v2` in a local `.env`.

## Experiment 3: replace a data key

```sh
docker compose exec api python -m app.cli replace-key "$NOTE_ID"
docker compose exec api python -m app.cli demo --note "$NOTE_ID"
```

Payload hash, nonce, and wrapped-key hash all change. The UUID, title, creation
time, and decrypted content stay the same. The application decrypts the old
payload and encrypts it using a newly generated data key under its active alias.
The row is locked throughout; all new envelope fields commit together.

Rewrapping cannot repair a compromised plaintext data key: that key still decrypts
any captured old payload ciphertext. Replacing it changes future ciphertext, but
cannot retract plaintext or old backups already obtained by an attacker.

## Experiment 4: PostgreSQL pgcrypto comparison

```sh
docker compose exec api python -m app.cli pgcrypto
```

This reports `round_trip: true` and `wrong_passphrase_rejected: true`. It uses a
random ephemeral passphrase, parameterized `pgp_sym_encrypt`/`pgp_sym_decrypt`
queries, and a temporary table dropped at commit. Only synthetic content enters
this path; it does not modify notes. [Trust boundaries and formats](docs/pattern.md)
explain why its PGP ciphertext is separate from the AES-GCM envelope.

## Tests and deployment verification

```sh
docker compose --profile testing run --build --rm tests
```

The test image includes pytest and Ruff. Its command runs lint, formatter checks,
and the complete test suite, returning nonzero for failures. Integration tests
use **notes_test**, refuse to clean any other database, and never truncate the
learner's `notes` database. They use PostgreSQL and Floci on the Compose network.
If you retained a volume created without the test database, create it once:

```sh
docker compose exec postgres psql -U notes -d notes -c 'CREATE DATABASE notes_test;'
```

To also verify fresh-volume startup, process restart persistence, idempotent setup,
Python 3.14, and the non-root runtime without compiler/test packages:

```sh
sh scripts/smoke.sh
```

This script orchestrates Compose from the host; all application and test code runs
in containers. It creates a unique disposable project with no host ports and
removes **only that project's** volumes on exit. It can run beside the main POC.
See [scenario coverage](docs/verification.md).

The dependency set is pinned in `requirements.lock` and `requirements-test.lock`.
To regenerate solver-produced locks with hashes using a standalone Python tools container:

```sh
sh scripts/lock.sh
docker compose --profile testing build api tests
```

The lock script needs Docker and network access, and does not need an API image. Commit the
resulting locks only after a successful build and test run. Python and PostgreSQL
major-version tags float for patch updates; pin image digests too when strict
image reproducibility is needed.

## Stop, keep data, or reset deliberately

```sh
docker compose down
# Later: restart with the same volumes and keys.
docker compose up --build --wait --wait-timeout 600 api
```

To erase **all this project's notes and emulator keys**, explicitly run:

```sh
docker compose down --volumes
```

Treat PostgreSQL and Floci volumes as a pair. Keeping encrypted rows but deleting
their KMS keys makes those rows unreadable. Setup cannot recreate old key material.
Schema initialization is additive. To roll back the application, stop the API
and retain both volumes. A rewrap can be reversed by rewrapping v2 to v1 while
both keys remain usable; this selects every row on v2. Replacing a data key cannot
restore the previous ciphertext without a backup. A destructive schema rollback
for this disposable POC is the explicit volume reset above.

## Explore the implementation

- [Cryptography and tradeoffs](docs/pattern.md): four flow diagrams, formats,
  trust boundaries, rotation, and moving to AWS.
- `app/api.py`, `app/cli.py`: HTTP and command entrypoints.
- `app/notes.py`: note operations and atomic rotation orchestration.
- `app/crypto.py`, `app/kms.py`: AES-GCM and the asynchronous KMS boundary.
- `app/db.py`: asyncpg lifecycle, parameterized SQL, and row transactions.
- [Approved behavior contract](features/envelope_encryption.feature).
