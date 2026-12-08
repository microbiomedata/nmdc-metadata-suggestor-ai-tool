# Agent Sandbox Deployment (E2B)

## Known issue: Embed template builds run out of disk space

On our self-hosted E2B (Embed), every template build step runs on a disk of about **800MB**. Our Python dependencies don't fit:

| | Size |
|---|---|
| Build disk | ~802MB |
| Already used (Python base image, apt packages, uv) | ~325MB |
| **Left for dependencies** | **~475MB** |
| Dependencies need | ~611MB |

The install fails with `No space left on device` while copying the Claude CLI that ships inside `claude-agent-sdk`. That package isn't the cause: installing it alone works. All the dependencies together are just too big for the space left.

### What didn't help

- **`min_free_disk_mb`**: only adds space *after* the build finishes, not during the build steps.
- **Raising the team's disk limit** in the E2B database: build steps don't use it.
- **Putting uv's cache in `/tmp`, or hardlinking**: these lower peak usage, but one copy of the dependencies still doesn't fit.

### Embed vs. E2B cloud

On E2B's cloud, the same template gets past the install step, so the disk limit is specific to Embed. We've reported it to the E2B team.

### Workaround

Build a Docker image with the dependencies already installed, then make the E2B template from that image. E2B sizes the disk to fit the image, so the limit doesn't apply.

```bash
docker build --platform linux/amd64 -f docker/e2b-agent-base.Dockerfile -t IMAGE .
docker push IMAGE
uv run --extra e2b python scripts/e2b_template.py --image IMAGE
```

See [Maintaining the Docker image workflow](#maintaining-the-docker-image-workflow) for the full process.

For dev/POC runs, rebuild and re-tag the template whenever code, skills, or dependencies change so sandboxes run directly from `/opt/nmdc/.venv` without building or installing a wheel on startup. For quick local iteration on `src/`, pass `--local-wheel` to `scripts/e2b_agent_demo.py` to overlay a fresh wheel without rebuilding the template.

## Maintaining the Docker image workflow

### How it fits together

- **Base image:** built from [docker/e2b-agent-base.Dockerfile](../docker/e2b-agent-base.Dockerfile) on the Embed VM. It contains Python, the locked dependencies, the package, `.claude/skills/`, the bundled Claude CLI, and a warm ENVO cache.
- **Registry:** a private `registry:2` container on the Embed VM, at `<VM_IP>:5000` (currently `10.138.0.4:5000`). It's only reachable inside the GCP network, so the image never leaves the VM. We don't use Artifact Registry because we don't have permissions for it.
- **E2B template:** `nmdc-agent`, built and tagged by [scripts/e2b_template.py](../scripts/e2b_template.py) (wrapped by [scripts/deploy_e2b_dev.sh](../scripts/deploy_e2b_dev.sh)). Each deploy tags the template with both an immutable version (`v<pkg_version>-<git_sha>`) and moving tags (`dev` and `default`). `scripts/e2b_agent_demo.py` defaults to `nmdc-agent:dev` (or `$E2B_TEMPLATE`). If a build fails, its tags are not updated; if no build has ever succeeded, `Sandbox.create` returns `404: tag 'dev' does not exist`.

### When to rebuild

| Change | Dev / POC deployment | Quick local iteration |
|---|---|---|
| Code in `src/` | Yes (`make e2b-image` + `make e2b-template`) | Optional: pass `--local-wheel` to `e2b_agent_demo.py` |
| `pyproject.toml` / `uv.lock` (dependencies) | Yes | Yes |
| `.claude/skills/` | Yes: skills are baked into `/opt/nmdc/.claude/skills` | Yes |
| Dockerfile, or the template's env/workdir | Yes | Yes |

### Rebuilding (versioned dev template)

[scripts/deploy_e2b_dev.sh](../scripts/deploy_e2b_dev.sh) computes `TAG=v<pyproject_version>-<git_short_sha>` automatically so E2B never reuses a stale cached Docker tag and every template build can be pinned or rolled back.

1. **On the Embed VM**, in a clean repo checkout (`~/nmdc-metadata-suggestor-ai-tool`), build and push the versioned image:
   ```bash
   cd ~/nmdc-metadata-suggestor-ai-tool && git pull
   make e2b-image
   # (auto-detects <VM_IP>:5000 on Linux and prints the TAG it pushed, e.g. v1.4.1-d222514)
   ```
   *(If `E2B_API_KEY` and `E2B_API_URL` are also configured on the Embed VM, you can run `make e2b-deploy` there to do steps 1 and 2 in one command.)*
2. **On your machine** (at the same git commit, or passing `TAG=<tag>`), build and tag the E2B template:
   ```bash
   E2B_REGISTRY=10.138.0.4:5000 make e2b-template
   # Or pin an explicit tag from step 1:
   E2B_REGISTRY=10.138.0.4:5000 make e2b-template TAG=v1.4.1-d222514
   ```
   It ends with `built template 'nmdc-agent' (tags=['v1.4.1-d222514', 'default', 'dev']): ...`.
3. **Run the agent against the baked-in `/opt/nmdc/.venv`** (no wheel build or `uv pip install`):
   ```bash
   uv run --extra e2b python scripts/e2b_agent_demo.py mapper \
       --gcp-credentials ~/keys/nmdc-e2b-trial.json
   ```
   To pin a specific template version instead of `nmdc-agent:dev`, pass `--template nmdc-agent:v1.4.1-d222514` or set `E2B_TEMPLATE` in `.env`. For quick local code edits without rebuilding the template, add `--local-wheel`.

### One-time VM setup (already done; redo if the VM is replaced)

```bash
# private registry, restarts with Docker
docker run -d --restart=always -p 5000:5000 --name registry registry:2

# allow Docker to push to it over plain HTTP
VM_IP=$(hostname -I | awk '{print $1}')
echo "{\"insecure-registries\": [\"$VM_IP:5000\"]}" | sudo tee /etc/docker/daemon.json
sudo systemctl restart docker
cd ~/e2b && docker compose up -d   # bring E2B back after the Docker restart
```

### Troubleshooting

- **`curl` to `10.138.0.4:5000` hangs from your laptop:** that's expected, since the IP is only reachable inside GCP. Run registry checks on the VM.
- **`404: tag 'default' does not exist`:** the last template build failed. Check its output. On the VM, `docker compose logs | grep <build id>` shows the failing step.
- **`No space left on device` during a build:** the template is installing dependencies in E2B build steps (the `--no-docker` path) instead of using the image. Pass `--image` and leave out `--no-docker`.
- **Registry gone after a reboot:** check `docker ps | grep registry`. Images are stored in the container's volume, so recreating the container with a new volume means you have to push again.
- **Disk on the VM:** old tags accumulate. Check with `docker system df` and remove unused local images with `docker image prune`.

### Security

- Don't make the registry reachable outside the VPC. Keep port 5000 closed in the GCP firewall.
- Every sandbox can read everything in the image. [.dockerignore](../.dockerignore) keeps `.env` and key files out. Build from a clean checkout.

## Running the Agent Service in the Embed VPC

[src/nmdc_metadata_suggestor_ai_tool/agent_service/](../src/nmdc_metadata_suggestor_ai_tool/agent_service/) exposes the E2B sandbox runner behind FastAPI endpoints (`POST /pipelines/mapper`, `POST /pipelines/env-triad`, `POST /pipelines/recommendation`, `POST /pipelines/agentic`, and `GET /healthz`).

### 1. Build & run the service container in the same VPC

Pass `E2B_API_KEY`, `E2B_API_URL`, and a dedicated Vertex-only service account key (`GOOGLE_APPLICATION_CREDENTIALS` or `VERTEX_CREDENTIALS_JSON`) via environment variables:

```bash
docker build -f docker/agent-service.Dockerfile -t nmdc-agent-service:dev .

docker run -d --restart=unless-stopped --name nmdc-agent-service \
  -p 127.0.0.1:8000:8000 \
  -v /path/to/dedicated-vertex-sa.json:/run/secrets/vertex-sa.json:ro \
  -e E2B_API_KEY="$E2B_API_KEY" \
  -e E2B_API_URL="http://10.138.0.4:3000" \
  -e E2B_TEMPLATE="nmdc-agent:dev" \
  -e GOOGLE_APPLICATION_CREDENTIALS="/run/secrets/vertex-sa.json" \
  -e CLOUD_ML_REGION="us" \
  nmdc-agent-service:dev
```

*(Bind to `127.0.0.1:8000` or the VM's internal VPC IP so the unauthenticated dev endpoint is never exposed to the public internet.)*

### 2. Call the endpoints

```bash
# Health check
curl -s http://127.0.0.1:8000/healthz

# Run the non-agentic env-triad recommendation function
curl -s -X POST http://127.0.0.1:8000/pipelines/env-triad \
  -H "Content-Type: application/json" \
  -d '{"submission_object": {...}, "sample_set_object": {...}, "interface_names":["soil"]}' \
  | jq

# Run the non-agentic recommendation pipeline
curl -s -X POST http://127.0.0.1:8000/pipelines/recommendation \
  -H "Content-Type: application/json" \
  -d '{"submission_object": {...}, "sample_set_object": {...}, "interface_name":"soil"}' \
  | jq

# Run the agentic metadata suggestion flow
curl -s -X POST http://127.0.0.1:8000/pipelines/agentic \
  -H "Content-Type: application/json" \
  -d '{"submission": {...}, "sample_set": {...}}' \
  | jq

# Run mapper
curl -s -X POST http://127.0.0.1:8000/pipelines/mapper \
  -H "Content-Type: application/json" \
  -d '{"files":[{"filename":"samples.csv","content":"samp_name\ns1\n"}],"mixs_extensions":["water"]}' \
  | jq
```

## Current status

| Item | Status |
|---|---|
| Docker image workflow on Embed | ✅ Working, and the approach we're using |
| `--no-docker` build on Embed | ❌ Blocked by the ~800MB build disk |
| `--no-docker` build on E2B cloud | ⚠️ Install step passes; a later step failed because it used the system Python. Fixed, needs a rerun |
| Bug report to E2B | ✅ Submitted |

### Next steps

- [ ] Hear back from E2B on whether Embed's build disk size can be configured.
- [x] Try the Docker deployment: the template builds from `10.138.0.4:5000/nmdc-agent-base:v1`.
- [ ] Run `e2b_demo.py --template nmdc-agent` end to end on Embed.