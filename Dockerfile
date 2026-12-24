# Modified by the Gradus project, 2026.
# Roll back by restoring FROM python:3.11-slim for python-base/production,
# removing python-build and its COPY/PATH lines, and restoring Python package paths.
# ============================================
# DeepTutor Multi-Stage Dockerfile
# ============================================
# This Dockerfile builds a production-ready image for DeepTutor
# containing both the FastAPI backend and Next.js frontend.
# The same image also carries the tutor service in /app/tutor. It runs in a container of its
# own, started with /app/tutor/service/start.sh in place of the entrypoint below.
#
# Build/run:
#   docker build -t deeptutor:local .
#   docker run -p 127.0.0.1:3782:3782 -p 127.0.0.1:8001:8001 \
#     -v deeptutor-data:/app/data deeptutor:local
#
# Prerequisites:
#   1. Runtime settings are created under data/user/settings on first start
#   2. Configure provider profiles from the web Settings page or model_catalog.json
# ============================================

# ============================================
# Stage 1: Frontend Builder
# ============================================
# Run on the build platform natively (not under QEMU emulation).
# The output is platform-independent static assets (JS/HTML/CSS),
# so there is no need to cross-compile this stage.
FROM --platform=$BUILDPLATFORM node:22.23.4-slim@sha256:aaa4b5baf1ecff3b283486bb1f90405cdda225a3e6f79660d2c559fa510a7292 AS frontend-builder

WORKDIR /app/web

# Copy package files first for better caching
COPY web/package.json web/package-lock.json* ./

# Install dependencies with generous timeout for CI environments
# Cache npm downloads across rebuilds without baking them into the image
RUN --mount=type=cache,target=/root/.npm,sharing=locked \
    npm config set fetch-timeout 600000 && \
    npm config set fetch-retries 5 && \
    npm ci --legacy-peer-deps

# Copy frontend source code
COPY web/ ./

# Provide the single source of truth for the app version so next.config.js
# can read it during ``npm run build`` and inline it into the bundle.
COPY deeptutor/gradus_version.py /app/deeptutor/gradus_version.py

# Create .env.local with the single env var the build needs (the app version,
# exposed to the browser via next.config.js). URL knowledge is no longer baked
# into the bundle: `apiUrl`/`wsUrl` in web/lib/api.ts are pass-throughs and
# the actual backend host is read at request time by web/proxy.ts from
# DEEPTUTOR_API_BASE_URL (exported by the entrypoint on every start).
RUN printf 'NEXT_PUBLIC_APP_VERSION=\n' > .env.local

# Build Next.js for production with standalone output
# This allows runtime environment variable injection
RUN npm run build

# ============================================
# Stage 1b: Node Runtime for Target Platform
# ============================================
# Provides the correctly-architected node binary for the final image.
# Unlike frontend-builder (pinned to BUILDPLATFORM), this stage pulls
# the node image matching each target platform (amd64 / arm64).
FROM node:22.23.4-slim@sha256:aaa4b5baf1ecff3b283486bb1f90405cdda225a3e6f79660d2c559fa510a7292 AS node-runtime

# ============================================
# Python interpreter (pinned standalone build, shared by the app and tutor/)
# ============================================
# Pinned uv binary, copied into the stages that install Python packages.
FROM ghcr.io/astral-sh/uv:0.13.1@sha256:4a1f3666816dafadd20ceb71eac9a7d56d7ef30279f7d64048519ab901ada336 AS uv-bin

# CA bundle only: lets the slim stages reach the Debian archive over HTTPS.
FROM docker.io/library/buildpack-deps:trixie-curl@sha256:02cf37bed4cf99845542589e7d7ef53c63665489c8015371f4a5dcb64b747fcd AS ca-bundle

# Tokenizer vocabulary (1.7 MB). Without it in the image the backend would download
# it during the first conversation; deeptutor/utils/token_vocabulary.py reads it.
# The file name is the one tiktoken looks for, and the verified file is kept in a
# build cache so rebuilds do not fetch it again.
FROM ca-bundle AS token-vocabulary
RUN --mount=type=cache,target=/var/cache/token-vocabulary,sharing=locked \
    file=/var/cache/token-vocabulary/9b5ad71b2ce5302211f9c61530b329a4922fc6a4 \
    && sum='223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7' \
    && if ! echo "$sum  $file" | sha256sum --check --strict --status; then \
        curl --fail --location --retry 5 --retry-all-errors \
            https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken \
            --output "$file"; \
    fi \
    && echo "$sum  $file" | sha256sum --check --strict \
    && install -D -m 0644 -t /opt/token-vocabulary "$file"

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS python-build

# Debian archive base URL over HTTPS (e.g. https://mirrors.aliyun.com/debian for builds in mainland China).
ARG APT_MIRROR=https://deb.debian.org/debian
COPY --from=ca-bundle /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && mirror="${APT_MIRROR:-https://deb.debian.org/debian}" && mirror="${mirror%/}" \
    && sed -i "s|http://deb.debian.org/debian|${mirror}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 -o Acquire::https::CAInfo=/etc/ssl/certs/ca-certificates.crt update \
    && apt-get -o Acquire::Retries=3 -o Acquire::https::CAInfo=/etc/ssl/certs/ca-certificates.crt install -y --no-install-recommends ca-certificates curl
# This archive is x86_64 only; reject other target architectures explicitly.
# The verified archive is kept in a build cache so rebuilds do not fetch it again.
RUN --mount=type=cache,target=/var/cache/python-build,sharing=locked \
    test "$(dpkg --print-architecture)" = amd64 \
    && archive=/var/cache/python-build/cpython-3.15.3-20261211-freethreaded.tar.gz \
    && if ! echo '67c436c4c55b57004f529a3ba23297745399a5c2e13e82da8cfeda8305ba40df  '"$archive" | sha256sum --check --strict --status; then \
        curl --fail --location --retry 5 --retry-all-errors \
            'https://github.com/astral-sh/python-build-standalone/releases/download/20261211/cpython-3.15.3%2B20261211-x86_64-unknown-linux-gnu-freethreaded-install_only_stripped.tar.gz' \
            --output "$archive"; \
    fi \
    && echo '67c436c4c55b57004f529a3ba23297745399a5c2e13e82da8cfeda8305ba40df  '"$archive" | sha256sum --check --strict \
    && tar -xzf "$archive" -C /opt \
    && rm -f /opt/python/lib/python3.15t/EXTERNALLY-MANAGED \
    && /opt/python/bin/python -m compileall -q -j 0 -x site-packages /opt/python/lib/python3.15t

# ============================================
# Stage 2: Python Base with Dependencies
# ============================================
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS python-base

# Debian archive base URL over HTTPS (e.g. https://mirrors.aliyun.com/debian for builds in mainland China).
ARG APT_MIRROR=https://deb.debian.org/debian
COPY --from=ca-bundle /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt

COPY --from=python-build /opt/python /opt/python
ENV PATH=/opt/python/bin:$PATH

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_LINK_MODE=copy \
    UV_NO_BUILD=1

WORKDIR /app

# Install system dependencies
# apt fetches over HTTPS from the first update: a plain-HTTP path can be served
# stale indexes by caches on the way, so trust comes from the
# pinned ca-bundle stage until ca-certificates itself is installed.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && mirror="${APT_MIRROR:-https://deb.debian.org/debian}" && mirror="${mirror%/}" \
    && sed -i "s|http://deb.debian.org/debian|${mirror}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 -o Acquire::https::CAInfo=/etc/ssl/certs/ca-certificates.crt update \
    && apt-get -o Acquire::Retries=3 -o Acquire::https::CAInfo=/etc/ssl/certs/ca-certificates.crt install -y --no-install-recommends ca-certificates
# Note: libgl1 and libglib2.0-0t64 support OpenCV-based tooling.
# Only psutil may build from source; it requires build-essential.
# Cache apt packages and lists across rebuilds; disable docker-clean so downloads persist
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    curl \
    git \
    build-essential \
    libgl1 \
    libglib2.0-0t64 \
    libsm6 \
    libxext6 \
    libxrender1 \
    pkg-config \
    libssl-dev

# Copy requirements and install Python dependencies
COPY requirements/ ./requirements/
COPY requirements.txt ./
# Pinned set from the verified rehearsal image (see the file header); keeps a
# server-side rebuild identical to what was tested.
COPY deploy/prod/constraints.txt ./constraints.txt
# Optional PyPI mirror (an index URL, e.g. for builds on networks far from pypi.org); empty = pypi.org.
# Mirrors serve the same files, and constraints.txt pins the versions, so the image content is unchanged.
ARG PYPI_MIRROR=
# Pinned uv binary from its official image (no pip bootstrap, nothing to download here).
COPY --from=uv-bin /uv /usr/local/bin/uv
# uv 0.13.1: --no-build is --only-binary :all:; --no-binary psutil
# supplies the per-package source exception. Keep editable-build tools explicit:
# constraints alone do not install setuptools/wheel.
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    CC=gcc CXX=g++ UV_INDEX_URL="${PYPI_MIRROR:-https://pypi.org/simple}" \
    uv pip install --system --python /opt/python/bin/python \
        --only-binary :all: --no-binary psutil \
        -r requirements.txt -r requirements/tutor.txt -c constraints.txt setuptools wheel \
    && python -m compileall -q -j 0 /opt/python/lib/python3.15t/site-packages

# ============================================
# Stage 3: Production Image
# ============================================
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS production

# Debian archive base URL over HTTPS (e.g. https://mirrors.aliyun.com/debian for builds in mainland China).
ARG APT_MIRROR=https://deb.debian.org/debian
COPY --from=ca-bundle /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt

COPY --from=python-build /opt/python /opt/python
ENV PATH=/opt/python/bin:$PATH

# Labels
LABEL maintainer="DeepTutor Team" \
      description="DeepTutor: AI-Powered Personalized Learning Assistant"

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PYTHON_THREAD_INHERIT_CONTEXT=0 \
    MALLOC_ARENA_MAX=2 \
    MALLOC_TRIM_THRESHOLD_=131072 \
    NODE_ENV=production \
    TIKTOKEN_CACHE_DIR=/opt/token-vocabulary \
    DEEPTUTOR_IGNORE_PROCESS_ENV_OVERRIDES=1

# Code-execution sandbox: the restricted-subprocess backend (which the office
# skills — docx/pdf/pptx/xlsx — rely on for `exec`) is
# enabled by default via the `sandbox_allow_subprocess` runtime setting
# (system.json, default on), exported to DEEPTUTOR_SANDBOX_ALLOW_SUBPROCESS at
# startup. No hardcoded ENV here — that would override the setting and block
# disabling it. docker-compose still routes exec to the hardened runner sidecar
# (DEEPTUTOR_SANDBOX_RUNNER_URL), which build_backend() prefers.

WORKDIR /app

# Install system dependencies
# apt fetches over HTTPS from the first update: a plain-HTTP path can be served
# stale indexes by caches on the way, so trust comes from the
# pinned ca-bundle stage until ca-certificates itself is installed.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && mirror="${APT_MIRROR:-https://deb.debian.org/debian}" && mirror="${mirror%/}" \
    && sed -i "s|http://deb.debian.org/debian|${mirror}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 -o Acquire::https::CAInfo=/etc/ssl/certs/ca-certificates.crt update \
    && apt-get -o Acquire::Retries=3 -o Acquire::https::CAInfo=/etc/ssl/certs/ca-certificates.crt install -y --no-install-recommends ca-certificates
# Note: libgl1 and libglib2.0-0t64 support OpenCV-based tooling.
# Office previews convert documents to PDF in the main app. Writer, Calc and
# Impress cover DOCX, XLSX and PPTX; Noto CJK preserves Chinese text and
# Liberation supplies common Latin font substitutes in the rendered pages.
# Maxima checks calculations for the tutor. Debian's maxima-sage is a standalone build on ECL and
# brings no SageMath; integrate loads files from maxima-sage-share while it runs.
# Cache apt packages and lists across rebuilds; disable docker-clean so downloads persist
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    curl \
    ca-certificates \
    bash \
    git \
    supervisor \
    libgl1 \
    libglib2.0-0t64 \
    libsm6 \
    libxext6 \
    libxrender1 \
    libreoffice-writer \
    libreoffice-calc \
    libreoffice-impress \
    libreoffice-math \
    fonts-noto-cjk \
    fonts-stix \
    fonts-liberation \
    maxima-sage \
    maxima-sage-share \
    && ln -s /usr/bin/maxima-sage /usr/local/bin/maxima

# Copy Node.js from node-runtime stage (platform-matched binary)
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version && npm --version

# Copy Python packages from builder stage
# Replace the base image's package tree instead of merging dist-info from
# different pip/setuptools versions into one environment.
RUN rm -rf /opt/python/lib/python3.15t/site-packages
COPY --from=python-base /opt/python/lib/python3.15t/site-packages /opt/python/lib/python3.15t/site-packages
COPY --from=python-base /opt/python/bin /opt/python/bin
RUN python -m pip --version
COPY --from=token-vocabulary /opt/token-vocabulary /opt/token-vocabulary

# Copy built frontend from frontend-builder stage (standalone mode)
# The standalone output contains a self-contained server.js + minimal node_modules
# Static assets and public/ must be copied alongside standalone manually
COPY --from=frontend-builder /app/web/.next/standalone/ ./web/
COPY --from=frontend-builder /app/web/.next/static/ ./web/.next/static/
COPY --from=frontend-builder /app/web/public/ ./web/public/

# Copy application source code
COPY deeptutor/ ./deeptutor/
COPY scripts/ ./scripts/
# Interface schemas: ingest reads the move vocabulary from them (deeptutor/learning/move_vocab.py), and the
# tutor service checks what it sends and receives against them.
COPY contracts/*.json ./contracts/
COPY pyproject.toml build_metadata.py ./
COPY LICENSE-APACHE LICENSE-MIT THIRD_PARTY_NOTICES.md ./
COPY requirements/ ./requirements/
COPY requirements.txt ./

# Register the project's package metadata so its entry points load: the
# tm_mastery capability (Learning mode) is published only through the
# "deeptutor.extensions" entry point in pyproject.toml. Without this the
# image reports "Unknown capability: tm_mastery". Dependencies are already in
# site-packages, so install nothing else and fetch nothing.
RUN --network=none python -m pip install --no-input --no-index --no-deps --no-build-isolation --no-cache-dir --root-user-action=ignore -e . \
    && python -c "from importlib.metadata import entry_points as e; eps = {x.name: x for x in e(group='deeptutor.extensions')}; eps['tm_mastery'].load()"

# PYTHONDONTWRITEBYTECODE holds at run time, so bytecode has to come from the build, here and
# in the Python stages above. Every document is read in a process of its own; without this each
# one compiled all its modules again, a second or more for a file.
RUN python -m compileall -q -j 0 /app/deeptutor

# Create necessary directories (these will be overwritten by volume mounts)
RUN mkdir -p \
    data/user/settings \
    data/memory \
    data/user/workspace/memory \
    data/user/workspace/notebook \
    data/user/workspace/chat/chat \
    data/user/workspace/chat/deep_research/reports \
    data/user/workspace/chat/_detached_exec \
    data/user/logs \
    data/knowledge_bases

# Bake a non-root user (UID 1000 by default) for the supervisord programs.
# supervisord itself runs as PID 1's UID — root under rootful Docker/Podman,
# or the host UID under rootless podman + `userns_mode: keep-id`. Each child
# (backend/frontend) is dropped to this `deeptutor` user via the per-program
# `user=deeptutor` directive, so the app processes stay non-root. The
# entrypoint remaps this user's UID/GID to PUID/PGID when PID 1 is root, so
# Unraid/NAS bind mounts owned by a host user other than 1000 stay writable
# without running the app as root. Under rootless keep-id the remap is
# skipped (no CAP_SETUID) and UID 1000 matches the typical host user.
RUN groupadd --system --gid 1000 deeptutor \
    && useradd --system --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin deeptutor \
    && install -d -o deeptutor -g deeptutor -m 0755 /home/deeptutor \
    && chown -R deeptutor:deeptutor /app/data /app/web/.next

# supervisord config is split into two files so the production and development
# images share one daemon-level [supervisord] section instead of duplicating it:
#   - /etc/supervisor/supervisord.conf      — daemon-level settings (shared)
#   - /etc/supervisor/conf.d/programs.conf  — the backend/frontend programs
# Production defines the programs here; the development stage overrides only
# programs.conf, leaving the shared daemon section untouched.
# Program output goes to the container's stdout/stderr so `docker logs` captures it.
RUN mkdir -p /etc/supervisor/conf.d

# Daemon-level config. No `user=` in [supervisord]: supervisord runs as PID 1's
# UID (root under rootful; UID 1000 under rootless podman + keep-id, which has
# no CAP_SETUID and would make a `user=` line fail at startup with
# "Can't drop privilege as nonroot user" — see supervisord options.py). The
# pidfile lives in /tmp, which is world-writable, so supervisord can create it
# whether it runs as root or UID 1000; /var/run is root-owned and not writable
# by UID 1000 under rootless keep-id.
RUN cat > /etc/supervisor/supervisord.conf <<'EOF'
[supervisord]
nodaemon=true
logfile=/dev/null
logfile_maxbytes=0
pidfile=/tmp/supervisord.pid

[include]
files = /etc/supervisor/conf.d/programs.conf
EOF

RUN sed -i 's/\r$//' /etc/supervisor/supervisord.conf

# Program definitions (production). Each child drops to the unprivileged
# deeptutor user (UID 1000) via per-program `user=deeptutor`; see the note on
# the user= design above the daemon config.
RUN cat > /etc/supervisor/conf.d/programs.conf <<'EOF'
[program:backend]
command=/bin/bash /app/start-backend.sh
directory=/app
user=deeptutor
autostart=true
autorestart=true
stdout_logfile=/dev/fd/1
stdout_logfile_maxbytes=0
stderr_logfile=/dev/fd/2
stderr_logfile_maxbytes=0
environment=PYTHONPATH="/app",PYTHONUNBUFFERED="1",HOME="/home/deeptutor"

[program:frontend]
command=/bin/bash /app/start-frontend.sh
directory=/app/web
user=deeptutor
autostart=true
autorestart=true
startsecs=5
stdout_logfile=/dev/fd/1
stdout_logfile_maxbytes=0
stderr_logfile=/dev/fd/2
stderr_logfile_maxbytes=0
environment=NODE_ENV="production",HOME="/home/deeptutor"
EOF

RUN sed -i 's/\r$//' /etc/supervisor/conf.d/programs.conf

# Create backend startup script
RUN cat > /app/start-backend.sh <<'EOF'
#!/bin/bash
set -e

BACKEND_PORT=${BACKEND_PORT:-8001}
BACKEND_HOST=${BACKEND_HOST:-0.0.0.0}
BACKEND_WORKERS=${BACKEND_WORKERS:-1}

echo "[Backend]  🚀 Starting FastAPI backend on ${BACKEND_HOST}:${BACKEND_PORT}..."

# Run uvicorn directly - the application's logging system already handles:
# 1. Console output (visible in docker logs)
# 2. File logging to data/user/logs/ai_tutor_*.log
#
# BACKEND_HOST defaults to 0.0.0.0 (LAN-reachable, matches bridge-mode
# port publishing). Set BACKEND_HOST=127.0.0.1 when running with
# network_mode: host to keep the backend on loopback only.
#
# --ws-max-size: attachments are uploaded over HTTP, so this stays at 16 MB.
#
# --timeout-keep-alive: the frontend proxy (web/proxy.ts) forwards over Node's
# http.globalAgent, which reaps idle sockets on a 5s timer — identical to
# uvicorn's default, so both ends raced to close the same socket and the loser's
# request died with ECONNRESET (a 500 in the UI). Stay well above the proxy's
# reaper so the client is the only side retiring idle connections.
WS_MAX_SIZE=$(python -c "from deeptutor.services.config import WS_MAX_SIZE; print(WS_MAX_SIZE)" 2>/dev/null || echo 16777216)
KEEP_ALIVE=$(python -c "from deeptutor.services.config import HTTP_KEEP_ALIVE_TIMEOUT; print(HTTP_KEEP_ALIVE_TIMEOUT)" 2>/dev/null || echo 300)
exec python -m uvicorn deeptutor.api.main:app --host ${BACKEND_HOST} --port ${BACKEND_PORT} --workers ${BACKEND_WORKERS} --no-access-log --no-proxy-headers --ws-max-size ${WS_MAX_SIZE} --timeout-keep-alive ${KEEP_ALIVE}
EOF

RUN sed -i 's/\r$//' /app/start-backend.sh && chmod +x /app/start-backend.sh

# Create frontend startup script
# This script starts the Next.js standalone server. URL knowledge is no
# longer baked into the bundle: web/proxy.ts rewrites /api/* and /ws/* to
# the configured backend at request time, reading DEEPTUTOR_API_BASE_URL
# (exported by the entrypoint from data/user/settings/system.json).
RUN cat > /app/start-frontend.sh <<'EOF'
#!/bin/bash
set -e

FRONTEND_PORT=${FRONTEND_PORT:-3782}
FRONTEND_HOST=${FRONTEND_HOST:-0.0.0.0}
echo "[Frontend] 🚀 Starting Next.js frontend on ${FRONTEND_HOST}:${FRONTEND_PORT}..."

export PORT=${FRONTEND_PORT}
export HOSTNAME=${FRONTEND_HOST}
exec node /app/web/server.js
EOF

RUN sed -i 's/\r$//' /app/start-frontend.sh && chmod +x /app/start-frontend.sh

# Create entrypoint script
RUN cat > /app/entrypoint.sh <<'EOF'
#!/bin/bash
set -e

echo "============================================"
echo "🚀 Starting DeepTutor"
echo "============================================"

export DEEPTUTOR_IGNORE_PROCESS_ENV_OVERRIDES=1

# Docker is JSON-driven. Ignore runtime env names even if the host or a stale
# Compose environment provides them; the entrypoint re-exports values from
# data/user/settings/*.json below.
for key in \
    BACKEND_PORT \
    BACKEND_WORKERS \
    DEEPTUTOR_BACKEND_WORKERS \
    FRONTEND_PORT \
    NEXT_PUBLIC_API_BASE_EXTERNAL \
    NEXT_PUBLIC_API_BASE \
    CORS_ORIGIN \
    CORS_ORIGINS \
    DISABLE_SSL_VERIFY \
    CHAT_ATTACHMENT_DIR \
    AUTH_USERNAME \
    AUTH_PASSWORD_HASH \
    AUTH_TOKEN_EXPIRE_HOURS \
    AUTH_COOKIE_SECURE \
    DEEPTUTOR_API_BASE_URL; do
    unset "$key"
done

# Runtime user for supervisord children (`user=deeptutor`). Default 1000:1000
# matches ordinary Docker and rootless keep-id. Unraid/NAS bind mounts are
# often owned by another host user that *reverts* in-container chown; set
# PUID/PGID to that owner instead of running the app as root.
PUID="${PUID:-${DEEPTUTOR_PUID:-1000}}"
PGID="${PGID:-${DEEPTUTOR_PGID:-1000}}"
export PUID PGID

if [ "$(id -u)" -eq 0 ]; then
    case "$PUID$PGID" in
        ''|*[!0-9]*)
            echo "❌ PUID and PGID must be non-root integers (got PUID=${PUID} PGID=${PGID})"
            exit 1
            ;;
    esac
    if [ "$PUID" -eq 0 ] || [ "$PGID" -eq 0 ]; then
        echo "❌ PUID/PGID must be non-root so the app does not run as root (got PUID=${PUID} PGID=${PGID})"
        exit 1
    fi
    echo "👤 Runtime user deeptutor → uid=${PUID} gid=${PGID}"
    if [ "$(id -g deeptutor)" != "$PGID" ]; then
        if getent group "$PGID" >/dev/null 2>&1; then
            usermod -g "$PGID" deeptutor
        else
            groupmod -o -g "$PGID" deeptutor
        fi
    fi
    if [ "$(id -u deeptutor)" != "$PUID" ]; then
        usermod -o -u "$PUID" deeptutor
    fi
else
    echo "👤 Rootless runtime uid=$(id -u) gid=$(id -g); skipping PUID remap"
fi

# Initialize user data directories if empty
echo "📁 Checking data directories..."
echo "   Ensuring runtime settings and workspace layout..."
python -c "
from pathlib import Path
from deeptutor.services.setup import init_user_directories
init_user_directories(Path('/app'))
" || echo "   ⚠️ Directory initialization failed (volume writability check follows)"

# Re-chown /app/data to the (possibly remapped) deeptutor user. Named Docker
# volumes are typically root-owned and need this. Bind mounts on Unraid/NFS
# often reject chown and keep the host owner — do NOT swallow that with
# `|| true`; warn and let the writability probe fail-fast if the runtime
# user still cannot write.
if [ "$(id -u)" -eq 0 ]; then
    if chown -R deeptutor:deeptutor /app/data; then
        echo "   ✅ /app/data owned by deeptutor (uid=${PUID} gid=${PGID})"
    else
        echo "   ⚠️ chown /app/data failed (common on Unraid/NFS bind mounts that reject ownership changes)."
        echo "      The app will run as uid=${PUID} gid=${PGID}; the volume must already be writable by that user."
        echo "      Set PUID/PGID to the host owner of the bind mount rather than running as root."
    fi
else
    echo "   Skipping chown under rootless runtime"
fi

echo "📁 Verifying /app/data is writable by the runtime user..."
python -c "from deeptutor.services.setup.data_volume import check_container_data_volume; check_container_data_volume()"

# Optional dependencies (#762). A container is disposable, so anything
# `docker exec … pip install`ed into a running one is gone at the next
# `compose down`. Declare them on the deployment instead and every container
# started from it has them:
#
#   environment:
#     DEEPTUTOR_APT_PACKAGES: "ffmpeg"
#
# Both steps are idempotent — a warm container only pays a check — and neither
# is allowed to be fatal: a missing wheel leaves that one feature unavailable,
# exactly as it was before, rather than taking the whole deployment down.
# The pip cache lives on the data volume so a rebuild reuses the downloads it
# already paid for instead of fetching them again.
export PIP_CACHE_DIR="${PIP_CACHE_DIR:-/app/data/.cache/pip}"
mkdir -p "$PIP_CACHE_DIR" 2>/dev/null || true

if [ -n "${DEEPTUTOR_APT_PACKAGES:-}" ]; then
    echo "🔧 Ensuring system packages: ${DEEPTUTOR_APT_PACKAGES}"
    apt_missing=""
    for pkg in $(echo "${DEEPTUTOR_APT_PACKAGES}" | tr ',' ' '); do
        dpkg -s "$pkg" >/dev/null 2>&1 || apt_missing="$apt_missing $pkg"
    done
    if [ -z "$apt_missing" ]; then
        echo "   ✅ System packages already present"
    elif ! (apt-get update -qq && apt-get install -y --no-install-recommends $apt_missing); then
        echo "   ⚠️ apt-get failed; these packages stay unavailable:$apt_missing"
    fi
fi

if [ -n "${DEEPTUTOR_EXTRAS:-}" ]; then
    echo "🔧 Ensuring Python extras: ${DEEPTUTOR_EXTRAS}"
    python /app/scripts/install_extras.py "${DEEPTUTOR_EXTRAS}" || true
    if [ "$(id -u)" -eq 0 ]; then
        if ! chown -R deeptutor:deeptutor "$PIP_CACHE_DIR"; then
            echo "   ⚠️ chown pip cache failed; continuing if the runtime user can still write it"
        fi
    fi
fi

echo "⚙️  Loading runtime JSON settings..."
eval "$(python - <<'PY'
import shlex
from deeptutor.services.config import export_runtime_settings_to_env

for key, value in export_runtime_settings_to_env(overwrite=True).items():
    print(f"export {key}={shlex.quote(str(value))}")
PY
)"

export BACKEND_PORT=${BACKEND_PORT:-8001}
export FRONTEND_PORT=${FRONTEND_PORT:-3782}

# export_runtime_settings_to_env sets DEEPTUTOR_API_BASE_URL above.
# web/proxy.ts reads it at request time to route /api/* and /ws/*.
# Export JSON settings for the supervised backend and frontend.
echo "📌 API Base URL (proxy): ${DEEPTUTOR_API_BASE_URL:-http://localhost:${BACKEND_PORT}}"

echo "📌 Backend Port: ${BACKEND_PORT}"
echo "📌 Frontend Port: ${FRONTEND_PORT}"

echo "============================================"
echo "📦 Configuration loaded from:"
echo "   - data/user/settings/system.json"
echo "   - data/user/settings/auth.json"
echo "   - data/user/settings/integrations.json"
echo "   - data/user/settings/model_catalog.json"
echo "   - data/user/settings/main.yaml"
echo "   - data/user/settings/agents.yaml"
echo "============================================"

# Hand off to supervisord as PID 1. The daemon-level config deliberately omits
# `user=` so supervisord inherits PID 1's UID and stays portable across rootful
# and rootless-keep-id runtimes; children drop to the deeptutor user via
# per-program `user=`. Full rationale lives next to the [supervisord] section
# in the build step that writes /etc/supervisor/supervisord.conf.
exec /usr/bin/supervisord -c /etc/supervisor/supervisord.conf
EOF

RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh

RUN cat > /app/healthcheck.py <<'EOF'
from pathlib import Path
import json
import urllib.request

port = 8001
settings_path = Path("/app/data/user/settings/system.json")
try:
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    port = int(settings.get("backend_port") or port)
except Exception:
    pass

urllib.request.urlopen(f"http://localhost:{port}/health/ready", timeout=5).close()
EOF

# Validate without network access or deployment settings/secrets.
RUN --network=none env -i /opt/python/bin/python -c "import sys; assert not sys._is_gil_enabled()" \
    && check_home="$(mktemp -d)" \
    && env -i PATH="$PATH" PYTHON_THREAD_INHERIT_CONTEXT=0 \
        PYTHONDONTWRITEBYTECODE=1 DEEPTUTOR_HOME="$check_home" \
        DEEPTUTOR_IGNORE_PROCESS_ENV_OVERRIDES=1 \
        python -c "import deeptutor.api.main" \
    && python scripts/checks/bytecode.py deeptutor.runtime.worker_process \
        deeptutor.utils.document_extractor pypdfium2 \
    && rm -rf "$check_home"

# The tutor service. It comes after the backend so that a change to it, usually to a prompt,
# leaves every layer above untouched. It reads the schemas in /app/contracts. Tests and documents stay out (.dockerignore), except the
# prompt inventory it reads at startup.
COPY tutor/service/ ./tutor/service/
COPY tutor/plugin/ ./tutor/plugin/
COPY tutor/docs/prompts/INVENTORY.md ./tutor/docs/prompts/INVENTORY.md
# The journal is the only place the tutor writes to. The check loads the whole service and its prompts.
RUN --network=none python -m compileall -q -j 0 /app/tutor \
    && install -d -o deeptutor -g deeptutor /app/tutor/plugin/runtime/logs \
    && cd /app/tutor \
    && env -u PYTHON_THREAD_INHERIT_CONTEXT PYTHONPATH=/app/tutor:/app/tutor/plugin python -c "\
import service.tm_service.app; \
from service.tm_service.config import DEFAULT_RUNTIME_DIR; \
from tm.services.required_prompts import RequiredPrompts; \
RequiredPrompts(DEFAULT_RUNTIME_DIR).check()" \
    && command -v maxima

# Expose ports
EXPOSE 8001 3782

# Health check. Read the port from JSON so standalone `docker run` does not
# depend on a Dockerfile-level BACKEND_PORT default.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python /app/healthcheck.py

# Set entrypoint
ENTRYPOINT ["/app/entrypoint.sh"]

# ============================================
# Stage 4: Development Image (Optional)
# ============================================
FROM production AS development

# `next dev` compiles from source, so the development image needs the whole
# web tree. This used to cherry-pick node_modules, package.json and
# next.config.js on top of the production stage — but that stage's ./web is
# `.next/standalone/`, a compiled server bundle carrying no sources, no
# tsconfig and no scripts/. So the supervisor program below launched
# `node scripts/dev.mjs` against a path that never existed, the dev frontend
# went FATAL, and the image looked broken (#906). Taking the builder's tree
# wholesale also stops the list from drifting each time web/ grows a
# top-level entry. `--chown` during the copy avoids re-layering node_modules.
COPY --chown=deeptutor:deeptutor --from=frontend-builder /app/web ./web

# `next dev` runs as the unprivileged deeptutor user (via `user=deeptutor` in
# the supervisord config) and must create/write its build cache under
# /app/web/.next, so give that user ownership of the web dir and the cache.
# The production build copied in above is not reusable by `next dev`, so it
# starts from an empty cache rather than a half-valid one.
RUN rm -rf /app/web/.next \
    && mkdir -p /app/web/.next \
    && chown deeptutor:deeptutor /app/web /app/web/.next

# Install development tools (reuse apt cache mounts)
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache \
    && apt-get update && apt-get install -y --no-install-recommends \
    vim \
    git

# Install development Python packages with the same wheel policy/interpreter.
ARG PYPI_MIRROR=
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    --mount=type=bind,from=uv-bin,source=/uv,target=/usr/local/bin/uv \
    UV_LINK_MODE=copy UV_NO_BUILD=1 \
    UV_INDEX_URL="${PYPI_MIRROR:-https://pypi.org/simple}" \
    uv pip install --system --python /opt/python/bin/python \
    --only-binary :all: \
    black \
    ruff

# Development overrides only the program definitions (uvicorn --reload and
# `next dev`); the shared daemon-level /etc/supervisor/supervisord.conf from
# the production stage is reused as-is.
RUN cat > /etc/supervisor/conf.d/programs.conf <<'EOF'
[program:backend]
command=/bin/bash -c "exec python -m uvicorn deeptutor.api.main:app --host 0.0.0.0 --port ${BACKEND_PORT:-8001} --reload --no-access-log --no-proxy-headers --ws-max-size $(python -c 'from deeptutor.services.config import WS_MAX_SIZE; print(WS_MAX_SIZE)' 2>/dev/null || echo 16777216) --timeout-keep-alive $(python -c 'from deeptutor.services.config import HTTP_KEEP_ALIVE_TIMEOUT; print(HTTP_KEEP_ALIVE_TIMEOUT)' 2>/dev/null || echo 300)"
directory=/app
user=deeptutor
autostart=true
autorestart=true
stdout_logfile=/dev/fd/1
stdout_logfile_maxbytes=0
stderr_logfile=/dev/fd/2
stderr_logfile_maxbytes=0
environment=PYTHONPATH="/app",PYTHONUNBUFFERED="1",HOME="/home/deeptutor"

[program:frontend]
command=/bin/bash -c "cd /app/web && node scripts/dev.mjs -H 0.0.0.0 -p ${FRONTEND_PORT:-3782}"
directory=/app/web
user=deeptutor
autostart=true
autorestart=true
startsecs=5
stdout_logfile=/dev/fd/1
stdout_logfile_maxbytes=0
stderr_logfile=/dev/fd/2
stderr_logfile_maxbytes=0
environment=NODE_ENV="development",HOME="/home/deeptutor"
EOF

RUN sed -i 's/\r$//' /etc/supervisor/conf.d/programs.conf

# Development ports
EXPOSE 8001 3782
