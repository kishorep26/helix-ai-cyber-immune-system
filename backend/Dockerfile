# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml ./
COPY helix ./helix
COPY evals ./evals
COPY alembic ./alembic
COPY alembic.ini ./
RUN pip install . && useradd --create-home --uid 10001 helix
USER helix

EXPOSE 8000
# The same image runs the API (default), the worker (`helix-worker`), migrations
# (`alembic upgrade head`) and the MCP server (`helix-mcp`).
CMD ["uvicorn", "helix.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
