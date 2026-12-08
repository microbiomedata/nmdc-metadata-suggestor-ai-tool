#!/usr/bin/env bash
# Build, push, and register a versioned E2B template (`nmdc-agent`) for dev/POC runs.
#
# Why two stages (Docker image -> E2B template):
#   Self-hosted E2B (Embed) runs template build steps on an ~800MB rootfs, too small
#   for our Python venv + bundled Claude CLI. Prebuilding the Docker image lets E2B
#   size the rootfs to fit the image. See docs/agent-sandbox-deployment.md.
#
# Versioning strategy:
#   - Every build computes an immutable tag (`v<pkg_version>-<git_sha>`) so E2B never
#     serves a stale cached Docker layer and you can always pin or roll back to an
#     exact template version (`--template nmdc-agent:v1.4.1-abc1234`).
#   - By default, it ALSO tags the E2B template with `dev` (and `default`), so the
#     runner (`scripts/e2b_agent_demo.py`) automatically picks up the latest dev
#     build via `nmdc-agent:dev`.
#
# Modes:
#   1. Full deploy (run on the Embed VM or anywhere that can push to REGISTRY and
#      reach the E2B API):
#        E2B_REGISTRY=10.138.0.4:5000 ./scripts/deploy_e2b_dev.sh
#
#   2. Split deploy (when Docker runs on the Embed VM and E2B template build runs
#      from your workstation):
#        # On the Embed VM:
#        E2B_REGISTRY=10.138.0.4:5000 ./scripts/deploy_e2b_dev.sh --image-only
#        # On your laptop (using the tag printed above):
#        E2B_REGISTRY=10.138.0.4:5000 ./scripts/deploy_e2b_dev.sh --template-only --tag <TAG>

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# Load E2B_REGISTRY / E2B_TEMPLATE_NAME from .env if not already in the environment,
# without exporting unrelated secrets into child processes.
env_from_dotenv() {
    local key="$1"
    if [[ -f .env ]]; then
        grep -E "^${key}=" .env | tail -n 1 | cut -d'=' -f2- | sed -e 's/^["'"'"']//;s/["'"'"']$//' || true
    fi
}

REGISTRY="${E2B_REGISTRY:-$(env_from_dotenv E2B_REGISTRY)}"
IMAGE_NAME="${E2B_IMAGE_NAME:-nmdc-agent-base}"
TEMPLATE_NAME="${E2B_TEMPLATE_NAME:-nmdc-agent}"
ENV_TAG="${E2B_ENV_TAG:-dev}"
MODE="all" # all | image-only | template-only
VERSION_TAG=""
ALLOW_DIRTY=0
EXTRA_TEMPLATE_ARGS=()

usage() {
    cat <<EOF
Usage: $(basename "$0") [options] [-- extra e2b_template.py args]

Options:
  --registry HOST[:PORT]/PATH  Docker registry prefix (default: \$E2B_REGISTRY, or <vm-ip>:5000 on Linux)
  --name NAME                  E2B template name (default: $TEMPLATE_NAME)
  --tag TAG                    Explicit version tag (default: v<pyproject-version>-<git-short-sha>)
  --env-tag TAG                Moving environment tag to update (default: $ENV_TAG; pass "" to skip)
  --image-only                 Only build and push the Docker base image
  --template-only              Only build/tag the E2B template from an already-pushed image
  --allow-dirty                Allow building from a dirty git working tree (appends -dirty to auto tag)
  -h, --help                   Show this help
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --registry)
            REGISTRY="$2"
            shift 2
            ;;
        --name)
            TEMPLATE_NAME="$2"
            shift 2
            ;;
        --tag)
            VERSION_TAG="$2"
            shift 2
            ;;
        --env-tag)
            ENV_TAG="$2"
            shift 2
            ;;
        --image-only)
            MODE="image-only"
            shift
            ;;
        --template-only)
            MODE="template-only"
            shift
            ;;
        --allow-dirty)
            ALLOW_DIRTY=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        --)
            shift
            EXTRA_TEMPLATE_ARGS+=("$@")
            break
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

# Auto-detect the local registry on the Linux Embed VM if E2B_REGISTRY wasn't set.
if [[ -z "$REGISTRY" ]] && command -v hostname >/dev/null 2>&1 && hostname -I >/dev/null 2>&1; then
    VM_IP="$(hostname -I | awk '{print $1}')"
    if [[ -n "$VM_IP" ]]; then
        REGISTRY="${VM_IP}:5000"
    fi
fi

if [[ -z "$REGISTRY" ]]; then
    echo "Error: Docker registry not set. Pass --registry 10.138.0.4:5000 or set E2B_REGISTRY in .env." >&2
    exit 1
fi

# Compute version tag if not explicitly given.
if [[ -z "$VERSION_TAG" ]]; then
    PKG_VERSION="$(awk -F'"' '/^version *= *"/ {print $2; exit}' pyproject.toml)"
    GIT_SHA="$(git rev-parse --short HEAD)"
    DIRTY_SUFFIX=""
    if [[ -n "$(git status --porcelain -- src pyproject.toml uv.lock .claude/skills docker/e2b-agent-base.Dockerfile)" ]]; then
        if [[ "$ALLOW_DIRTY" -ne 1 && "$MODE" != "template-only" ]]; then
            echo "Error: uncommitted changes in src/, pyproject.toml, uv.lock, .claude/skills/, or Dockerfile." >&2
            echo "Commit your changes first for a reproducible template tag, or pass --allow-dirty." >&2
            exit 1
        fi
        DIRTY_SUFFIX="-dirty"
    fi
    VERSION_TAG="v${PKG_VERSION}-${GIT_SHA}${DIRTY_SUFFIX}"
fi

FULL_IMAGE="${REGISTRY%/}/${IMAGE_NAME}:${VERSION_TAG}"

if [[ "$MODE" == "all" || "$MODE" == "image-only" ]]; then
    echo "==> Building Docker image: ${FULL_IMAGE}"
    docker build \
        --platform linux/amd64 \
        -f docker/e2b-agent-base.Dockerfile \
        -t "${FULL_IMAGE}" \
        .

    echo "==> Pushing Docker image: ${FULL_IMAGE}"
    docker push "${FULL_IMAGE}"

    if [[ "$MODE" == "image-only" ]]; then
        echo ""
        echo "Image pushed: ${FULL_IMAGE}"
        echo "Next, build and tag the E2B template:"
        echo "  ./scripts/deploy_e2b_dev.sh --template-only --registry ${REGISTRY} --tag ${VERSION_TAG}"
        exit 0
    fi
fi

if [[ "$MODE" == "all" || "$MODE" == "template-only" ]]; then
    TAG_ARGS=(--tag "${VERSION_TAG}" --tag "default")
    if [[ -n "$ENV_TAG" && "$ENV_TAG" != "$VERSION_TAG" && "$ENV_TAG" != "default" ]]; then
        TAG_ARGS+=(--tag "${ENV_TAG}")
    fi

    echo "==> Building E2B template '${TEMPLATE_NAME}' from ${FULL_IMAGE}"
    echo "    Tags: ${TAG_ARGS[*]}"
    uv run --extra e2b python scripts/e2b_template.py \
        --image "${FULL_IMAGE}" \
        --name "${TEMPLATE_NAME}" \
        "${TAG_ARGS[@]}" \
        "${EXTRA_TEMPLATE_ARGS[@]}"

    ACTIVE_TAG="${ENV_TAG:-${VERSION_TAG}}"
    echo ""
    echo "==> Deployed E2B template:"
    echo "    Pinned version : ${TEMPLATE_NAME}:${VERSION_TAG}"
    echo "    Moving tag     : ${TEMPLATE_NAME}:${ACTIVE_TAG}"
fi
