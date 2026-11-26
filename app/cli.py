"""Compose-only setup, rotation, and synthetic learning commands."""

import argparse
import asyncio
import json
import sys
import urllib.error
import urllib.request
from uuid import UUID

from app.config import Settings
from app.crypto import EnvelopeCrypto
from app.db import Repository, close_pool, open_pool
from app.errors import CorruptEnvelope, DependencyUnavailable, NotFound
from app.kms import BotoKMS
from app.notes import NoteService
from app.operations import CapabilityError, check_kms, pgcrypto_comparison


async def setup(
    repository: Repository, kms: BotoKMS, settings: Settings, schema_only: bool
) -> None:
    """Initialize schema and local aliases with bounded retries and no destructive reset."""
    await repository.initialize()
    if schema_only:
        return
    for attempt in range(settings.startup_attempts):
        try:
            await kms.ensure_demo_alias("alias/notes-v1")
            await kms.ensure_demo_alias("alias/notes-v2")
            await check_kms(kms)
            return
        except DependencyUnavailable:
            if attempt + 1 == settings.startup_attempts:
                raise
            await asyncio.sleep(settings.retry_delay)


def http_request(path: str, body: dict | None = None) -> dict:
    """Call the local API from inside its container; demo requests contain synthetic data."""
    request = urllib.request.Request(
        "http://127.0.0.1:8000" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


async def run(args: argparse.Namespace) -> dict:
    """Run one operation and return only its safe CLI summary."""
    if args.command == "demo":
        if args.note:
            return await asyncio.to_thread(http_request, f"/notes/{args.note}")
        return await asyncio.to_thread(
            http_request,
            "/notes",
            {"title": "Public demonstration title", "payload": {"secret": "Synthetic private 雪"}},
        )
    settings = Settings.from_env()
    kms = BotoKMS(settings)
    pool = None
    try:
        if args.command == "check-kms":
            return await check_kms(kms)
        pool = await open_pool(settings)
        repository = Repository(pool)
        service = NoteService(repository, EnvelopeCrypto(kms), settings.active_key)
        if args.command == "setup":
            await setup(repository, kms, settings, args.schema_only)
            return {"setup": "ready"}
        if args.command == "pgcrypto":
            return await pgcrypto_comparison(repository)
        if args.command == "replace-key":
            await service.replace_key(args.note)
            return {"replaced": str(args.note)}
        if args.command == "rewrap":
            count = await service.rewrap(
                args.source, args.destination, args.batch_size, args.max_rows
            )
            return {"migrated": count}
        raise ValueError("Unknown command")
    finally:
        if pool is not None:
            await close_pool(pool, settings.shutdown_timeout)
        await kms.close()


def main() -> None:
    """Parse CLI arguments, emit safe summaries, and signal failures with a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup_parser = commands.add_parser("setup")
    setup_parser.add_argument("--schema-only", action="store_true")
    commands.add_parser("check-kms")
    commands.add_parser("pgcrypto")
    rewrap = commands.add_parser("rewrap")
    rewrap.add_argument("--source", required=True)
    rewrap.add_argument("--destination", required=True)
    rewrap.add_argument("--batch-size", type=int, default=20)
    rewrap.add_argument("--max-rows", type=int)
    replace = commands.add_parser("replace-key")
    replace.add_argument("note", type=UUID)
    demo = commands.add_parser("demo")
    demo.add_argument("--note", type=UUID)
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except NotFound:
        parser.exit(1, "Note not found\n")
    except CorruptEnvelope:
        parser.exit(1, "Unable to decrypt note\n")
    except CapabilityError:
        parser.exit(1, "Required KMS/pgcrypto capability check failed\n")
    except (DependencyUnavailable, OSError, urllib.error.URLError):
        parser.exit(1, "Dependency unavailable; no partial row update was committed\n")
    except ValueError:
        parser.exit(2, "Invalid configuration or arguments\n")
    sys.stdout.write(json.dumps(result, default=str) + "\n")


if __name__ == "__main__":
    main()
