"""Real Compose dependency checks @s1, @s11, @s16, @s25."""

from uuid import uuid4

import pytest

from app.config import Settings
from app.crypto import EnvelopeCrypto, encryption_context
from app.errors import CorruptEnvelope
from app.kms import BotoKMS
from app.operations import check_kms, pgcrypto_comparison

pytestmark = pytest.mark.integration


async def test_pgcrypto_installation_round_trip_and_wrong_passphrase(repository):
    async with repository.connection() as connection:
        assert await connection.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname='pgcrypto'"
        )
    assert await pgcrypto_comparison(repository) == {
        "round_trip": True,
        "wrong_passphrase_rejected": True,
    }
    async with repository.connection() as connection:
        assert (
            await connection.fetchval("SELECT to_regclass('pg_temp.pgcrypto_comparison')") is None
        )
        assert await connection.fetchval("SELECT count(*) FROM notes") == 0


async def test_real_kms_capabilities():
    kms = BotoKMS(Settings.from_env())
    try:
        assert await check_kms(kms) == {
            "generate": True,
            "decrypt": True,
            "rewrap": True,
            "context": True,
        }
    finally:
        await kms.close()


async def test_real_kms_context_and_local_encryption():
    kms = BotoKMS(Settings.from_env())
    try:
        note_id = uuid4()
        key = await kms.generate("alias/notes-v1", encryption_context(note_id, 1))
        for context in (encryption_context(uuid4(), 1), encryption_context(note_id, 2)):
            with pytest.raises(CorruptEnvelope):
                await kms.decrypt(key.wrapped, key.key_arn, context)
        crypto = EnvelopeCrypto(kms)
        envelope = await crypto.encrypt(note_id, {"secret": "synthetic-雪"}, "alias/notes-v1")
        assert await crypto.decrypt(note_id, envelope) == {"secret": "synthetic-雪"}
    finally:
        await kms.close()


async def test_setup_aliases_are_idempotent():
    kms = BotoKMS(Settings.from_env())
    try:
        for alias in ("alias/notes-v1", "alias/notes-v2"):
            before = await kms.resolve(alias)
            assert await kms.ensure_demo_alias(alias) == before
    finally:
        await kms.close()


async def test_real_kms_note_rotations(repository):
    """@s17, @s22: exercise complete envelopes with both real Compose dependencies."""
    from app.notes import NoteService

    kms = BotoKMS(Settings.from_env())
    try:
        service = NoteService(repository, EnvelopeCrypto(kms), "alias/notes-v1")
        note = await service.create("Public", {"secret": "synthetic-rotation"})
        before = await repository.get(note["id"])
        assert await service.rewrap("alias/notes-v1", "alias/notes-v2", 1) == 1
        after = await repository.get(note["id"])
        assert before.envelope.ciphertext == after.envelope.ciphertext
        assert before.envelope.nonce == after.envelope.nonce
        assert before.envelope.wrapped_key != after.envelope.wrapped_key
        assert (await service.read(note["id"]))["payload"] == note["payload"]
        service.active_key = "alias/notes-v2"
        await service.replace_key(note["id"])
        replaced = await repository.get(note["id"])
        assert replaced.envelope.ciphertext != after.envelope.ciphertext
        assert replaced.envelope.nonce != after.envelope.nonce
        assert (await service.read(note["id"]))["payload"] == note["payload"]
    finally:
        await kms.close()
