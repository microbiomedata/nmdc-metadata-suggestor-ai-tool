"""Environment-variable settings resolver for the E2B agent service."""

from __future__ import annotations

import json

from nmdc_metadata_suggestor_ai_tool.agent_service.models.settings import (
    ResolvedSecrets,
    ServiceSettings,
)

__all__ = ["ResolvedSecrets", "ServiceSettings", "resolve_runtime_secrets"]


def resolve_runtime_secrets(settings: ServiceSettings) -> ResolvedSecrets:
    """Validate E2B, Vertex SA, and optional Langfuse credentials from env settings."""
    e2b_key = settings.e2b_api_key.get_secret_value().strip() if settings.e2b_api_key else ""
    if not e2b_key:
        raise ValueError("E2B_API_KEY must be set.")

    if settings.vertex_credentials_json and settings.vertex_credentials_json.get_secret_value():
        vertex_bytes = settings.vertex_credentials_json.get_secret_value().encode("utf-8")
    elif settings.GOOGLE_APPLICATION_CREDENTIALS:
        vertex_bytes = settings.GOOGLE_APPLICATION_CREDENTIALS.expanduser().read_bytes()
    else:
        raise ValueError("Set GOOGLE_APPLICATION_CREDENTIALS or VERTEX_CREDENTIALS_JSON.")

    try:
        key_doc = json.loads(vertex_bytes)
    except json.JSONDecodeError as exc:
        raise ValueError("Vertex credentials payload is not valid JSON.") from exc
    if not isinstance(key_doc, dict) or key_doc.get("type") != "service_account":
        raise ValueError("Vertex credentials JSON must have type='service_account'.")

    project = settings.vertex_project_id or str(key_doc.get("project_id") or "").strip()
    if not project:
        raise ValueError("No Vertex project: set VERTEX_PROJECT_ID or include project_id in key.")

    langfuse_secret: str | None = None
    if settings.langfuse_public_key and settings.langfuse_base_url and settings.langfuse_secret_key:
        langfuse_secret = settings.langfuse_secret_key.get_secret_value().strip() or None

    return ResolvedSecrets(
        e2b_api_key=e2b_key,
        vertex_sa_key_bytes=vertex_bytes,
        vertex_project_id=project,
        langfuse_secret_key=langfuse_secret,
    )
