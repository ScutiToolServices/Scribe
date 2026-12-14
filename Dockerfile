# syntax=docker/dockerfile:1
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH="/opt/venv/bin:$PATH" SERVICE_DATA_DIR=/data SERVICE_HOST=0.0.0.0 SERVICE_PORT=29401
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
ARG BUILTIN=1
ARG VOICE=0
RUN set -e; \
  EXTRA_ARGS="--extra service"; \
  [ "$BUILTIN" = "1" ] && EXTRA_ARGS="$EXTRA_ARGS --extra builtin"; \
  [ "$VOICE" = "1" ] && EXTRA_ARGS="$EXTRA_ARGS --extra voice"; \
  uv sync --frozen --no-dev --no-cache --no-install-project $EXTRA_ARGS
COPY src ./src
RUN set -e; \
  EXTRA_ARGS="--extra service"; \
  [ "$BUILTIN" = "1" ] && EXTRA_ARGS="$EXTRA_ARGS --extra builtin"; \
  [ "$VOICE" = "1" ] && EXTRA_ARGS="$EXTRA_ARGS --extra voice"; \
  uv sync --frozen --no-dev --no-cache --no-editable $EXTRA_ARGS

EXPOSE 29401
# No weights in the image: the admin page's Download button puts the built-in Whisper model into /data.
CMD ["python", "-m", "scuti_scribe.service"]
