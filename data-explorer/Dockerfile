FROM node:26.14.0-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.13.13 AS uv

FROM python:3.12-slim AS build
ENV UV_COMPILE_BYTECODE=0 UV_LINK_MODE=copy UV_NO_CACHE=1
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/ backend/
RUN uv sync --frozen --no-dev

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends --only-upgrade ca-certificates libc-bin libc6 libssl3t64 libzstd1 login.defs openssl openssl-provider-legacy passwd zlib1g \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home data-explorer
COPY --from=build /app/.venv .venv
COPY backend/ backend/
COPY --from=frontend /src/backend/data_explorer_app/static backend/data_explorer_app/static
USER 10001
EXPOSE 8001
CMD ["/app/.venv/bin/uvicorn", "--factory", "data_explorer_app.app:create_app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log"]
