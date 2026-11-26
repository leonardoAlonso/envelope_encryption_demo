"""Approved @s4, @s9, @s17–s24 against real PostgreSQL transactions."""

import asyncio
from uuid import uuid4

import pytest

from app.crypto import EnvelopeCrypto
from app.errors import DependencyUnavailable, NotFound
from app.notes import NoteService
from tests.fakes import MemoryKMS

pytestmark = pytest.mark.integration


@pytest.fixture
async def service(repository):
    return NoteService(repository, EnvelopeCrypto(MemoryKMS()), "alias/notes-v1")


async def test_note_round_trip_and_missing(service):
    result = await service.create("Public", {"secret": "雪"})
    assert await service.read(result["id"]) == result
    with pytest.raises(NotFound):
        await service.read(uuid4())


async def test_rewrap_preserves_payload_and_nonce_and_is_idempotent(service, repository):
    note = await service.create("Public", {"secret": "synthetic"})
    before = await repository.get(note["id"])
    assert await service.rewrap("alias/notes-v1", "alias/notes-v2", 2) == 1
    after = await repository.get(note["id"])
    assert after.envelope.ciphertext == before.envelope.ciphertext
    assert after.envelope.nonce == before.envelope.nonce
    assert after.envelope.wrapped_key != before.envelope.wrapped_key
    assert after.envelope.key_arn.endswith("/notes-v2")
    assert (await service.read(note["id"]))["payload"] == note["payload"]
    assert await service.rewrap("alias/notes-v1", "alias/notes-v2", 2) == 0
    assert await repository.get(note["id"]) == after


async def test_interrupted_rewrap_resumes_committed_work(service):
    notes = [await service.create("Public", {"n": n}) for n in range(5)]
    assert await service.rewrap("alias/notes-v1", "alias/notes-v2", 2, max_rows=2) == 2
    assert await service.rewrap("alias/notes-v1", "alias/notes-v2", 2) == 3
    assert [(await service.read(n["id"]))["payload"] for n in notes] == [{"n": n} for n in range(5)]


async def test_failure_rolls_back_each_rotation(service, repository):
    note = await service.create("Public", {"secret": "synthetic"})
    before = await repository.get(note["id"])
    service.crypto.kms.fail = True
    with pytest.raises(DependencyUnavailable):
        await service.rewrap("alias/notes-v1", "alias/notes-v2", 1)
    assert await repository.get(note["id"]) == before
    # Decryption succeeds, then generation fails, while a row lock is held.
    service.crypto.kms.fail = False
    original_generate = service.crypto.kms.generate

    async def fail_generate(*args):
        raise DependencyUnavailable()

    service.crypto.kms.generate = fail_generate
    with pytest.raises(DependencyUnavailable):
        await service.replace_key(note["id"])
    assert await repository.get(note["id"]) == before
    service.crypto.kms.generate = original_generate
    assert (await service.read(note["id"]))["payload"] == note["payload"]


async def test_replace_key_preserves_content_and_identity(service, repository):
    note = await service.create("Public", {"secret": "synthetic"})
    before = await repository.get(note["id"])
    await service.replace_key(note["id"])
    after = await repository.get(note["id"])
    assert after.envelope.ciphertext != before.envelope.ciphertext
    assert after.envelope.nonce != before.envelope.nonce
    assert after.envelope.wrapped_key != before.envelope.wrapped_key
    result = await service.read(note["id"])
    assert result["id"] == note["id"]
    assert result["title"] == note["title"]
    assert result["created_at"] == note["created_at"]
    assert result["payload"] == note["payload"]


async def test_change_active_alias_leaves_old_note_key(service, repository):
    old = await service.create("old", {"n": 1})
    service.active_key = "alias/notes-v2"
    new = await service.create("new", {"n": 2})
    assert (await repository.get(old["id"])).envelope.key_arn.endswith("/notes-v1")
    assert (await repository.get(new["id"])).envelope.key_arn.endswith("/notes-v2")
    assert (await service.read(old["id"]))["payload"] == {"n": 1}
    assert (await service.read(new["id"]))["payload"] == {"n": 2}


async def test_concurrent_rotations_and_requests(service):
    notes = await asyncio.gather(*(service.create("Public", {"n": n}) for n in range(10)))
    counts = await asyncio.gather(
        service.rewrap("alias/notes-v1", "alias/notes-v2", 3),
        service.rewrap("alias/notes-v1", "alias/notes-v2", 2),
        service.replace_key(notes[0]["id"]),
    )
    assert 10 <= sum(counts[:2]) <= 11
    # Replacement uses v1 and can happen after a rewrap; resume any remaining v1 row.
    await service.rewrap("alias/notes-v1", "alias/notes-v2", 2)
    results = await asyncio.gather(*(service.read(n["id"]) for n in notes))
    assert [n["payload"] for n in results] == [{"n": n} for n in range(10)]


async def test_database_failure_after_update_rolls_back(service, repository, monkeypatch):
    note = await service.create("Public", {"secret": "synthetic"})
    before = await repository.get(note["id"])
    original = repository.update_envelope

    async def fail_after_update(connection, note_id, envelope):
        await original(connection, note_id, envelope)
        raise DependencyUnavailable()

    monkeypatch.setattr(repository, "update_envelope", fail_after_update)
    with pytest.raises(DependencyUnavailable):
        await service.replace_key(note["id"])
    assert await repository.get(note["id"]) == before


async def test_private_payload_never_reaches_persisted_fields(service, repository):
    marker = "private-sentinel-雪"
    note = await service.create("visible", {"secret": marker})
    stored = await repository.get(note["id"])
    assert marker not in str(stored)
    envelope = stored.envelope
    assert marker.encode() not in envelope.ciphertext + envelope.nonce + envelope.wrapped_key
    key = await service.crypto.kms.decrypt(
        envelope.wrapped_key,
        envelope.key_arn,
        {"purpose": "private-notes", "note_id": str(note["id"]), "version": "1"},
    )
    assert key not in envelope.ciphertext + envelope.nonce + envelope.wrapped_key


async def test_wrong_row_envelope_fails(service, repository):
    from app.errors import CorruptEnvelope

    first = await service.create("a", {"value": 1})
    second = await service.create("b", {"value": 2})
    other = await repository.get(first["id"])
    async with repository.locked(second["id"]) as (connection, _):
        await repository.update_envelope(connection, second["id"], other.envelope)
    with pytest.raises(CorruptEnvelope):
        await service.read(second["id"])


async def test_cancelled_rewrap_recovers_committed_rows(service, repository):
    """@s19: cancellation while a row is locked rolls back only that row."""
    notes = [await service.create("Public", {"n": n}) for n in range(5)]
    original = service.crypto.kms.rewrap
    blocked = asyncio.Event()
    calls = 0

    async def interrupt_second(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            blocked.set()
            await asyncio.Event().wait()
        return await original(*args)

    service.crypto.kms.rewrap = interrupt_second
    task = asyncio.create_task(service.rewrap("alias/notes-v1", "alias/notes-v2", 2))
    await asyncio.wait_for(blocked.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with repository.connection() as connection:
        assert (
            await connection.fetchval(
                "SELECT count(*) FROM notes WHERE key_arn=$1",
                service.crypto.kms.arn("alias/notes-v2"),
            )
            == 1
        )
    service.crypto.kms.rewrap = original
    assert await service.rewrap("alias/notes-v1", "alias/notes-v2", 2) == 4
    assert [(await service.read(n["id"]))["payload"] for n in notes] == [{"n": n} for n in range(5)]
