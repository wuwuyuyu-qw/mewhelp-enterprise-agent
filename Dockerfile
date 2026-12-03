ARG JOB_TOOLS_IMAGE=ghcr.io/astral-sh/uv:python3.12-trixie-slim
FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim AS api
# The uv Python base already includes uv; avoid a second floating tool download.
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-group ml --no-install-project --no-cache \
    && .venv/bin/python -c "import uvicorn; from importlib.metadata import version; assert callable(uvicorn.run); assert version('uvicorn'); print('Uvicorn OK:', version('uvicorn'))"
COPY app/ ./app/
COPY data/agent_fixtures/ ./data/agent_fixtures/
COPY data/policies/ ./data/policies/
COPY Makefile ./
COPY scripts/ ./scripts/
COPY sql/ ./sql/
COPY mcp_servers/ ./mcp_servers/

EXPOSE 8000
CMD ["/app/.venv/bin/python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

FROM api AS demo
ENV PATH="/app/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1
COPY tests/__init__.py ./tests/__init__.py
COPY tests/enterprise/lab_model.py ./tests/enterprise/lab_model.py
COPY tests/phase2d/provider.py ./tests/phase2d/provider.py
COPY demo/ ./demo/
CMD ["python", "-m", "demo.runtime", "a"]

FROM ${JOB_TOOLS_IMAGE} AS job-tools
RUN command -v make || (apt-get update && apt-get install -y --no-install-recommends make \
    && rm -rf /var/lib/apt/lists/*)

FROM api AS jobs
COPY --from=job-tools /usr/bin/make /usr/bin/make
ENV PATH="/app/.venv/bin:${PATH}" UV_NO_SYNC=1 UV_OFFLINE=1 PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1 UV_CACHE_DIR=/tmp/uv-cache
CMD ["/app/.venv/bin/celery", "-A", "app.core.job_worker:celery_app", "worker", "-Q", "mewhelp_jobs", "--concurrency=1", "--loglevel=INFO"]

FROM jobs AS agentops-test
RUN UV_OFFLINE=0 uv sync --locked --group dev --no-install-project --no-cache
COPY tests/ ./tests/
CMD ["/app/.venv/bin/python", "scripts/check_agentops.py", "--integration"]

# Preserve the existing default application image when no --target is supplied.
FROM api AS default
