FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app/backend

RUN groupadd --system --gid 10001 icpe && \
    useradd --system --uid 10001 --gid icpe --create-home icpe

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY scripts ./scripts

RUN uv sync --frozen --no-dev && \
    chown -R icpe:icpe /app/backend

USER icpe

EXPOSE 8000

CMD ["uv", "run", "--no-sync", "uvicorn", "icpe.main:app", "--host", "0.0.0.0", "--port", "8000"]
