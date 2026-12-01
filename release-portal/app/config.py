"""Runtime configuration for the release portal.

Every setting can be supplied via environment variables (see README) or via
``create_app({"KEY": value})`` in tests.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
# Docker repository name: slash-separated path components, no leading slash.
REPO_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*$")

ARCH_ALIASES = {
    "amd64": "amd64",
    "x86_64": "amd64",
    "x86-64": "amd64",
    "arm64": "arm64",
    "aarch64": "arm64",
}


def normalize_arch(value: Any) -> str | None:
    """Return the canonical OCI architecture name, or ``None``."""
    if not isinstance(value, str):
        return None
    return ARCH_ALIASES.get(value.strip().lower())


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    data_dir: Path = Path("/data")
    artifact_dir: Path = Path("/artifacts")
    tag: str = "latest"
    arches: tuple[str, ...] = ("amd64", "arm64")
    verify_workers: int = 4
    reconcile_interval: float = 5.0
    max_upload_bytes: int = 4 * 1024**3
    max_blob_bytes: int = 4 * 1024**3
    max_extracted_bytes: int = 32 * 1024**3
    max_uncompressed_bytes: int = 16 * 1024**3
    max_json_bytes: int = 16 * 1024**2
    host: str = "0.0.0.0"
    port: int = 8080
    secret_key: str = "release-portal-local"
    debug: bool = False
    sync_verify: bool = False
    start_reconciler: bool = True
    # Read-only Registry HTTP API v2 settings.
    registry_repo: str = "app"
    # Preferred host:port shown in copy-paste pull commands.  When empty the
    # request's Host header is used.
    registry_external_host: str = ""
    portal_version: str = "0.0.0-dev"


def _env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def _read_portal_version() -> str:
    """Resolve the pinned portal release version.

    Priority: ``RELEASE_VERSION`` environment variable, then a ``VERSION``
    file shipped next to the package (baked into the container image), then a
    development placeholder.
    """

    env_value = os.environ.get("RELEASE_VERSION", "").strip()
    if env_value:
        return env_value
    version_file = Path(__file__).resolve().parent.parent / "VERSION"
    try:
        text = version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0-dev"
    return text or "0.0.0-dev"


def load_config(overrides: Mapping[str, Any] | None = None) -> Config:
    env = {
        "data_dir": Path(_env("RELEASE_DATA_DIR", "/data")),
        "artifact_dir": Path(_env("RELEASE_ARTIFACT_DIR", "/artifacts")),
        "tag": _env("RELEASE_TAG", "latest"),
        "arches": tuple(
            a.strip()
            for a in (_env("RELEASE_ARCHES", "amd64,arm64") or "").split(",")
            if a.strip()
        ),
        "verify_workers": int(_env("RELEASE_VERIFY_WORKERS", "4")),
        "reconcile_interval": float(_env("RELEASE_RECONCILE_INTERVAL", "5")),
        "max_upload_bytes": int(
            _env("RELEASE_MAX_UPLOAD_BYTES", str(4 * 1024**3))
        ),
        "max_blob_bytes": int(_env("RELEASE_MAX_BLOB_BYTES", str(4 * 1024**3))),
        "max_extracted_bytes": int(
            _env("RELEASE_MAX_EXTRACTED_BYTES", str(32 * 1024**3))
        ),
        "max_uncompressed_bytes": int(
            _env("RELEASE_MAX_UNCOMPRESSED_BYTES", str(16 * 1024**3))
        ),
        "max_json_bytes": int(
            _env("RELEASE_MAX_JSON_BYTES", str(16 * 1024**2))
        ),
        "host": _env("RELEASE_HOST", "0.0.0.0"),
        "port": int(_env("RELEASE_PORT", "8080")),
        "secret_key": _env("RELEASE_SECRET_KEY", "release-portal-local"),
        "debug": _as_bool(_env("RELEASE_DEBUG"), False),
        "sync_verify": _as_bool(_env("RELEASE_SYNC_VERIFY"), False),
        "start_reconciler": _as_bool(_env("RELEASE_START_RECONCILER"), True),
        "registry_repo": _env("RELEASE_REGISTRY_REPO", "app"),
        "registry_external_host": _env("RELEASE_REGISTRY_HOST", ""),
        "portal_version": _read_portal_version(),
    }
    if overrides:
        env.update(overrides)
    env["data_dir"] = Path(env["data_dir"])
    env["artifact_dir"] = Path(env["artifact_dir"])
    env["arches"] = tuple(str(a) for a in env["arches"])
    cfg = Config(**env)
    validate_config(cfg)
    return cfg


def validate_config(cfg: Config) -> None:
    if not TAG_RE.match(cfg.tag):
        raise ValueError(f"invalid tag name: {cfg.tag!r}")
    if not cfg.arches:
        raise ValueError("at least one architecture must be configured")
    if len(set(cfg.arches)) != len(cfg.arches):
        raise ValueError("duplicate architecture in configuration")
    for arch in cfg.arches:
        canonical = normalize_arch(arch)
        if canonical != arch:
            raise ValueError(
                f"architecture {arch!r} must be canonical "
                f"(expected {canonical!r})"
            )
    if cfg.verify_workers < 1:
        raise ValueError("verify_workers must be >= 1")
    if not REPO_RE.match(cfg.registry_repo):
        raise ValueError(f"invalid registry repository name: {cfg.registry_repo!r}")
