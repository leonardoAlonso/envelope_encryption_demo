"""Versioned AES-GCM envelopes; PostgreSQL never receives plaintext payloads or keys."""

import json
import os
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.errors import CorruptEnvelope
from app.kms import KMS

FORMAT_VERSION = 1


def encryption_context(note_id: UUID, version: int) -> dict[str, str]:
    """Return public context that KMS must authenticate on every unwrap/rewrap."""
    return {"purpose": "private-notes", "note_id": str(note_id), "version": str(version)}


def associated_data(note_id: UUID, version: int) -> bytes:
    """Canonically encode identity and format for AES-GCM authentication."""
    return json.dumps(
        encryption_context(note_id, version), sort_keys=True, separators=(",", ":")
    ).encode()


@dataclass(frozen=True)
class Envelope:
    """Only encrypted material and public metadata are eligible for persistence."""

    ciphertext: bytes = field(repr=False)
    nonce: bytes = field(repr=False)
    wrapped_key: bytes = field(repr=False)
    key_arn: str
    version: int = FORMAT_VERSION

    def validate(self) -> None:
        """Reject unsupported formats and malformed fields before requesting a key."""
        if (
            self.version != FORMAT_VERSION
            or len(self.nonce) != 12
            or len(self.ciphertext) < 16
            or not self.wrapped_key
            or not self.key_arn.startswith("arn:")
            or ":kms:" not in self.key_arn
            or ":key/" not in self.key_arn
        ):
            raise CorruptEnvelope()


class EnvelopeCrypto:
    """Encrypt JSON with a new KMS data key per write and never cache plaintext keys."""

    def __init__(self, kms: KMS) -> None:
        self.kms = kms

    async def encrypt(self, note_id: UUID, payload: dict, key: str) -> Envelope:
        """Return an authenticated envelope; raise safe dependency errors on KMS failure."""
        version = FORMAT_VERSION
        plaintext = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        data_key = await self.kms.generate(key, encryption_context(note_id, version))
        nonce = os.urandom(12)
        try:
            ciphertext = AESGCM(data_key.plaintext).encrypt(
                nonce, plaintext, associated_data(note_id, version)
            )
            envelope = Envelope(ciphertext, nonce, data_key.wrapped, data_key.key_arn, version)
            envelope.validate()
            return envelope
        finally:
            # Drops references, not secure erasure: bytes, JSON, and SDK copies may
            # survive in Python memory until collection/reuse.
            del data_key
            del plaintext

    async def decrypt(self, note_id: UUID, envelope: Envelope) -> dict:
        """Authenticate the envelope and decode its JSON object, or raise CorruptEnvelope."""
        envelope.validate()
        key = await self.kms.decrypt(
            envelope.wrapped_key,
            envelope.key_arn,
            encryption_context(note_id, envelope.version),
        )
        try:
            plaintext = AESGCM(key).decrypt(
                envelope.nonce, envelope.ciphertext, associated_data(note_id, envelope.version)
            )
            payload = json.loads(plaintext)
            if not isinstance(payload, dict):
                raise CorruptEnvelope()
            return payload
        except (InvalidTag, ValueError, UnicodeError):
            raise CorruptEnvelope() from None
        finally:
            del key
