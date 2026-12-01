#!/usr/bin/env bash
# Pinned deployment of the release portal.
#
# A release is immutable: the portal runs from an image tagged with an exact
# version number from the VERSION file (no `latest`, no floating reference).
# docker-compose.yml resolves that tag through PORTAL_VERSION, which this
# script exports so the whole stack is fixed to one formal release.
#
# Usage:
#   scripts/deploy.sh                 # deploy the version pinned in VERSION
#   PORTAL_VERSION=1.2.3 scripts/deploy.sh
#   PORTAL_VERSION=1.2.3 scripts/deploy.sh --build   # build locally first
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/.." && pwd)"
cd "${ROOT}"

PINNED_VERSION="$(tr -d '[:space:]' < "${ROOT}/VERSION")"
export PORTAL_VERSION="${PORTAL_VERSION:-${PINNED_VERSION}}"

if [[ -z "${PORTAL_VERSION}" ]]; then
  echo "ERROR: could not determine the release version (VERSION file empty)" >&2
  exit 1
fi

IMAGE="release-portal:${PORTAL_VERSION}"
echo ">> deploying release-portal pinned to ${IMAGE}"

if [[ "${1:-}" == "--build" ]] || ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
  echo ">> building image ${IMAGE}"
  docker build \
    --build-arg "RELEASE_VERSION=${PORTAL_VERSION}" \
    --tag "${IMAGE}" \
    "${ROOT}"
fi

# Normalise `docker compose` vs legacy `docker-compose`.
if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
else
  COMPOSE=(docker-compose)
fi

echo ">> starting stack (image pinned by PORTAL_VERSION=${PORTAL_VERSION})"
"${COMPOSE[@]}" up -d

echo
"${COMPOSE[@]}" ps
echo
echo ">> portal:   http://127.0.0.1:${PORTAL_PORT:-8080}"
echo ">> registry: http://127.0.0.1:${PORTAL_PORT:-8080}/v2/"
echo ">> publish the dual-arch sample with: scripts/publish_sample.sh"
