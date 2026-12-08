# Lightweight container for the FastAPI E2B orchestrator service.
#
# Unlike docker/e2b-agent-base.Dockerfile (which runs INSIDE E2B sandboxes and carries
# the 600MB ENVO SQLite cache + skills), this service only orchestrates E2B sandboxes
# over HTTP using runtime env vars.
#
# Build from the repo root:
#   docker build --platform linux/amd64 -f docker/agent-service.Dockerfile -t nmdc-agent-service:dev .

FROM python:3.12-slim

ENV UV_PROJECT_ENVIRONMENT=/opt/service/.venv \
    PATH=/opt/service/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --quiet --no-cache-dir uv \
    && useradd --create-home --uid 1000 appuser

WORKDIR /opt/service

COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project && rm -rf /root/.cache/uv

COPY src ./src
RUN uv sync --frozen --no-dev && rm -rf /root/.cache/uv \
    && chmod -R a+rX /opt/service

USER appuser
EXPOSE 8000

CMD ["uvicorn", "nmdc_metadata_suggestor_ai_tool.agent_service.app:app", "--host", "0.0.0.0", "--port", "8000"]
