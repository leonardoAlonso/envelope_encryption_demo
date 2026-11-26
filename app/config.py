"""Explicit configuration; local credentials belong only to the Compose demo."""

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    kms_endpoint_url: str | None = None
    region: str = "us-east-1"
    active_key: str = "alias/notes-v1"
    pool_max_size: int = 5
    kms_concurrency: int = 4
    startup_attempts: int = 12
    retry_delay: float = 1.0
    database_timeout: float = 5.0
    shutdown_timeout: float = 10.0

    @classmethod
    def from_env(cls) -> Settings:
        """Read environment values and reject invalid resource limits."""
        settings = cls(
            database_url=os.environ["DATABASE_URL"],
            kms_endpoint_url=os.getenv("KMS_ENDPOINT_URL") or None,
            region=os.getenv("AWS_REGION", "us-east-1"),
            active_key=os.getenv("ACTIVE_KMS_KEY", "alias/notes-v1"),
            pool_max_size=int(os.getenv("POOL_MAX_SIZE", "5")),
            kms_concurrency=int(os.getenv("KMS_CONCURRENCY", "4")),
        )
        if settings.pool_max_size < 1 or settings.kms_concurrency < 1:
            raise ValueError("Pool and KMS concurrency must be positive")
        return settings
