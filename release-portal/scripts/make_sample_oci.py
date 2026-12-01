"""Generate throwaway single-architecture OCI layouts for demos and tests.

The produced layouts are *real* OCI images: layers are gzip-compressed tar
archives and the config's ``rootfs.diff_ids`` carry their uncompressed
digests, so an image assembled from them can be pulled through the portal's
read-only Registry API with an ordinary ``docker pull`` and run on a matching
architecture.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

INDEX_MEDIA_TYPE = "application/vnd.oci.image.index.v1+json"
MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"
CONFIG_MEDIA_TYPE = "application/vnd.oci.image.config.v1+json"
LAYER_MEDIA_TYPE = "application/vnd.oci.image.layer.v1.tar+gzip"


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _canonical(document: Any) -> bytes:
    return json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def _layer_targz(arch: str, version: str, position: int) -> tuple[bytes, bytes]:
    """Return ``(compressed tar bytes, uncompressed tar bytes)`` for one layer."""

    marker = (
        f"release-portal sample layer {position}\n"
        f"arch={arch} version={version}\n"
    ).encode()
    uncompressed = io.BytesIO()
    with tarfile.open(fileobj=uncompressed, mode="w") as archive:
        info = tarfile.TarInfo("etc/release-portal-marker.txt")
        info.size = len(marker)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(marker))
    raw = uncompressed.getvalue()
    import gzip

    compressed = gzip.compress(raw, mtime=0)
    return compressed, raw


def build_layout(
    target: Path,
    arch: str,
    version: str,
    *,
    os_name: str = "linux",
    layer_payloads: list[bytes] | None = None,
    layer_diff_ids: list[str] | None = None,
    extra_annotations: dict[str, str] | None = None,
    multi_arch: bool = False,
) -> dict[str, str]:
    """Write an OCI layout for one image and return key digests.

    ``layer_payloads`` are the bytes stored as layer blobs.  For real images
    they are gzip tarballs and ``layer_diff_ids`` carries the digest of each
    uncompressed tar; when omitted, the payloads are treated as raw fixtures
    (their own digest is used as the diff id).
    """

    blobs = target / "blobs" / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)
    (target / "oci-layout").write_text(
        json.dumps({"imageLayoutVersion": "1.0.0"}), encoding="utf-8"
    )

    layer_descriptors: list[dict[str, Any]] = []
    if layer_payloads is None:
        compressed, raw = _layer_targz(arch, version, 0)
        layer_payloads = [compressed]
        layer_diff_ids = [_digest(raw)]
    if layer_diff_ids is None:
        # Legacy fixture path: stored bytes are the uncompressed content.
        layer_diff_ids = [_digest(blob) for blob in layer_payloads]
    diff_ids = list(layer_diff_ids)
    for payload in layer_payloads:
        digest = _digest(payload)
        (blobs / digest.split(":", 1)[1]).write_bytes(payload)
        layer_descriptors.append(
            {
                "mediaType": LAYER_MEDIA_TYPE,
                "digest": digest,
                "size": len(payload),
                "annotations": {"org.opencontainers.image.title": "layer.tar.gz"},
            }
        )

    config = {
        "architecture": arch,
        "os": os_name,
        "created": "2026-01-01T00:00:00Z",
        "config": {
            "Env": ["RELEASE_PORTAL_SAMPLE=1"],
            "Cmd": ["/bin/sh", "-c", "cat /etc/release-portal-marker.txt || true"],
        },
        "rootfs": {"type": "layers", "diff_ids": diff_ids},
        "history": [
            {
                "created": "2026-01-01T00:00:00Z",
                "comment": f"release-portal sample {arch} {version}",
            }
        ],
    }
    config_bytes = _canonical(config)
    config_digest = _digest(config_bytes)
    (blobs / config_digest.split(":", 1)[1]).write_bytes(config_bytes)

    manifest = {
        "schemaVersion": 2,
        "mediaType": MANIFEST_MEDIA_TYPE,
        "config": {
            "mediaType": CONFIG_MEDIA_TYPE,
            "digest": config_digest,
            "size": len(config_bytes),
        },
        "layers": layer_descriptors,
    }
    manifest_bytes = _canonical(manifest)
    manifest_digest = _digest(manifest_bytes)
    (blobs / manifest_digest.split(":", 1)[1]).write_bytes(manifest_bytes)

    manifest_descriptor = {
        "mediaType": MANIFEST_MEDIA_TYPE,
        "digest": manifest_digest,
        "size": len(manifest_bytes),
        "platform": {"architecture": arch, "os": os_name},
    }
    annotations = {
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.ref.name": version,
    }
    annotations.update(extra_annotations or {})
    manifests = [manifest_descriptor]
    if multi_arch:
        other_arch = "arm64" if arch == "amd64" else "amd64"
        other_config = dict(config, architecture=other_arch)
        other_config_bytes = _canonical(other_config)
        other_config_digest = _digest(other_config_bytes)
        (blobs / other_config_digest.split(":", 1)[1]).write_bytes(other_config_bytes)
        other_manifest = {
            "schemaVersion": 2,
            "mediaType": MANIFEST_MEDIA_TYPE,
            "config": {
                "mediaType": CONFIG_MEDIA_TYPE,
                "digest": other_config_digest,
                "size": len(other_config_bytes),
            },
            "layers": [],
        }
        other_manifest_bytes = _canonical(other_manifest)
        other_manifest_digest = _digest(other_manifest_bytes)
        (blobs / other_manifest_digest.split(":", 1)[1]).write_bytes(
            other_manifest_bytes
        )
        manifests.append(
            {
                "mediaType": MANIFEST_MEDIA_TYPE,
                "digest": other_manifest_digest,
                "size": len(other_manifest_bytes),
                "platform": {"architecture": other_arch, "os": os_name},
            }
        )
    index = {
        "schemaVersion": 2,
        "mediaType": INDEX_MEDIA_TYPE,
        "manifests": manifests,
        "annotations": annotations,
    }
    index_bytes = _canonical(index)
    (target / "index.json").write_bytes(index_bytes)
    return {
        "index": _digest(index_bytes),
        "manifest": manifest_digest,
        "config": config_digest,
        "layers": ",".join(d["digest"] for d in layer_descriptors),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--arch", default="amd64", choices=["amd64", "arm64"])
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--os", default="linux", dest="os_name")
    parser.add_argument("--layers", type=int, default=1)
    parser.add_argument("--multi-arch", action="store_true")
    args = parser.parse_args()
    target = args.target / f"app-{args.version}-{args.arch}"
    if target.exists():
        import shutil

        shutil.rmtree(target)
    if args.layers > 1:
        built = [
            _layer_targz(args.arch, args.version, position)
            for position in range(args.layers)
        ]
        payloads = [compressed for compressed, _ in built]
        diff_ids = [_digest(raw) for _, raw in built]
    else:
        payloads = None
        diff_ids = None
    digests = build_layout(
        target,
        args.arch,
        args.version,
        os_name=args.os_name,
        layer_payloads=payloads,
        layer_diff_ids=diff_ids,
        multi_arch=args.multi_arch,
    )
    print(json.dumps({"target": str(target), **digests}, indent=2))


if __name__ == "__main__":
    main()
