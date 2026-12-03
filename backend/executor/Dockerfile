# syntax=docker/dockerfile:1
# =============================================================================
# SPECTER_AI — executor service image (M7.1)
#
# The ONLY service that owns the Docker socket. Runs plugin commands in
# hardened ephemeral containers via the Docker SDK. Requires at runtime:
#   * /var/run/docker.sock  (docker socket)
#   * no host PID namespace or elevated executor capabilities; target-only
#     policy is installed by a short-lived NET_ADMIN-only helper container
#   * the `specter-plugins:local` image built from ../Dockerfile.plugins
# =============================================================================

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /srv/executor

# iptables is used by the short-lived helper container in the plugin's
# network namespace. The executor itself does not need NET_ADMIN or nsenter.
RUN apt-get update && apt-get install -y --no-install-recommends \
        iptables \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
