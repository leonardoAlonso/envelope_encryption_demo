"""Bounded asynchronous adapter around boto3's synchronous KMS client."""

import asyncio
from dataclasses import dataclass, field
from typing import Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings
from app.errors import CorruptEnvelope, DependencyUnavailable


@dataclass(frozen=True)
class DataKey:
    """Transient KMS data key; never serialize or log the plaintext member."""

    plaintext: bytes = field(repr=False)
    wrapped: bytes = field(repr=False)
    key_arn: str


class KMS(Protocol):
    """Operations required by envelope encryption and key rotation."""

    async def generate(self, key: str, context: dict[str, str]) -> DataKey: ...

    async def decrypt(self, wrapped: bytes, arn: str, context: dict[str, str]) -> bytes: ...

    async def rewrap(
        self, wrapped: bytes, source: str, destination: str, context: dict[str, str]
    ) -> bytes: ...

    async def resolve(self, key: str) -> str: ...


class BotoKMS:
    """Use SDK timeouts/retries and cap in-flight blocking calls, including on cancellation."""

    def __init__(self, settings: Settings, client=None) -> None:
        self._client = client or boto3.client(
            "kms",
            endpoint_url=settings.kms_endpoint_url,
            region_name=settings.region,
            config=Config(
                connect_timeout=2,
                read_timeout=3,
                retries={"mode": "standard", "total_max_attempts": 3},
                max_pool_connections=settings.kms_concurrency,
            ),
        )
        self._slots = asyncio.Semaphore(settings.kms_concurrency)
        self._inflight: set[asyncio.Task] = set()

    async def _call(self, operation: str, **kwargs) -> dict:
        return await self._run(getattr(self._client, operation), **kwargs)

    async def _run(self, function, **kwargs):
        await self._slots.acquire()
        task = asyncio.create_task(asyncio.to_thread(function, **kwargs))
        self._inflight.add(task)

        def completed(worker: asyncio.Task) -> None:
            # The worker owns its slot. Repeated cancellation of its caller must
            # never release it while its synchronous SDK call is still running.
            self._inflight.discard(worker)
            self._slots.release()
            if not worker.cancelled():
                worker.exception()  # Retrieve failures if the caller disconnected.

        task.add_done_callback(completed)
        try:
            return await asyncio.shield(task)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in {"InvalidCiphertextException", "IncorrectKeyException"}:
                raise CorruptEnvelope() from None
            raise DependencyUnavailable() from None
        except (BotoCoreError, OSError):
            raise DependencyUnavailable() from None

    async def resolve(self, key: str) -> str:
        """Resolve an alias or key ID to a concrete ARN, or raise dependency unavailability."""
        response = await self._call("describe_key", KeyId=key)
        return response["KeyMetadata"]["Arn"]

    async def generate(self, key: str, context: dict[str, str]) -> DataKey:
        """Generate an independent AES-256 data key bound to public encryption context."""
        response = await self._call(
            "generate_data_key", KeyId=key, KeySpec="AES_256", EncryptionContext=context
        )
        return DataKey(response["Plaintext"], response["CiphertextBlob"], response["KeyId"])

    async def decrypt(self, wrapped: bytes, arn: str, context: dict[str, str]) -> bytes:
        """Unwrap using a concrete key and exact context; invalid envelopes fail closed."""
        response = await self._call(
            "decrypt", CiphertextBlob=wrapped, KeyId=arn, EncryptionContext=context
        )
        if response["KeyId"] != arn:
            raise CorruptEnvelope()
        return response["Plaintext"]

    async def rewrap(
        self, wrapped: bytes, source: str, destination: str, context: dict[str, str]
    ) -> bytes:
        """Move a wrapped key inside KMS; no plaintext data key crosses this boundary."""
        response = await self._call(
            "re_encrypt",
            CiphertextBlob=wrapped,
            SourceKeyId=source,
            SourceEncryptionContext=context,
            DestinationKeyId=destination,
            DestinationEncryptionContext=context,
        )
        if response["KeyId"] != destination:
            raise CorruptEnvelope()
        return response["CiphertextBlob"]

    async def ensure_demo_alias(self, alias: str) -> str:
        """Idempotently create a local demonstration key; never repoint an existing alias."""

        # Keep special NotFound handling inside the SDK worker, with the same
        # resource bound as every other KMS operation.
        def ensure() -> str:
            try:
                return self._client.describe_key(KeyId=alias)["KeyMetadata"]["Arn"]
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "NotFoundException":
                    raise
            arn = self._client.create_key(
                Description="Synthetic envelope encryption learning POC",
                KeyUsage="ENCRYPT_DECRYPT",
                KeySpec="SYMMETRIC_DEFAULT",
            )["KeyMetadata"]["Arn"]
            try:
                self._client.create_alias(AliasName=alias, TargetKeyId=arn)
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "AlreadyExistsException":
                    raise
                # A competing setup won the alias race. Its key is authoritative.
                self._client.schedule_key_deletion(KeyId=arn, PendingWindowInDays=7)
                return self._client.describe_key(KeyId=alias)["KeyMetadata"]["Arn"]
            return arn

        return await self._run(ensure)

    async def close(self) -> None:
        """Close the shared client's HTTP resources after callers have finished."""
        if self._inflight:
            await asyncio.gather(
                *(asyncio.shield(task) for task in self._inflight), return_exceptions=True
            )
        await asyncio.to_thread(self._client.close)
