"""Regression cases that cross the route, job ledger and storage boundaries."""

import json
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pytest

import config
import server_lifecycle
from core.migrations import run_migrations
from routes import training as training_route
from services import chroma, db, operations, source_embeddings, training
from styleai_server import app


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path = tmp_path / "caf\u00e9" / "styleai.db"
    path.mkdir(parents=True)
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setattr(server_lifecycle, "_ready_catalog", None)
    for module, names in (
        (chroma, ("chroma_client", "collection")),
        (training, ("_chroma_client", "_training_collection")),
    ):
        for name in names:
            monkeypatch.setattr(module, name, None)
    yield str(path)
    chroma.unload_collections()
    training.unload_collections()


def test_readiness_failure_retries_and_foreign_mutations_never_dispatch(
    catalog, mocker
):
    migrate = mocker.patch(
        "core.migrations.run_migrations", side_effect=OSError("injected")
    )
    prune = mocker.patch.object(db, "prune_database")
    marker = mocker.patch.object(server_lifecycle, "write_ok_file")
    client = app.test_client()
    assert client.post("/initialize", json={"db_path": catalog}).status_code == 500
    marker.assert_not_called()
    assert client.post("/initialize", json={"db_path": catalog}).status_code == 500
    assert migrate.call_count == 2
    mocker.stop(migrate)
    assert (
        client.post("/initialize", json={"db_path": catalog}).get_json()["results"][
            "status"
        ]
        == "success"
    )
    marker.assert_called_once()
    for kwargs in (
        {"headers": {"X-StyleAI-Database": quote(catalog + "-other")}},
        {"query_string": {"db_path": catalog + "-other"}},
    ):
        assert (
            client.post(
                "/db/prune", json={"valid_photo_ids": ["keep"]}, **kwargs
            ).status_code
            == 409
        )
    prune.assert_not_called()


def test_restore_retires_snapshot_jobs_and_cleans_staging_on_backup_failure(
    catalog, mocker
):
    run_migrations(catalog)
    server_lifecycle.recover_catalog_session()
    job, _ = operations.create_job(catalog, kind="training", item_ids=["p"])
    archive, _ = db.build_backup_zip(persist=False)
    try:
        operations.request_cancel(catalog, job["job_id"])
        fail = mocker.patch.object(
            db, "create_persistent_backup", side_effect=OSError("disk full")
        )
        with pytest.raises(OSError, match="disk full"):
            db.restore_backup_archive(archive)
        assert not list(Path(catalog).parent.glob(".styleai-restore-stage-*"))
        assert operations.get_job(catalog, job["job_id"])["state"] == "canceled"
        mocker.stop(fail)
        db.restore_backup_archive(archive)
        restored = operations.get_job(catalog, job["job_id"])
        assert restored["state"] == restored["items"][0]["state"] == "interrupted"
    finally:
        Path(archive).unlink()


def test_discard_preserves_vector_and_prune_handles_training_only_records(
    catalog, mocker
):
    chroma.add_image("keep", [1.0, 0.0], {"title": "discard", "rating": 5})
    assert chroma.clear_image_metadata("keep")
    stored = chroma.get_image("keep")
    assert "title" not in stored["metadatas"][0]
    assert stored["metadatas"][0]["rating"] == 5
    assert list(stored["embeddings"][0]) == [1, 0]
    training._ensure_initialized()
    training._training_collection.add(
        ids=["keep", "gone1", "gone2"], embeddings=[[0.0, 1.0]] * 3
    )
    rebuild = mocker.patch("services.policy_runtime.schedule_rebuild")
    assert db.prune_database(["keep"])["training_deleted"] == 2
    assert training._training_collection.get(include=[])["ids"] == ["keep"]
    rebuild.assert_called_once()


def test_rendered_vector_cannot_be_restamped_as_raw(mocker):
    from routes import training as route

    pixels = b"edited"
    rendered = source_embeddings.NeutralSource(
        pixels,
        source_embeddings.RENDERED_PREVIEW_PROVENANCE,
        source_embeddings.rendered_preview_fingerprint(pixels),
    )
    record = {
        "ids": ["p"],
        "embeddings": [[1.0, 0.0]],
        "metadatas": [source_embeddings.stamp_metadata({}, rendered)],
    }
    raw = source_embeddings.NeutralSource(
        b"raw", source_embeddings.RAW_PREVIEW_PROVENANCE, "fp"
    )
    mocker.patch.object(source_embeddings, "resolve_neutral_source", return_value=raw)
    mocker.patch.object(chroma, "get_image", return_value=record)
    mocker.patch.object(chroma, "get_images", return_value=record)
    mocker.patch.object(training, "get_training_source_records", return_value={})
    mocker.patch.object(source_embeddings, "decode_for_embedding", return_value=None)
    generate = mocker.patch.object(
        route, "_compute_clip_embedding", return_value=[0.0, 1.0]
    )
    for result in (
        route._resolve_training_source("p", pixels, "raw.dng"),
        route._resolve_training_sources_batch([("p", pixels, "raw.dng")])["p"],
    ):
        assert result[0] == [0.0, 1.0]
        assert result[3]["source_embedding_fingerprint"] == raw.fingerprint
    assert generate.call_count == 2


def test_large_registration_publishes_only_the_complete_set(catalog):
    run_migrations(catalog)
    client = app.test_client()
    count = 100_001
    job = client.post(
        "/operations", json={"kind": "edit", "registration_size": count}
    ).get_json()["results"]["job"]
    key = job["job_id"]
    url = f"/operations/{key}/register"
    assert client.post(url, json={"item_ids": ["0"], "final": True}).status_code == 409
    for i in range(0, count, 5000):
        stop = min(i + 5000, count)
        response = client.post(
            url,
            json={"item_ids": [str(n) for n in range(i, stop)], "final": stop == count},
        )
        assert response.status_code == 200
        if i == 0:
            assert operations.get_job_item(catalog, key, "0") is None
    assert operations.get_job_item(catalog, key, "100000")["state"] == "queued"
    ack = client.post(
        f"/operations/{key}/items",
        json={"items": [{"item_id": "0", "state": "succeeded"}]},
    )
    assert ack.status_code == 200 and len(ack.data) < 512


def test_pressure_never_escalates_explicit_gpu_limit_or_strands_ticket(mocker):
    mocker.patch.object(config, "STYLEAI_GPU_BATCH_SIZE", 1)
    for level in ("critical", "constrained"):
        mocker.patch.object(
            operations, "refresh_system_pressure", return_value={"level": level}
        )
        assert operations.recommended_gpu_batch_size() == 1
    admission = operations.ResourceAdmission({"image_bytes": 10})
    admission.update_capacities({"image_bytes": 4})
    with (
        pytest.raises(ValueError, match="budget"),
        admission.acquire({"image_bytes": 5}),
    ):
        pytest.fail("oversized batch was admitted")
    assert admission.snapshot()["waiting"] == 0


def _synthetic_training_source(photo_id, vector):
    """Complete stamped RAW evidence tuple without any model or ExifTool work."""
    source = source_embeddings.NeutralSource(
        b"raw-" + photo_id.encode(),
        source_embeddings.RAW_PREVIEW_PROVENANCE,
        f"fingerprint-{photo_id}",
    )
    return (
        vector,
        b"",
        source.provenance,
        source_embeddings.stamp_metadata({}, source),
    )


def _stub_source_resolver(mocker, vectors):
    return mocker.patch.object(
        training_route,
        "_resolve_training_sources_batch",
        side_effect=lambda items, **_kwargs: {
            photo_id: _synthetic_training_source(photo_id, vectors[photo_id])
            for photo_id, _rendered, _filepath in items
        },
    )


def _stored_training_metadata(photo_id):
    record = training._training_collection.get(ids=[photo_id], include=["metadatas"])
    metadatas = record.get("metadatas") or []
    return metadatas[0] if metadatas else None


def _seeded_metadata(photo_id, develop_settings, *, verified=True):
    source = source_embeddings.NeutralSource(
        b"",
        source_embeddings.RAW_PREVIEW_PROVENANCE,
        f"fingerprint-{photo_id}",
    )
    metadata = source_embeddings.stamp_metadata({}, source)
    metadata.update(
        {
            "photo_id": photo_id,
            "has_embedding": True,
            "is_panorama": False,
            "source_provenance": source_embeddings.RAW_PREVIEW_PROVENANCE,
            "develop_settings": json.dumps(develop_settings),
            "canonical_settings": "{}",
            "captured_at": "2020-01-01 00:00:00",
            "label": "seed",
        }
    )
    if verified:
        metadata["verified_raw_training_source"] = True
    return metadata


def test_add_batch_writes_exact_bounded_upsert_groups(catalog, mocker):
    mocker.patch.object(training, "TRAINING_WRITE_BATCH_SIZE", 2)
    vectors = {f"p{i}": [float(i + 1), 0.0] for i in range(5)}
    resolver = _stub_source_resolver(mocker, vectors)
    training._ensure_initialized()
    upsert = mocker.spy(training._training_collection, "upsert")
    chroma._ensure_initialized()

    client = app.test_client()
    response = client.post(
        "/training/add-batch",
        json={
            "examples": [
                {"photo_id": f"p{i}", "develop_settings": {"Exposure2012": i / 10}}
                for i in range(5)
            ],
            "rebuild_policies": False,
        },
    )

    assert response.status_code == 200
    payload = response.get_json()["results"]
    assert [result["photo_id"] for result in payload["results"]] == [
        f"p{i}" for i in range(5)
    ]
    assert all(result["status"] == "ok" for result in payload["results"])
    assert payload["added"] == 5

    assert [call.kwargs["ids"] for call in upsert.call_args_list] == [
        ["p0", "p1"],
        ["p2", "p3"],
        ["p4"],
    ]
    assert [
        [photo_id for photo_id, _rendered, _filepath in call.args[0]]
        for call in resolver.call_args_list
    ] == [["p0", "p1"], ["p2", "p3"], ["p4"]]

    stored = training._training_collection.get(
        ids=[f"p{i}" for i in range(5)], include=["metadatas", "embeddings"]
    )
    metadata_by_id = dict(zip(stored["ids"], stored["metadatas"]))
    embedding_by_id = dict(zip(stored["ids"], stored["embeddings"]))
    for i in range(5):
        metadata = metadata_by_id[f"p{i}"]
        assert json.loads(metadata["develop_settings"])["Exposure2012"] == i / 10
        assert metadata["source_provenance"] == "raw_preview"
        assert metadata["verified_raw_training_source"] is True
        assert metadata["source_embedding_fingerprint"] == f"fingerprint-p{i}"
        np.testing.assert_allclose(embedding_by_id[f"p{i}"], vectors[f"p{i}"])
    # The bounded write path must never touch the isolated image index.
    assert chroma.collection.count() == 0


def test_add_batch_skip_refresh_and_force_retrain_readback(catalog, mocker):
    _stub_source_resolver(
        mocker, {"verified": [1.0, 0.0], "legacy": [0.0, 1.0], "fresh": [0.5, 0.5]}
    )
    training._ensure_initialized()
    training._training_collection.upsert(
        ids=["verified", "legacy"],
        embeddings=[[1.0, 0.0], [0.0, 1.0]],
        metadatas=[
            _seeded_metadata("verified", {"Exposure2012": -1.0}),
            _seeded_metadata("legacy", {"Exposure2012": -2.0}, verified=False),
        ],
    )
    client = app.test_client()
    response = client.post(
        "/training/add-batch",
        json={
            "force_retrain": False,
            "examples": [
                {"photo_id": "verified", "develop_settings": {"Exposure2012": 2.0}},
                {"photo_id": "legacy", "develop_settings": {"Exposure2012": 3.0}},
                {"photo_id": "fresh", "develop_settings": {"Exposure2012": 4.0}},
            ],
            "rebuild_policies": False,
        },
    )

    assert response.status_code == 200
    results = {
        result["photo_id"]: result
        for result in response.get_json()["results"]["results"]
    }
    assert results["verified"]["status"] == "ok"
    assert results["verified"]["warning"] == "Skipped verified: Already trained"
    assert results["legacy"]["status"] == "ok"
    assert "warning" not in results["legacy"]
    assert results["fresh"]["status"] == "ok"

    verified = _stored_training_metadata("verified")
    assert json.loads(verified["develop_settings"])["Exposure2012"] == -1.0
    legacy = _stored_training_metadata("legacy")
    assert json.loads(legacy["develop_settings"])["Exposure2012"] == 3.0
    assert legacy["verified_raw_training_source"] is True
    fresh = _stored_training_metadata("fresh")
    assert json.loads(fresh["develop_settings"])["Exposure2012"] == 4.0

    response = client.post(
        "/training/add-batch",
        json={
            "force_retrain": True,
            "examples": [
                {"photo_id": "verified", "develop_settings": {"Exposure2012": 9.0}}
            ],
            "rebuild_policies": False,
        },
    )
    assert response.status_code == 200
    result = response.get_json()["results"]["results"][0]
    assert result["status"] == "ok" and "warning" not in result
    verified = _stored_training_metadata("verified")
    assert json.loads(verified["develop_settings"])["Exposure2012"] == 9.0


def test_add_batch_isolates_bad_vector_and_updates_ledger(catalog, mocker):
    vectors = {"bad": [1.0, 0.0, 0.5], "ok1": [1.0, 0.0], "ok2": [0.0, 1.0]}
    _stub_source_resolver(mocker, vectors)
    training._ensure_initialized()
    collection = training._training_collection
    collection.upsert(
        ids=["seed"],
        embeddings=[[0.5, 0.5]],
        metadatas=[_seeded_metadata("seed", {"Exposure2012": 0.0})],
    )
    run_migrations(catalog)
    job, _ = operations.create_job(
        catalog, kind="training", item_ids=["ok1", "bad", "ok2"]
    )
    client = app.test_client()
    response = client.post(
        "/training/add-batch",
        json={
            "job_id": job["job_id"],
            "examples": [
                {"photo_id": photo_id, "develop_settings": {"Exposure2012": 1.0}}
                for photo_id in ("ok1", "bad", "ok2")
            ],
            "rebuild_policies": False,
        },
    )

    assert response.status_code == 200
    results = {
        result["photo_id"]: result
        for result in response.get_json()["results"]["results"]
    }
    assert results["ok1"]["status"] == "ok"
    assert results["ok2"]["status"] == "ok"
    assert results["bad"]["status"] == "error"
    assert "dimension" in results["bad"]["error"].lower()

    assert collection.get(ids=["bad"], include=[])["ids"] == []
    assert sorted(collection.get(include=[])["ids"]) == ["ok1", "ok2", "seed"]

    items = {
        item["item_id"]: item
        for item in operations.get_job(catalog, job["job_id"])["items"]
    }
    assert items["ok1"]["state"] == "succeeded"
    assert items["ok2"]["state"] == "succeeded"
    assert items["bad"]["state"] == "failed"
    assert "dimension" in (items["bad"]["error"] or "").lower()


@pytest.mark.parametrize("photo_ids", [["w1a", "w1b"], ["w1a", "w1b", "w2a", "w2b"]])
def test_add_batch_cancel_between_groups_keeps_first_group(catalog, mocker, photo_ids):
    mocker.patch.object(training, "TRAINING_WRITE_BATCH_SIZE", 2)
    _stub_source_resolver(
        mocker, {photo_id: [1.0, 0.0] for photo_id in ("w1a", "w1b", "w2a", "w2b")}
    )
    rebuild = mocker.patch("services.policy_runtime.request_rebuild")
    training._ensure_initialized()
    collection = training._training_collection
    run_migrations(catalog)
    job, _ = operations.create_job(catalog, kind="training", item_ids=photo_ids)
    original_set_item_states = operations.set_item_states

    def cancel_after_first_success(db_path, job_id, updates):
        original_set_item_states(db_path, job_id, updates)
        if any(update.get("state") == "succeeded" for update in updates):
            operations.request_cancel(db_path, job_id)

    mocker.patch.object(
        operations, "set_item_states", side_effect=cancel_after_first_success
    )
    client = app.test_client()
    response = client.post(
        "/training/add-batch",
        json={
            "job_id": job["job_id"],
            "examples": [
                {"photo_id": photo_id, "develop_settings": {"Exposure2012": 1.0}}
                for photo_id in photo_ids
            ],
        },
    )

    assert response.status_code == 200
    results = response.get_json()["results"]["results"]
    assert [result["photo_id"] for result in results] == ["w1a", "w1b"]
    assert sorted(collection.get(include=[])["ids"]) == ["w1a", "w1b"]
    rebuild.assert_not_called()

    items = {
        item["item_id"]: item["state"]
        for item in operations.get_job(catalog, job["job_id"])["items"]
    }
    assert items["w1a"] == "succeeded"
    assert items["w1b"] == "succeeded"
    for photo_id in photo_ids[2:]:
        assert items[photo_id] == "canceled"


def test_add_batch_repeated_photo_id_splits_write_windows(catalog, mocker):
    mocker.patch.object(training, "TRAINING_WRITE_BATCH_SIZE", 2)
    _stub_source_resolver(mocker, {"dup": [1.0, 0.0]})
    training._ensure_initialized()
    upsert = mocker.spy(training._training_collection, "upsert")
    client = app.test_client()
    response = client.post(
        "/training/add-batch",
        json={
            "examples": [{"photo_id": "dup", "develop_settings": {}}] * 3,
            "rebuild_policies": False,
        },
    )

    assert response.status_code == 200
    results = response.get_json()["results"]["results"]
    assert [result["status"] for result in results] == ["ok", "ok", "ok"]
    assert "warning" not in results[0]
    assert results[1]["warning"] == "Skipped dup: Already trained"
    assert results[2]["warning"] == "Skipped dup: Already trained"
    assert [call.kwargs["ids"] for call in upsert.call_args_list] == [["dup"]]


def test_partial_training_deletion_can_restore_original_examples(catalog, monkeypatch):
    from chromadb.errors import InternalError
    from services import policy_runtime
    from test_policy_runtime import _examples

    run_migrations(catalog)
    server_lifecycle.recover_catalog_session()
    chroma.add_image("keep", [1.0, 0.0], {"title": "search"})
    training._ensure_initialized()
    collection = training._training_collection
    collection.add(ids=["keep", "other"], embeddings=[[1.0, 0.0], [0.0, 1.0]])
    with monkeypatch.context() as patch:
        patch.setattr(
            training, "iter_training_examples_with_embeddings", lambda **kw: _examples()
        )
        generation = policy_runtime.rebuild_active_generation()["generation_id"]
    assert policy_runtime.active_generation_id() == generation
    monkeypatch.setattr(training, "TRAINING_PAGE_SIZE", 1)
    original = collection.get

    def fail_second_page(**kwargs):
        if collection.count() == 1:
            raise InternalError("simulated storage failure")
        return original(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(collection, "get", fail_second_page)
        response = app.test_client().delete("/training/all")
    assert response.status_code == 500
    assert "1 of 2" in response.get_json()["error"]
    assert collection.count() == 1
    assert policy_runtime.active_generation_id() is None
    assert chroma.get_image("keep")["metadatas"][0]["title"] == "search"
    (backup,) = (Path(catalog) / "backups").glob("*-pre-delete-training-*.zip")
    assert db.restore_backup_archive(str(backup))["success"]
    assert training.get_training_count() == 2
    assert policy_runtime.active_generation_id() == generation
    policy_runtime.invalidate_runtime_cache()
    assert chroma.get_image("keep")["metadatas"][0]["title"] == "search"
