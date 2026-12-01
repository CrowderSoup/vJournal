FROM python:3.13.16-slim-bookworm AS build

# uv from PyPI rather than its ghcr image.
RUN pip install --no-cache-dir uv==0.12.24
ENV UV_NO_CACHE=1 UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project
# The embedding model for semantic search (apps/files/embedding.py), in the
# image so the app never downloads it. Before the source, so a code change
# doesn't fetch it again.
ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
# Without huggingface_hub's cache of the repo's file listing, which it
# writes 0600 (unreadable by the app's user) and offline doesn't need.
RUN .venv/bin/python -c "from fastembed import TextEmbedding; TextEmbedding('$EMBEDDING_MODEL', cache_dir='/app/models')" \
    && rm -rf /app/models/*/trees
COPY . .
RUN .venv/bin/python manage.py collectstatic --noinput


FROM python:3.13.16-slim-bookworm

ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    EMBEDDING_MODEL=$EMBEDDING_MODEL \
    EMBEDDING_CACHE_DIR=/app/models \
    HF_HUB_OFFLINE=1
WORKDIR /app
COPY --from=build /app /app

# The app never writes under /app, so its files stay root-owned and the
# process runs unprivileged.
RUN useradd --system --no-create-home app
USER app

EXPOSE 8000
# Migrations run on boot, as in vTodo. One ASGI app serves the site and /mcp.
CMD ["sh", "-c", "python manage.py migrate --noinput && exec uvicorn config.asgi:application --host 0.0.0.0 --port 8000 --workers ${WEB_WORKERS:-1} --proxy-headers --forwarded-allow-ips '*'"]
