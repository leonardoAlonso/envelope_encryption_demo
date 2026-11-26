"""Private-note operations and per-row atomic key rotation."""

from dataclasses import replace
from uuid import UUID, uuid4

from app.crypto import EnvelopeCrypto, encryption_context
from app.db import Repository, StoredNote


def note_response(note: StoredNote, payload: dict) -> dict:
    """Return the note representation exposed by the API."""
    return {
        "id": note.id,
        "title": note.title,
        "payload": payload,
        "created_at": note.created_at,
        "updated_at": note.updated_at,
    }


class NoteService:
    """Coordinate cryptography with atomic persistence; no plaintext key caching."""

    def __init__(self, repository: Repository, crypto: EnvelopeCrypto, active_key: str) -> None:
        self.repository = repository
        self.crypto = crypto
        self.active_key = active_key

    async def create(self, title: str, payload: dict) -> dict:
        """Encrypt and atomically create a new independent note envelope."""
        note_id = uuid4()
        envelope = await self.crypto.encrypt(note_id, payload, self.active_key)
        note = await self.repository.insert(note_id, title, envelope)
        return note_response(note, payload)

    async def read(self, note_id: UUID) -> dict:
        """Load and authenticate a note; propagate safe missing/corruption/dependency errors."""
        note = await self.repository.get(note_id)
        return note_response(note, await self.crypto.decrypt(note_id, note.envelope))

    async def replace_key(self, note_id: UUID) -> None:
        """Atomically encrypt one note under a fresh data key and nonce using the active key."""
        async with self.repository.locked(note_id) as (connection, note):
            payload = await self.crypto.decrypt(note_id, note.envelope)
            envelope = await self.crypto.encrypt(note_id, payload, self.active_key)
            await self.repository.update_envelope(connection, note_id, envelope)

    async def rewrap(
        self, source: str, destination: str, batch_size: int = 20, max_rows: int | None = None
    ) -> int:
        """Rewrap keyset pages with per-row locks; return commits, stopping safely on failure."""
        if not 1 <= batch_size <= 1000 or (max_rows is not None and max_rows < 1):
            raise ValueError("Batch size must be 1..1000; max rows must be positive")
        source_arn = await self.crypto.kms.resolve(source)
        destination_arn = await self.crypto.kms.resolve(destination)
        if source_arn == destination_arn:
            return 0
        cursor = UUID(int=0)
        migrated = 0
        while ids := await self.repository.candidates(source_arn, cursor, batch_size):
            for note_id in ids:
                async with self.repository.locked(note_id) as (connection, note):
                    envelope = note.envelope
                    if envelope.key_arn == source_arn:
                        envelope.validate()
                        wrapped = await self.crypto.kms.rewrap(
                            envelope.wrapped_key,
                            source_arn,
                            destination_arn,
                            encryption_context(note_id, envelope.version),
                        )
                        await self.repository.update_envelope(
                            connection,
                            note_id,
                            replace(envelope, wrapped_key=wrapped, key_arn=destination_arn),
                        )
                        migrated += 1
                cursor = note_id
                if max_rows is not None and migrated >= max_rows:
                    return migrated
        return migrated
