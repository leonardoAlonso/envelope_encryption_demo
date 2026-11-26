"""FastAPI boundary with a shared lifespan-managed asyncpg pool and KMS client."""

from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, JsonValue

from app.config import Settings
from app.crypto import EnvelopeCrypto
from app.db import Repository, close_pool, open_pool
from app.errors import CorruptEnvelope, DependencyUnavailable, NotFound
from app.kms import BotoKMS
from app.notes import NoteService


class CreateNote(BaseModel):
    """Public title and a JSON object containing synthetic private content."""

    title: str = Field(min_length=1, max_length=200)
    payload: dict[str, JsonValue]


class NoteResponse(CreateNote):
    """Decrypted note returned to the local API client."""

    id: UUID
    created_at: datetime
    updated_at: datetime


@asynccontextmanager
async def application_resources(_app: FastAPI):
    """Initialize one pool and KMS adapter, closing both on shutdown or startup failure."""
    settings = Settings.from_env()
    pool = await open_pool(settings)
    kms = None
    try:
        kms = BotoKMS(settings)
        yield NoteService(Repository(pool), EnvelopeCrypto(kms), settings.active_key)
    finally:
        await close_pool(pool, settings.shutdown_timeout)
        if kms is not None:
            await kms.close()


def create_app(resources=application_resources) -> FastAPI:
    """Create an app with injectable resources for boundary tests."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with resources(app) as service:
            app.state.notes = service
            yield

    app = FastAPI(title="Envelope Encryption Learning POC", lifespan=lifespan)

    @app.exception_handler(NotFound)
    async def missing(_request: Request, _exc: NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "Note not found"})

    @app.exception_handler(DependencyUnavailable)
    async def unavailable(_request: Request, _exc: DependencyUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "Dependency unavailable"})

    @app.exception_handler(CorruptEnvelope)
    async def corrupt(_request: Request, _exc: CorruptEnvelope) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": "Unable to decrypt note"})

    @app.exception_handler(RequestValidationError)
    async def validation(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        # Default validation bodies can echo private input; return a safe summary.
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    @app.post("/notes", status_code=201, response_model=NoteResponse)
    async def create_note(body: CreateNote, request: Request) -> dict:
        return await request.app.state.notes.create(body.title, body.payload)

    @app.get("/notes/{note_id}", response_model=NoteResponse)
    async def read_note(note_id: UUID, request: Request) -> dict:
        return await request.app.state.notes.read(note_id)

    @app.get("/health")
    async def health(request: Request) -> dict[str, str]:
        await request.app.state.notes.repository.health()
        return {"status": "ok"}

    return app
