# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.14-slim-bookworm
FROM ghcr.io/astral-sh/uv:0.9.8 AS uv
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libffi-dev \
    && rm -rf /var/lib/apt/lists/*
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /build
COPY requirements*.lock ./
RUN python -m venv /opt/venv \
    && uv pip sync --python /opt/venv/bin/python requirements.lock \
    && uv pip check --python /opt/venv/bin/python
FROM builder AS test-builder
RUN uv pip sync --python /opt/venv/bin/python requirements-test.lock \
    && uv pip check --python /opt/venv/bin/python
FROM ${PYTHON_IMAGE} AS runtime
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
USER 10001:10001
CMD ["uvicorn", "app.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
FROM runtime AS test
ENV RUFF_CACHE_DIR=/tmp/ruff-cache PYTEST_ADDOPTS="-o cache_dir=/tmp/pytest-cache"
COPY --from=test-builder /opt/venv /opt/venv
COPY tests ./tests
COPY pyproject.toml ./
CMD ["sh", "-c", "ruff check app tests && ruff format --check app tests && pytest"]
