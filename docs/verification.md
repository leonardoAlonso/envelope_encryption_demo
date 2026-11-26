# Acceptance coverage and execution status

The Gherkin contract was approved before production code was written. The feature
file is the human-readable contract; pytest contains its executable assertions.
There is no Behave runner or generated step binding.

| Approved scenarios | Verification location |
| --- | --- |
| s1–s3 fresh startup, restart, non-root multistage runtime | scripts/smoke.sh; test_demonstrations.py setup/extension checks |
| s4–s7 create, JSON/Unicode, stored confidentiality, independent envelopes | test_crypto.py, test_notes.py, test_api.py |
| s8–s9 validation and missing notes | test_api.py, test_notes.py |
| s10–s12 tampering, copied envelopes, KMS context, AES-GCM AAD | test_crypto.py, test_notes.py, test_api.py, test_demonstrations.py |
| s13–s15 dependency failures and independent health | test_api.py, test_lifecycle.py |
| s16 KMS capabilities | test_demonstrations.py |
| s17–s24 rewrap/replacement, repeatability, cancellation, rollback, concurrency, alias selection | test_notes.py, test_demonstrations.py |
| s25 pgcrypto extension, round trip, wrong passphrase, temporary state | test_demonstrations.py |
| s26 concurrent requests and bounded resources | test_api.py, test_notes.py, test_lifecycle.py |
| s27 pool shutdown and startup-failure cleanup | test_lifecycle.py |
| s28 Swagger and wire contract | test_api.py |
| s29 Compose test profile and failing-check exit propagation | Dockerfile test command; scripts/smoke.sh |

From the repository root, run:

```sh
docker compose --profile testing run --build --rm tests
sh scripts/smoke.sh
```

Tests use a dedicated `notes_test` database and synthetic KMS contexts. Most
transaction and API tests use the real PostgreSQL service plus a KMS boundary
fake so failure points are deterministic. The demonstration tests additionally
use real Floci calls. The smoke script starts a fresh deployment, persists a
synthetic note, restarts all service processes, reads it, reruns setup, and runs
the full test image. It removes its own disposable project and volumes on exit.

At authoring time, Docker socket access was denied. No image build, Python test,
or deployment smoke test has run; no pass count is claimed. A red/green TDD cycle
could not be observed. Host static checks are supplementary and are not evidence
that the Python 3.14 dependency set builds or that Floci satisfies the contract.
