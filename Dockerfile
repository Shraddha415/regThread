# BLUEPRINT §9: python:3.12-slim + tesseract + libgl1; uv sync; non-root user.
FROM python:3.12-slim AS base

# §1.1 system packages. libgl1 is needed by PyMuPDF's page rasteriser (the OCR path renders at 300 dpi);
# curl is used by the container healthchecks.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tesseract-ocr \
      tesseract-ocr-eng \
      libgl1 \
      curl \
 && rm -rf /var/lib/apt/lists/*

# uv, pinned. Installed from PyPI rather than copied from ghcr.io/astral-sh/uv, because ghcr.io pulls
# are denied in this build environment — see decision.md D-029.
ARG UV_VERSION=0.11.23
RUN pip install --no-cache-dir "uv==${UV_VERSION}"

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Dependency layer: changes only when the lockfile changes.
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Project layer.
COPY README.md ./
COPY src/ ./src/
COPY alembic.ini ./
COPY alembic/ ./alembic/
COPY config/ ./config/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# §10: PyMuPDF opens untrusted PDFs, so the parse stage must not run as root.
RUN useradd --create-home --uid 10001 regthreads \
 && mkdir -p /app/data \
 && chown -R regthreads:regthreads /app
USER regthreads

# fastembed caches its ONNX model here; the directory is a bind mount so the ~130 MB download survives
# a container rebuild (§1 embeddings).
ENV FASTEMBED_CACHE_PATH=/app/data/models

ENTRYPOINT ["regthreads"]
CMD ["--help"]
