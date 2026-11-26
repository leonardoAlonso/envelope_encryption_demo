"""Approved contracts @s5–s7, @s10–s12 at the cryptography boundary."""

from dataclasses import replace
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.crypto import EnvelopeCrypto, associated_data, encryption_context
from app.errors import CorruptEnvelope
from tests.fakes import MemoryKMS


async def test_json_unicode_round_trip_and_private_storage():
    kms = MemoryKMS()
    crypto = EnvelopeCrypto(kms)
    note_id = uuid4()
    payload = {"secret": "private-雪-🔑", "array": [None, True, 42, {"value": 2.5}]}
    envelope = await crypto.encrypt(note_id, payload, "alias/notes-v1")
    assert await crypto.decrypt(note_id, envelope) == payload
    assert len(envelope.nonce) == 12
    assert len(envelope.ciphertext) > 16
    assert b"private-" not in envelope.ciphertext + envelope.wrapped_key
    assert envelope.key_arn == kms.arn("alias/notes-v1")


async def test_identical_payloads_have_independent_envelopes():
    crypto = EnvelopeCrypto(MemoryKMS())
    a = await crypto.encrypt(uuid4(), {"value": 1}, "alias/notes-v1")
    b = await crypto.encrypt(uuid4(), {"value": 1}, "alias/notes-v1")
    assert a.ciphertext != b.ciphertext
    assert a.nonce != b.nonce
    assert a.wrapped_key != b.wrapped_key


@pytest.mark.parametrize("field", ["ciphertext", "nonce", "wrapped_key", "key_arn", "version"])
async def test_tampering_is_rejected(field):
    crypto = EnvelopeCrypto(MemoryKMS())
    note_id = uuid4()
    original = await crypto.encrypt(note_id, {"private": "secret"}, "alias/notes-v1")
    old = getattr(original, field)
    changed = old[:-1] + bytes([old[-1] ^ 1]) if isinstance(old, bytes) else "wrong"
    if field == "version":
        changed = 99
    with pytest.raises(CorruptEnvelope):
        await crypto.decrypt(note_id, replace(original, **{field: changed}))


async def test_copying_an_envelope_to_another_uuid_fails():
    crypto = EnvelopeCrypto(MemoryKMS())
    envelope = await crypto.encrypt(uuid4(), {"value": 1}, "alias/notes-v1")
    with pytest.raises(CorruptEnvelope):
        await crypto.decrypt(uuid4(), envelope)


async def test_aad_authenticates_identity_independently_of_kms():
    kms = MemoryKMS()
    crypto = EnvelopeCrypto(kms)
    note_id = uuid4()
    envelope = await crypto.encrypt(note_id, {"value": 1}, "alias/notes-v1")
    key = await kms.decrypt(envelope.wrapped_key, envelope.key_arn, encryption_context(note_id, 1))
    with pytest.raises(InvalidTag):
        AESGCM(key).decrypt(envelope.nonce, envelope.ciphertext, associated_data(uuid4(), 1))
