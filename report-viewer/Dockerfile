# Stage 1: build the Vite SPA. Output lands at
# /work/src/scout_report_viewer/static (vite.config.ts writes to
# `../src/scout_report_viewer/static` relative to the frontend dir).
FROM node:24-alpine AS frontend
WORKDIR /work
COPY frontend/package.json frontend/package-lock.json frontend/
RUN cd frontend && npm ci
COPY frontend frontend
RUN mkdir -p src/scout_report_viewer && cd frontend && npm run build

# Stage 2: Python runtime.
FROM python:3.12-slim AS base

# Debian security patches lag this base image tag; pull them in explicitly
# until upstream rebuilds. No-op once the base image catches up.
RUN apt-get update && apt-get install -y --no-install-recommends --only-upgrade \
        bsdutils libblkid1 liblastlog2-2 libmount1 libsmartcols1 libuuid1 login login.defs passwd mount util-linux \
        ca-certificates libssl3t64 openssl openssl-provider-legacy \
        perl-base libsqlite3-0 gzip libpcre2-8-0 zlib1g libzstd1 \
        libc6 libc-bin \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp

WORKDIR /app

COPY pyproject.toml /app/
COPY src /app/src
COPY --from=frontend /work/src/scout_report_viewer/static /app/src/scout_report_viewer/static
# pip's default context adds its vendored certifi (CVE-2026-91403) to the system store, so only
# legacy-certs plus --cert installs over the system bundle alone. Then drop pip, which nothing
# uses at runtime.
RUN pip install --use-deprecated=legacy-certs --cert /etc/ssl/certs/ca-certificates.crt . \
    && pip uninstall -y pip

EXPOSE 8000

# UID/GID pinned so the K8s podSecurityContext (runAsUser=1001) matches.
RUN groupadd --system --gid 1001 report-viewer \
    && useradd --system --uid 1001 --gid 1001 --home /app report-viewer
USER report-viewer

CMD ["python", "-m", "scout_report_viewer"]
