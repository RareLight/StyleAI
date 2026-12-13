"""Tests for routes/style_edit.py — covers POST /style_edit."""

import io
import json
import pytest

from core.migrations import run_migrations
from services import operations
from services.source_embeddings import SOURCE_METRIC_KEYS
from services.style_engine import StyleEngineResult
from styleai_server import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def available_policy_generation(mocker):
    mocker.patch(
        "routes.style_edit.policy_runtime.active_generation_id",
        return_value="generation-test",
    )
    mocker.patch(
        "routes.style_edit.policy_runtime._load_generation_artifacts",
        return_value={"partition": object()},
    )


def test_style_edit_missing_images_returns_400(client):
    response = client.post("/style_edit", data={"photo_id": "photo-1"})
    assert response.status_code == 400
    json_data = response.get_json()
    assert "error" in json_data


def test_style_edit_mismatched_lengths_returns_400(client):
    data = {
        "image": (io.BytesIO(b"fakejpeg"), "test.jpg"),
        "photo_id": ["photo-1", "photo-2"],
    }
    response = client.post("/style_edit", data=data, content_type="multipart/form-data")
    assert response.status_code == 400
    json_data = response.get_json()
    assert "Mismatch" in json_data["error"]


@pytest.mark.parametrize("field", ("profile_mode", "hdr_mode"))
def test_style_edit_rejects_invalid_rendering_mode(client, field):
    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"fakejpeg"), "test.jpg"),
            "photo_id": "photo-1",
            field: "sometimes",
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["results"] is None
    assert field in payload["error"]


def test_style_edit_single_photo_success(client, mocker):
    mocker.patch(
        "routes.style_edit._run_single_style_edit",
        return_value={
            "recipe": {"exposure": 0.5, "contrast": 10},
            "confidence": 0.85,
            "source": "ml_predictive",
        },
    )

    data = {
        "image": (io.BytesIO(b"fakejpegbytes"), "test.jpg"),
        "photo_id": "photo-123",
        "camera_profile": "Adobe Standard",
    }
    response = client.post("/style_edit", data=data, content_type="multipart/form-data")
    assert response.status_code == 200
    json_data = response.get_json()
    assert json_data.get("error") is None
    res = json_data["results"]
    assert res["recipe"]["exposure"] == 0.5
    assert res["confidence"] == 0.85
    assert res["source"] == "ml_predictive"


def test_style_edit_batch_photos_success(client, mocker):
    mocker.patch(
        "routes.style_edit._run_single_style_edit",
        side_effect=[
            {"photo_id": "photo-1", "recipe": {"exposure": 0.2}, "confidence": 0.8},
            {"photo_id": "photo-2", "recipe": {"exposure": -0.1}, "confidence": 0.9},
        ],
    )

    data = {
        "image": [
            (io.BytesIO(b"fake1"), "test1.jpg"),
            (io.BytesIO(b"fake2"), "test2.jpg"),
        ],
        "photo_id": ["photo-1", "photo-2"],
    }
    response = client.post("/style_edit", data=data, content_type="multipart/form-data")
    assert response.status_code == 200
    json_data = response.get_json()
    assert json_data.get("error") is None
    res = json_data["results"]
    assert res["status"] == "ok"
    assert res["batch_size"] == 2
    items = res["results"]
    assert len(items) == 2
    assert items[0]["photo_id"] == "photo-1"
    assert items[1]["photo_id"] == "photo-2"


def test_versioned_batch_preserves_per_photo_contracts(client, mocker, tmp_path):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(
        db_path, kind="edit", item_ids=["photo-1", "photo-2"]
    )
    run_batch = mocker.patch(
        "routes.style_edit._run_coherent_style_edit_batch",
        return_value=(
            [
                {
                    "status": "success",
                    "photo_id": "photo-1",
                    "engine": "policy_v2",
                    "confidence": 0.9,
                },
                {
                    "status": "skipped",
                    "photo_id": "photo-2",
                    "engine": "none",
                    "skip_reason": "low_confidence",
                },
            ],
            {"tier_counts": {"independent": 2}},
        ),
    )
    item_contracts = [
        {
            "photo_id": "photo-1",
            "capture_time": 100.0,
            "camera_make": "Canon",
            "camera_model": "R5",
            "camera_profile": "Adobe Color",
            "lens": "70-200",
            "iso": 400,
            "aperture": 2.8,
            "shutter_speed": "1/1000",
            "current_settings": {"Exposure2012": -0.25},
            "raw_filepath": "/photos/one.cr3",
        },
        {
            "photo_id": "photo-2",
            "capture_time": 100.1,
            "camera_make": "Canon",
            "camera_model": "R5",
            "camera_profile": "Adobe Color",
            "current_settings": {"Exposure2012": 0.1},
            "raw_filepath": "/photos/two.cr3",
        },
    ]

    response = client.post(
        "/style_edit",
        data={
            "image": [
                (io.BytesIO(b"first"), "one.jpg"),
                (io.BytesIO(b"second"), "two.jpg"),
            ],
            "photo_id": ["photo-1", "photo-2"],
            "job_id": job["job_id"],
            "items_json": json.dumps(item_contracts),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["error"] is None
    assert payload["results"]["contract_version"] == "style-edit-batch-v1"
    structured = run_batch.call_args.args[0]
    assert structured[0]["options"]["current_settings"] == {"Exposure2012": -0.25}
    assert structured[1]["options"]["raw_filepath"] == "/photos/two.cr3"
    assert structured[0]["options"]["generation_id"] == "generation-test"
    assert structured[1]["options"]["generation_id"] == "generation-test"
    stored = operations.get_job(db_path, job["job_id"])
    assert stored["details"]["generation_id"] == "generation-test"
    assert [item["state"] for item in stored["items"]] == [
        "committing",
        "committing",
    ]
    assert stored["items"][1]["result"]["outcome"] == "skipped"
    assert stored["items"][1]["result"]["skip_reason"] == "low_confidence"


def test_versioned_batch_rejects_mismatched_item_order(client, tmp_path, mocker):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(db_path, kind="edit", item_ids=["photo-1"])

    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"first"), "one.jpg"),
            "photo_id": "photo-1",
            "job_id": job["job_id"],
            "items_json": json.dumps([{"photo_id": "photo-other"}]),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert "multipart order" in response.get_json()["error"]


def test_versioned_batch_retry_uses_job_pinned_generation(client, tmp_path, mocker):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(
        db_path,
        kind="edit",
        item_ids=["photo-1"],
        details={"generation_id": "generation-old"},
    )
    run_batch = mocker.patch(
        "routes.style_edit._run_coherent_style_edit_batch",
        return_value=(
            [{"status": "success", "photo_id": "photo-1", "confidence": 0.9}],
            {"tier_counts": {"independent": 1}},
        ),
    )

    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"first"), "one.jpg"),
            "photo_id": "photo-1",
            "job_id": job["job_id"],
            "items_json": json.dumps([{"photo_id": "photo-1"}]),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert (
        run_batch.call_args.args[0][0]["options"]["generation_id"] == "generation-old"
    )
    assert (
        operations.get_job(db_path, job["job_id"])["details"]["generation_id"]
        == "generation-old"
    )


def test_versioned_batch_replays_committing_and_skips_terminal_items(
    client, tmp_path, mocker
):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(
        db_path, kind="edit", item_ids=["p1", "p2", "p3", "p4", "p5"]
    )
    saved_success = {
        "photo_id": "p1",
        "status": "success",
        "engine": "policy_v2",
        "edit": {"global": {"exposure": 0.5}},
        "edit_inference_id": "inference-1",
    }
    saved_skip = {
        "photo_id": "p4",
        "status": "skipped",
        "engine": "none",
        "skip_reason": "low_confidence",
    }
    operations.set_item_states(
        db_path,
        job["job_id"],
        [
            {
                "item_id": "p1",
                "state": "committing",
                "result": {"edit_response": saved_success},
            },
            {
                "item_id": "p2",
                "state": "succeeded",
                "result": {"edit_response": {"edit": {"global": {"exposure": 9}}}},
            },
            {
                "item_id": "p4",
                "state": "committing",
                "result": {"edit_response": saved_skip},
            },
            {
                "item_id": "p5",
                "state": "committing",
                "result": {"outcome": "success"},
            },
        ],
    )
    before = {
        item["item_id"]: item
        for item in operations.get_job(db_path, job["job_id"])["items"]
    }
    pending_skip = {
        "photo_id": "p3",
        "status": "skipped",
        "engine": "none",
        "skip_reason": "ambiguous_policy_match",
    }
    pending_error = {
        "photo_id": "p5",
        "status": "error",
        "engine": "error",
        "error": "model unavailable",
    }
    run_batch = mocker.patch(
        "routes.style_edit._run_coherent_style_edit_batch",
        return_value=(
            [pending_skip, pending_error],
            {"tier_counts": {"independent": 1}},
        ),
    )

    def post(ids):
        return client.post(
            "/style_edit",
            data={
                "image": [
                    (io.BytesIO(b"image"), f"{photo_id}.jpg") for photo_id in ids
                ],
                "photo_id": ids,
                "job_id": job["job_id"],
                "items_json": json.dumps([{"photo_id": photo_id} for photo_id in ids]),
            },
            content_type="multipart/form-data",
        )

    response = post(["p3", "p1", "p2", "p4", "p5"])
    assert response.status_code == 200
    body = response.get_json()["results"]
    terminal_skip = {
        "photo_id": "p2",
        "status": "skipped",
        "engine": "none",
        "skip_reason": "operation_item_already_terminal",
    }
    assert body["results"] == [
        pending_skip,
        saved_success,
        terminal_skip,
        saved_skip,
        pending_error,
    ]
    assert body["diagnostics"]["replayed_count"] == 2
    assert [item["photo_id"] for item in run_batch.call_args.args[0]] == ["p3", "p5"]
    after = {
        item["item_id"]: item
        for item in operations.get_job(db_path, job["job_id"])["items"]
    }
    assert all(after[photo_id] == before[photo_id] for photo_id in ("p1", "p2", "p4"))
    assert after["p3"]["result"]["edit_response"] == pending_skip
    assert after["p5"]["state"] == "failed"
    assert after["p5"]["result"]["edit_response"] == pending_error
    run_batch.reset_mock()

    response = post(["p1", "p2", "p4", "p3", "p5"])
    assert response.status_code == 200
    body = response.get_json()["results"]
    assert body["results"] == [
        saved_success,
        terminal_skip,
        saved_skip,
        pending_skip,
        pending_error,
    ]
    assert body["diagnostics"] == {"replayed_count": 4}
    run_batch.assert_not_called()


def test_edit_retry_and_application_receipts_survive_generation_prune(
    client, tmp_path, mocker, monkeypatch
):
    import config
    from routes import style_edit as edit_route
    from services import chroma, edit_history, policy_store, training

    chroma.unload_collections()
    training.unload_collections()
    db_path = str(tmp_path / "styleai.db")
    monkeypatch.setattr(config, "DB_PATH", db_path)
    connection = policy_store.connect_policy_store(db_path)

    def activate(generation_id):
        policy_store.create_generation(
            connection,
            generation_id=generation_id,
            algorithm_version="v2",
            feature_schema_version="f1",
            target_schema_version="t1",
        )
        policy_store.add_policy_model(
            connection,
            generation_id=generation_id,
            policy_id="policy-1",
            hard_partition_key="sdr",
            expert_index=0,
            estimator_type="ridge",
            artifact_name=f"{generation_id}/policy.joblib",
        )
        policy_store.activate_generation(connection, generation_id)

    def post(job_id, ids):
        return client.post(
            "/style_edit",
            data={
                "image": [
                    (io.BytesIO(b"preview"), f"{photo_id}.jpg") for photo_id in ids
                ],
                "photo_id": ids,
                "job_id": job_id,
                "items_json": json.dumps(
                    [
                        {
                            "photo_id": photo_id,
                            "current_settings": {"Exposure2012": 0.0},
                        }
                        for photo_id in ids
                    ]
                ),
            },
            content_type="multipart/form-data",
        )

    try:
        activate("generation-a")
        edit_route.policy_runtime.active_generation_id.side_effect = lambda: (
            policy_store.get_active_generation(connection)["generation_id"]
        )
        load_artifacts = edit_route.policy_runtime._load_generation_artifacts
        source = mocker.patch(
            "routes.style_edit._prepare_batch_source_embeddings",
            side_effect=lambda items, _job_id: [
                {
                    "embedding": [1.0, 0.0],
                    "source_provenance": "raw_preview",
                    "source_metrics": {},
                    "cache_hit": True,
                }
                for _item in items
            ],
        )

        def predict(**kwargs):
            exposure = 0.5 if kwargs["photo_id"] == "p1" else -0.25
            return StyleEngineResult(
                recipe={
                    "summary": "Policy recipe",
                    "global": {"exposure": exposure},
                    "warnings": [],
                },
                confidence=0.9,
                matched_count=12,
                generation_id=kwargs["generation_id"],
                policy_id="policy-1",
                hard_partition_key="sdr",
                entropy=0.1,
                absolute_target={"exposure": exposure},
            )

        model = mocker.patch(
            "routes.style_edit.style_engine.generate_style_edit", side_effect=predict
        )
        mocker.patch(
            "routes.style_edit.style_engine.generate_style_edit_batch",
            side_effect=lambda inputs, *, generation_id: [
                model(**item, generation_id=generation_id) for item in inputs
            ],
        )
        job, _ = operations.create_job(db_path, kind="edit", item_ids=["p1", "p2"])
        first = post(job["job_id"], ["p1", "p2"])
        assert first.status_code == 200
        first_results = first.get_json()["results"]["results"]
        assert [item["status"] for item in first_results] == ["success", "success"]
        inference_ids = [item["edit_inference_id"] for item in first_results]
        assert len(set(inference_ids)) == 2
        assert model.call_count == 2
        assert source.call_count == 1
        assert all(
            call.kwargs["generation_id"] == "generation-a"
            for call in model.call_args_list
        )
        original_history = [
            edit_history.get_inference(db_path=db_path, inference_id=inference_id)
            for inference_id in inference_ids
        ]
        assert all(row["generation_id"] == "generation-a" for row in original_history)
        assert all(
            [event["event_kind"] for event in row["events"]] == ["generated"]
            for row in original_history
        )

        canceled_job, _ = operations.create_job(
            db_path,
            kind="edit",
            item_ids=["cancel-photo"],
            details={"generation_id": "generation-a"},
        )
        activate("generation-b")
        assert policy_store.prune_inactive_generations(connection) == []
        load_artifacts.reset_mock()
        retry = post(job["job_id"], ["p1", "p2"])
        assert retry.status_code == 200
        assert retry.get_json()["results"]["results"] == first_results
        assert retry.get_json()["results"]["diagnostics"]["replayed_count"] == 2
        load_artifacts.assert_called_once_with("generation-a")
        assert model.call_count == 2
        assert source.call_count == 1
        assert [
            edit_history.get_inference(db_path=db_path, inference_id=inference_id)
            for inference_id in inference_ids
        ] == original_history

        events = [
            {
                "edit_inference_id": inference_id,
                "idempotency_key": f"application:{inference_id}",
                "status": "apply_confirmed",
                "current_settings": {
                    "Exposure2012": first_results[index]["edit"]["global"]["exposure"]
                },
                "global_applied": True,
                "applied_to_virtual_copy": index == 1,
                "applied_copy_name": "Styled Copy" if index == 1 else "",
            }
            for index, inference_id in enumerate(inference_ids)
        ]
        receipt = client.post("/style_edit/events/application", json={"events": events})
        assert receipt.status_code == 200
        first_events = receipt.get_json()["results"]["events"]
        assert len(first_events) == 2
        assert first_events[0]["details"]["applied_to_virtual_copy"] is False
        assert first_events[1]["details"]["applied_to_virtual_copy"] is True
        assert first_events[1]["details"]["applied_copy_name"] == "Styled Copy"

        operations.request_cancel(db_path, canceled_job["job_id"])
        canceled = post(canceled_job["job_id"], ["cancel-photo"])
        assert canceled.status_code == 422
        assert canceled.get_json()["error"] == "canceled"
        assert model.call_count == 2
        assert policy_store.prune_inactive_generations(connection) == []
        assert operations.recover_interrupted_jobs(db_path) == 1
        assert policy_store.prune_inactive_generations(connection) == ["generation-a"]
        assert (
            policy_store.get_active_generation(connection)["generation_id"]
            == "generation-b"
        )

        repeated = client.post(
            "/style_edit/events/application", json={"events": events}
        )
        assert repeated.status_code == 200
        repeated_events = repeated.get_json()["results"]["events"]
        assert [event["event_id"] for event in repeated_events] == [
            event["event_id"] for event in first_events
        ]
        for inference_id, first_event, original in zip(
            inference_ids, first_events, original_history, strict=True
        ):
            history = edit_history.get_inference(
                db_path=db_path, inference_id=inference_id
            )
            assert history["generation_id"] == "generation-a"
            assert [event["event_kind"] for event in history["events"]] == [
                "generated",
                "apply_confirmed",
            ]
            assert history["events"][0]["event_id"] == original["events"][0]["event_id"]
            assert history["events"][1]["event_id"] == first_event["event_id"]
    finally:
        connection.close()
        chroma.unload_collections()
        training.unload_collections()


@pytest.fixture
def burst_route(client, tmp_path, mocker, monkeypatch):
    import config
    from services import chroma, edit_burst_coherence, training

    chroma.unload_collections()
    training.unload_collections()
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setenv("STYLEAI_EDIT_BURST_COHERENCE", "1")
    monkeypatch.delenv("STYLEAI_EDIT_BURST_EXACT_REUSE", raising=False)
    mocker.patch(
        "routes.style_edit.operations.pressure_snapshot",
        return_value={"level": "normal"},
    )
    exposures = {}
    mocker.patch(
        "routes.style_edit._prepare_batch_source_embeddings",
        side_effect=lambda items, _job_id: [
            {
                "embedding": [1.0, 0.0],
                "source_provenance": "raw_preview",
                "source_metrics": {key: 0.25 for key in SOURCE_METRIC_KEYS},
                "cache_hit": True,
            }
            for _ in items
        ],
    )

    def predict(**kwargs):
        exposure = exposures[kwargs["photo_id"]]
        if exposure is None:
            return StyleEngineResult({}, 0.0, 0, engine="error", error="model failed")
        return StyleEngineResult(
            {"summary": "Synthetic", "global": {"exposure": exposure}, "warnings": []},
            0.9,
            12,
            generation_id=kwargs["generation_id"],
            policy_id="policy-1",
            hard_partition_key="sdr",
            entropy=0.1,
            absolute_target={"exposure": exposure},
        )

    model = mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit", side_effect=predict
    )
    mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit_batch",
        side_effect=lambda inputs, *, generation_id: [
            model(**item, generation_id=generation_id) for item in inputs
        ],
    )
    job_ids = []

    def create(ids, generation_id=None):
        job, _ = operations.create_job(
            db_path,
            kind="edit",
            item_ids=ids,
            details={"generation_id": generation_id} if generation_id else None,
        )
        job_ids.append(job["job_id"])
        return job["job_id"]

    def post(job_id, records):
        raw_items = []
        for record in records:
            exposures[record["photo_id"]] = record.get("exposure", 0.5)
            raw_items.append(
                {
                    "photo_id": record["photo_id"],
                    "capture_time": record.get("capture_time"),
                    "camera_make": "Canon",
                    "camera_model": record.get("camera_model", "R5"),
                    "camera_profile": record.get("camera_profile", "Adobe Color"),
                    "current_settings": record.get(
                        "current_settings", {"Exposure2012": 0.0}
                    ),
                    "iso": record.get("iso"),
                }
            )
        response = client.post(
            "/style_edit",
            data={
                "image": [
                    (io.BytesIO(b"preview"), f"{item['photo_id']}.jpg")
                    for item in raw_items
                ],
                "photo_id": [item["photo_id"] for item in raw_items],
                "items_json": json.dumps(raw_items),
                "job_id": job_id,
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 200, response.get_json()
        return response.get_json()["results"]

    try:
        yield db_path, create, post, model
    finally:
        for job_id in job_ids:
            edit_burst_coherence.clear_job_boundaries(db_path, job_id)
        chroma.unload_collections()
        training.unload_collections()


def test_cross_request_burst_preserves_recipes_and_stops_at_incompatible_member(
    burst_route, monkeypatch
):
    from services import edit_burst_coherence

    monkeypatch.setenv("STYLEAI_EDIT_BURST_EXACT_REUSE", "1")
    db_path, create, post, model = burst_route
    job = create(["a", "b", "c", "d", "e"])
    first_record = {"photo_id": "a", "capture_time": 100.0, "exposure": 0.1}
    first = post(job, [first_record])["results"][0]
    old_group = first["burst_coherence"]["group_id"]
    assert old_group and first["burst_coherence"]["group_size"] == 1
    next_batch = post(
        job,
        [
            {"photo_id": "b", "capture_time": 100.1, "exposure": 0.2},
            {"photo_id": "c", "capture_time": 100.2, "exposure": 0.3},
        ],
    )
    assert next_batch["diagnostics"]["continued_member_count"] == 2
    for result, exposure in zip(next_batch["results"], (0.2, 0.3), strict=True):
        assert result["edit"]["global"]["exposure"] == exposure
        assert result["burst_coherence"]["group_id"] == old_group
        assert result["burst_coherence"]["group_size"] == 3
        assert result["burst_coherence"]["tier"] == "policy_coherent"
        assert result["burst_coherence"]["fallback_reason"] == (
            "cross_request_exact_reuse_disabled"
        )
    key = (db_path, job, "generation-test")
    cached = edit_burst_coherence.get_boundary(key)
    replay = post(job, [first_record])
    assert replay["results"] == [first]
    assert edit_burst_coherence.get_boundary(key) == cached
    assert model.call_count == 3
    broken = post(
        job,
        [
            {"photo_id": "d", "capture_time": 100.3, "camera_model": "R6"},
            {"photo_id": "e", "capture_time": 100.4},
        ],
    )
    assert broken["diagnostics"]["continued_member_count"] == 0
    assert all(
        result["burst_coherence"]["group_id"] != old_group
        for result in broken["results"]
    )


def test_opted_in_same_request_exact_reuse_returns_persisted_recipe(
    burst_route, monkeypatch
):
    from services import edit_history

    monkeypatch.setenv("STYLEAI_EDIT_BURST_EXACT_REUSE", "1")
    db_path, create, post, _model = burst_route
    job = create(["a", "b"])
    batch = post(
        job,
        [
            {"photo_id": "a", "capture_time": 100.0, "exposure": 0.1},
            {"photo_id": "b", "capture_time": 100.1, "exposure": 0.2},
        ],
    )["results"]
    assert [result["status"] for result in batch] == ["success", "success"]
    assert batch[1]["burst_coherence"]["tier"] == "global_target_reuse"
    assert batch[1]["edit"]["global"]["exposure"] == pytest.approx(0.1)
    history = edit_history.get_inference(
        db_path=db_path, inference_id=batch[1]["edit_inference_id"]
    )
    assert history["target_state"]["exposure"] == pytest.approx(
        batch[1]["edit"]["global"]["exposure"]
    )


def test_opted_in_exact_reuse_does_not_use_failed_representative(
    burst_route, monkeypatch, mocker
):
    from routes import style_edit as edit_route

    monkeypatch.setenv("STYLEAI_EDIT_BURST_EXACT_REUSE", "1")
    _db_path, create, post, _model = burst_route
    real_persist = edit_route._persist_edit_recipe

    def persist(photo_id, *args, **kwargs):
        if photo_id == "a":
            raise ValueError("injected persistence failure")
        return real_persist(photo_id, *args, **kwargs)

    mocker.patch("routes.style_edit._persist_edit_recipe", side_effect=persist)
    job = create(["a", "b"])
    batch = post(
        job,
        [
            {"photo_id": "a", "capture_time": 100.0, "exposure": 0.1},
            {"photo_id": "b", "capture_time": 100.1, "exposure": 0.2},
        ],
    )
    assert batch["results"][0]["status"] == "error"
    member = batch["results"][1]
    assert member["status"] == "success"
    assert member["burst_coherence"]["tier"] == "independent"
    assert (
        member["burst_coherence"]["fallback_reason"]
        == "representative_result_unavailable"
    )
    assert member["edit"]["global"]["exposure"] == pytest.approx(0.2)
    assert batch["diagnostics"]["tier_counts"]["global_target_reuse"] == 0


@pytest.mark.parametrize("failure", ["missing_time", "model_error"])
def test_cross_request_burst_does_not_cross_a_missing_or_failed_item(
    burst_route, failure
):
    _db_path, create, post, _model = burst_route
    job = create(["a", "bad", "later"])
    old_group = post(job, [{"photo_id": "a", "capture_time": 100.0}])["results"][0][
        "burst_coherence"
    ]["group_id"]
    bad = {
        "photo_id": "bad",
        "capture_time": None if failure == "missing_time" else 100.1,
        "exposure": None if failure == "model_error" else 0.5,
    }
    batch = post(job, [bad, {"photo_id": "later", "capture_time": 100.2}])
    assert batch["diagnostics"]["continued_member_count"] == 0
    assert batch["results"][1]["burst_coherence"]["group_id"] != old_group


def test_last_item_without_required_metadata_does_not_anchor(burst_route):
    from services import edit_burst_coherence

    db_path, create, post, _model = burst_route
    job = create(["a", "missing", "later"])
    post(
        job,
        [
            {"photo_id": "a", "capture_time": 100.0},
            {"photo_id": "missing", "capture_time": 100.1, "camera_profile": None},
        ],
    )
    assert edit_burst_coherence.get_boundary((db_path, job, "generation-test")) == (
        100.1,
        None,
    )
    later = post(job, [{"photo_id": "later", "capture_time": 100.2}])["results"][0]
    assert later["burst_coherence"]["representative_photo_id"] == "later"


def test_mixed_replay_and_new_suffix_can_continue_boundary(burst_route):
    _db_path, create, post, model = burst_route
    job = create(["a", "b"])
    first_record = {"photo_id": "a", "capture_time": 100.0}
    first = post(job, [first_record])["results"][0]
    batch = post(
        job,
        [first_record, {"photo_id": "b", "capture_time": 100.1}],
    )
    assert batch["results"][0] == first
    assert batch["diagnostics"]["replayed_count"] == 1
    assert batch["diagnostics"]["continued_member_count"] == 1
    assert (
        batch["results"][1]["burst_coherence"]["group_id"]
        == first["burst_coherence"]["group_id"]
    )
    assert model.call_count == 2


def test_mixed_terminal_gap_clears_boundary_before_new_members(burst_route):
    from services import edit_burst_coherence

    db_path, create, post, _model = burst_route
    job = create(["a", "gap", "b", "c"])
    first = post(job, [{"photo_id": "a", "capture_time": 100.0}])["results"][0]
    operations.set_item_states(
        db_path, job, [{"item_id": "gap", "state": "failed", "error": "failed"}]
    )
    batch = post(
        job,
        [
            {"photo_id": "gap", "capture_time": 100.1},
            {"photo_id": "b", "capture_time": 100.2},
        ],
    )
    assert batch["results"][0]["skip_reason"] == "operation_item_already_terminal"
    assert batch["diagnostics"]["continued_member_count"] == 0
    assert (
        batch["results"][1]["burst_coherence"]["group_id"]
        != first["burst_coherence"]["group_id"]
    )
    assert edit_burst_coherence.get_boundary((db_path, job, "generation-test")) == (
        100.2,
        None,
    )
    later = post(job, [{"photo_id": "c", "capture_time": 100.3}])["results"][0]
    assert later["burst_coherence"]["representative_photo_id"] == "c"


def test_cross_request_burst_splits_at_sixteen_and_isolates_jobs(burst_route):
    from services import edit_burst_coherence

    db_path, create, post, model = burst_route
    ids = [f"p{index:02d}" for index in range(18)]
    job = create(ids)
    records = [
        {"photo_id": photo_id, "capture_time": 100 + index * 0.05}
        for index, photo_id in enumerate(ids)
    ]
    first = post(job, records[:2])["results"]
    old_group = first[0]["burst_coherence"]["group_id"]
    for start in range(2, 16, 2):
        batch = post(job, records[start : start + 2])
        assert batch["diagnostics"]["continued_member_count"] == 2
        assert all(
            row["burst_coherence"]["group_id"] == old_group for row in batch["results"]
        )
    assert batch["results"][-1]["burst_coherence"]["group_size"] == 16
    last = post(job, records[16:])["results"]
    assert last[0]["burst_coherence"]["group_id"] != old_group
    assert (
        last[0]["burst_coherence"]["group_id"] == last[1]["burst_coherence"]["group_id"]
    )
    other_job = create(["other"], generation_id="generation-other")
    other = post(other_job, [{"photo_id": "other", "capture_time": 100.9}])["results"][
        0
    ]
    assert (
        other["burst_coherence"]["group_id"] != last[0]["burst_coherence"]["group_id"]
    )
    assert model.call_args.kwargs["generation_id"] == "generation-other"
    assert (
        edit_burst_coherence.get_boundary((db_path, other_job, "generation-test"))
        is None
    )
    assert (
        edit_burst_coherence.get_boundary((db_path, other_job, "generation-other"))
        is not None
    )


def test_out_of_order_burst_does_not_regress_boundary(burst_route):
    _db_path, create, post, _model = burst_route
    job = create(["first", "past", "descending-a", "descending-b", "future"])
    first = post(job, [{"photo_id": "first", "capture_time": 100.0}])["results"][0]
    past = post(job, [{"photo_id": "past", "capture_time": 99.0}])["results"][0]
    assert past["burst_coherence"]["group_id"] is None
    descending = post(
        job,
        [
            {"photo_id": "descending-a", "capture_time": 101.0},
            {"photo_id": "descending-b", "capture_time": 100.9},
        ],
    )
    assert descending["diagnostics"]["continued_member_count"] == 0
    future = post(job, [{"photo_id": "future", "capture_time": 100.1}])["results"][0]
    assert future["burst_coherence"]["group_id"] == first["burst_coherence"]["group_id"]


def test_failed_persistence_does_not_anchor_next_batch(burst_route, mocker):
    from routes import style_edit as edit_route

    _db_path, create, post, _model = burst_route
    real_persist = edit_route._persist_edit_recipe

    def persist(photo_id, *args, **kwargs):
        if photo_id == "a":
            raise ValueError("injected persistence failure")
        return real_persist(photo_id, *args, **kwargs)

    mocker.patch("routes.style_edit._persist_edit_recipe", side_effect=persist)
    job = create(["a", "b", "c"])
    first = post(
        job,
        [
            {"photo_id": "a", "capture_time": 100.0},
            {"photo_id": "b", "capture_time": 100.1},
        ],
    )["results"]
    assert first[0]["status"] == "error"
    assert first[1]["status"] == "success"
    later = post(job, [{"photo_id": "c", "capture_time": 100.2}])["results"][0]
    assert (
        later["burst_coherence"]["group_id"] != first[1]["burst_coherence"]["group_id"]
    )


def test_failed_continued_member_blocks_later_members(burst_route, mocker):
    from routes import style_edit as edit_route

    _db_path, create, post, _model = burst_route
    job = create(["a", "b", "c", "d"])
    first = post(job, [{"photo_id": "a", "capture_time": 100.0}])["results"][0]
    old_group = first["burst_coherence"]["group_id"]
    real_persist = edit_route._persist_edit_recipe

    def persist(photo_id, *args, **kwargs):
        if photo_id == "b":
            raise ValueError("injected persistence failure")
        return real_persist(photo_id, *args, **kwargs)

    mocker.patch("routes.style_edit._persist_edit_recipe", side_effect=persist)
    response = post(
        job,
        [
            {"photo_id": "b", "capture_time": 100.1},
            {"photo_id": "c", "capture_time": 100.2},
        ],
    )
    batch = response["results"]
    assert batch[0]["status"] == "error"
    assert batch[1]["status"] == "success"
    assert batch[1]["burst_coherence"]["group_id"] is None
    assert (
        batch[1]["burst_coherence"]["fallback_reason"]
        == "prior_member_persistence_failed"
    )
    assert response["diagnostics"]["continued_member_count"] == 0
    assert response["diagnostics"]["accepted_group_count"] == 0
    assert response["diagnostics"]["group_sizes"] == []
    later = post(job, [{"photo_id": "d", "capture_time": 100.3}])["results"][0]
    assert later["burst_coherence"]["group_id"] != old_group


def test_continuation_diagnostics_count_only_persisted_members(burst_route, mocker):
    from routes import style_edit as edit_route

    _db_path, create, post, _model = burst_route
    job = create(["a", "b", "c"])
    post(job, [{"photo_id": "a", "capture_time": 100.0}])
    real_persist = edit_route._persist_edit_recipe

    def persist(photo_id, *args, **kwargs):
        if photo_id == "c":
            raise ValueError("injected persistence failure")
        return real_persist(photo_id, *args, **kwargs)

    mocker.patch("routes.style_edit._persist_edit_recipe", side_effect=persist)
    response = post(
        job,
        [
            {"photo_id": "b", "capture_time": 100.1},
            {"photo_id": "c", "capture_time": 100.2},
        ],
    )
    assert [row["status"] for row in response["results"]] == ["success", "error"]
    assert response["diagnostics"]["continued_member_count"] == 1
    assert response["diagnostics"]["accepted_group_count"] == 1
    assert response["diagnostics"]["group_sizes"] == [2]
    assert response["results"][0]["burst_coherence"]["group_size"] == 3


@pytest.mark.parametrize("batch_mode", ["success", "raises", "misaligned"])
def test_partition_batch_dispatch_preserves_items_and_falls_back(
    burst_route, mocker, batch_mode
):
    _db_path, create, post, model = burst_route
    sources = [
        {
            "embedding": [1.0, 0.0],
            "source_provenance": "raw_preview",
            "source_metrics": {key: 0.2 + index * 0.1 for key in SOURCE_METRIC_KEYS},
            "cache_hit": True,
        }
        for index in range(3)
    ]
    mocker.patch(
        "routes.style_edit._prepare_batch_source_embeddings",
        return_value=[sources[0], None, sources[2]],
    )
    mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(
            sources[1]["embedding"],
            {"source_embedding_provenance": "raw_preview"},
            sources[1]["source_metrics"],
        ),
    )

    def run_batch(inputs, *, generation_id):
        if batch_mode == "raises":
            raise RuntimeError("injected shared failure")
        if batch_mode == "misaligned":
            return []
        return [model(**item, generation_id=generation_id) for item in inputs]

    batch_mock = mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit_batch",
        side_effect=run_batch,
    )
    job = create(["a", "b", "c"])
    response = post(
        job,
        [
            {
                "photo_id": photo_id,
                "capture_time": 100.0 + index * 0.1,
                "current_settings": {"Exposure2012": index},
                "camera_profile": f"Profile {index}",
                "iso": 100 + index,
            }
            for index, photo_id in enumerate(("a", "b", "c"))
        ],
    )
    assert [row["photo_id"] for row in response["results"]] == ["a", "b", "c"]
    assert all(row["status"] == "success" for row in response["results"])
    inputs = batch_mock.call_args.args[0]
    assert [item["photo_id"] for item in inputs] == ["a", "c"]
    for item, index in zip(inputs, (0, 2), strict=True):
        assert item["camera_profile"] == f"Profile {index}"
        assert item["iso"] == 100 + index
        assert item["current_settings"] == {"Exposure2012": index}
        assert item["source_metrics"] == sources[index]["source_metrics"]
    assert batch_mock.call_args.kwargs["generation_id"] == "generation-test"
    assert sorted(call.kwargs["photo_id"] for call in model.call_args_list) == [
        "a",
        "b",
        "c",
    ]
    assert response["diagnostics"]["partition_batch_items"] == (
        2 if batch_mode == "success" else 0
    )
    assert response["diagnostics"]["avoided_policy_predictions"] == 0


def test_mixed_generation_items_use_scalar_path(burst_route, mocker):
    from routes import style_edit as edit_route

    _db_path, create, _post, _model = burst_route
    job = create(["a", "b", "c"])
    items = [
        {
            "photo_id": photo_id,
            "filename": f"{photo_id}.jpg",
            "image_bytes": b"preview",
            "capture_time": 100.0 + index * 0.1,
            "options": {"generation_id": generation_id},
        }
        for index, (photo_id, generation_id) in enumerate(
            (("a", "generation-a"), ("b", "generation-b"), ("c", "generation-a"))
        )
    ]
    core = mocker.patch(
        "routes.style_edit._run_single_style_edit_core",
        side_effect=lambda **kwargs: {
            "photo_id": kwargs["photo_id"],
            "status": "skipped",
        },
    )
    batch = edit_route.style_engine.generate_style_edit_batch
    results, diagnostics = edit_route._run_coherent_style_edit_batch(items, job_id=job)
    assert [row["photo_id"] for row in results] == ["a", "b", "c"]
    assert core.call_count == 3
    batch.assert_not_called()
    assert diagnostics["partition_batch_items"] == 0


def test_partition_batch_interruption_returns_canceled(burst_route, client, mocker):
    db_path, create, _post, model = burst_route
    job = create(["a", "b"])

    def cancel_batch(_inputs, *, generation_id):
        assert generation_id == "generation-test"
        operations.request_cancel(db_path, job)
        raise InterruptedError

    mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit_batch",
        side_effect=cancel_batch,
    )
    response = client.post(
        "/style_edit",
        data={
            "job_id": job,
            "photo_id": ["a", "b"],
            "image": [(io.BytesIO(b"a"), "a.jpg"), (io.BytesIO(b"b"), "b.jpg")],
            "items_json": json.dumps(
                [
                    {"photo_id": "a", "capture_time": 100.0},
                    {"photo_id": "b", "capture_time": 100.1},
                ]
            ),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.get_json()["error"] == "canceled"
    model.assert_not_called()


@pytest.mark.parametrize("blocker", ["critical", "kill_switch"])
def test_cross_request_boundary_clears_under_pressure_or_kill_switch(
    burst_route, monkeypatch, blocker
):
    from routes import style_edit as edit_route

    _db_path, create, post, _model = burst_route
    job = create(["a", "b", "c"])
    first = post(job, [{"photo_id": "a", "capture_time": 100.0}])["results"][0]
    old_group = first["burst_coherence"]["group_id"]
    if blocker == "critical":
        edit_route.operations.pressure_snapshot.return_value = {"level": "critical"}
    else:
        monkeypatch.setenv("STYLEAI_EDIT_BURST_COHERENCE", "0")
    post(job, [{"photo_id": "b", "capture_time": 100.1}])
    edit_route.operations.pressure_snapshot.return_value = {"level": "normal"}
    monkeypatch.setenv("STYLEAI_EDIT_BURST_COHERENCE", "1")
    later = post(job, [{"photo_id": "c", "capture_time": 100.2}])["results"][0]
    assert later["burst_coherence"]["group_id"] != old_group


def test_cancel_after_batch_returns_no_recipe_and_clears_boundary(
    burst_route, client, mocker
):
    from services import edit_burst_coherence

    db_path, create, post, _model = burst_route
    job = create(["a", "b"])
    post(job, [{"photo_id": "a", "capture_time": 100.0}])
    key = (db_path, job, "generation-test")
    assert edit_burst_coherence.get_boundary(key)[1] is not None

    def cancel_during_batch(items, *, job_id):
        operations.request_cancel(db_path, job_id)
        return (
            [
                {
                    "photo_id": "b",
                    "status": "success",
                    "edit": {"global": {"exposure": 9}},
                }
            ],
            {},
        )

    mocker.patch(
        "routes.style_edit._run_coherent_style_edit_batch",
        side_effect=cancel_during_batch,
    )
    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"preview"), "b.jpg"),
            "photo_id": "b",
            "job_id": job,
            "items_json": json.dumps([{"photo_id": "b"}]),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.get_json()["error"] == "canceled"
    assert edit_burst_coherence.get_boundary(key) is None


def test_cancel_during_item_commit_returns_no_recipe(burst_route, client, mocker):
    db_path, create, _post, model = burst_route
    job = create(["a"])
    real_transition = operations.set_item_states
    model.side_effect = lambda **kwargs: StyleEngineResult(
        {"global": {"exposure": 0.5}},
        0.9,
        1,
        generation_id=kwargs["generation_id"],
        policy_id="policy-1",
        hard_partition_key="sdr",
        entropy=0.1,
    )

    def transition(path, job_id, updates):
        real_transition(path, job_id, updates)
        if any(update["state"] == "committing" for update in updates):
            operations.request_cancel(path, job_id)

    mocker.patch("routes.style_edit.operations.set_item_states", side_effect=transition)
    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"preview"), "a.jpg"),
            "photo_id": "a",
            "job_id": job,
            "items_json": json.dumps([{"photo_id": "a"}]),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.get_json()["error"] == "canceled"


def test_cancel_while_waiting_for_batch_admission_returns_422(
    burst_route, client, mocker
):
    from services import edit_burst_coherence

    db_path, create, post, _model = burst_route
    job = create(["a", "b"])
    post(job, [{"photo_id": "a", "capture_time": 100.0}])
    key = (db_path, job, "generation-test")

    def interrupted(_items, *, job_id):
        operations.request_cancel(db_path, job_id)
        raise InterruptedError

    mocker.patch(
        "routes.style_edit._run_coherent_style_edit_batch", side_effect=interrupted
    )
    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"preview"), "b.jpg"),
            "photo_id": "b",
            "job_id": job,
            "items_json": json.dumps([{"photo_id": "b"}]),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.get_json()["error"] == "canceled"
    assert edit_burst_coherence.get_boundary(key) is None


def test_deferred_persistence_admission_observes_job_cancel(burst_route):
    from routes.style_edit import _persist_deferred_style_edit

    db_path, create, _post, _model = burst_route
    job = create(["a"])
    operations.request_cancel(db_path, job)
    payload = {
        "_style_result": StyleEngineResult({"global": {"exposure": 0.5}}, 0.9, 1),
        "_source_evidence": object(),
    }
    with pytest.raises(InterruptedError):
        _persist_deferred_style_edit(
            payload=payload,
            photo_id="a",
            filename="a.jpg",
            options={},
            job_id=job,
            burst_provenance={},
        )


def test_deferred_persistence_interrupt_is_reported_as_canceled(burst_route, mocker):
    db_path, create, post, _model = burst_route
    job = create(["a"])
    mocker.patch(
        "routes.style_edit._persist_deferred_style_edit",
        side_effect=InterruptedError,
    )
    result = post(job, [{"photo_id": "a", "capture_time": 100.0}])["results"][0]
    assert result["status"] == "error"
    assert result["error"] == "canceled"
    item = operations.get_job_item(db_path, job, "a")
    assert item["state"] == "canceled"
    assert item["result"]["edit_response"] is None


def test_versioned_edit_requests_for_one_job_are_serialized(tmp_path, mocker):
    import threading

    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(db_path, kind="edit", item_ids=["a", "b"])
    first_entered = threading.Event()
    second_entered = threading.Event()
    second_started = threading.Event()
    release = threading.Event()
    responses = {}

    def run(items, *, job_id):
        photo_id = items[0]["photo_id"]
        if photo_id == "a":
            first_entered.set()
            assert release.wait(5)
        else:
            second_entered.set()
        return ([{"photo_id": photo_id, "status": "skipped", "engine": "none"}], {})

    mocker.patch("routes.style_edit._run_coherent_style_edit_batch", side_effect=run)

    def post(photo_id):
        if photo_id == "b":
            second_started.set()
        with app.test_client() as local_client:
            responses[photo_id] = local_client.post(
                "/style_edit",
                data={
                    "image": (io.BytesIO(b"preview"), f"{photo_id}.jpg"),
                    "photo_id": photo_id,
                    "job_id": job["job_id"],
                    "items_json": json.dumps([{"photo_id": photo_id}]),
                },
                content_type="multipart/form-data",
            ).status_code

    first = threading.Thread(target=post, args=("a",))
    second = threading.Thread(target=post, args=("b",))
    first.start()
    try:
        assert first_entered.wait(5)
        second.start()
        assert second_started.wait(5)
        assert not second_entered.wait(0.2)
    finally:
        release.set()
        first.join(timeout=5)
        if second.ident is not None:
            second.join(timeout=5)
    assert not first.is_alive()
    assert not second.is_alive()
    assert responses == {"a": 200, "b": 200}


@pytest.mark.parametrize(
    ("items_json", "expected"),
    (
        ("not-json", "valid JSON"),
        (
            json.dumps([{"photo_id": "photo-1", "profile_mode": "sometimes"}]),
            "profile_mode",
        ),
    ),
)
def test_versioned_batch_rejects_malformed_contracts(
    client, tmp_path, mocker, items_json, expected
):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(db_path, kind="edit", item_ids=["photo-1"])

    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"first"), "one.jpg"),
            "photo_id": "photo-1",
            "job_id": job["job_id"],
            "items_json": items_json,
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert expected in response.get_json()["error"]


def test_versioned_batch_enforces_item_and_image_byte_bounds(client, tmp_path, mocker):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(
        db_path, kind="edit", item_ids=["photo-1", "photo-2"]
    )
    mocker.patch("routes.style_edit.config.STYLEAI_INDEX_QUEUE_CAPACITY", 1)
    response = client.post(
        "/style_edit",
        data={
            "image": [
                (io.BytesIO(b"one"), "one.jpg"),
                (io.BytesIO(b"two"), "two.jpg"),
            ],
            "photo_id": ["photo-1", "photo-2"],
            "job_id": job["job_id"],
            "items_json": json.dumps(
                [{"photo_id": "photo-1"}, {"photo_id": "photo-2"}]
            ),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "at most 1" in response.get_json()["error"]

    mocker.patch("routes.style_edit.config.STYLEAI_INDEX_QUEUE_CAPACITY", 32)
    mocker.patch("routes.style_edit.config.STYLEAI_METADATA_CACHE_BYTES", 4)
    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"large"), "one.jpg"),
            "photo_id": "photo-1",
            "job_id": job["job_id"],
            "items_json": json.dumps([{"photo_id": "photo-1"}]),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "image-byte limit" in response.get_json()["error"]


def test_style_edit_updates_durable_operation_item(client, mocker, tmp_path):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(db_path, kind="edit", item_ids=["photo-1"])
    mocker.patch(
        "routes.style_edit._run_single_style_edit",
        return_value={
            "status": "success",
            "photo_id": "photo-1",
            "engine": "policy_v2",
            "confidence": 0.9,
        },
    )

    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"fakejpeg"), "test.jpg"),
            "photo_id": "photo-1",
            "job_id": job["job_id"],
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    stored = operations.get_job(db_path, job["job_id"])
    assert stored["items"][0]["state"] == "committing"


def test_style_edit_honors_scoped_operation_cancel(client, mocker, tmp_path):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.style_edit.config.DB_PATH", db_path)
    job, _ = operations.create_job(db_path, kind="edit", item_ids=["photo-1"])
    operations.request_cancel(db_path, job["job_id"])
    run_edit = mocker.patch("routes.style_edit._run_single_style_edit")

    response = client.post(
        "/style_edit",
        data={
            "image": (io.BytesIO(b"fakejpeg"), "test.jpg"),
            "photo_id": "photo-1",
            "job_id": job["job_id"],
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 422
    assert response.get_json()["error"] == "canceled"
    run_edit.assert_not_called()


def test_low_confidence_policy_abstains_without_generative_fallback(mocker):
    source_metrics = {key: 0.0 for key in SOURCE_METRIC_KEYS}
    mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(
            [1.0, 0.0],
            {"source_embedding_provenance": "raw_preview"},
            source_metrics,
        ),
    )
    mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit",
        return_value=StyleEngineResult(
            recipe={"global": {"exposure": 0.25}},
            confidence=0.1,
            matched_count=3,
            engine="policy_v2",
        ),
    )
    metadata_service = mocker.patch("services.metadata.get_analysis_service")

    from routes.style_edit import _run_single_style_edit

    result = _run_single_style_edit(
        "photo-1",
        b"jpeg",
        "photo.jpg",
        {},
        camera_profile="Adobe Color",
    )

    assert result["engine"] == "none"
    assert result["status"] == "skipped"
    assert result["skip_reason"] == "low_confidence"
    assert "error" not in result
    assert result["source_embedding_cache_hit"] is True
    metadata_service.assert_not_called()


def test_policy_abstention_is_a_safe_skip(mocker):
    source_metrics = {key: 0.0 for key in SOURCE_METRIC_KEYS}
    mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(
            [1.0, 0.0],
            {"source_embedding_provenance": "raw_preview"},
            source_metrics,
        ),
    )
    mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit",
        return_value=StyleEngineResult(
            recipe={},
            confidence=0.0,
            matched_count=0,
            engine="none",
            warning=(
                "No learned editing policy is available for HDR photos using "
                "Nikon Z7 AgX (Contrast)."
            ),
            abstention_reason="unsupported_rendering_partition",
        ),
    )

    from routes.style_edit import _run_single_style_edit

    result = _run_single_style_edit(
        "photo-1",
        b"jpeg",
        "photo.jpg",
        {},
        camera_profile="Nikon Z7 AgX (Contrast)",
        is_hdr=True,
    )

    assert result["status"] == "skipped"
    assert result["skip_reason"] == "unsupported_rendering_partition"
    assert "HDR photos using Nikon Z7 AgX (Contrast)" in result["message"]
    assert "error" not in result


def test_policy_setup_failure_remains_an_error(mocker):
    source_metrics = {key: 0.0 for key in SOURCE_METRIC_KEYS}
    mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(
            [1.0, 0.0],
            {"source_embedding_provenance": "raw_preview"},
            source_metrics,
        ),
    )
    mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit",
        return_value=StyleEngineResult(
            recipe={},
            confidence=0.0,
            matched_count=0,
            engine="none",
            warning="No trained editing-policy generation is active.",
            abstention_reason="model_unavailable",
        ),
    )

    from routes.style_edit import _run_single_style_edit

    result = _run_single_style_edit("photo-1", b"jpeg", "photo.jpg", {})

    assert result["status"] == "error"
    assert result["error"] == "model_unavailable"


def test_cache_miss_computes_once_and_cache_failure_does_not_fail_edit(mocker):
    from services import source_embeddings
    from routes.style_edit import _run_single_style_edit

    metrics = {key: 0.0 for key in SOURCE_METRIC_KEYS}
    source = source_embeddings.NeutralSource(
        image_bytes=b"neutral-preview",
        provenance=source_embeddings.RAW_PREVIEW_PROVENANCE,
        fingerprint="source-fingerprint",
    )
    mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(None, {}, None),
    )
    mocker.patch(
        "routes.style_edit.source_embeddings.resolve_neutral_source",
        return_value=source,
    )
    mocker.patch(
        "services.training.compute_exposure_metrics",
        return_value=metrics,
    )
    image = mocker.MagicMock()
    mocker.patch(
        "routes.style_edit.source_embeddings.decode_for_embedding",
        return_value=image,
    )
    mocker.patch("server_lifecycle.get_model", return_value=mocker.MagicMock())
    mocker.patch("server_lifecycle.get_processor", return_value=mocker.MagicMock())
    analysis = mocker.MagicMock()
    analysis._generate_image_embeddings.return_value = [[1.0, 0.0]]
    mocker.patch("services.metadata.get_analysis_service", return_value=analysis)
    cache = mocker.patch(
        "routes.style_edit._cache_canonical_source_embedding",
        side_effect=RuntimeError("cache unavailable"),
    )
    mocker.patch(
        "routes.style_edit.style_engine.generate_style_edit",
        return_value=StyleEngineResult(
            recipe={"global": {"exposure": 0.25}},
            confidence=0.1,
            matched_count=3,
            engine="policy_v2",
        ),
    )

    result = _run_single_style_edit(
        "photo-1",
        b"rendered-preview",
        "photo.jpg",
        {"raw_filepath": "/photos/photo.raw"},
        camera_profile="Adobe Color",
    )

    assert result["status"] == "skipped"
    assert result["skip_reason"] == "low_confidence"
    assert result["source_embedding_cache_hit"] is False
    assert "embedding_inference" in result["timings_ms"]
    assert "embedding_cache_write" in result["timings_ms"]
    cache.assert_called_once()
    image.close.assert_called_once()


def test_batch_source_cache_misses_use_one_embedding_call(mocker):
    from routes.style_edit import _prepare_batch_source_embeddings
    from services import source_embeddings

    mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(None, {}, None),
    )
    sources = [
        source_embeddings.NeutralSource(b"raw-one", "raw_preview", "one"),
        source_embeddings.NeutralSource(b"raw-two", "raw_preview", "two"),
    ]
    mocker.patch(
        "routes.style_edit.source_embeddings.resolve_neutral_source",
        side_effect=sources,
    )
    metrics = {key: 0.0 for key in SOURCE_METRIC_KEYS}
    mocker.patch(
        "routes.style_edit.training_service.compute_exposure_metrics",
        return_value=metrics,
    )
    images = [mocker.MagicMock(), mocker.MagicMock()]
    mocker.patch(
        "routes.style_edit.source_embeddings.decode_for_embedding",
        side_effect=images,
    )
    mocker.patch("server_lifecycle.get_model", return_value=mocker.MagicMock())
    mocker.patch("server_lifecycle.get_processor", return_value=mocker.MagicMock())
    analysis = mocker.MagicMock()
    analysis._generate_image_embeddings.return_value = [[1.0, 0.0], [0.9, 0.1]]
    mocker.patch("services.metadata.get_analysis_service", return_value=analysis)
    mocker.patch(
        "routes.style_edit.operations.JobCancelSignal.is_set", return_value=False
    )
    cache = mocker.patch("routes.style_edit._cache_canonical_source_embedding")
    items = [
        {
            "photo_id": "photo-1",
            "image_bytes": b"rendered-one",
            "filename": "one.jpg",
            "options": {"raw_filepath": "/photos/one.cr3"},
        },
        {
            "photo_id": "photo-2",
            "image_bytes": b"rendered-two",
            "filename": "two.jpg",
            "options": {"raw_filepath": "/photos/two.cr3"},
        },
    ]

    prepared = _prepare_batch_source_embeddings(items, "operation-1")

    analysis._generate_image_embeddings.assert_called_once()
    assert [item["embedding"] for item in prepared] == [
        [1.0, 0.0],
        [0.9, 0.1],
    ]
    assert cache.call_count == 2
    for image in images:
        image.close.assert_called_once()


def test_batch_source_cache_hits_use_one_order_independent_chroma_read(mocker):
    from routes.style_edit import _prepare_batch_source_embeddings

    metrics = {key: 0.25 for key in SOURCE_METRIC_KEYS}
    bulk_get = mocker.patch(
        "routes.style_edit.chroma_service.get_images",
        return_value={
            "ids": ["photo-2", "photo-1"],
            "metadatas": [
                {"source_embedding_provenance": "raw_preview", "slot": 2},
                {"source_embedding_provenance": "raw_preview", "slot": 1},
            ],
            "embeddings": [[0.0, 1.0], [1.0, 0.0]],
        },
    )

    def compatible(existing, **_kwargs):
        return existing["embeddings"][0]

    mocker.patch(
        "routes.style_edit.source_embeddings.compatible_embedding",
        side_effect=compatible,
    )
    mocker.patch(
        "routes.style_edit.source_embeddings.cached_source_metrics",
        side_effect=lambda metadata: metrics if metadata.get("slot") else None,
    )
    resolve = mocker.patch("routes.style_edit.source_embeddings.resolve_neutral_source")
    items = [
        {
            "photo_id": "photo-1",
            "image_bytes": b"rendered-one",
            "filename": "one.jpg",
            "options": {"raw_filepath": "/photos/one.cr3"},
        },
        {
            "photo_id": "photo-2",
            "image_bytes": b"rendered-two",
            "filename": "two.jpg",
            "options": {"raw_filepath": "/photos/two.cr3"},
        },
    ]

    prepared = _prepare_batch_source_embeddings(items, "operation-1")

    bulk_get.assert_called_once_with(["photo-1", "photo-2"])
    assert [item["embedding"] for item in prepared] == [[1.0, 0.0], [0.0, 1.0]]
    assert all(item["cache_hit"] for item in prepared)
    resolve.assert_not_called()


def test_batch_source_bulk_read_failure_uses_compatible_per_photo_fallback(mocker):
    from routes.style_edit import _prepare_batch_source_embeddings

    metrics = {key: 0.5 for key in SOURCE_METRIC_KEYS}
    mocker.patch(
        "routes.style_edit.chroma_service.get_images",
        side_effect=RuntimeError("bulk read unavailable"),
    )
    fallback = mocker.patch(
        "routes.style_edit._get_canonical_source_embedding",
        return_value=(
            [1.0, 0.0],
            {"source_embedding_provenance": "raw_preview"},
            metrics,
        ),
    )
    item = {
        "photo_id": "photo-1",
        "image_bytes": b"rendered-one",
        "filename": "one.jpg",
        "options": {"raw_filepath": "/photos/one.cr3"},
    }

    prepared = _prepare_batch_source_embeddings([item], "operation-1")

    fallback.assert_called_once_with(
        "photo-1",
        raw_filepath="/photos/one.cr3",
        rendered_image_bytes=b"rendered-one",
    )
    assert prepared == [
        {
            "embedding": [1.0, 0.0],
            "source_provenance": "raw_preview",
            "source_metrics": metrics,
            "cache_hit": True,
        }
    ]


@pytest.mark.parametrize(
    ("member_tier", "expected_exposure"),
    (("policy_coherent", -0.25), ("global_target_reuse", 0.5)),
)
def test_batch_coherence_keeps_member_prediction_or_reuses_only_safe_target(
    mocker, member_tier, expected_exposure
):
    from routes.style_edit import _run_coherent_style_edit_batch
    from services import edit_burst_coherence

    metrics = {key: 0.25 for key in SOURCE_METRIC_KEYS}
    evidence = [
        edit_burst_coherence.BurstEvidence(
            photo_id=photo_id,
            capture_time=100.0 + index * 0.1,
            embedding=(1.0, index * 0.01),
            source_provenance="raw_preview",
            source_metrics=metrics,
            camera_make="Canon",
            camera_model="R5",
            camera_profile="Adobe Color",
            hard_partition_key="sdr|adobe color",
            policy_id="policy-1",
            confidence=0.9,
            entropy=0.1,
        )
        for index, photo_id in enumerate(("representative", "member"))
    ]
    representative_result = StyleEngineResult(
        recipe={"global": {"exposure": 1.0, "temperature": 7000.0}},
        confidence=0.9,
        matched_count=10,
        policy_id="policy-1",
        hard_partition_key="sdr|adobe color",
        absolute_target={"exposure": 1.0, "temperature": 7000.0},
    )
    member_result = StyleEngineResult(
        recipe={
            "global": {
                "exposure": -0.25,
                "temperature": 5100.0,
                "crop": {"angle": 0.5},
            }
        },
        confidence=0.9,
        matched_count=10,
        policy_id="policy-1",
        hard_partition_key="sdr|adobe color",
        absolute_target={
            "exposure": -0.5,
            "temperature": 5200.0,
            "crop": {"angle": 1.0},
        },
    )
    payloads = [
        {
            "status": "success",
            "photo_id": "representative",
            "recipe": representative_result.recipe,
            "_style_result": representative_result,
            "_source_evidence": evidence[0],
            "timings_ms": {},
        },
        {
            "status": "success",
            "photo_id": "member",
            "recipe": member_result.recipe,
            "_style_result": member_result,
            "_source_evidence": evidence[1],
            "timings_ms": {},
        },
    ]
    mocker.patch(
        "routes.style_edit._prepare_batch_source_embeddings",
        return_value=[
            {"embedding": [1.0, 0.0], "source_metrics": metrics},
            {"embedding": [1.0, 0.01], "source_metrics": metrics},
        ],
    )
    mocker.patch(
        "routes.style_edit.edit_burst_coherence.representative_first_order",
        return_value=[0, 1],
    )
    mocker.patch("routes.style_edit._run_single_style_edit_core", side_effect=payloads)
    decisions = {
        "representative": edit_burst_coherence.BurstDecision(
            photo_id="representative",
            group_id="edit-burst:one",
            representative_photo_id="representative",
            group_size=2,
        ),
        "member": edit_burst_coherence.BurstDecision(
            photo_id="member",
            tier=member_tier,
            fallback_reason=None,
            group_id="edit-burst:one",
            representative_photo_id="representative",
            group_size=2,
        ),
    }
    mocker.patch(
        "routes.style_edit.edit_burst_coherence.decide_reuse_tiers",
        return_value=(decisions, {"tier_counts": {member_tier: 1}}),
    )
    mocker.patch(
        "routes.style_edit.operations.pressure_snapshot",
        return_value={"level": "normal"},
    )
    persist = mocker.patch("routes.style_edit._persist_deferred_style_edit")
    items = [
        {
            "photo_id": "representative",
            "image_bytes": b"one",
            "filename": "one.jpg",
            "options": {"current_settings": {}, "style_strength": 0.5},
        },
        {
            "photo_id": "member",
            "image_bytes": b"two",
            "filename": "two.jpg",
            "options": {
                "current_settings": {
                    "Exposure2012": 0.0,
                    "Temperature": 5000.0,
                    "CropAngle": 0.0,
                },
                "style_strength": 0.5,
            },
        },
    ]

    _run_coherent_style_edit_batch(items, job_id="operation-1")

    assert member_result.recipe["global"]["exposure"] == expected_exposure
    assert member_result.recipe["global"]["temperature"] == 5100.0
    assert member_result.recipe["global"]["crop"]["angle"] == 0.5
    assert (
        persist.call_args_list[1].kwargs["burst_provenance"]["selected_tier"]
        == member_tier
    )


@pytest.mark.parametrize(
    ("allow_crop", "allow_rotate", "expected"),
    (
        (True, True, {"left": 0.1, "right": 0.9, "angle": 2.0}),
        (True, False, {"left": 0.1, "right": 0.9}),
        (False, True, {"angle": 2.0}),
        (False, False, None),
    ),
)
def test_crop_and_rotation_permissions_are_independent(
    allow_crop,
    allow_rotate,
    expected,
):
    from routes.style_edit import _filter_recipe_crop_rotate

    recipe = {
        "global": {
            "crop": {
                "left": 0.1,
                "right": 0.9,
                "angle": 2.0,
            }
        }
    }

    _filter_recipe_crop_rotate(
        recipe,
        {
            "allow_auto_crop": allow_crop,
            "allow_auto_rotate": allow_rotate,
        },
    )

    assert recipe["global"].get("crop") == expected


def test_record_application_confirmation(client, mocker):
    record = mocker.patch(
        "routes.style_edit.edit_history.record_application",
        return_value={"event_id": "event-1", "event_kind": "apply_confirmed"},
    )
    response = client.post(
        "/style_edit/events/application",
        json={
            "events": [
                {
                    "edit_inference_id": "inference-1",
                    "idempotency_key": "application:inference-1",
                    "status": "apply_confirmed",
                    "current_settings": {"Exposure2012": 0.5},
                    "global_applied": True,
                }
            ]
        },
    )

    assert response.status_code == 200
    assert response.get_json()["results"]["stored"] == 1
    assert record.call_args.kwargs["current_settings"] == {"Exposure2012": 0.5}


def test_record_application_rejects_unbounded_batch(client):
    response = client.post(
        "/style_edit/events/application",
        json={"events": [{}] * 251},
    )
    assert response.status_code == 400


def test_reconcile_selected_edit_states(client, mocker):
    reconcile = mocker.patch(
        "routes.style_edit.edit_history.reconcile_photo_state",
        return_value={
            "photo_id": "photo-1",
            "inference_id": "inference-1",
            "state": "reverted",
            "recorded": True,
        },
    )
    response = client.post(
        "/style_edit/events/reconcile",
        json={
            "items": [
                {
                    "photo_id": "photo-1",
                    "current_settings": {"Exposure2012": 0.0},
                }
            ]
        },
    )

    assert response.status_code == 200
    assert response.get_json()["results"]["photos"][0]["state"] == "reverted"
    assert reconcile.call_args.kwargs["photo_id"] == "photo-1"


def test_reconciliation_rejects_unbounded_batch(client):
    response = client.post(
        "/style_edit/events/reconcile",
        json={"items": [{}] * 101},
    )
    assert response.status_code == 400


def test_record_explicit_edit_outcomes(client, mocker):
    mocker.patch(
        "routes.style_edit.edit_history.get_user_outcome_statuses",
        return_value=[
            {
                "inference_id": "inference-1",
                "photo_id": "photo-1",
                "applied": True,
                "reviewed": False,
                "outcome": None,
            }
        ],
    )
    record = mocker.patch(
        "routes.style_edit.edit_history.record_user_outcome",
        return_value={
            "photo_id": "photo-1",
            "inference_id": "inference-1",
            "outcome": "modified_and_kept",
            "state": "diverged",
            "recorded": True,
        },
    )
    response = client.post(
        "/style_edit/events/outcomes",
        json={
            "items": [
                {
                    "edit_inference_id": "inference-1",
                    "outcome": "modified_and_kept",
                    "current_settings": {"Exposure2012": 0.4},
                }
            ]
        },
    )

    assert response.status_code == 200
    assert response.get_json()["results"]["stored"] == 1
    assert response.get_json()["results"]["new_reviews"] == 1
    assert record.call_args.kwargs["outcome"] == "modified_and_kept"


def test_edit_outcomes_reject_unbounded_batch(client):
    response = client.post(
        "/style_edit/events/outcomes",
        json={"items": [{}] * 101},
    )
    assert response.status_code == 400


def test_edit_outcomes_report_per_item_validation_failures(client, mocker):
    mocker.patch(
        "routes.style_edit.edit_history.get_user_outcome_statuses",
        return_value=[
            {
                "inference_id": "inference-1",
                "photo_id": "photo-1",
                "applied": True,
                "reviewed": False,
                "outcome": None,
            }
        ],
    )
    mocker.patch(
        "routes.style_edit.edit_history.record_user_outcome",
        side_effect=ValueError("use modified_and_kept"),
    )
    response = client.post(
        "/style_edit/events/outcomes",
        json={
            "items": [
                {
                    "edit_inference_id": "inference-1",
                    "outcome": "accepted",
                    "current_settings": {"Exposure2012": 0.4},
                }
            ]
        },
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["results"]["stored"] == 0
    assert payload["results"]["failed"] == 1
    assert payload["results"]["failures"][0]["error"] == "use modified_and_kept"


def test_edit_outcomes_skip_previously_reviewed_by_default(client, mocker):
    mocker.patch(
        "routes.style_edit.edit_history.get_user_outcome_statuses",
        return_value=[
            {
                "inference_id": "inference-1",
                "photo_id": "photo-1",
                "applied": True,
                "reviewed": True,
                "outcome": "accepted",
            }
        ],
    )
    record = mocker.patch("routes.style_edit.edit_history.record_user_outcome")

    response = client.post(
        "/style_edit/events/outcomes",
        json={
            "items": [
                {
                    "edit_inference_id": "inference-1",
                    "outcome": "rejected",
                    "current_settings": {"Exposure2012": 0.5},
                }
            ]
        },
    )

    assert response.status_code == 200
    result = response.get_json()["results"]
    assert result["stored"] == 0
    assert result["skipped_reviewed"] == 1
    assert result["photos"][0]["outcome"] == "accepted"
    record.assert_not_called()


def test_edit_outcomes_allow_explicit_review_correction(client, mocker):
    mocker.patch(
        "routes.style_edit.edit_history.get_user_outcome_statuses",
        return_value=[
            {
                "inference_id": "inference-1",
                "photo_id": "photo-1",
                "applied": True,
                "reviewed": True,
                "outcome": "accepted",
            }
        ],
    )
    mocker.patch(
        "routes.style_edit.edit_history.record_user_outcome",
        return_value={
            "photo_id": "photo-1",
            "inference_id": "inference-1",
            "outcome": "rejected",
            "state": "apply_confirmed",
            "recorded": True,
        },
    )

    response = client.post(
        "/style_edit/events/outcomes",
        json={
            "skip_existing": False,
            "items": [
                {
                    "edit_inference_id": "inference-1",
                    "outcome": "rejected",
                    "current_settings": {"Exposure2012": 0.5},
                }
            ],
        },
    )

    result = response.get_json()["results"]
    assert result["stored"] == 1
    assert result["corrected_reviews"] == 1
    assert result["new_reviews"] == 0


def test_edit_outcome_status_preflight(client, mocker):
    query = mocker.patch(
        "routes.style_edit.edit_history.get_user_outcome_statuses",
        return_value=[
            {
                "inference_id": "inference-1",
                "photo_id": "photo-1",
                "applied": True,
                "reviewed": True,
                "outcome": "modified_and_kept",
            }
        ],
    )

    response = client.post(
        "/style_edit/events/outcomes/status",
        json={"edit_inference_ids": ["inference-1"]},
    )

    assert response.status_code == 200
    assert response.get_json()["results"]["photos"][0]["reviewed"] is True
    assert query.call_args.kwargs["inference_ids"] == ["inference-1"]
