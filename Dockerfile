FROM python:3.13-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --extra otel --no-install-project
COPY README.md LICENSE ./
COPY openproject_mcp/ openproject_mcp/
RUN uv sync --locked --no-dev --extra otel --no-editable --no-cache

FROM python:3.13-slim-bookworm
LABEL org.opencontainers.image.source="https://github.com/kar-thik/openproject-mcp"
RUN useradd --uid 10001 --user-group --create-home --shell /usr/sbin/nologin mcp
COPY --from=builder /app/.venv /app/.venv
COPY scripts/container_health.py /app/health.py
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /home/mcp
USER 10001:10001
EXPOSE 8000
# Probe the protected route without credentials or an upstream request.
HEALTHCHECK --interval=30s --start-period=15s --timeout=5s --retries=3 \
    CMD ["python", "/app/health.py"]
CMD ["openproject-mcp", "--transport", "http", "--host", "0.0.0.0"]
