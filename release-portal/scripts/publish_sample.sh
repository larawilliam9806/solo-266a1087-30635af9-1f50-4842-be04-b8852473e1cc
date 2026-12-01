#!/usr/bin/env bash
# Build the dual-architecture sample image, drop it into the artifact
# directory and publish it through the portal.
#
# After the script finishes, the portal index page and the version detail
# page show a copy-paste `docker pull <host>/app@<index-digest>` command that
# pulls the exact multi-arch release, pinned by digest.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/.." && pwd)"
PORT="${PORTAL_PORT:-8080}"
VERSION="${SAMPLE_VERSION:-1.0.0}"
ARTIFACT_DIR="${ARTIFACT_DIR:-${ROOT}/artifacts}"

PYTHON="${PYTHON:-python3}"
if [[ ! -d "${ROOT}/.venv" ]]; then
  echo ">> creating local virtualenv (.venv)"
  "${PYTHON}" -m venv --without-pip "${ROOT}/.venv" || true
fi
if "${ROOT}/.venv/bin/python" -c 'import flask' >/dev/null 2>&1; then
  PYTHON="${ROOT}/.venv/bin/python"
fi

mkdir -p "${ARTIFACT_DIR}"
echo ">> generating amd64 + arm64 sample OCI layouts for version ${VERSION}"
"${PYTHON}" "${ROOT}/scripts/make_sample_oci.py" "${ARTIFACT_DIR}" \
  --arch amd64 --version "${VERSION}"
"${PYTHON}" "${ROOT}/scripts/make_sample_oci.py" "${ARTIFACT_DIR}" \
  --arch arm64 --version "${VERSION}"

BASE="http://127.0.0.1:${PORT}"
echo ">> waiting for the portal at ${BASE}"
for _ in $(seq 1 30); do
  if curl -fsS "${BASE}/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
curl -fsS "${BASE}/healthz" >/dev/null

echo ">> submitting both architectures for verification and publication"
curl -fsS -X POST "${BASE}/submit/json" \
  -H 'Content-Type: application/json' \
  -d "$(ARTIFACT_DIR="${ARTIFACT_DIR}" VERSION="${VERSION}" "${PYTHON}" - <<'PY'
import json, os
root = os.environ["ARTIFACT_DIR"]
version = os.environ["VERSION"]
print(json.dumps({"paths": [
    os.path.join(root, f"app-{version}-amd64"),
    os.path.join(root, f"app-{version}-arm64"),
]}))
PY
)" | "${PYTHON}" -m json.tool

echo
echo ">> done. Open ${BASE} or fetch the published index digest with:"
echo "   curl -fsS ${BASE}/v2/app/manifests/latest -H 'Accept: application/vnd.oci.image.index.v1+json' -D - -o /dev/null"
