# See https://github.com/apache/superset/blob/master/Dockerfile
# On a base bump, move validate-deploy.yaml's sqlalchemy pin to the new base's version.
FROM apache/superset:5.0.0

USER root

# Install system-level dependencies
RUN apt-get update && apt-get install -y \
    python3-dev \
    build-essential \
    pkg-config \
    zip \
    ca-certificates \
    && apt-get install -y --no-install-recommends --only-upgrade \
        login passwd libc6 libc-bin libc6-dev libc-dev-bin libzstd1 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* /tmp/* /var/tmp/*

# Remove this backport once the base includes apache/superset#41173.
RUN sed -i 's/^gunicorn /exec gunicorn /' \
    /usr/bin/run-server.sh /app/docker/entrypoints/run-server.sh \
    && grep -q '^exec gunicorn ' /usr/bin/run-server.sh \
    && grep -q '^exec gunicorn ' /app/docker/entrypoints/run-server.sh

# Install required Python packages using uv
# uv's built-in roots predate the CVE-2026-91403 fix; use the upgraded system store.
# boto3: RDS IAM tokens for the metadata DB, used only when a site loads superset_rds_iam.py.
RUN UV_NATIVE_TLS=1 uv pip install --no-cache \
    authlib \
    boto3 \
    psycopg2-binary \
    pyhive \
    trino \
    pillow \
    prometheus_client \
    statsd \
    'certifi>=2026.10.19'

# The base image's pip (23.0.1, the `pip` on PATH; the venv has none) trusts the compromised chain
# through its vendored certifi. 26.2.2+ verifies with the system store.
RUN /usr/local/bin/python -m pip install --no-cache-dir --cert /etc/ssl/certs/ca-certificates.crt -U 'pip>=26.2.2'

# Switch to user that runs Superset
USER superset

# Create bootstrap marker file
RUN echo 'Running Superset with pre-built dependencies' > ~/bootstrap
