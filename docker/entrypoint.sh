#!/bin/sh
# Apply migrations then start the API. Used by the `api` service in docker-compose.yml.
set -e
uv run --no-sync alembic upgrade head
exec uv run --no-sync uvicorn apps.api.main:app --host 0.0.0.0 --port 8000
