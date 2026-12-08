"""FastAPI application for running NMDC agent pipelines in E2B sandboxes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from nmdc_metadata_suggestor_ai_tool.agent_service.config import (
    ResolvedSecrets,
    ServiceSettings,
    resolve_runtime_secrets,
)
from nmdc_metadata_suggestor_ai_tool.agent_service.routers.pipeline_routers import pipeline_router


def create_app(
    settings: ServiceSettings | None = None,
    secrets: ResolvedSecrets | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        cfg = settings or ServiceSettings()
        app.state.settings = cfg
        app.state.secrets = secrets or resolve_runtime_secrets(cfg)
        app.state.semaphore = asyncio.Semaphore(cfg.e2b_max_concurrent_sandboxes)
        yield

    application = FastAPI(title="NMDC Agent Sandbox Service", lifespan=lifespan)
    application.include_router(pipeline_router)

    @application.get("/healthz")
    async def healthz(request: Request) -> dict[str, str]:
        cfg: ServiceSettings = request.app.state.settings
        return {"status": "ok", "template": cfg.e2b_template}

    return application


app = create_app()
