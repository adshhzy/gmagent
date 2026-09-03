#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="${IMAGE:-local/gmagent:latest}"
PLATFORM="${DOCKER_PLATFORM:-linux/amd64}"
export BUILDX_NO_DEFAULT_ATTESTS="${BUILDX_NO_DEFAULT_ATTESTS:-1}"

if docker buildx version >/dev/null 2>&1; then
  docker buildx build --load --platform "$PLATFORM" --provenance=false --sbom=false -t "$IMAGE" "$REPO_DIR"
else
  docker build -t "$IMAGE" "$REPO_DIR"
fi

echo "[gmagent-build] ready: $IMAGE"
