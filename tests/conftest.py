"""Integration tests require the dedicated notes_test database, never the learner's notes."""

import pytest

from app.config import Settings
from app.db import Repository, close_pool, open_pool


@pytest.fixture
async def repository():
    settings = Settings.from_env()
    if not settings.database_url.endswith("/notes_test"):
        pytest.fail("Refusing to clean a database other than notes_test")
    pool = await open_pool(settings)
    repository = Repository(pool)
    try:
        await repository.initialize()
        async with repository.connection() as connection:
            await connection.execute("TRUNCATE notes")
        yield repository
    finally:
        await close_pool(pool)
