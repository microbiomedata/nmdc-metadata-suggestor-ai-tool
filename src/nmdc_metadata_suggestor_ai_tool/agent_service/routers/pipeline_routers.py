"""Pipeline routes for running NMDC agents inside E2B sandboxes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from nmdc_metadata_suggestor_ai_tool.agent_service.models.jobs import (
    EnvTriadRequest,
    MapperRequest,
    MapperResponse,
    MetadataSuggestRequest,
    RecommendationRequest,
    SuggestResponse,
)
from nmdc_metadata_suggestor_ai_tool.agent_service.sandbox import (
    PipelineName,
    SandboxResult,
    run_in_sandbox,
)
from nmdc_metadata_suggestor_ai_tool.models.llm_output import LLMOutput
from nmdc_metadata_suggestor_ai_tool.models.metadata_mapper_output import MetadataMapperOutput

pipeline_router = APIRouter(prefix="/pipelines", tags=["pipelines"])


async def _run(
    request: Request,
    pipeline: PipelineName,
    payload: dict[str, Any],
    *,
    csv_files: list[tuple[str, bytes, str | None]] | None = None,
    session_id: str | None = None,
    timeout_seconds: int | None = None,
) -> SandboxResult:
    semaphore: asyncio.Semaphore = request.app.state.semaphore
    async with semaphore:
        res = await run_in_sandbox(
            pipeline,
            payload,
            settings=request.app.state.settings,
            secrets=request.app.state.secrets,
            csv_files=csv_files,
            session_id=session_id,
            timeout_seconds=timeout_seconds,
        )
    if res.error or res.output is None:
        raise HTTPException(status_code=502, detail=res.error or "Empty sandbox output")
    return res


@pipeline_router.post("/mapper", response_model=MapperResponse)
async def mapper_endpoint(req: MapperRequest, request: Request) -> MapperResponse:
    res = await _run(
        request,
        "mapper",
        {"mixs_extensions": req.mixs_extensions},
        csv_files=[(f.filename, f.content.encode("utf-8"), f.file_id) for f in req.files],
        session_id=req.session_id,
        timeout_seconds=req.timeout_seconds,
    )
    return MapperResponse(
        sandbox_id=res.sandbox_id,
        session_id=res.session_id,
        duration_seconds=res.duration_seconds,
        output=MetadataMapperOutput.model_validate(res.output),
    )


@pipeline_router.post("/env-triad", response_model=SuggestResponse)
async def env_triad_endpoint(req: EnvTriadRequest, request: Request) -> SuggestResponse:
    res = await _run(
        request,
        "env-triad",
        {
            "submission_object": req.submission_object,
            "sample_set_object": req.sample_set_object,
            "interface_names": req.interface_names,
            "max_tokens": req.max_tokens,
            "chunk_size": req.chunk_size,
        },
        session_id=req.session_id,
        timeout_seconds=req.timeout_seconds,
    )
    return SuggestResponse(
        sandbox_id=res.sandbox_id,
        session_id=res.session_id,
        duration_seconds=res.duration_seconds,
        output=LLMOutput.model_validate(res.output),
    )


@pipeline_router.post("/recommendation", response_model=SuggestResponse)
async def recommendation_endpoint(req: RecommendationRequest, request: Request) -> SuggestResponse:
    res = await _run(
        request,
        "recommendation",
        {
            "submission_object": req.submission_object,
            "sample_set_object": req.sample_set_object,
            "interface_name": req.interface_name,
            "max_tokens": req.max_tokens,
        },
        timeout_seconds=req.timeout_seconds,
    )
    return SuggestResponse(
        sandbox_id=res.sandbox_id,
        session_id=res.session_id,
        duration_seconds=res.duration_seconds,
        output=LLMOutput.model_validate(res.output),
    )


@pipeline_router.post("/agentic", response_model=SuggestResponse)
@pipeline_router.post(
    "/metadata-suggest",
    response_model=SuggestResponse,
    include_in_schema=False,
)
async def metadata_suggest_endpoint(
    req: MetadataSuggestRequest, request: Request
) -> SuggestResponse:
    res = await _run(
        request,
        "agentic",
        {
            "submission": req.submission,
            "sample_set": req.sample_set,
            "interface_names": req.interface_names,
        },
        session_id=req.session_id,
        timeout_seconds=req.timeout_seconds,
    )
    return SuggestResponse(
        sandbox_id=res.sandbox_id,
        session_id=res.session_id,
        duration_seconds=res.duration_seconds,
        output=LLMOutput.model_validate(res.output),
    )
