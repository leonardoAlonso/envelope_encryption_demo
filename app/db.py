"""asyncpg pool lifecycle, schema, and transactional encrypted-envelope persistence."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg

from app.config import Settings
from app.crypto import Envelope
from app.errors import DependencyUnavailable, NotFound

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE TABLE IF NOT EXISTS notes (
    id uuid PRIMARY KEY,
    title text NOT NULL,
    ciphertext bytea NOT NULL,
    nonce bytea NOT NULL CHECK (octet_length(nonce) = 12),
    wrapped_key bytea NOT NULL,
    key_arn text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS notes_key_arn_id_idx ON notes(key_arn, id);
"""


async def open_pool(settings: Settings) -> asyncpg.Pool:
    """Connect with bounded retries; raise DependencyUnavailable when startup expires."""
    for attempt in range(settings.startup_attempts):
        try:
            return await asyncpg.create_pool(
                settings.database_url,
                min_size=1,
                max_size=settings.pool_max_size,
                timeout=settings.database_timeout,
                command_timeout=settings.database_timeout,
                server_settings={"application_name": "envelope-notes", "lock_timeout": "5000"},
            )
        except (asyncpg.PostgresError, OSError, TimeoutError):
            if attempt + 1 == settings.startup_attempts:
                raise DependencyUnavailable() from None
            await asyncio.sleep(settings.retry_delay)
    raise DependencyUnavailable()


async def close_pool(pool: asyncpg.Pool, grace_seconds: float = 10) -> None:
    """Gracefully close the pool, forcibly terminating it after the shutdown timeout."""
    try:
        await asyncio.wait_for(pool.close(), grace_seconds)
    except TimeoutError:
        pool.terminate()


@dataclass(frozen=True)
class StoredNote:
    """Persisted note metadata and an encrypted envelope, never a private payload."""

    id: UUID
    title: str
    envelope: Envelope
    created_at: datetime
    updated_at: datetime


def stored_note(row: asyncpg.Record) -> StoredNote:
    """Map a database row to the public persistence value object."""
    return StoredNote(
        row["id"],
        row["title"],
        Envelope(
            row["ciphertext"], row["nonce"], row["wrapped_key"], row["key_arn"], row["version"]
        ),
        row["created_at"],
        row["updated_at"],
    )


class Repository:
    """Persist complete envelopes atomically and expose locks for rotation workflows."""

    def __init__(self, pool: asyncpg.Pool, timeout: float = 5) -> None:
        self.pool = pool
        self.timeout = timeout

    @asynccontextmanager
    async def connection(self):
        """Acquire a bounded connection and map driver failures to safe dependency errors."""
        try:
            async with self.pool.acquire(timeout=self.timeout) as connection:
                yield connection
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            raise DependencyUnavailable() from None

    async def initialize(self) -> None:
        """Install pgcrypto and create missing schema without dropping existing data."""
        async with self.connection() as connection, connection.transaction():
            await connection.execute(SCHEMA)

    async def health(self) -> None:
        """Check PostgreSQL reachability, independently of KMS availability."""
        async with self.connection() as connection:
            await connection.fetchval("SELECT 1")

    async def insert(self, note_id: UUID, title: str, envelope: Envelope) -> StoredNote:
        """Commit one complete envelope and return persisted metadata."""
        async with self.connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """INSERT INTO notes
                (id, title, ciphertext, nonce, wrapped_key, key_arn, version)
                VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *""",
                note_id,
                title,
                envelope.ciphertext,
                envelope.nonce,
                envelope.wrapped_key,
                envelope.key_arn,
                envelope.version,
            )
            return stored_note(row)

    async def get(self, note_id: UUID) -> StoredNote:
        """Read an encrypted row or raise NotFound."""
        async with self.connection() as connection:
            row = await connection.fetchrow("SELECT * FROM notes WHERE id = $1", note_id)
        if row is None:
            raise NotFound()
        return stored_note(row)

    @asynccontextmanager
    async def locked(self, note_id: UUID):
        """Hold a row lock and transaction through an atomic rotation operation."""
        async with self.connection() as connection, connection.transaction():
            row = await connection.fetchrow("SELECT * FROM notes WHERE id = $1 FOR UPDATE", note_id)
            if row is None:
                raise NotFound()
            yield connection, stored_note(row)

    async def candidates(self, source: str, after: UUID, limit: int) -> list[UUID]:
        """Return one bounded, keyset-ordered page; locks recheck source before update."""
        async with self.connection() as connection:
            rows = await connection.fetch(
                "SELECT id FROM notes WHERE key_arn = $1 AND id > $2 ORDER BY id LIMIT $3",
                source,
                after,
                limit,
            )
        return [row["id"] for row in rows]

    async def update_envelope(
        self, connection: asyncpg.Connection, note_id: UUID, envelope: Envelope
    ) -> None:
        """Replace all envelope fields inside the caller's existing locked transaction."""
        await connection.execute(
            """UPDATE notes SET ciphertext=$2, nonce=$3, wrapped_key=$4,
            key_arn=$5, version=$6, updated_at=clock_timestamp() WHERE id=$1""",
            note_id,
            envelope.ciphertext,
            envelope.nonce,
            envelope.wrapped_key,
            envelope.key_arn,
            envelope.version,
        )
