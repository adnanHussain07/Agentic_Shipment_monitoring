# note: pinned by digest, a tag can be moved to another image
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /srv
COPY pyproject.toml uv.lock README.md ./
COPY packages/core/pyproject.toml packages/core/
COPY app/pyproject.toml app/
COPY observability/pyproject.toml observability/
# note: only what the app needs. no evals, no agent sdk, no dev tools
RUN uv sync --locked --no-default-groups --no-install-workspace
COPY packages packages
COPY app app
COPY observability observability
RUN uv sync --locked --no-default-groups --no-editable

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin desk \
    && install -d -o desk -g desk -m 700 /var/lib/shipdesk/mcp_auth
WORKDIR /srv
COPY --from=build /srv/.venv .venv
COPY fixtures fixtures
ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER desk
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=60s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["python", "-m", "app.api.main", "--host", "0.0.0.0"]
