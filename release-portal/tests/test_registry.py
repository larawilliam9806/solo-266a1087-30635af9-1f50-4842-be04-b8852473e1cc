"""Tests for the read-only Registry HTTP API v2 and digest pull commands."""

from __future__ import annotations

import gzip
import io
import json
import tarfile

from app.oci import blob_file
from app.versions import classify_name

from conftest import make_layout


def publish(manager, tmp_path, version):
    """Submit both architectures and return the published index digest."""

    for arch in ("amd64", "arm64"):
        layout = make_layout(
            tmp_path / f"rel-{version}-{arch}", arch, version
        )
        manager.submit(
            layout["root"],
            classify_name(f"app-{version}-{arch}"),
            f"app-{version}-{arch}",
        )
    store = manager.store
    return store.read_state()["current"]["indexDigest"]


# -- API base ----------------------------------------------------------------
def test_v2_base_and_tags_list(app, client):
    assert client.get("/v2/").status_code == 200
    payload = client.get("/v2/app/tags/list").get_json()
    assert payload["tags"] == []


def test_v2_tags_list_after_publish(app, client, manager, tmp_path):
    publish(manager, tmp_path, "1.0.0")
    payload = client.get("/v2/app/tags/list").get_json()
    assert payload == {"name": "app", "tags": ["latest"]}


# -- gating: unpublished objects are refused --------------------------------
def test_manifest_and_blobs_refused_before_publish(app, client, manager, tmp_path):
    # Stage amd64 only: its blobs are ingested on disk but no release is live.
    layout = make_layout(tmp_path / "staged-amd64", "amd64", "1.0.0")
    manager.submit(
        layout["root"], classify_name("app-1.0.0-amd64"), "app-1.0.0-amd64"
    )
    store = manager.store
    assert blob_file(store.root, layout["manifest"]).is_file()

    # The ingested manifest and its layers must not be pullable yet.
    response = client.get(f"/v2/app/manifests/{layout['manifest']}")
    assert response.status_code == 404
    assert response.headers["Content-Type"] == "application/json"
    assert response.get_json()["errors"][0]["code"] == "NOT_FOUND"
    for layer in layout["layers"]:
        assert client.get(f"/v2/app/blobs/{layer}").status_code == 404
        assert client.head(f"/v2/app/blobs/{layer}").status_code == 404


def test_failed_publish_objects_remain_refused(
    app, client, manager, tmp_path, monkeypatch
):
    store = manager.store
    layouts = {
        arch: make_layout(tmp_path / f"fail-{arch}", arch, "1.0.0")
        for arch in ("amd64", "arm64")
    }
    manager.submit(
        layouts["amd64"]["root"],
        classify_name("app-1.0.0-amd64"),
        "app-1.0.0-amd64",
    )
    monkeypatch.setattr(
        store, "write_index", lambda index: (_ for _ in ()).throw(OSError("boom"))
    )
    result = manager.submit(
        layouts["arm64"]["root"],
        classify_name("app-1.0.0-arm64"),
        "app-1.0.0-arm64",
    )
    assert result.publish_error
    monkeypatch.undo()

    # Even though every blob is physically present, the failed release and its
    # objects must not be pullable.
    for arch in ("amd64", "arm64"):
        assert (
            client.get(
                f"/v2/app/manifests/{layouts[arch]['manifest']}"
            ).status_code
            == 404
        )
        for layer in layouts[arch]["layers"]:
            assert client.get(f"/v2/app/blobs/{layer}").status_code == 404


# -- happy path after publication --------------------------------------------
def test_pull_index_manifests_and_blobs_after_publish(
    app, client, manager, tmp_path
):
    store = manager.store
    index_digest = publish(manager, tmp_path, "1.0.0")

    # Top-level multi-arch index by digest.
    response = client.get(f"/v2/app/manifests/{index_digest}")
    assert response.status_code == 200
    assert response.headers["Docker-Content-Digest"] == index_digest
    assert (
        response.headers["Content-Type"]
        == "application/vnd.oci.image.index.v1+json"
    )
    index_doc = response.get_json()
    assert {m["platform"]["architecture"] for m in index_doc["manifests"]} == {
        "amd64",
        "arm64",
    }

    # Tag resolves to the same index.
    tagged = client.get(
        "/v2/app/manifests/latest",
        headers={"Accept": "application/vnd.oci.image.index.v1+json"},
    )
    assert tagged.status_code == 200
    assert tagged.headers["Docker-Content-Digest"] == index_digest
    assert tagged.get_json() == index_doc
    assert client.get("/v2/app/manifests/never-a-tag").status_code == 404

    # Walk the whole graph: per-arch manifest, config and every layer come back
    # byte-for-byte identical to the stored blob.
    for descriptor in index_doc["manifests"]:
        manifest_digest = descriptor["digest"]
        head = client.head(f"/v2/app/manifests/{manifest_digest}")
        assert head.status_code == 200
        assert head.headers["Docker-Content-Digest"] == manifest_digest
        manifest = client.get(f"/v2/app/manifests/{manifest_digest}").get_json()
        assert (
            client.head(f"/v2/app/manifests/{manifest_digest}").headers[
                "Content-Type"
            ]
            == "application/vnd.oci.image.manifest.v1+json"
        )
        config_digest = manifest["config"]["digest"]
        config_response = client.get(f"/v2/app/blobs/{config_digest}")
        assert config_response.status_code == 200
        assert config_response.data == blob_file(store.root, config_digest).read_bytes()
        for layer in manifest["layers"]:
            digest = layer["digest"]
            head = client.head(f"/v2/app/blobs/{digest}")
            assert head.status_code == 200
            assert int(head.headers["Content-Length"]) == layer["size"]
            body = client.get(f"/v2/app/blobs/{digest}")
            assert body.data == blob_file(store.root, digest).read_bytes()
            assert body.headers["Docker-Content-Digest"] == digest


def test_blob_supports_range_requests(app, client, manager, tmp_path):
    index_digest = publish(manager, tmp_path, "1.0.0")
    index_doc = client.get(f"/v2/app/manifests/{index_digest}").get_json()
    layer_digest = index_doc["manifests"][0]["digest"]
    manifest = client.get(f"/v2/app/manifests/{layer_digest}").get_json()
    blob_digest = manifest["layers"][0]["digest"]
    full = blob_file(manager.store.root, blob_digest).read_bytes()

    partial = client.get(
        f"/v2/app/blobs/{blob_digest}", headers={"Range": "bytes=0-9"}
    )
    assert partial.status_code == 206
    assert partial.data == full[:10]
    assert partial.headers["Content-Range"].startswith("bytes 0-9/")


def test_invalid_digest_is_404(app, client):
    assert client.get("/v2/app/blobs/sha256:not-hex").status_code == 404
    assert client.get("/v2/app/manifests/sha256:" + "0" * 64).status_code == 404


def test_registry_is_read_only(app, client):
    init = client.post("/v2/app/blobs/uploads/")
    assert init.status_code == 405
    assert init.get_json()["errors"][0]["code"] == "DENIED"
    put = client.put(
        "/v2/app/manifests/latest",
        data=b"{}",
        headers={"Content-Type": "application/vnd.oci.image.index.v1+json"},
    )
    assert put.status_code == 405


# -- immutability across tag moves and restarts ------------------------------
def test_old_digest_still_pullable_after_tag_moves_forward(
    app, client, manager, tmp_path
):
    store = manager.store
    first_index = publish(manager, tmp_path, "1.0.0")
    second_index = publish(manager, tmp_path, "2.0.0")
    assert first_index != second_index
    assert store.read_state()["current"]["version"] == "2.0.0"

    # The tag now points at 2.0.0, but the 1.0.0 pull command still resolves.
    assert (
        client.get(f"/v2/app/manifests/{first_index}").status_code == 200
    )
    old_doc = client.get(f"/v2/app/manifests/{first_index}").get_json()
    for descriptor in old_doc["manifests"]:
        assert (
            client.head(
                f"/v2/app/manifests/{descriptor['digest']}"
            ).status_code
            == 200
        )
    # Newer objects are equally reachable.
    assert client.get(f"/v2/app/manifests/{second_index}").status_code == 200


def test_published_allowlist_survives_store_reopen(
    app, client, manager, tmp_path, app_config
):
    from app.config import Config
    from app.store import Store

    index_digest = publish(manager, tmp_path, "1.0.0")
    reopened = Store(Config(**app_config))
    reopened.initialise()
    # Re-point the blueprint's store at the reopened store by rebuilding the app.
    from app import create_app

    new_app = create_app(app_config)
    new_client = new_app.test_client()
    assert (
        new_client.get(f"/v2/app/manifests/{index_digest}").status_code == 200
    )
    # The durable release log was persisted.
    assert reopened.read_state()["publishedIndexes"][0]["indexDigest"] == index_digest


def test_backfill_for_legacy_state(app, manager, tmp_path):
    """A state file without publishedIndexes is backfilled on startup."""

    from app.config import Config
    from app.store import Store

    store = manager.store
    cfg = manager.cfg
    index_digest = publish(manager, tmp_path, "1.0.0")
    state = store.read_state()
    del state["publishedIndexes"]
    del state["publishedByVersion"]
    store.write_state(state)

    options = {
        "data_dir": cfg.data_dir,
        "artifact_dir": cfg.artifact_dir,
        "tag": cfg.tag,
        "arches": cfg.arches,
        "start_reconciler": False,
        "sync_verify": True,
    }
    reopened = Store(Config(**options))
    reopened.initialise()
    log = reopened.read_state()["publishedIndexes"]
    assert any(item["indexDigest"] == index_digest for item in log)
    assert (
        reopened.latest_published_index("1.0.0")["indexDigest"] == index_digest
    )


# -- UI: copy-paste pull commands --------------------------------------------
def test_version_page_shows_pull_command_after_publish(
    app, client, manager, tmp_path
):
    index_digest = publish(manager, tmp_path, "1.0.0")
    body = client.get("/versions/1.0.0").get_data(as_text=True)
    assert f"docker pull" in body
    assert index_digest in body
    assert "复制" in body


def test_version_page_without_publish_has_no_pull_command(
    app, client, manager, tmp_path
):
    layout = make_layout(tmp_path / "only-amd64", "amd64", "1.0.0")
    manager.submit(
        layout["root"], classify_name("app-1.0.0-amd64"), "app-1.0.0-amd64"
    )
    body = client.get("/versions/1.0.0").get_data(as_text=True)
    assert "docker pull" not in body


def test_index_page_shows_current_pull_command(app, client, manager, tmp_path):
    index_digest = publish(manager, tmp_path, "1.0.0")
    body = client.get("/").get_data(as_text=True)
    assert index_digest in body
    assert "docker pull localhost/app@" in body or "docker pull" in body


def test_pull_command_uses_configured_external_host(
    app_config, tmp_path
):
    from app import create_app

    application = create_app(
        dict(app_config, registry_external_host="registry.example.local:5000")
    )
    manager = application.extensions["release_manager"]
    publish(manager, tmp_path, "1.0.0")
    body = application.test_client().get("/").get_data(as_text=True)
    assert "docker pull registry.example.local:5000/app@" in body


# -- real gzip layer sample is structurally pullable --------------------------
def test_sample_layout_uses_gzip_tar_layers_with_matching_diff_ids(tmp_path):
    import sys

    sys.path.insert(0, "scripts")
    from make_sample_oci import build_layout  # type: ignore

    layout_root = tmp_path / "app-1.0.0-amd64"
    info = build_layout(layout_root, "amd64", "1.0.0")
    manifest = json.loads(
        (layout_root / "blobs" / "sha256" / info["manifest"].split(":", 1)[1]).read_text()
    )
    config = json.loads(
        (layout_root / "blobs" / "sha256" / info["config"].split(":", 1)[1]).read_text()
    )
    layer_blob = (
        layout_root / "blobs" / "sha256" / manifest["layers"][0]["digest"].split(":", 1)[1]
    ).read_bytes()
    # Stored layer really is a gzip stream...
    assert gzip.decompress(layer_blob)
    # ...and the config diff id matches the uncompressed tar digest.
    import hashlib

    expected = "sha256:" + hashlib.sha256(gzip.decompress(layer_blob)).hexdigest()
    assert config["rootfs"]["diff_ids"] == [expected]
    # The uncompressed bytes are a valid tar with the marker file.
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(layer_blob))) as archive:
        assert "etc/release-portal-marker.txt" in archive.getnames()
