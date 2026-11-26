"""Approved API contracts @s4, @s8–s10, @s13–s15, @s26–s28."""

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest

from app.api import create_app
from app.crypto import EnvelopeCrypto
from app.db import Repository
from app.errors import DependencyUnavailable
from app.notes import NoteService
from tests.fakes import MemoryKMS

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(repository):
    service = NoteService(repository, EnvelopeCrypto(MemoryKMS()), "alias/notes-v1")

    @asynccontextmanager
    async def resources(_app):
        yield service

    app = create_app(resources=resources)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, service


async def test_api_contract_and_swagger(client):
    client, _ = client
    response = await client.post("/notes", json={"title": "Public", "payload": {"private": "雪"}})
    assert response.status_code == 201
    note = response.json()
    assert set(note) == {"id", "title", "payload", "created_at", "updated_at"}
    assert (await client.get(f"/notes/{note['id']}")).json() == note
    assert (await client.get("/docs")).status_code == 200
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert {"/notes", "/notes/{note_id}", "/health"} <= paths.keys()
    assert (await client.get(f"/notes/{uuid4()}")).status_code == 404
    assert (await client.get("/notes/invalid")).status_code == 422


@pytest.mark.parametrize(
    "body", [{}, {"title": "x"}, {"payload": {}}, {"title": "x", "payload": []}]
)
async def test_validation_does_not_persist_notes(client, body):
    client, service = client
    response = await client.post("/notes", json=body)
    assert response.status_code == 422
    async with service.repository.connection() as connection:
        assert await connection.fetchval("SELECT count(*) FROM notes") == 0


async def test_kms_failure_and_health(client, caplog):
    client, service = client
    response = await client.post("/notes", json={"title": "x", "payload": {"p": "private-marker"}})
    note_id = response.json()["id"]
    service.crypto.kms.fail = True
    assert (await client.get("/health")).status_code == 200
    assert (await client.get(f"/notes/{note_id}")).status_code == 503
    response = await client.post("/notes", json={"title": "x", "payload": {"p": "private-marker"}})
    assert response.status_code == 503
    assert "private-marker" not in response.text + caplog.text
    async with service.repository.connection() as connection:
        assert await connection.fetchval("SELECT count(*) FROM notes") == 1


async def test_database_unavailable_has_safe_api_errors(client, monkeypatch):
    client, service = client

    @asynccontextmanager
    async def unavailable(_self):
        raise DependencyUnavailable()
        yield  # pragma: no cover

    monkeypatch.setattr(Repository, "connection", unavailable)
    assert (await client.get("/health")).status_code == 503
    assert (await client.get(f"/notes/{uuid4()}")).status_code == 503
    response = await client.post("/notes", json={"title": "x", "payload": {"p": "secret"}})
    assert response.status_code == 503
    assert "secret" not in response.text


async def test_corrupt_envelope_returns_generic_error(client, caplog):
    client, service = client
    response = await client.post("/notes", json={"title": "x", "payload": {"p": "private-marker"}})
    note_id = response.json()["id"]
    async with service.repository.connection() as connection:
        await connection.execute("UPDATE notes SET ciphertext=$1", b"broken" * 8)
    response = await client.get(f"/notes/{note_id}")
    assert response.status_code == 500
    assert response.json() == {"detail": "Unable to decrypt note"}
    assert "private-marker" not in response.text + caplog.text


async def test_concurrent_requests_preserve_payloads(client):
    client, _ = client
    responses = await asyncio.gather(
        *(client.post("/notes", json={"title": str(n), "payload": {"n": n}}) for n in range(12))
    )
    assert all(response.status_code == 201 for response in responses)
    ids = [response.json()["id"] for response in responses]
    reads = await asyncio.gather(*(client.get(f"/notes/{note_id}") for note_id in ids))
    assert [response.json()["payload"] for response in reads] == [{"n": n} for n in range(12)]
    assert len(set(ids)) == 12
