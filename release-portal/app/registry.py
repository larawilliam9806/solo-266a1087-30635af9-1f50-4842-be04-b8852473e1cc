"""Read-only OCI Distribution Registry HTTP API v2.

The portal serves the blobs it has published through a minimal, read-only
implementation of the Docker/OCI registry protocol, so a released image can be
pulled with plain ``docker pull host:port/<repo>@<digest>``.

Security model: every served digest must be reachable from an index that has
actually gone live (``Store.published_digests``).  An object that was ingested
for a version still pending publication, or whose publication failed, is not in
that allowlist and therefore answers 404 even though its bytes already sit in
the content store -- it is impossible to pull a release that never happened.

Endpoints implemented:

* ``GET  /v2/``                          API base / version check
* ``GET  /v2/<name>/tags/list``         read-only tag enumeration
* ``GET  /v2/<name>/manifests/<ref>``   manifest or index by digest or tag
* ``HEAD /v2/<name>/manifests/<ref>``
* ``GET  /v2/<name>/blobs/<digest>``    raw blob bytes (streamed, Range aware)
* ``HEAD /v2/<name>/blobs/<digest>``
"""

from __future__ import annotations

import json
import logging
from typing import Any

from flask import Blueprint, Response, send_file

from .config import Config
from .oci import INDEX_MEDIA_TYPE, blob_file, parse_digest
from .store import Store

log = logging.getLogger(__name__)

DIGEST_HEADER = "Docker-Content-Digest"


def _registry_error(code: str, message: str, status: int) -> Response:
    """Build a Distribution-spec error envelope."""

    payload = json.dumps({"errors": [{"code": code, "message": message}]})
    return Response(response=payload, status=status, mimetype="application/json")


def _not_found(message: str = "object not found") -> Response:
    return _registry_error("NOT_FOUND", message, 404)


def _denied() -> Response:
    return _registry_error(
        "DENIED", "this registry is read-only; use the portal to publish", 405
    )


def _manifest_media_type(store: Store, digest: str) -> str:
    return store.infer_media_type(digest) or "application/vnd.oci.image.manifest.v1+json"


def _serve_blob(store: Store, digest: str, head_only: bool) -> Response:
    """Stream a published blob; refuse anything that never went live."""

    if parse_digest(digest) is None:
        return _not_found("invalid digest")
    if not store.is_published_digest(digest):
        # Do not distinguish "missing" from "not yet published": unpublished
        # objects must look identical to absent ones to a pull client.
        return _not_found("blob is not part of any published release")
    try:
        path = blob_file(store.root, digest)
    except ValueError:
        return _not_found("invalid digest")
    if not path.is_file():
        return _not_found("blob object missing on disk")
    if head_only:
        response = Response(status=200)
        response.headers["Content-Length"] = str(path.stat().st_size)
        response.headers["Content-Type"] = "application/octet-stream"
    else:
        # send_file with conditional=True streams from disk (large layers are
        # never buffered in RAM) and honours Range/If-None-Match requests.
        response = send_file(
            path,
            mimetype="application/octet-stream",
            conditional=True,
            etag=False,
            max_age=0,
        )
    response.headers[DIGEST_HEADER] = digest
    response.headers["Cache-Control"] = "no-cache"
    return response


def _resolve_manifest(store: Store, ref: str) -> tuple[str, str] | None:
    """Resolve ``ref`` (digest or tag) to ``(digest, media_type)``."""

    if parse_digest(ref) is not None:
        if not store.is_published_digest(ref):
            return None
        return ref, _manifest_media_type(store, ref)
    # Tag references: only the portal's configured release tag exists.
    if ref != store.cfg.tag:
        return None
    document = store.current_index_document()
    if document is None:
        return None
    index_digest = document[1]
    if not store.is_published_digest(index_digest):
        return None
    return index_digest, INDEX_MEDIA_TYPE


def _serve_manifest(store: Store, ref: str, head_only: bool) -> Response:
    resolved = _resolve_manifest(store, ref)
    if resolved is None:
        return _not_found(f"manifest {ref} is not published")
    digest, media_type = resolved
    try:
        path = blob_file(store.root, digest)
    except ValueError:
        return _not_found("invalid digest")
    if not path.is_file():
        return _not_found("manifest object missing on disk")
    if head_only:
        response = Response(status=200)
        response.headers["Content-Length"] = str(path.stat().st_size)
    else:
        response = send_file(path, mimetype=media_type, etag=False, max_age=0)
    response.headers["Content-Type"] = media_type
    response.headers[DIGEST_HEADER] = digest
    response.headers["Cache-Control"] = "no-cache"
    return response


def register_registry(app: Any, store: Store, cfg: Config) -> None:
    # A fresh blueprint per app: Flask finalises a blueprint after its first
    # registration, and the test suite builds many applications in one process.
    registry_bp = Blueprint("registry", __name__, url_prefix="/v2")

    @registry_bp.get("/")
    def api_base() -> Response:
        # Read-only registry: the base check always succeeds; no auth dance.
        response = Response(status=200)
        response.headers["Docker-Distribution-API-Version"] = "registry/2.0"
        return response

    @registry_bp.get("/<path:name>/tags/list")
    def list_tags(name: str) -> Response:
        document = store.current_index_document()
        tags = [cfg.tag] if document is not None else []
        payload = json.dumps({"name": name, "tags": tags})
        return Response(response=payload, status=200, mimetype="application/json")

    @registry_bp.get("/<path:name>/manifests/<path:ref>")
    def get_manifest(name: str, ref: str) -> Response:
        return _serve_manifest(store, ref, head_only=False)

    @registry_bp.route(
        "/<path:name>/manifests/<path:ref>", methods=["HEAD"]
    )
    def head_manifest(name: str, ref: str) -> Response:
        return _serve_manifest(store, ref, head_only=True)

    @registry_bp.get("/<path:name>/blobs/<path:digest>")
    def get_blob(name: str, digest: str) -> Response:
        return _serve_blob(store, digest, head_only=False)

    @registry_bp.route(
        "/<path:name>/blobs/<path:digest>", methods=["HEAD"]
    )
    def head_blob(name: str, digest: str) -> Response:
        return _serve_blob(store, digest, head_only=True)

    # Mutating endpoints are deliberately not implemented: this registry is
    # read-only.  Answer 405 instead of 404 so a misconfigured push client
    # gets a meaningful response.
    @registry_bp.post("/<path:name>/blobs/uploads/")
    def denied_upload_init(name: str) -> Response:
        return _denied()

    @registry_bp.route(
        "/<path:name>/blobs/uploads/<path:uuid>", methods=["POST", "PUT", "PATCH"]
    )
    def denied_upload(name: str, uuid: str) -> Response:
        return _denied()

    @registry_bp.put("/<path:name>/manifests/<path:ref>")
    def denied_manifest_put(name: str, ref: str) -> Response:
        return _denied()

    app.register_blueprint(registry_bp)
