"""Synthetic capability and pgcrypto demonstrations, kept separate from note storage."""

import secrets
from uuid import uuid4

import asyncpg

from app.crypto import encryption_context
from app.db import Repository
from app.errors import CorruptEnvelope
from app.kms import KMS


class CapabilityError(Exception):
    """The KMS implementation did not enforce a required security property."""


async def check_kms(kms: KMS) -> dict[str, bool]:
    """Probe data keys, encryption context, and ReEncrypt; never return secret material."""
    note_id = uuid4()
    context = encryption_context(note_id, 1)
    key = await kms.generate("alias/notes-v1", context)
    try:
        if await kms.decrypt(key.wrapped, key.key_arn, context) != key.plaintext:
            raise CapabilityError()
        try:
            await kms.decrypt(key.wrapped, key.key_arn, encryption_context(uuid4(), 1))
        except CorruptEnvelope:
            pass
        else:
            raise CapabilityError()
        destination = await kms.resolve("alias/notes-v2")
        wrapped = await kms.rewrap(key.wrapped, key.key_arn, destination, context)
        if await kms.decrypt(wrapped, destination, context) != key.plaintext:
            raise CapabilityError()
        # Context must survive rewrapping as well as initial generation.
        try:
            await kms.decrypt(wrapped, destination, encryption_context(note_id, 2))
        except CorruptEnvelope:
            pass
        else:
            raise CapabilityError()
        return {"generate": True, "decrypt": True, "rewrap": True, "context": True}
    finally:
        del key


async def pgcrypto_comparison(repository: Repository) -> dict[str, bool]:
    """Round trip synthetic PGP ciphertext in a temporary table, testing a wrong passphrase."""
    passphrase = secrets.token_urlsafe(32)
    synthetic = "Synthetic pgcrypto comparison — 雪"
    try:
        async with repository.connection() as connection, connection.transaction():
            await connection.execute(
                "CREATE TEMP TABLE pgcrypto_comparison (ciphertext bytea) ON COMMIT DROP"
            )
            await connection.execute(
                "INSERT INTO pgcrypto_comparison VALUES (pgp_sym_encrypt($1, $2, $3))",
                synthetic,
                passphrase,
                "cipher-algo=aes256",
            )
            restored = await connection.fetchval(
                "SELECT pgp_sym_decrypt(ciphertext, $1) FROM pgcrypto_comparison", passphrase
            )
            wrong_rejected = False
            try:
                # A savepoint recovers the connection after the expected SQL error.
                async with connection.transaction():
                    await connection.fetchval(
                        "SELECT pgp_sym_decrypt(ciphertext, $1) FROM pgcrypto_comparison",
                        secrets.token_urlsafe(32),
                    )
            except asyncpg.PostgresError as exc:
                if exc.sqlstate != "39000":
                    raise
                wrong_rejected = True
            if restored != synthetic or not wrong_rejected:
                raise CapabilityError()
        return {"round_trip": True, "wrong_passphrase_rejected": True}
    finally:
        del passphrase
