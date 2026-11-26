"""External-boundary fakes; ciphertext authentication uses real AES-GCM."""

import os

from app.errors import CorruptEnvelope, DependencyUnavailable
from app.kms import DataKey


class MemoryKMS:
    def __init__(self):
        self.keys = {}
        self.fail = False
        self.calls = 0

    @staticmethod
    def arn(key):
        if key.startswith("arn:"):
            return key
        return "arn:aws:kms:us-east-1:000000000000:key/" + key.split("/")[-1]

    async def resolve(self, key):
        return self.arn(key)

    async def generate(self, key, context):
        if self.fail:
            raise DependencyUnavailable()
        self.calls += 1
        plaintext = os.urandom(32)
        wrapped = os.urandom(64)
        arn = self.arn(key)
        self.keys[wrapped] = (plaintext, arn, dict(context))
        return DataKey(plaintext, wrapped, arn)

    async def decrypt(self, wrapped, arn, context):
        if self.fail:
            raise DependencyUnavailable()
        try:
            plaintext, original_arn, original_context = self.keys[wrapped]
        except KeyError:
            raise CorruptEnvelope() from None
        if original_arn != arn or original_context != context:
            raise CorruptEnvelope()
        return plaintext

    async def rewrap(self, wrapped, source, destination, context):
        plaintext = await self.decrypt(wrapped, source, context)
        replacement = os.urandom(64)
        self.keys[replacement] = (plaintext, destination, dict(context))
        return replacement

    async def close(self):
        pass
