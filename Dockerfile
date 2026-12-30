# note: pinned by digest, a tag can be moved to another image
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS build
COPY --from=uv /uv /usr/local/bin/uv
# note: the cache keeps finished downloads, so a build that broke off does not start from zero
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_HTTP_TIMEOUT=300
WORKDIR /srv
COPY pyproject.toml uv.lock README.md ./
COPY packages/core/pyproject.toml packages/core/
COPY app/pyproject.toml app/
COPY observability/pyproject.toml observability/
# note: only what the app needs. no evals, no agent sdk, no dev tools
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --no-install-workspace
COPY packages packages
COPY app app
COPY observability observability
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --no-editable

FROM build AS build-ui
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-default-groups --group ui --no-editable

# note: the page. an image of its own, streamlit would double the size of the api
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS ui
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin desk
WORKDIR /srv
COPY --from=build-ui /srv/.venv .venv
# note: the shared code finds its folder by these files
COPY fixtures fixtures
ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER desk
EXPOSE 8501
HEALTHCHECK --interval=10s --timeout=5s --start-period=60s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4)"]
CMD ["python", "-m", "app.ui", "--host", "0.0.0.0"]

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin desk \
    && install -d -o desk -g desk -m 700 /var/lib/shipdesk/mcp_auth
WORKDIR /srv
COPY --from=build /srv/.venv .venv
COPY fixtures fixtures
COPY evals/reports evals/reports
COPY docs/benchmarks docs/benchmarks
ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER desk
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=60s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["python", "-m", "app.api.main", "--host", "0.0.0.0"]
