# syntax=docker/dockerfile:1

# 1. Compile the stylesheet and vendor HTMX.
FROM node:24-slim AS assets
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
COPY app/ /src/app/
RUN npm run build

# 2. Install the locked dependencies into a virtual environment.
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.8 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /srv
# Optional providers, e.g. --build-arg EXTRAS="--extra postgres --extra pinecone"
ARG EXTRAS=""
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project ${EXTRAS}

# 3. Runtime image: no compilers, no Node, no root.
FROM python:3.12-slim
RUN useradd --uid 10001 --create-home app && install -d -o app -g app -m 700 /data
WORKDIR /srv
COPY --from=build /srv/.venv ./.venv
COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY app/ ./app/
COPY --from=assets /src/app/static/ ./app/static/
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data DATABASE_URL=sqlite:////data/openrag.db CHROMA_PERSIST_DIR=/data/chroma
USER app
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
# Exactly one worker: see docs/ARCHITECTURE.md. Migrations are safe here for that reason.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 10"]
