#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TIMESTAMP="${CCE_BUILD_TS:-$(date +%y%m%d%H%M)}"
GIT_HASH="${CCE_GIT_HASH:-$(git -C "$REPO_DIR" rev-parse --short=7 HEAD 2>/dev/null || echo 0000)}"
[[ "$GIT_HASH" =~ ^[0-9a-fA-F]{4,8}$ ]] || GIT_HASH=0000
IMAGE="${GMAGENT_IMAGE:-local/gmagent:${TIMESTAMP}_${GIT_HASH}}"

IMAGE="$IMAGE" DOCKER_PLATFORM="${DOCKER_PLATFORM:-linux/amd64}" bash "$REPO_DIR/build/package/build.sh"

if [[ "${CCE_SKIP_EXPORT:-${SKIP_IMAGE_ARCHIVE:-0}}" == "1" || "${EXPORT_ARCHIVE:-1}" == "0" ]]; then
  echo "[gmagent-cce] image ready without archive: $IMAGE"
  exit 0
fi

OUT="$REPO_DIR/runtime-images/cce-export"
mkdir -p "$OUT"
TAR="$OUT/gmagent_${TIMESTAMP}_${GIT_HASH}.tar"
docker save -o "$TAR" "$IMAGE"
printf '%s\n' "$TAR" >"$OUT/.cce-export-path"
echo "[gmagent-cce] image exported: $TAR"
