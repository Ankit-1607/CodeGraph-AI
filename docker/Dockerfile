FROM maven:3.9.9-eclipse-temurin-21 AS java-resolver-build

WORKDIR /worker
COPY packages/resolvers/java/worker/pom.xml ./pom.xml
COPY packages/resolvers/java/worker/src ./src
RUN mvn --batch-mode -DskipTests package

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

RUN apt-get update && apt-get install -y --no-install-recommends git openjdk-17-jre-headless && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY apps ./apps
COPY packages ./packages
COPY migrations ./migrations
COPY alembic.ini ./
COPY docker ./docker
COPY --from=java-resolver-build /worker/target/codegraph-java-resolver.jar ./packages/resolvers/java/worker/target/codegraph-java-resolver.jar
RUN uv sync --frozen --no-dev --group worker

RUN useradd --create-home --uid 10001 codegraph && mkdir -p /app/data && chown -R codegraph /app
USER codegraph

EXPOSE 8000
CMD ["uv", "run", "--no-sync", "uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
