# How the envelope works

A data key encrypts one note's private JSON. A KMS key wraps that data key. The
wrapped key travels with the ciphertext, so each database row is self-contained
except for access to KMS. The KMS key stays in KMS; a plaintext data key exists
briefly inside the application during creation, reads, and data-key replacement.

## Create

```mermaid
sequenceDiagram
    participant C as Local client
    participant A as FastAPI application
    participant K as KMS
    participant P as PostgreSQL
    C->>A: POST title and private JSON
    A->>A: Assign note UUID and format version
    A->>K: GenerateDataKey(active alias, context)
    K-->>A: Plaintext AES-256 key, wrapped key, concrete ARN
    A->>A: Fresh 12-byte nonce AES-GCM(JSON, UUID/version AAD)
    A->>P: Transaction: INSERT complete encrypted envelope
    P-->>A: Persisted UUID and timestamps
    A-->>C: Created note with decrypted payload
```

The KMS context is a public dictionary of `purpose=private-notes`, `note_id`, and
`version`. AES-GCM associated data is the same dictionary encoded as sorted,
compact JSON. Changing the UUID or version therefore invalidates both layers.
Context is not a secret: do not put private fields in it, including when using
real AWS audit logs. Public title and timestamps are deliberately outside the
payload; they are also outside its authenticated associated data in this POC.

## Read

```mermaid
sequenceDiagram
    participant C as Local client
    participant A as FastAPI application
    participant P as PostgreSQL
    participant K as KMS
    C->>A: GET note UUID
    A->>P: SELECT encrypted row by UUID
    P-->>A: Envelope and public metadata
    A->>A: Check supported version and envelope shape
    A->>K: Decrypt(wrapped key, stored concrete ARN, context)
    K-->>A: Plaintext data key
    A->>A: AES-GCM authenticate and decrypt with UUID/version AAD
    A-->>C: Decrypted JSON note
```

An alias is resolved on new writes, while existing rows use concrete ARNs. A
nonce is public, but must never repeat under the same data key. Every encryption
in this implementation requests a fresh key and a fresh nonce. It does not cache
keys or retry a payload encryption with an old nonce.

A malformed envelope, unsupported version, authentication failure, or invalid KMS
ciphertext produces a generic error. KMS operational failures, including denied
access or disabled/missing keys, produce dependency unavailability. A failed read
never returns partial private data. Validation responses do not echo private
request input.

## Rewrap

```mermaid
sequenceDiagram
    participant O as Rotation CLI
    participant P as PostgreSQL
    participant K as KMS
    O->>P: Fetch bounded page of source-key UUIDs
    loop Each row
        O->>P: BEGIN SELECT row FOR UPDATE
        O->>O: Recheck source ARN after locking
        O->>K: ReEncrypt(wrapped key, source/destination ARNs, contexts)
        K->>K: Unwrap then wrap under destination key
        K-->>O: New wrapped key
        O->>P: UPDATE wrapped key, ARN, updated_at COMMIT
    end
```

Payload ciphertext and nonce remain byte-for-byte unchanged. KMS does not see
private JSON in any main-path operation. Rewrapping transfers wrapping-key
protection, without exposing the plaintext data key to this CLI. The source key
must still work during migration. If the source becomes unavailable first,
rewrapping cannot rescue the data.

## Replace one data key

```mermaid
sequenceDiagram
    participant O as Rotation CLI
    participant P as PostgreSQL
    participant K as KMS
    O->>P: BEGIN SELECT note FOR UPDATE
    O->>K: Decrypt old wrapped data key with context
    K-->>O: Old plaintext data key
    O->>O: Authenticate and decrypt JSON locally
    O->>K: GenerateDataKey(active alias, context)
    K-->>O: New data key, wrapped key, ARN
    O->>O: Encrypt JSON with new key and fresh nonce
    O->>P: UPDATE complete envelope COMMIT
```

This costs more work than rewrapping: old payload plaintext enters application
memory, and all encrypted fields change. A KMS failure or database error before
commit leaves the original row intact. Process interruption rolls back its open
transaction; earlier rows in a multi-row rewrap remain committed.

## Three different kinds of rotation

| Operation | Logical KMS key identity | Per-row data key | Payload ciphertext |
| --- | --- | --- | --- |
| Automatic KMS backing-material rotation | Same | Same | Same |
| Rewrap to another KMS key | Changes stored ARN | Same | Same |
| Replace a note's data key | Active key at time of replacement | New | New |

AWS retains the older backing material needed to decrypt ciphertext under the
same logical key. Automatic rotation does not replace existing data keys or
re-encrypt payloads. Moving an alias only changes which key future calls select;
it does not migrate rows. See [AWS key rotation documentation](https://docs.aws.amazon.com/kms/latest/developerguide/rotate-keys.html).

## Application encryption versus pgcrypto

| Aspect | Main AES-GCM envelope | Separate pgcrypto demonstration |
| --- | --- | --- |
| Where plaintext is processed | Client and application | Client/application and database process |
| Where encryption secrets are processed | Application data keys; KMS wrapping keys | Database receives the symmetric passphrase |
| Stored format | Versioned raw AES-GCM ciphertext/tag plus nonce and wrapped key | OpenPGP symmetric message from pgp_sym_encrypt |
| Key management | Per-note data key wrapped by KMS | Random passphrase used only for the synthetic demo |
| SQL operations on private content | Decrypt in application first | Database can decrypt if given the passphrase |
| Database-only compromise | Does not by itself give access to KMS | Can expose plaintext/passphrase during execution |

These ciphertext formats are incompatible. `pgp_sym_decrypt` cannot read a main
note envelope, and AES-GCM cannot read its PGP message. The demonstration uses a
temporary table with an ephemeral passphrase, verifies the expected SQL error for
a wrong passphrase inside a savepoint, and drops the table at transaction commit.

Parameterized SQL prevents SQL injection and keeps secrets out of query text;
it does not hide parameters from the database process, administrators, tracing,
or an unsafe database logging configuration. PostgreSQL's own
[pgcrypto documentation](https://www.postgresql.org/docs/current/pgcrypto.html)
explains that server-side cryptography requires trusting the database and system
administrators and protecting the client/server channel.

## Benefits, costs, and limitations

The useful security boundary is between an encrypted database and the application
identity allowed to ask KMS for keys. A stolen database backup without access to
those keys does not reveal private JSON. Per-row envelopes let you rotate a
single note's data key and migrate wrapped keys without touching large payloads.
AES-GCM authenticates the private content and its bound identity before returning
plaintext.

The UUID, title, version, ARN, timestamps, ciphertext length, row counts, and
access patterns remain exposed. Titles must not contain private content. Payload
sizes can reveal information even if their contents are encrypted. There is no
padding scheme here. Titles and timestamps are not authenticated; a database
writer can change those public fields. A database writer can also delete rows,
roll back an entire row to a previously valid envelope with the same UUID/version,
or cause denial of service. AEAD prevents undetected payload modification, not
rollback or deletion. Detecting replay needs a trusted revision outside the row.

PostgreSQL cannot index, filter, aggregate, or join on private JSON fields in this
format. You can search public metadata. Decrypting many rows to search is slow
and expands plaintext exposure. Blind indexes or other searchable-encryption
schemes introduce leakage, key-management work, and a separate design; none is
included here.

Each note adds a wrapped-key blob, 12-byte nonce, 16-byte GCM tag, key ARN, and
version in addition to encrypted JSON and ordinary row overhead. Small notes can
have much more envelope overhead than content. Base64 would add further size;
this database uses `bytea` directly.

Creation usually requires one GenerateDataKey call, a read one Decrypt, a rewrap
one ReEncrypt per row, and replacement Decrypt plus GenerateDataKey. Real AWS
calls add latency, request cost, quotas, and an availability dependency. Reads
fail when the key cannot be unwrapped. SDK timeouts and retries bound each call;
a semaphore caps simultaneous blocking calls and asyncpg caps DB connections.
This POC has no durable job queue, request admission policy, bulk progress table,
or workload sizing guarantees.

Caching plaintext data keys could reduce KMS traffic, but increases their lifetime
in memory and complicates expiry, revocation, accounting, and concurrency. This
POC deliberately has no such cache. Retries may consume extra KMS requests; an
unsuccessful create can generate a data key without committing any row, and an
HTTP client retry after a lost success response can create another note. There
is no API idempotency-key contract.

An application compromise can observe plaintext and use its KMS credentials to
unwrap keys. KMS does not protect against an identity already authorized to
perform these operations. Use least privilege, authentication, authorization,
network controls, and audit monitoring in a real deployment. PostgreSQL RLS is
an independent authorization mechanism, not this encryption pattern.

Python cannot guarantee secret erasure. Immutable bytes, JSON strings, SDK return
values, allocator behavior, swap, and crash dumps can retain copies. Dropping
references with `del` shortens reachability; it is not zeroization. Keep diagnostic
logging from dumping request bodies, keys, memory, or decrypted payloads. The
sample returns plaintext to the authorized caller by design and disables API
access logs. The CLI's `demo` output contains synthetic plaintext for learning.

Backups need the matching KMS keys for their entire retention period. Rewrapping
today's database does not rewrite yesterday's backup. Test recovery with old
backups before disabling or scheduling deletion of old keys. Deleting a local
Floci volume is equivalent to losing all its wrapping keys; do not mistake its
persistent storage for managed key durability.

## Emulator scope and a later move to AWS

The Compose default pins Floci 2.2.0, uses persistent storage at `/app/data`, and
publishes no emulator port or Docker socket. Floci's documented
[storage modes](https://floci.io/floci/configuration/storage/) and
[KMS operations](https://floci.io/floci/services/kms/) describe its implementation.
An emulator cannot establish AWS hardware protection, production IAM policy
correctness, real quotas, pricing, audit integration, or disaster recovery.
Its ciphertext blobs and persisted key material are not portable AWS KMS backups.
The shared Compose network and fake AWS credentials do not enforce separation
between database and KMS identities. This local stack demonstrates the pattern;
the database-only threat boundary in the comparison assumes separately controlled
KMS credentials and access, as in a properly configured AWS deployment.

Setup refuses to proceed if required GenerateDataKey, Decrypt, ReEncrypt, or
context-authentication checks fail. It does not silently omit encryption context
or emulate rewrapping by decrypting in the application. If a pinned emulator fails
the capability probe, inspect its release notes, select another compatible image
with `FLOCI_IMAGE`, and rerun all checks. Back up emulator state before upgrading;
its storage format can change.

For a real AWS experiment, create a separate Compose override that removes the
local endpoint and fake credentials, sets your region and active key ARN/alias,
and injects a standard short-lived AWS credential source. Use TLS for the
PostgreSQL connection too. Do not send real credentials to the Floci endpoint.
Provision AWS keys and permissions outside the automatic local-demo setup:
run `setup --schema-only`, and replace the API's setup dependency in that override
so the default local setup does not create demonstration keys in AWS.

Use one identity for API GenerateDataKey/Decrypt and DescribeKey as needed, and a
separate rotation identity for ReEncryptFrom on the source and ReEncryptTo on the
destination. Key policies and IAM permissions both matter. Constrain the expected
public encryption context in policy where appropriate. Verify the entire suite,
including negative context tests, against dedicated AWS test keys; the default
`check-kms` probe expects the two local demonstration aliases and needs equivalent
aliases or a separately adapted probe in that environment. Never point integration
tests at an existing application database.
