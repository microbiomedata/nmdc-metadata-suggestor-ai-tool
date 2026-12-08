"""CLI wrapper around `nmdc_metadata_suggestor_ai_tool.agent_service.run_in_sandbox`.

Runs `mapper`, `env-triad`, `recommendation`, or `agentic` inside a fresh E2B sandbox, streams
the agent's turns here, writes the result JSON to `workspace/e2b-demo/`, and kills the
sandbox.

    uv run python scripts/e2b_agent_demo.py mapper
    uv run python scripts/e2b_agent_demo.py env-triad --langfuse
    uv run python scripts/e2b_agent_demo.py agentic --gcp-credentials ~/keys/vertex.json
    uv run python scripts/e2b_agent_demo.py mapper --local-wheel
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from e2b_demo import OUT_DIR, REPO, build_wheel, log

from nmdc_metadata_suggestor_ai_tool.agent_service import (
    PipelineName,
    ServiceSettings,
    resolve_runtime_secrets,
    run_in_sandbox,
)

FIXTURES = REPO / "tests" / "fixtures"
PIPELINES: tuple[PipelineName, ...] = ("env-triad", "mapper", "recommendation", "agentic")


def _load_fixture_inputs(
    pipeline: PipelineName,
) -> tuple[dict[str, Any], list[tuple[str, bytes, str | None]] | None]:
    if pipeline == "mapper":
        csv_path = FIXTURES / "PRJEB13831_Phage_metadata.csv"
        return {"mixs_extensions": ["water"]}, [(csv_path.name, csv_path.read_bytes(), "phage")]
    if pipeline == "env-triad":
        submission = json.loads(
            (FIXTURES / "submission_response_multiple_sample_sets.json").read_text(encoding="utf-8")
        )
        sample_set = json.loads((FIXTURES / "submission_sample_set.json").read_text())
        return {
            "submission_object": submission,
            "sample_set_object": sample_set,
            "interface_names": ["soil"],
        }, None
    submission = json.loads(
        (FIXTURES / "submission_cc_by_publication.json").read_text(encoding="utf-8")
    )
    sample_set = json.loads((FIXTURES / "submission_sample_set.json").read_text(encoding="utf-8"))
    if pipeline == "recommendation":
        return {
            "submission_object": submission,
            "sample_set_object": sample_set,
            "interface_name": "soil",
        }, None
    return {"submission": submission, "sample_set": sample_set, "interface_names": ["soil"]}, None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pipeline", choices=PIPELINES)
    parser.add_argument(
        "--gcp-credentials",
        type=Path,
        default=None,
        help=(
            "Vertex SA JSON file (default: $GOOGLE_APPLICATION_CREDENTIALS / "
            "$VERTEX_CREDENTIALS_JSON)"
        ),
    )
    parser.add_argument(
        "--template",
        default=None,
        help="E2B template name[:tag] (default: $E2B_TEMPLATE or nmdc-agent:dev)",
    )
    parser.add_argument(
        "--local-wheel",
        action="store_true",
        help="build and install a fresh wheel over the template venv (for local dev)",
    )
    parser.add_argument("--timeout", type=int, default=900, help="sandbox lifetime (s)")
    parser.add_argument("--langfuse", action="store_true", help="enable Langfuse tracing")
    args = parser.parse_args()

    settings = ServiceSettings()
    if args.template:
        settings.e2b_template = args.template
    if args.gcp_credentials:
        settings.GOOGLE_APPLICATION_CREDENTIALS = args.gcp_credentials
    if not args.langfuse:
        settings.langfuse_public_key = None
        settings.langfuse_base_url = None
    elif not (settings.langfuse_public_key and settings.langfuse_base_url):
        sys.exit("--langfuse requires LANGFUSE_PUBLIC_KEY and LANGFUSE_BASE_URL.")

    secrets = resolve_runtime_secrets(settings)

    local_wheel: tuple[str, bytes] | None = None
    if args.local_wheel:
        t0 = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            wheel = build_wheel(Path(tmp))
            local_wheel = (wheel.name, wheel.read_bytes())
        print(f"built {local_wheel[0]} in {time.time() - t0:.1f}s", flush=True)

    payload, csv_files = _load_fixture_inputs(args.pipeline)
    result = asyncio.run(
        run_in_sandbox(
            args.pipeline,
            payload,
            settings=settings,
            secrets=secrets,
            csv_files=csv_files,
            timeout_seconds=args.timeout,
            local_wheel=local_wheel,
            on_log=log,
        )
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUT_DIR / f"{args.pipeline}-{result.sandbox_id}.json"
    out_file.write_text(json.dumps(asdict(result), indent=2, default=str), encoding="utf-8")
    print(f"saved {out_file.relative_to(REPO)}")
    if result.error:
        sys.exit(f"failed: {result.error}")


if __name__ == "__main__":
    main()
