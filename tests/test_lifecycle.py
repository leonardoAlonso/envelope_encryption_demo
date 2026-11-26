"""Pool lifecycle and bounded adapter contracts @s13, @s26, @s27."""

import asyncio
import threading
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import pytest
from botocore.exceptions import ClientError

from app.api import application_resources
from app.config import Settings
from app.db import close_pool, open_pool
from app.errors import CorruptEnvelope, DependencyUnavailable
from app.kms import BotoKMS


def settings():
    return Settings("postgresql://unused", startup_attempts=2, retry_delay=0)


async def test_pool_closes_on_app_shutdown(monkeypatch):
    pool = MagicMock()
    pool.close = AsyncMock()
    kms = MagicMock()
    kms.close = AsyncMock()
    monkeypatch.setattr("app.api.Settings.from_env", settings)
    monkeypatch.setattr("app.api.open_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr("app.api.BotoKMS", lambda _: kms)
    async with application_resources(None):
        pass
    pool.close.assert_awaited_once()
    kms.close.assert_awaited_once()


async def test_pool_cleanup_if_kms_construction_fails(monkeypatch):
    pool = MagicMock()
    pool.close = AsyncMock()
    monkeypatch.setattr("app.api.Settings.from_env", settings)
    monkeypatch.setattr("app.api.open_pool", AsyncMock(return_value=pool))

    def fail(_settings):
        raise ValueError("invalid config")

    monkeypatch.setattr("app.api.BotoKMS", fail)
    with pytest.raises(ValueError):
        async with application_resources(None):
            pass
    pool.close.assert_awaited_once()


async def test_pool_startup_retries_are_bounded(monkeypatch):
    factory = AsyncMock(side_effect=OSError())
    monkeypatch.setattr("app.db.asyncpg.create_pool", factory)
    with pytest.raises(DependencyUnavailable):
        await open_pool(settings())
    assert factory.await_count == 2


async def test_pool_forced_shutdown():
    pool = MagicMock()

    async def never_closes():
        await asyncio.Event().wait()

    pool.close = never_closes
    await close_pool(pool, grace_seconds=0.01)
    pool.terminate.assert_called_once()


async def test_kms_concurrency_stays_bounded_after_cancellation():
    entered = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    active = 0
    maximum = 0

    def describe_key(**_kwargs):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        entered.set()
        release.wait(timeout=3)
        with lock:
            active -= 1
        return {"KeyMetadata": {"Arn": "arn:test"}}

    client = MagicMock()
    client.describe_key = describe_key
    kms = BotoKMS(replace(settings(), kms_concurrency=1), client=client)
    first = asyncio.create_task(kms.resolve("a"))
    assert await asyncio.to_thread(entered.wait, 2)
    first.cancel()
    second = asyncio.create_task(kms.resolve("b"))
    await asyncio.sleep(0.02)
    assert maximum == 1
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await second == "arn:test"
    assert maximum == 1


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("InvalidCiphertextException", CorruptEnvelope),
        ("AccessDeniedException", DependencyUnavailable),
    ],
)
async def test_sdk_errors_are_safe(code, expected):
    client = MagicMock()
    client.decrypt.side_effect = ClientError({"Error": {"Code": code}}, "Decrypt")
    kms = BotoKMS(settings(), client=client)
    with pytest.raises(expected):
        await kms.decrypt(b"ciphertext", "arn:key", {})


async def test_double_cancellation_does_not_release_a_running_kms_slot():
    """@s26: a cancelled request must not let worker threads exceed the SDK cap."""
    entered = threading.Event()
    second_entered = threading.Event()
    release = threading.Event()
    calls = 0

    def describe_key(**_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
        else:
            second_entered.set()
        release.wait(timeout=3)
        return {"KeyMetadata": {"Arn": "arn:test"}}

    client = MagicMock()
    client.describe_key = describe_key
    kms = BotoKMS(replace(settings(), kms_concurrency=1), client=client)
    first = asyncio.create_task(kms.resolve("a"))
    second = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(kms.resolve("b"))
        assert not await asyncio.to_thread(second_entered.wait, 0.1)
    finally:
        release.set()
        if second is not None:
            await second
        await kms.close()
