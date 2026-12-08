"""E2B sandbox execution for NMDC agentic pipelines."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from e2b import AsyncSandbox, CommandExitException
from e2b.sandbox.network import ALL_TRAFFIC

from nmdc_metadata_suggestor_ai_tool import constants
from nmdc_metadata_suggestor_ai_tool.agent_service import sandbox_worker
from nmdc_metadata_suggestor_ai_tool.agent_service.config import ResolvedSecrets, ServiceSettings

logger = logging.getLogger(__name__)

PipelineName = Literal["mapper", "env-triad", "recommendation", "agentic"]

APP_DIR = "/opt/nmdc"
TEMPLATE_VENV = "/opt/nmdc/.venv"
REMOTE_DIR = "/home/user/run"

_PUBLICATION_API_URLS = (
    constants.DOI_RESOLVER_URL,
    constants.CROSSREF_API_URL,
    constants.DATACITE_API_URL,
    constants.OPENALEX_API_URL,
    constants.OSTI_API_URL,
    constants.EUROPEPMC_REST_URL,
    constants.DRYAD_API_URL,
    constants.PUBMED_ID_CONVERTER,
    constants.PUBMED_EFETCH,
    constants.EDI_DOI_API,
    constants.EMSL_PROJECTS_API,
    constants.ESS_DIVE_API,
    constants.DATAONE_CN_SOLR_API,
    constants.FIGSHARE_API,
    constants.JGI_SEARCH_API,
    constants.KBASE_SEARCH_API,
    constants.PROXI_DATASETS_API,
    constants.CYVERSE_METADATA_API,
    constants.CYVERSE_DATACOMMONS_API,
    constants.ZENODO_API,
)
_PUBLICATION_WILDCARDS = (
    "*.doi.org",
    "*.ncbi.nlm.nih.gov",
    "*.figshare.com",
    "*.zenodo.org",
    "*.cyverse.org",
    "*.osti.gov",
)


def _format_allow_host(host: str) -> str:
    try:
        ipaddress.ip_address(host)
        return f"{host}/32"
    except ValueError:
        return host


def build_allowed_hosts(pipeline: PipelineName, settings: ServiceSettings) -> list[str]:
    """Return the E2B outbound allowlist for a pipeline."""
    hosts: list[str] = ["*.googleapis.com"]
    if settings.langfuse_base_url and settings.langfuse_public_key:
        lf_host = urlparse(settings.langfuse_base_url).hostname
        if lf_host:
            hosts.append(_format_allow_host(lf_host))
    if pipeline in {"env-triad", "recommendation", "agentic"}:
        for url in _PUBLICATION_API_URLS:
            host = urlparse(url).hostname
            if host:
                hosts.append(host)
        hosts.extend(_PUBLICATION_WILDCARDS)
    hosts.extend(_format_allow_host(h) for h in settings.e2b_extra_allowed_hosts)
    return list(dict.fromkeys(hosts))


def _build_agent_env(
    sandbox_id: str, settings: ServiceSettings, secrets: ResolvedSecrets
) -> dict[str, str]:
    env = {
        "CLAUDE_CODE_USE_VERTEX": "1",
        "ANTHROPIC_VERTEX_PROJECT_ID": secrets.vertex_project_id,
        "CLOUD_ML_REGION": settings.cloud_ml_region,
        "GOOGLE_APPLICATION_CREDENTIALS": f"{REMOTE_DIR}/gcp_credentials.json",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "UV_NO_SYNC": "1",
        "UV_FROZEN": "1",
        "PYSTOW_HOME": f"{APP_DIR}/data",
        "UV_PROJECT_ENVIRONMENT": TEMPLATE_VENV,
        "NMDC_E2B_SANDBOX_ID": sandbox_id,
    }
    if settings.langfuse_public_key and settings.langfuse_base_url and secrets.langfuse_secret_key:
        env.update(
            {
                "LANGFUSE_PUBLIC_KEY": settings.langfuse_public_key,
                "LANGFUSE_SECRET_KEY": secrets.langfuse_secret_key,
                "LANGFUSE_BASE_URL": settings.langfuse_base_url.rstrip("/"),
                "LANGFUSE_TRACING_ENVIRONMENT": settings.langfuse_tracing_environment,
            }
        )
    return env


@dataclass
class SandboxResult:
    sandbox_id: str
    session_id: str | None
    output: Any
    error: str | None
    duration_seconds: float
    num_turns: int | None = None
    total_cost_usd: float | None = None
    permission_denials: list[Any] = field(default_factory=list)


async def run_in_sandbox(
    pipeline: PipelineName,
    payload: dict[str, Any],
    *,
    settings: ServiceSettings,
    secrets: ResolvedSecrets,
    csv_files: list[tuple[str, bytes, str | None]] | None = None,
    session_id: str | None = None,
    timeout_seconds: int | None = None,
    local_wheel: tuple[str, bytes] | None = None,
    on_log: Callable[[str, str], None] | None = None,
) -> SandboxResult:
    """Boot a fresh E2B sandbox, run `pipeline`, return the result, and always kill the sandbox."""

    def emit(sid: str, msg: str) -> None:
        if on_log:
            on_log(sid, msg)
        else:
            logger.info("[%s] %s", sid[:8], msg)

    timeout = timeout_seconds or settings.e2b_sandbox_timeout
    allow_out = build_allowed_hosts(pipeline, settings)
    api_opts: dict[str, Any] = {"api_key": secrets.e2b_api_key}
    if settings.e2b_api_url:
        api_opts["api_url"] = settings.e2b_api_url
    if settings.e2b_domain:
        api_opts["domain"] = settings.e2b_domain
    if settings.e2b_sandbox_url:
        api_opts["sandbox_url"] = settings.e2b_sandbox_url

    start = time.time()
    sandbox = await AsyncSandbox.create(
        template=settings.e2b_template,
        timeout=timeout,
        metadata={"purpose": "nmdc-agent-service", "pipeline": pipeline},
        network={"allow_out": allow_out, "deny_out": [ALL_TRAFFIC]},
        **api_opts,
    )
    sid = sandbox.sandbox_id
    agent_env = _build_agent_env(sid, settings, secrets)
    emit(sid, f"sandbox {sid} created from {settings.e2b_template}")

    worker_result: dict[str, Any] | None = None
    cmd_error: str | None = None
    try:
        worker_req: dict[str, Any] = {
            "pipeline": pipeline,
            "session_id": session_id,
            **payload,
        }
        if csv_files:
            files_meta: list[dict[str, str]] = []
            for idx, (filename, content, file_id) in enumerate(csv_files):
                safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)
                remote_csv = f"{REMOTE_DIR}/inputs/{idx}_{safe_name}"
                await sandbox.files.write(remote_csv, content)
                files_meta.append(
                    {
                        "file_id": file_id or Path(safe_name).stem or f"file_{idx}",
                        "display_name": Path(filename).name,
                        "path": remote_csv,
                    }
                )
            worker_req["files"] = files_meta

        worker_src = Path(sandbox_worker.__file__).read_text(encoding="utf-8")
        await sandbox.files.write(f"{REMOTE_DIR}/worker.py", worker_src)
        await sandbox.files.write(f"{REMOTE_DIR}/request.json", json.dumps(worker_req))
        await sandbox.files.write(f"{REMOTE_DIR}/gcp_credentials.json", secrets.vertex_sa_key_bytes)
        await sandbox.commands.run(f"chmod 600 {REMOTE_DIR}/gcp_credentials.json")

        if local_wheel is not None:
            wheel_name, wheel_bytes = local_wheel
            emit(sid, f"installing local wheel {wheel_name} ...")
            await sandbox.files.write(f"{REMOTE_DIR}/{wheel_name}", wheel_bytes)
            await sandbox.commands.run(
                f"uv pip install --quiet --no-deps --reinstall "
                f"--python {TEMPLATE_VENV} {REMOTE_DIR}/{wheel_name}",
                user="root",
                timeout=120,
                on_stderr=lambda s: emit(sid, s),
            )

        if "LANGFUSE_BASE_URL" in agent_env:
            await sandbox.commands.run(
                f"{TEMPLATE_VENV}/bin/python {REMOTE_DIR}/worker.py probe-langfuse",
                envs=agent_env,
                timeout=60,
                on_stdout=lambda s: emit(sid, s),
                on_stderr=lambda s: emit(sid, s),
            )

        await sandbox.commands.run(
            f"{TEMPLATE_VENV}/bin/python {REMOTE_DIR}/worker.py preflight",
            cwd=APP_DIR,
            envs=agent_env,
            timeout=120,
            on_stdout=lambda s: emit(sid, s),
            on_stderr=lambda s: emit(sid, s),
        )
        emit(sid, f"ready in {time.time() - start:.1f}s; starting agent ...")

        await sandbox.commands.run(
            f"{TEMPLATE_VENV}/bin/python {REMOTE_DIR}/worker.py run "
            f"{REMOTE_DIR}/request.json {REMOTE_DIR}/result.json",
            cwd=APP_DIR,
            envs=agent_env,
            timeout=timeout,
            on_stdout=lambda s: emit(sid, s),
            on_stderr=lambda s: emit(sid, s),
        )
    except CommandExitException as exc:
        cmd_error = f"sandbox command exited with code {exc.exit_code}"
        emit(sid, cmd_error)
    finally:
        try:
            raw_json = await sandbox.files.read(f"{REMOTE_DIR}/result.json")
            worker_result = json.loads(raw_json)
        except Exception:  # noqa: BLE001
            emit(sid, "no result.json to fetch")
        try:
            await asyncio.shield(sandbox.kill())
        except Exception:  # noqa: BLE001
            logger.warning("Failed to kill sandbox %s cleanly", sid, exc_info=True)
        emit(sid, f"sandbox killed; total {time.time() - start:.1f}s")

    total_seconds = round(time.time() - start, 1)
    if not worker_result:
        return SandboxResult(
            sandbox_id=sid,
            session_id=None,
            output=None,
            error=cmd_error or "Sandbox produced no result.json",
            duration_seconds=total_seconds,
        )

    raw_info: dict[str, Any] = worker_result.get("raw") or {}
    result_msg: dict[str, Any] = raw_info.get("result_message") or {}
    return SandboxResult(
        sandbox_id=sid,
        session_id=worker_result.get("session_id"),
        output=worker_result.get("output"),
        error=worker_result.get("error") or cmd_error,
        duration_seconds=float(worker_result.get("seconds") or total_seconds),
        num_turns=result_msg.get("num_turns"),
        total_cost_usd=result_msg.get("total_cost_usd"),
        permission_denials=result_msg.get("permission_denials") or [],
    )
