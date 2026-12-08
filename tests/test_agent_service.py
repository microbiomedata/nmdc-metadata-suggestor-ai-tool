"""Unit tests for the E2B agent service, sandbox runner, worker, and env settings."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2b import CommandExitException
from fastapi.testclient import TestClient

from nmdc_metadata_suggestor_ai_tool.agent_service import (
    SandboxResult,
    ServiceSettings,
    build_allowed_hosts,
    create_app,
    resolve_runtime_secrets,
    run_in_sandbox,
    sandbox_worker,
)
from nmdc_metadata_suggestor_ai_tool.agent_service import sandbox as sandbox_mod
from nmdc_metadata_suggestor_ai_tool.agent_service.routers import pipeline_routers
from nmdc_metadata_suggestor_ai_tool.models.llm_output import LLMOutput, MetadataFieldSuggestion
from nmdc_metadata_suggestor_ai_tool.models.metadata_mapper_output import (
    MetadataMapperOutput,
    SourceFile,
)

FAKE_SA_JSON = json.dumps(
    {
        "type": "service_account",
        "project_id": "test-vertex-proj",
        "private_key_id": "k1",
        "client_email": "vertex@test-vertex-proj.iam.gserviceaccount.com",
    }
)


def _test_settings(**overrides: Any) -> ServiceSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "e2b_api_key": "e2b_test_key",
        "vertex_credentials_json": FAKE_SA_JSON,
    }
    defaults.update(overrides)
    return ServiceSettings(**defaults)


# ---------------------------------------------------------------------------
# 1. Config & env-var validation tests
# ---------------------------------------------------------------------------


def test_resolve_secrets_from_env_and_redacts_repr() -> None:
    settings = _test_settings(
        langfuse_public_key="pk-lf",
        langfuse_base_url="https://us.cloud.langfuse.com",
        langfuse_secret_key="sk-lf-secret",
    )
    secrets = resolve_runtime_secrets(settings)

    assert secrets.e2b_api_key == "e2b_test_key"
    assert secrets.vertex_project_id == "test-vertex-proj"
    assert secrets.vertex_sa_key_bytes == FAKE_SA_JSON.encode("utf-8")
    assert secrets.langfuse_secret_key == "sk-lf-secret"
    assert "e2b_test_key" not in repr(secrets)
    assert "private_key_id" not in repr(secrets)
    assert "sk-lf-secret" not in repr(secrets)


def test_resolve_secrets_from_credentials_file(tmp_path: Path) -> None:
    key_file = tmp_path / "vertex.json"
    key_file.write_text(FAKE_SA_JSON, encoding="utf-8")
    settings = _test_settings(vertex_credentials_json=None, GOOGLE_APPLICATION_CREDENTIALS=key_file)
    secrets = resolve_runtime_secrets(settings)
    assert secrets.vertex_project_id == "test-vertex-proj"


def test_resolve_secrets_rejects_missing_or_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="E2B_API_KEY"):
        resolve_runtime_secrets(_test_settings(e2b_api_key=None))

    with pytest.raises(ValueError, match="VERTEX_CREDENTIALS"):
        resolve_runtime_secrets(_test_settings(vertex_credentials_json=None))

    with pytest.raises(ValueError, match="service_account"):
        resolve_runtime_secrets(
            _test_settings(vertex_credentials_json='{"type": "authorized_user"}')
        )


# ---------------------------------------------------------------------------
# 2. Network allowlist tests
# ---------------------------------------------------------------------------


def test_build_allowed_hosts_minimal_vs_publication_pipelines() -> None:
    settings = _test_settings(
        langfuse_public_key="pk-lf",
        langfuse_base_url="https://10.138.0.10:3000",
    )
    assert build_allowed_hosts("mapper", settings) == ["*.googleapis.com", "10.138.0.10/32"]
    for pipeline in ("env-triad", "recommendation", "agentic"):
        hosts = build_allowed_hosts(pipeline, settings)
        assert "api.crossref.org" in hosts
        assert "*.ncbi.nlm.nih.gov" in hosts


# ---------------------------------------------------------------------------
# 3. Standalone sandbox_worker tests
# ---------------------------------------------------------------------------


def test_sandbox_worker_has_no_host_service_imports() -> None:
    source = Path(sandbox_worker.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden = {"fastapi", "uvicorn", "e2b", "agent_service"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not (set(alias.name.split(".")) & forbidden), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not (set(node.module.split(".")) & forbidden), node.module


def test_sandbox_worker_dispatches_all_three_pipelines(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_mapper(**kwargs: Any) -> tuple[MetadataMapperOutput, str]:
        return (
            MetadataMapperOutput(
                source_files=[SourceFile(file_id="phage", display_name="phage.csv")]
            ),
            "sess-mapper",
        )

    class FakeCM:
        def __init__(self, llm_client: Any, system_prompt: str) -> None:
            self.system_prompt = system_prompt

        async def agentic(
            self,
            session_id: str | None = None,
            message: str | None = None,
            interface_names: list[str] | None = None,
        ) -> tuple[LLMOutput, str]:
            return (
                LLMOutput(
                    metadata_fields=[
                        MetadataFieldSuggestion(
                            field_name="env_broad_scale",
                            value="terrestrial biome [ENVO:00000446]",
                            reason="test reason",
                        )
                    ]
                ),
                "sess-agentic",
            )

    def fake_env_triad(**kwargs: Any) -> LLMOutput:
        assert kwargs["submission_object"] == {"id": "sub-1"}
        assert kwargs["sample_set_object"]["sample_data"]
        return LLMOutput(metadata_fields=[])

    def fake_recommendation(**kwargs: Any) -> LLMOutput:
        assert kwargs["interface_name"] == "soil"
        return LLMOutput(metadata_fields=[])

    monkeypatch.setattr(sandbox_worker.mapper, "run_metadata_mapper_agentic", fake_mapper)
    monkeypatch.setattr(sandbox_worker.llm_client, "ConversationManager", FakeCM)
    monkeypatch.setattr(sandbox_worker, "get_env_triad_recommendation", fake_env_triad)
    monkeypatch.setattr(sandbox_worker, "run_recommendation_pipeline", fake_recommendation)

    mapper_res = asyncio.run(
        sandbox_worker.run_pipeline(
            {
                "pipeline": "mapper",
                "files": [{"file_id": "phage", "display_name": "phage.csv", "path": "/tmp/a.csv"}],
                "mixs_extensions": ["water"],
            }
        )
    )
    assert mapper_res["session_id"] == "sess-mapper"

    triad_res = asyncio.run(
        sandbox_worker.run_pipeline(
            {
                "pipeline": "env-triad",
                "submission_object": {"id": "sub-1"},
                "sample_set_object": {"sample_data": {"data": {"soil_data": []}}},
                "interface_names": ["soil"],
            }
        )
    )
    assert triad_res["session_id"] is None

    recommendation_res = asyncio.run(
        sandbox_worker.run_pipeline(
            {
                "pipeline": "recommendation",
                "submission_object": {"id": "sub-1"},
                "sample_set_object": {},
                "interface_name": "soil",
            }
        )
    )
    assert recommendation_res["session_id"] is None

    suggest_res = asyncio.run(
        sandbox_worker.run_pipeline({"pipeline": "agentic", "submission": {"id": "sub-1"}})
    )
    assert suggest_res["session_id"] == "sess-agentic"


# ---------------------------------------------------------------------------
# 4. run_in_sandbox lifecycle & kill-on-failure tests
# ---------------------------------------------------------------------------


def _make_fake_sandbox(
    result_payload: dict[str, Any] | None = None,
    fail_run: bool = False,
) -> MagicMock:
    sbx = MagicMock()
    sbx.sandbox_id = "sbx-12345678"
    written_files: dict[str, bytes | str] = {}

    async def write_file(path: str, data: bytes | str) -> None:
        written_files[path] = data

    async def read_file(path: str) -> str:
        if result_payload is None:
            raise FileNotFoundError(path)
        return json.dumps(result_payload)

    async def run_cmd(cmd: str, **kwargs: Any) -> Any:
        if fail_run and "worker.py run" in cmd:
            raise CommandExitException(stdout="", stderr="boom", exit_code=1, error="exit 1")
        return MagicMock(exit_code=0)

    sbx.written_files = written_files
    sbx.files.write = AsyncMock(side_effect=write_file)
    sbx.files.read = AsyncMock(side_effect=read_file)
    sbx.commands.run = AsyncMock(side_effect=run_cmd)
    sbx.kill = AsyncMock()
    return sbx


def test_run_in_sandbox_uploads_files_and_kills_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sbx = _make_fake_sandbox(
        result_payload={
            "session_id": "sess-1",
            "output": {"metadata_fields": []},
            "error": None,
            "seconds": 4.2,
            "raw": {"result_message": {"num_turns": 3}},
        }
    )
    monkeypatch.setattr(sandbox_mod.AsyncSandbox, "create", AsyncMock(return_value=fake_sbx))

    settings = _test_settings(e2b_api_url="http://10.138.0.4:3000")
    secrets = resolve_runtime_secrets(settings)

    res = asyncio.run(
        run_in_sandbox(
            "mapper",
            {"mixs_extensions": ["water"]},
            settings=settings,
            secrets=secrets,
            csv_files=[("../weird name!.csv", b"col1\nval1\n", None)],
        )
    )

    assert res.error is None
    assert res.sandbox_id == "sbx-12345678"
    assert "/home/user/run/inputs/0_weird_name_.csv" in fake_sbx.written_files
    assert "/home/user/run/gcp_credentials.json" in fake_sbx.written_files
    fake_sbx.kill.assert_awaited_once()


def test_run_in_sandbox_kills_sandbox_when_command_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_sbx = _make_fake_sandbox(result_payload=None, fail_run=True)
    monkeypatch.setattr(sandbox_mod.AsyncSandbox, "create", AsyncMock(return_value=fake_sbx))

    settings = _test_settings()
    res = asyncio.run(
        run_in_sandbox(
            "env-triad",
            {"samples": [{}]},
            settings=settings,
            secrets=resolve_runtime_secrets(settings),
        )
    )

    assert res.error is not None and "exited with code 1" in res.error
    fake_sbx.kill.assert_awaited_once()


# ---------------------------------------------------------------------------
# 5. FastAPI router tests (/healthz, /pipelines/*)
# ---------------------------------------------------------------------------


def test_fastapi_pipeline_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run_in_sandbox(pipeline: str, payload: dict[str, Any], **kw: Any) -> Any:
        if pipeline == "mapper":
            return SandboxResult(
                sandbox_id="sbx-map",
                session_id="sess-map",
                duration_seconds=5.0,
                error=None,
                output={"source_files": [{"file_id": "phage", "display_name": "phage.csv"}]},
            )
        return SandboxResult(
            sandbox_id="sbx-llm",
            session_id="sess-llm",
            duration_seconds=8.0,
            error=None,
            output={
                "metadata_fields": [
                    {
                        "field_name": "env_broad_scale",
                        "value": "forest biome [ENVO:01000174]",
                        "reason": "Sample from forest topsoil",
                    }
                ]
            },
        )

    monkeypatch.setattr(pipeline_routers, "run_in_sandbox", fake_run_in_sandbox)

    settings = _test_settings()
    app = create_app(settings=settings, secrets=resolve_runtime_secrets(settings))

    with TestClient(app) as client:
        assert client.get("/healthz").json()["status"] == "ok"

        triad = client.post(
            "/pipelines/env-triad",
            json={
                "submission_object": {"id": "sub-1"},
                "sample_set_object": {"sample_data": {"data": {"soil_data": []}}},
                "interface_names": ["soil"],
            },
        )
        assert triad.status_code == 200
        assert triad.json()["output"]["metadata_fields"][0]["field_name"] == "env_broad_scale"

        mapper = client.post(
            "/pipelines/mapper",
            json={
                "files": [{"filename": "phage.csv", "content": "col1\nval1\n"}],
                "mixs_extensions": ["water"],
            },
        )
        assert mapper.status_code == 200
        assert mapper.json()["output"]["source_files"][0]["file_id"] == "phage"

        recommendation = client.post(
            "/pipelines/recommendation",
            json={
                "submission_object": {"id": "sub-1"},
                "sample_set_object": {},
                "interface_name": "soil",
            },
        )
        assert recommendation.status_code == 200

        suggest = client.post("/pipelines/agentic", json={"submission": {"id": "sub-1"}})
        assert suggest.status_code == 200
        assert suggest.json()["sandbox_id"] == "sbx-llm"
