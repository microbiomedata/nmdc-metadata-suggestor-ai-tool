"""Self-contained worker script executed INSIDE an E2B sandbox.

Uploaded to /home/user/run/worker.py by SandboxRunner and executed with
/opt/nmdc/.venv/bin/python from /opt/nmdc (where .claude/skills/ lives).

Keep imports strictly to Python stdlib + packages installed in /opt/nmdc/.venv.
Do NOT import anything from nmdc_metadata_suggestor_ai_tool.agent_service.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from nmdc_metadata_suggestor_ai_tool import llm_client, tracing
from nmdc_metadata_suggestor_ai_tool.env_triad_recommendation import (
    get_env_triad_recommendation,
)
from nmdc_metadata_suggestor_ai_tool.metadata_mapper import pipeline as mapper
from nmdc_metadata_suggestor_ai_tool.models.metadata_mapper_output import SourceFile
from nmdc_metadata_suggestor_ai_tool.recommendation_pipeline import (
    run_recommendation_pipeline,
)
from nmdc_metadata_suggestor_ai_tool.system_prompt import system_prompt

SYSTEM_CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
HEARTBEAT_S = 30
PREFLIGHT = (
    "command -v python3 && python3 -c "
    "'from nmdc_metadata_suggestor_ai_tool.envo import get_envo; get_envo(); "
    'print("preflight ok: package + ENVO cache")\''
)


def gcp_client() -> llm_client.LLMClient:
    """Skip LLMClient.__init__ (which eagerly builds a Gemini client the agent never uses)."""
    client = llm_client.LLMClient.__new__(llm_client.LLMClient)
    client.access_provider = "gcp"
    client.model = llm_client.DEFAULT_CLAUDE_MODEL
    return client


async def run_pipeline(req: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one of the 3 agentic pipelines inside the sandbox."""
    pipeline: str = req["pipeline"]
    session_id: str | None = req.get("session_id")

    if pipeline == "mapper":
        csv_files = [
            (SourceFile(file_id=f["file_id"], display_name=f["display_name"]), Path(f["path"]))
            for f in req["files"]
        ]
        mapper_out, out_session = await mapper.run_metadata_mapper_agentic(
            llm_client=gcp_client(),
            csv_files=csv_files,
            mixs_extensions=req["mixs_extensions"],
            session_id=session_id,
        )
        return {"session_id": out_session, "output": mapper_out.model_dump(mode="json")}

    if pipeline == "env-triad":
        triad_out = get_env_triad_recommendation(
            llm_client=gcp_client(),
            submission_object=req["submission_object"],
            sample_set_object=req["sample_set_object"],
            interface_names=req["interface_names"],
            max_tokens=req.get("max_tokens"),
            chunk_size=req.get("chunk_size", 50),
        )
        return {"session_id": None, "output": triad_out.model_dump(mode="json")}

    if pipeline == "recommendation":
        recommendation_out = run_recommendation_pipeline(
            submission_object=req["submission_object"],
            sample_set_object=req["sample_set_object"],
            llm_client=gcp_client(),
            interface_name=req.get("interface_name"),
            max_tokens=req.get("max_tokens"),
        )
        return {"session_id": None, "output": recommendation_out.model_dump(mode="json")}

    if pipeline == "agentic":
        suggest_body: dict[str, Any] = {"submission": req["submission"]}
        if req.get("sample_set") is not None:
            suggest_body["sample_set"] = req["sample_set"]
        cm = llm_client.ConversationManager(llm_client=gcp_client(), system_prompt=system_prompt)
        suggest_out, out_session = await cm.agentic(
            session_id=session_id,
            message=str(suggest_body),
            interface_names=req.get("interface_names"),
        )
        dumped = (
            suggest_out.model_dump(mode="json")
            if hasattr(suggest_out, "model_dump")
            else suggest_out
        )
        return {"session_id": out_session, "output": dumped}

    raise ValueError(f"Unknown pipeline: {pipeline!r}")


def probe_langfuse() -> int:
    """Verify the sandbox can reach Langfuse before spending model tokens."""
    base = os.environ["LANGFUSE_BASE_URL"].rstrip("/")
    host = urlparse(base).hostname or ""
    unverified = ssl.create_default_context()
    unverified.check_hostname = False
    unverified.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, 443), timeout=10) as sock:
            with unverified.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
        if der:
            issuer = subprocess.run(
                ["openssl", "x509", "-noout", "-issuer"],
                input=ssl.DER_cert_to_PEM_cert(der),
                capture_output=True,
                text=True,
            ).stdout.strip()
            print(f"langfuse probe: {host} cert {issuer}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"langfuse probe: could not read {host} cert: {exc!r}", flush=True)

    ok = False
    for label, bundle in (("default", True), ("system", SYSTEM_CA_BUNDLE)):
        try:
            resp = requests.get(f"{base}/api/public/health", timeout=15, verify=bundle)
            print(f"langfuse probe: {label} bundle -> HTTP {resp.status_code}", flush=True)
            ok = ok or resp.ok
        except Exception as exc:  # noqa: BLE001
            print(f"langfuse probe: {label} bundle -> {type(exc).__name__}: {exc}", flush=True)
    return 0 if ok else 1


def _install_sandbox_runtime(raw: dict[str, Any]) -> None:
    """Prepend venv to PATH and stream agent turns/tool results to stdout."""
    os.environ["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    started = time.time()
    last_event = [started]

    def say(line: str) -> None:
        last_event[0] = time.time()
        print(f"{time.time() - started:6.0f}s {line}", flush=True)

    def show_and_trace(content: Any) -> None:
        for block in content if isinstance(content, list) else [content]:
            if isinstance(block, str):
                say(f"agent: {block[:400]}")
            elif getattr(block, "text", None):
                say(f"agent: {block.text[:400]}")
            elif hasattr(block, "name") and hasattr(block, "input"):
                say(f"tool  {block.name}: {json.dumps(block.input)[:400]}")
        tracing.log_assistant_message(content)

    def watch(query_fn: Any) -> Any:
        async def watched(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            async for event in query_fn(*args, **kwargs):
                if isinstance(event, AssistantMessage):
                    for block in event.content or []:
                        if isinstance(block, ToolUseBlock) and block.name == "StructuredOutput":
                            raw["structured_output_calls"].append(block.input)
                elif isinstance(event, ResultMessage):
                    raw["result_message"] = {
                        "structured_output": event.structured_output,
                        "permission_denials": event.permission_denials,
                        "num_turns": event.num_turns,
                        "total_cost_usd": event.total_cost_usd,
                        "is_error": event.is_error,
                    }
                if isinstance(event, UserMessage) and isinstance(event.content, list):
                    for block in event.content:
                        if isinstance(block, ToolResultBlock):
                            text = block.content
                            if isinstance(text, list):
                                text = " ".join(str(p.get("text", p)) for p in text)
                            flat = " ".join(str(text or "").split())[:300]
                            say(f"  -> {'ERROR' if block.is_error else 'ok'}: {flat}")
                yield event

        return watched

    def heartbeat() -> None:
        while True:
            time.sleep(HEARTBEAT_S)
            idle = time.time() - last_event[0]
            if idle >= HEARTBEAT_S:
                print(
                    f"{time.time() - started:6.0f}s ... waiting on model ({idle:.0f}s quiet)",
                    flush=True,
                )

    llm_client.log_assistant_message = show_and_trace
    mapper.log_assistant_message = show_and_trace
    llm_client.query = watch(llm_client.query)
    mapper.query = watch(mapper.query)
    threading.Thread(target=heartbeat, daemon=True).start()


def main() -> None:
    os.environ["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    cmd = sys.argv[1]
    if cmd == "probe-langfuse":
        sys.exit(probe_langfuse())
    if cmd == "preflight":
        sys.exit(subprocess.run(["bash", "-c", PREFLIGHT]).returncode)
    if cmd != "run":
        sys.exit(f"Unknown command: {cmd!r}")

    req_path, out_path = Path(sys.argv[2]), Path(sys.argv[3])
    req: dict[str, Any] = json.loads(req_path.read_text(encoding="utf-8"))
    pipeline: str = req["pipeline"]

    raw: dict[str, Any] = {"structured_output_calls": [], "result_message": None}
    _install_sandbox_runtime(raw)

    t0 = time.time()
    payload: dict[str, Any] = {"session_id": None, "output": None, "error": None}
    try:
        with tracing.propagate_attributes(
            tags=["e2b", pipeline],
            metadata={"sandbox_id": os.environ.get("NMDC_E2B_SANDBOX_ID", "")},
        ):
            payload.update(asyncio.run(run_pipeline(req)))
    except Exception as exc:
        payload["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        payload["seconds"] = round(time.time() - t0, 1)
        payload["raw"] = raw
        out_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        tracing.flush()


if __name__ == "__main__":
    main()
