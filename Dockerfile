FROM python:3.12-slim

# uv for fast, locked dependency installs
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# dependencies first for layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# application code
COPY ratio/ ratio/
COPY templates/ templates/
COPY migrations/ migrations/
COPY static/ static/
RUN uv sync --frozen --no-dev

# non-root user
RUN useradd --create-home --uid 1000 ratio && chown -R ratio:ratio /app
USER ratio

ENV PORT=8000
EXPOSE 8000

# migrations, then serve behind Render's proxy.
# --no-sync: everything is installed at build time; no runtime installs.
CMD ["sh", "-c", "uv run --no-sync python -m ratio.admin migrate && uv run --no-sync python -m uvicorn ratio.web:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
