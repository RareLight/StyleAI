import json
import threading
from contextlib import closing
from types import SimpleNamespace

import numpy as np
import pytest

import config
from services import operations
from services import policy_runtime
from services import policy_store
from services import source_embeddings
from services.policy_evaluation import make_synthetic_policy_dataset
from services.policy_local import LocalResidualCorrector
from services.policy_targets import flatten_absolute_target
from services.rendering_state import rendering_state_from_settings


def _examples(count=12, *, camera_profile="Adobe Color", photo_prefix="photo"):
    rows = []
    for index in range(count):
        angle = 0.12 * index
        embedding = np.asarray(
            [np.cos(angle), np.sin(angle), 0.2 + index / 100.0],
            dtype=np.float64,
        )
        embedding /= np.linalg.norm(embedding)
        rows.append(
            {
                "photo_id": f"{photo_prefix}-{index:03d}",
                "embedding": embedding.tolist(),
                "metadata": {
                    "source_provenance": "raw_preview",
                    "source_embedding_provenance": "raw_preview",
                    "source_embedding_fingerprint": f"fingerprint-{index}",
                    "source_embedding_schema": source_embeddings.SOURCE_EMBEDDING_SCHEMA_VERSION,
                    "verified_raw_training_source": True,
                    "source_embedding_model": source_embeddings.SOURCE_EMBEDDING_MODEL_ID,
                    "source_embedding_preprocess": source_embeddings.SOURCE_EMBEDDING_PREPROCESS_VERSION,
                    "camera_profile": camera_profile,
                    "camera_make": "Example",
                    "camera_model": "Camera",
                    "lens": "Prime",
                    "capture_time": float(index * 60),
                    "exp_luminance_mean": 0.25 + index / 100.0,
                    "exp_contrast": 0.3 + index / 200.0,
                    "canonical_settings": json.dumps(
                        {
                            "exposure": -0.3 + index * 0.05,
                            "contrast": -10.0 + index * 2.0,
                            "white_balance": "As Shot",
                        }
                    ),
                },
            }
        )
    return rows


def test_descriptor_inputs_exclude_reserved_marker_and_deduplicate_provenance():
    observations = policy_runtime._descriptor_observations(
        [
            {
                "user_keywords": [
                    "Portrait",
                    "styleai_top-level_keyword",
                    "portrait",
                ],
                "content_tags": [
                    "Portrait",
                    "StyleAI Top-Level Keyword",
                    "Natural Light",
                ],
                "tags": ["natural-light", "Indoor"],
            }
        ]
    )[0]

    assert [item.descriptor for item in observations] == [
        "Portrait",
        "Natural Light",
        "Indoor",
    ]
    assert [item.descriptor_kind for item in observations] == [
        "user_keyword",
        "local_visual_tag",
        "local_visual_tag",
    ]


@pytest.fixture
def policy_database(tmp_path, monkeypatch):
    database = tmp_path / "styleai.db"
    database.mkdir()
    monkeypatch.setattr(config, "DB_PATH", str(database))
    policy_runtime.invalidate_runtime_cache()
    yield database
    policy_runtime.invalidate_runtime_cache()


def test_generation_round_trip_and_absolute_inference(policy_database, monkeypatch):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )

    result = policy_runtime.rebuild_active_generation(seed=9)
    policies = policy_runtime.list_active_policies()
    prediction = policy_runtime.predict_absolute_edit(
        embedding=examples[4]["embedding"],
        metadata=examples[4]["metadata"],
        current_settings={"Exposure2012": -2.0, "Contrast2012": 80.0},
        strength=1.0,
    )

    assert result["partition_count"] == 1
    assert result["policy_count"] == 1
    assert policies[0]["recommendation_version"] == "policy-v2"
    artifact = next(iter(policy_runtime._load_active_artifacts().values()))
    assert artifact.estimator_name in {
        "weighted_target_median",
        "reduced_rank_ridge",
        "weighted_pls",
        "multitask_elastic_net",
    }
    assert (
        artifact.validation["estimator_selection"]["selected_estimator"]
        == artifact.estimator_name
    )
    assert len(artifact.local_correctors) == len(artifact.policy_ids)
    assert len(artifact.validation["local_residual_correction"]) == len(
        artifact.policy_ids
    )
    assert artifact.example_embeddings[0].dtype == np.float32
    assert policies[0]["estimator_name"] == artifact.estimator_name
    assert policies[0]["local_correction_enabled"] is False
    assert policies[0]["training_status"] == "Global conditional policy"
    assert all(
        name.startswith("image_embedding_") for name in artifact.coverage.feature_names_
    )
    assert prediction is not None
    assert prediction.policy_id == policies[0]["policy_id"]
    assert prediction.applied == prediction.target
    policy_runtime.invalidate_runtime_cache()
    reloaded = policy_runtime.list_active_policies()
    assert reloaded == policies


@pytest.fixture
def pinned_edit(policy_database, monkeypatch):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    query = dict(
        embedding=examples[4]["embedding"],
        metadata=examples[4]["metadata"].copy(),
        current_settings={},
    )
    original = policy_runtime.rebuild_active_generation()["generation_id"]
    before = policy_runtime.predict_absolute_edit(**query)
    assert before.generation_id == original
    job, _ = operations.create_job(
        str(policy_database),
        kind="edit",
        item_ids=["probe"],
        details={"generation_id": original},
    )
    for row in examples:
        settings = json.loads(row["metadata"]["canonical_settings"])
        settings["exposure"] += 2
        row["metadata"]["canonical_settings"] = json.dumps(settings)
    active = policy_runtime.rebuild_active_generation()["generation_id"]
    policy_runtime.invalidate_runtime_cache()
    pin = operations.get_job(str(policy_database), job["job_id"])["details"]
    assert pin["generation_id"] == original != active
    return query, before, active


def test_pinned_edit_reloads_retired_model_without_replacing_active(pinned_edit):
    query, before, active = pinned_edit
    current = policy_runtime.predict_absolute_edit(**query)
    assert current.generation_id == active
    assert current.target["exposure"] != before.target["exposure"]
    scalar = policy_runtime.predict_absolute_edit(
        **query, generation_id=before.generation_id
    )
    [batched] = policy_runtime.predict_absolute_edits(
        [query], generation_id=before.generation_id
    )
    for prediction in (scalar, batched):
        assert prediction.generation_id == before.generation_id
        assert prediction.target == before.target
    assert policy_runtime.active_generation_id() == active
    policy_runtime.invalidate_runtime_cache()
    assert policy_runtime.active_generation_id() == active


@pytest.mark.parametrize("failure", ["missing", "incompatible", "model", "selector"])
def test_unusable_pinned_model_never_uses_active(policy_database, pinned_edit, failure):
    query, before, active = pinned_edit
    original = before.generation_id
    with closing(policy_store.connect_policy_store(str(policy_database))) as db:
        model = policy_store.list_generation_policy_models(db, original)[0]
        path = policy_database / model["artifact_name"]
        if failure == "incompatible":
            db.execute(
                "UPDATE policy_v2_generations SET feature_schema_version = 'old' "
                "WHERE generation_id = ?",
                (original,),
            )
            db.commit()
        elif failure == "missing":
            path.unlink()
        else:
            if failure == "selector":
                path = path.with_name("rendering_selector.joblib")
            replacement = path.parent.parent / active / path.name
            path.write_bytes(replacement.read_bytes())
    policy_runtime.invalidate_runtime_cache()
    assert policy_runtime.active_generation_id() == active
    if failure == "incompatible":
        assert policy_runtime.predict_absolute_edits(
            [query], generation_id=original
        ) == [None]
    elif failure == "missing":
        with pytest.raises(FileNotFoundError):
            policy_runtime.predict_absolute_edits([query], generation_id=original)
    else:
        with pytest.raises(ValueError, match="pinned .* artifact is invalid or stale"):
            policy_runtime.predict_absolute_edits([query], generation_id=original)
    assert policy_runtime.active_generation_id() == active


def test_failed_publication_preserves_examples_and_prune_failure_preserves_files(
    policy_database, mocker
):
    rows = _examples()
    mocker.patch.object(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        return_value=rows,
    )
    original = policy_runtime.rebuild_active_generation()["generation_id"]
    connection = policy_store.connect_policy_store(str(policy_database))
    try:

        def snapshot():
            return dict(
                connection.execute(
                    "SELECT photo_id, target_values_json FROM policy_v2_examples"
                )
            )

        old_evidence = snapshot()
        rows[0]["metadata"]["canonical_settings"] = json.dumps({"exposure": 2.0})
        fail = mocker.patch.object(
            policy_store, "activate_generation", side_effect=RuntimeError("injected")
        )
        with pytest.raises(RuntimeError, match="injected"):
            policy_runtime.rebuild_active_generation()
        assert snapshot() == old_evidence
        assert (
            policy_store.get_active_generation(connection)["generation_id"] == original
        )
        mocker.stop(fail)
        mocker.patch.object(
            policy_store, "prune_inactive_generations", side_effect=RuntimeError("busy")
        )
        new = policy_runtime.rebuild_active_generation()["generation_id"]
        assert new != original
        assert snapshot() != old_evidence
        assert policy_store.get_active_generation(connection)["generation_id"] == new
        assert policy_runtime._load_active_artifacts()
    finally:
        connection.close()


def test_incompatible_target_schema_requires_rebuild(policy_database, monkeypatch):
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: _examples(),
    )
    result = policy_runtime.rebuild_active_generation(seed=9)
    connection = policy_runtime.policy_store.connect_policy_store(str(policy_database))
    try:
        connection.execute(
            "UPDATE policy_v2_generations SET target_schema_version = ? "
            "WHERE generation_id = ?",
            ("policy-target-v2", result["generation_id"]),
        )
        connection.commit()
    finally:
        connection.close()

    policy_runtime.invalidate_runtime_cache()

    assert policy_runtime.has_active_generation() is False


def test_incompatible_algorithm_version_requires_rebuild(policy_database, monkeypatch):
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: _examples(),
    )
    result = policy_runtime.rebuild_active_generation(seed=9)
    connection = policy_runtime.policy_store.connect_policy_store(str(policy_database))
    try:
        connection.execute(
            "UPDATE policy_v2_generations SET algorithm_version = ? "
            "WHERE generation_id = ?",
            ("editing-policy-v2.6", result["generation_id"]),
        )
        connection.commit()
    finally:
        connection.close()

    policy_runtime.invalidate_runtime_cache()

    assert policy_runtime.has_active_generation() is False


def test_rendering_auto_uses_effective_metadata_for_features_and_calibration(
    monkeypatch,
):
    current = rendering_state_from_settings(
        {"CameraProfile": "Current", "HDREditMode": 0},
        camera_make="Example",
        camera_model="Camera",
    )
    target = rendering_state_from_settings(
        {"CameraProfile": "Target", "HDREditMode": 1},
        camera_make="Example",
        camera_model="Camera",
    )
    artifact = SimpleNamespace(
        feature_names=("feature",),
        generation_id="generation",
        policy_ids=("policy",),
        policy_names=("Policy",),
        partition_key=policy_runtime.rendering_partition_key(target),
        target_keys=("global.exposure",),
        example_photo_ids=(("photo",),),
    )
    monkeypatch.setattr(
        policy_runtime,
        "_load_active_artifacts",
        lambda: {artifact.partition_key: artifact},
    )
    monkeypatch.setattr(
        policy_runtime,
        "_load_active_rendering_selector",
        lambda: SimpleNamespace(
            select=lambda **_kwargs: {
                "schema_version": "rendering-state-v1",
                "current": current,
                "proposed": target,
                "effective": target,
                "profile_mode": "auto",
                "hdr_mode": "auto",
                "abstention_reason": None,
            }
        ),
    )
    observed = {}

    def source_row(metadata, _embedding):
        observed["source_metadata"] = metadata
        return np.asarray([1.0]), ("feature",)

    def predict_artifact(_artifact, **kwargs):
        observed["prediction_metadata"] = kwargs["metadata"]
        return policy_runtime.PartitionArtifactPrediction(
            policy_index=0,
            confidence=1.0,
            entropy=0.0,
            flat_target={"global.exposure": 0.5},
        )

    monkeypatch.setattr(policy_runtime, "_source_row", source_row)
    monkeypatch.setattr(policy_runtime, "predict_partition_artifact", predict_artifact)
    monkeypatch.setattr(policy_runtime, "_custom_policy_names", lambda: {})

    prediction = policy_runtime.predict_absolute_edit(
        embedding=[1.0],
        metadata={
            "camera_make": "Example",
            "camera_model": "Camera",
            "rendering_state": current,
        },
        current_settings={"Exposure2012": 0.0},
        profile_mode="auto",
        hdr_mode="auto",
        source_provenance="raw_preview",
    )

    assert prediction is not None
    assert observed["source_metadata"]["rendering_state"] == target
    assert observed["prediction_metadata"]["rendering_state"] == target


def test_inference_does_not_cross_camera_profile_partitions(
    policy_database, monkeypatch
):
    examples = [
        *_examples(camera_profile="Adobe Color", photo_prefix="color"),
        *_examples(camera_profile="Camera Standard", photo_prefix="standard"),
    ]
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    policy_runtime.rebuild_active_generation(seed=9)
    artifacts = policy_runtime._load_active_artifacts()
    color_artifact = artifacts["sdr|adobe color"]

    assert (
        policy_runtime.predict_absolute_edit(
            embedding=examples[0]["embedding"],
            metadata={**examples[0]["metadata"], "camera_profile": "Untrained Profile"},
            current_settings={},
        )
        is None
    )
    assert (
        policy_runtime.predict_absolute_edit(
            embedding=examples[-1]["embedding"],
            metadata=examples[-1]["metadata"],
            current_settings={},
            policy_override=color_artifact.policy_ids[0],
        )
        is None
    )


def test_partition_batch_matches_scalar_and_isolates_calibrator_failure(
    policy_database, monkeypatch, mocker
):
    from copy import deepcopy

    from services.policy_discovery import PolicyAssignment

    color = _examples(camera_profile="Adobe Color", photo_prefix="color")
    hdr = _examples(camera_profile="Camera Standard", photo_prefix="hdr")
    for row in hdr:
        row["metadata"]["is_hdr"] = True
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: [*color, *hdr],
    )
    generation_id = policy_runtime.rebuild_active_generation(seed=9)["generation_id"]
    fitted = policy_runtime._load_active_artifacts()
    color_artifact = fitted["sdr|adobe color"]
    hdr_artifact = fitted["hdr|camera standard"]
    current_state = rendering_state_from_settings(
        {"CameraProfile": "Adobe Color", "HDREditMode": 0},
        camera_make="Example",
        camera_model="Camera",
    )
    hdr_state = rendering_state_from_settings(
        {"CameraProfile": "Camera Standard", "HDREditMode": 1},
        camera_make="Example",
        camera_model="Camera",
    )
    color_artifact.partition_key = policy_runtime.rendering_partition_key(current_state)
    hdr_artifact.partition_key = policy_runtime.rendering_partition_key(hdr_state)
    artifacts = {
        color_artifact.partition_key: color_artifact,
        hdr_artifact.partition_key: hdr_artifact,
    }
    color_artifact.policy_ids = ("policy-a", "policy-b")
    color_artifact.policy_names = ("A", "B")
    color_artifact.calibrators.append(deepcopy(color_artifact.calibrators[0]))
    color_artifact.local_correctors.append(None)
    color_artifact.slider_bounds.append(dict(color_artifact.slider_bounds[0]))
    color_artifact.example_photo_ids.append(list(color_artifact.example_photo_ids[0]))
    embeddings = np.stack([np.asarray(row["embedding"]) for row in color])
    color_artifact.local_correctors[0] = LocalResidualCorrector(
        embeddings=embeddings,
        residuals=np.full((len(embeddings), len(color_artifact.target_keys)), 0.01),
        groups=np.asarray([f"group-{index}" for index in range(len(embeddings))]),
        photo_ids=np.asarray([row["photo_id"] for row in color]),
        sample_weight=np.ones(len(embeddings)),
        target_scales=np.ones(len(color_artifact.target_keys)),
        minimum_neighbors=1,
    )

    def assignments(source):
        assert source.shape[0] == 1
        policy_index = 0 if source[0, 0] > 0.8 else 1
        probabilities = (0.9, 0.1) if policy_index == 0 else (0.1, 0.9)
        return [PolicyAssignment(policy_index, probabilities, 0.1, 0.9, False)]

    monkeypatch.setattr(color_artifact.mixture, "assignments", assignments)

    def select(*, current_state, profile_mode, hdr_mode, **_kwargs):
        effective = (
            hdr_state
            if profile_mode == "auto" and hdr_mode == "auto"
            else current_state
        )
        return {
            "schema_version": "rendering-state-v1",
            "current": current_state,
            "proposed": effective,
            "effective": effective,
            "profile_mode": profile_mode,
            "hdr_mode": hdr_mode,
            "abstention_reason": None,
        }

    artifact_loader = mocker.patch.object(
        policy_runtime,
        "_load_generation_artifacts",
        return_value=artifacts,
    )
    selector_loader = mocker.patch.object(
        policy_runtime,
        "_load_generation_rendering_selector",
        return_value=SimpleNamespace(select=select),
    )
    name_loader = mocker.patch.object(
        policy_runtime, "_custom_policy_names", return_value={}
    )

    def query(index, *, mode="suggest", override=None):
        return {
            "embedding": color[index]["embedding"],
            "metadata": color[index]["metadata"],
            "current_settings": {"Exposure2012": -1.0 + index * 0.1},
            "strength": 0.3 + index * 0.04,
            "profile_mode": mode,
            "hdr_mode": mode,
            "source_provenance": "raw_preview",
            "policy_override": override,
        }

    queries = [
        query(0),
        query(1),
        query(8),
        query(2, mode="auto"),
        query(3, mode="auto"),
        query(4, override="missing-policy"),
        {**query(5), "metadata": {**color[5]["metadata"], "camera_profile": "Unknown"}},
    ]
    scalar = [
        policy_runtime.predict_absolute_edit(**item, generation_id=generation_id)
        for item in queries
    ]
    assert [prediction.policy_id if prediction else None for prediction in scalar] == [
        "policy-a",
        "policy-a",
        "policy-b",
        hdr_artifact.policy_ids[0],
        hdr_artifact.policy_ids[0],
        None,
        None,
    ]
    color_predict = mocker.spy(color_artifact.calibrators[0], "predict")
    hdr_predict = mocker.spy(hdr_artifact.calibrators[0], "predict")
    artifact_loader.reset_mock()
    selector_loader.reset_mock()
    name_loader.reset_mock()
    batch = policy_runtime.predict_absolute_edits(queries, generation_id=generation_id)
    artifact_loader.assert_called_once_with(generation_id)
    selector_loader.assert_called_once_with(generation_id)
    name_loader.assert_called_once_with()
    assert len(batch) == len(scalar)
    for expected, actual in zip(scalar, batch, strict=True):
        if expected is None:
            assert actual is None
            continue
        assert not isinstance(actual, Exception)
        assert actual.policy_id == expected.policy_id
        assert actual.hard_partition_key == expected.hard_partition_key
        assert actual.rendering_intent == expected.rendering_intent
        for field in ("target", "applied"):
            expected_flat = flatten_absolute_target(
                getattr(expected, field), include_applicability=True
            )
            actual_flat = flatten_absolute_target(
                getattr(actual, field), include_applicability=True
            )
            assert actual_flat == pytest.approx(expected_flat, abs=1e-8, rel=0)
    assert [len(call.args[0]) for call in color_predict.call_args_list] == [2]
    assert [len(call.args[0]) for call in hdr_predict.call_args_list] == [2]

    malformed = policy_runtime.predict_absolute_edits(
        [queries[0], {**queries[1], "embedding": ["bad"]}], generation_id=generation_id
    )
    assert malformed[0].policy_id == scalar[0].policy_id
    assert isinstance(malformed[1], Exception)

    mocker.stop(color_predict)
    calibrator = color_artifact.calibrators[0]
    original_predict = calibrator.predict
    bad_source = policy_runtime._prepare_absolute_edit(
        embedding=queries[0]["embedding"],
        metadata=queries[0]["metadata"],
        profile_mode="suggest",
        hdr_mode="suggest",
        source_provenance="raw_preview",
        artifacts=artifacts,
        selector=SimpleNamespace(select=select),
    ).source

    def reject_batch_and_one_row(source, *, categories):
        if len(source) > 1 or np.allclose(source[0], bad_source, rtol=0, atol=1e-12):
            raise ValueError("injected calibrator rejection")
        return original_predict(source, categories=categories)

    failing = mocker.patch.object(
        calibrator, "predict", side_effect=reject_batch_and_one_row
    )
    isolated = policy_runtime.predict_absolute_edits(
        queries[:2], generation_id=generation_id
    )
    assert isinstance(isolated[0], ValueError)
    assert isolated[1].policy_id == scalar[1].policy_id
    assert [len(call.args[0]) for call in failing.call_args_list] == [2, 1, 1]
    mocker.stop(failing)

    for shape in (
        (1, len(color_artifact.target_keys)),
        (2, len(color_artifact.target_keys) + 1),
    ):

        def misaligned_batch(source, *, categories):
            if len(source) > 1:
                return np.zeros(shape)
            return original_predict(source, categories=categories)

        misaligned = mocker.patch.object(
            calibrator, "predict", side_effect=misaligned_batch
        )
        recovered = policy_runtime.predict_absolute_edits(
            queries[:2], generation_id=generation_id
        )
        assert [item.policy_id for item in recovered] == ["policy-a", "policy-a"]
        assert [len(call.args[0]) for call in misaligned.call_args_list] == [2, 1, 1]
        mocker.stop(misaligned)


def test_successive_rebuilds_bound_generation_and_example_history(
    policy_database, monkeypatch
):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )

    generation_ids = [
        policy_runtime.rebuild_active_generation(seed=seed)["generation_id"]
        for seed in (1, 2, 3)
    ]

    connection = policy_runtime.policy_store.connect_policy_store(str(policy_database))
    try:
        generations = connection.execute(
            "SELECT generation_id, status FROM policy_v2_generations"
        ).fetchall()
        assert len(generations) == 1
        assert generations[0]["status"] == "active"
        assert generations[0]["generation_id"] == generation_ids[-1]
        assert connection.execute("SELECT COUNT(*) FROM policy_v2_examples").fetchone()[
            0
        ] == len(examples)
    finally:
        connection.close()
    assert not (
        policy_database / policy_runtime.MODEL_DIRECTORY_NAME / generation_ids[0]
    ).exists()


def test_partition_estimator_selection_uses_grouped_held_out_accuracy():
    dataset = make_synthetic_policy_dataset(
        seed=17,
        n_examples=120,
        n_source_features=16,
        n_targets=6,
        n_policies=1,
    )

    name, _, validation = policy_runtime._cross_validated_estimator(
        dataset.source_features,
        dataset.target_values,
        dataset.burst_group_ids,
        np.ones(len(dataset.source_features)),
    )

    assert name == "multitask_elastic_net"
    assert (
        validation["candidates"][name]["normalized_rmse"]
        < validation["candidates"]["reduced_rank_ridge"]["normalized_rmse"]
    )


def test_partition_estimator_skips_elastic_net_for_wide_embedding_features():
    dataset = make_synthetic_policy_dataset(
        seed=19,
        n_examples=48,
        n_source_features=policy_runtime.MAX_ELASTIC_NET_FEATURES + 1,
        n_targets=4,
        n_policies=1,
    )

    name, _, validation = policy_runtime._cross_validated_estimator(
        dataset.source_features,
        dataset.target_values,
        dataset.burst_group_ids,
        np.ones(len(dataset.source_features)),
    )

    assert name != "multitask_elastic_net"
    assert "multitask_elastic_net" not in validation["candidates"]
    assert "multitask_elastic_net" in validation["skipped_estimators"]


def test_policy_initialization_uses_cross_fitted_target_residuals():
    dataset = make_synthetic_policy_dataset(
        seed=61,
        n_examples=240,
        n_source_features=48,
        n_targets=6,
        n_policies=2,
    )

    labels = policy_runtime._cross_fitted_residual_labels(
        dataset.source_features,
        dataset.target_values,
        dataset.burst_group_ids,
        np.ones(len(dataset.source_features)),
        n_policies=2,
        expert_factory=policy_runtime.default_estimator_factories()[
            "reduced_rank_ridge"
        ],
        seed=17,
    )
    repeated = policy_runtime._cross_fitted_residual_labels(
        dataset.source_features,
        dataset.target_values,
        dataset.burst_group_ids,
        np.ones(len(dataset.source_features)),
        n_policies=2,
        expert_factory=policy_runtime.default_estimator_factories()[
            "reduced_rank_ridge"
        ],
        seed=17,
    )

    np.testing.assert_array_equal(labels, repeated)
    assert set(labels) == {0, 1}


def test_discovery_validation_sample_is_bounded_group_safe_and_deterministic():
    groups = np.asarray([f"group-{index // 2}" for index in range(1600)])

    first = policy_runtime._bounded_group_sample(groups, maximum=601)
    second = policy_runtime._bounded_group_sample(groups, maximum=601)

    np.testing.assert_array_equal(first, second)
    assert len(first) <= 601
    selected = set(int(index) for index in first)
    for index in first:
        paired = int(index) + 1 if int(index) % 2 == 0 else int(index) - 1
        assert paired in selected


def test_validated_local_correction_is_applied_before_target_clamping(
    policy_database,
    monkeypatch,
):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    policy_runtime.rebuild_active_generation(seed=9)
    artifact = next(iter(policy_runtime._load_active_artifacts().values()))
    embeddings = np.stack(
        [np.asarray(example["embedding"], dtype=np.float64) for example in examples]
    )
    target_count = len(artifact.target_keys)
    artifact.local_correctors[0] = LocalResidualCorrector(
        embeddings=embeddings,
        residuals=np.full((len(embeddings), target_count), 1e6),
        groups=np.asarray([f"group-{index}" for index in range(len(embeddings))]),
        photo_ids=np.asarray([example["photo_id"] for example in examples]),
        sample_weight=np.ones(len(embeddings)),
        target_scales=np.ones(target_count),
        minimum_neighbors=1,
    )

    prediction = policy_runtime.predict_absolute_edit(
        embedding=examples[4]["embedding"],
        metadata=examples[4]["metadata"],
        current_settings={},
    )

    assert prediction is not None
    flattened = flatten_absolute_target(
        prediction.target,
        include_applicability=True,
    )
    for key in artifact.target_keys:
        assert flattened[key] == pytest.approx(artifact.slider_bounds[0][key][1])


def test_upgrade_recommendations_batch_candidate_assignment(
    policy_database,
    monkeypatch,
):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    policy_runtime.rebuild_active_generation(seed=9)
    artifact = next(iter(policy_runtime._load_active_artifacts().values()))
    assignment_batch_sizes = []
    original_assignments = artifact.mixture.assignments

    def tracked_assignments(source):
        assignment_batch_sizes.append(len(source))
        return original_assignments(source)

    monkeypatch.setattr(artifact.mixture, "assignments", tracked_assignments)

    class FakeCollection:
        def __init__(self):
            self.query_count = 0
            self.get_count = 0
            self.query_kwargs = None

        def count(self):
            return 100

        def query(self, **kwargs):
            self.query_count += 1
            self.query_kwargs = kwargs
            return {
                "ids": [["candidate-a", "candidate-b"]],
                "metadatas": [[{}, {}]],
                "distances": [[0.01, 0.02]],
            }

        def get(self, **_kwargs):
            self.get_count += 1
            return {
                "ids": ["candidate-a", "candidate-b"],
                "metadatas": [examples[3]["metadata"], examples[7]["metadata"]],
                "embeddings": [
                    examples[3]["embedding"],
                    examples[7]["embedding"],
                ],
            }

    from services import chroma as chroma_service

    collection = FakeCollection()
    monkeypatch.setattr(chroma_service, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(chroma_service, "collection", collection)

    payloads = policy_runtime.get_upgrade_recommendations()

    assert payloads
    assert collection.query_count == 1
    assert collection.get_count == 1
    assert collection.query_kwargs["include"] == ["distances"]
    assert assignment_batch_sizes == [2]


def test_upgrade_recommendations_skip_complete_policies_before_query(
    policy_database,
    monkeypatch,
):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    policy_runtime.rebuild_active_generation(seed=9)

    class FakeCollection:
        def __init__(self):
            self.query_count = 0

        def count(self):
            return 100

        def query(self, **_kwargs):
            self.query_count += 1
            return {"ids": [], "distances": []}

    from services import chroma as chroma_service

    collection = FakeCollection()
    monkeypatch.setattr(chroma_service, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(chroma_service, "collection", collection)

    payloads = policy_runtime.get_upgrade_recommendations(target_examples_per_policy=1)

    assert payloads == []
    assert collection.query_count == 0


def test_upgrade_recommendation_budget_is_applied_after_eligibility(
    policy_database,
    monkeypatch,
):
    from types import SimpleNamespace
    from services import chroma as chroma_service
    from services import policy_feedback

    artifact = SimpleNamespace(
        partition_key="default",
        generation_id="generation-1",
        policy_ids=["complete", "needs-examples"],
        policy_names=["Complete", "Needs Examples"],
        image_anchors=[
            [np.asarray([1.0, 0.0])],
            [np.asarray([0.0, 1.0])],
        ],
        example_photo_ids=[[], []],
        example_embeddings=[
            np.asarray([[1.0, 0.0]]),
            np.asarray([[0.0, 1.0]]),
        ],
        mixture=SimpleNamespace(
            training_responsibilities_=np.asarray(
                [
                    [1.0, 0.0],
                    [1.0, 0.0],
                    [1.0, 0.0],
                    [1.0, 0.0],
                    [0.0, 1.0],
                ]
            )
        ),
        local_correctors=[None, None],
        descriptors=[{}, {}],
        camera_profile="Adobe Color",
        estimator_name="ridge",
    )
    monkeypatch.setattr(
        policy_runtime, "_load_active_artifacts", lambda: {"default": artifact}
    )
    monkeypatch.setattr(policy_runtime, "_custom_policy_names", lambda: {})
    monkeypatch.setattr(
        policy_feedback,
        "capture_recommendation_review",
        lambda **_kwargs: "review-1",
    )

    class FakeCollection:
        def __init__(self):
            self.query_embeddings = None

        def count(self):
            return 10

        def query(self, **kwargs):
            self.query_embeddings = kwargs["query_embeddings"]
            return {"ids": [[]], "distances": [[]]}

    collection = FakeCollection()
    monkeypatch.setattr(chroma_service, "_ensure_initialized", lambda: None)
    monkeypatch.setattr(chroma_service, "collection", collection)

    payloads = policy_runtime.get_upgrade_recommendations(
        top_policies_limit=1,
        target_examples_per_policy=3,
    )

    assert [payload["policy_id"] for payload in payloads] == ["needs-examples"]
    assert collection.query_embeddings == [[0.0, 1.0]]


def test_failed_candidate_preserves_active_generation(policy_database, monkeypatch):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    first = policy_runtime.rebuild_active_generation(seed=4)
    monkeypatch.setattr(
        policy_runtime,
        "_fit_partition",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("fit failed")),
    )

    with pytest.raises(RuntimeError, match="fit failed"):
        policy_runtime.rebuild_active_generation(seed=5)

    policy_runtime.invalidate_runtime_cache()
    assert policy_runtime.list_active_policies()
    assert (
        policy_runtime._load_active_artifacts().popitem()[1].generation_id
        == first["generation_id"]
    )


def test_canceled_candidate_preserves_active_generation(policy_database, monkeypatch):
    examples = _examples()
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: examples,
    )
    first = policy_runtime.rebuild_active_generation(seed=4)

    with pytest.raises(InterruptedError, match="canceled"):
        policy_runtime.rebuild_active_generation(
            seed=5,
            cancel_requested=lambda: True,
        )

    policy_runtime.invalidate_runtime_cache()
    assert (
        policy_runtime._load_active_artifacts().popitem()[1].generation_id
        == first["generation_id"]
    )


@pytest.mark.parametrize("strength", [0.5, 1.0])
def test_invalid_crop_preserves_user_rectangle_and_independent_edits(
    monkeypatch, strength
):
    example = _examples()[0]
    row = policy_runtime._prepare_rows([example])[0]
    artifact = SimpleNamespace(
        feature_names=row["feature_names"],
        generation_id="offline",
        policy_ids=("chosen",),
        policy_names=("Chosen",),
        partition_key=row["partition_key"],
        target_keys=("exposure", "crop_left", "crop_angle"),
        example_photo_ids=[["one"]],
    )
    monkeypatch.setattr(
        policy_runtime,
        "predict_partition_artifact",
        lambda *a, **kw: policy_runtime.PartitionArtifactPrediction(
            0,
            1.0,
            0.0,
            {
                "crop_left": 0.85,
                "crop_is_applied": 1.0,
                "crop_angle": 2.0,
                "rotation_is_applied": 1.0,
                "exposure": 1.0,
            },
        ),
    )
    result = policy_runtime.predict_with_artifacts(
        {row["partition_key"]: artifact},
        None,
        embedding=example["embedding"],
        metadata=example["metadata"],
        current_settings={
            "Exposure2012": 0,
            "CropLeft": 0.1,
            "CropRight": 0.7,
            "CropAngle": 0,
        },
        strength=strength,
    )
    assert result.applied["crop"] == {"angle": 2 * strength}
    assert result.applied["exposure"] == strength
    assert (
        result.rendering_intent["geometry_abstention_reason"]
        == "invalid_predicted_rectangle"
    )


def test_conditional_crop_uses_each_source_in_scalar_and_batch_edits(monkeypatch):
    examples = _examples()
    for index, example in enumerate(examples):
        settings = {
            "crop": {"left": 0.1 + index / 100, "right": 0.9, "top": 0.1, "bottom": 0.9}
        }
        example["metadata"]["canonical_settings"] = json.dumps(settings)
    rows, weights = policy_runtime._curate_bursts(
        policy_runtime._prepare_rows(examples)
    )
    artifact = policy_runtime._fit_partition(
        rows, weights, generation_id="offline", seed=17, conditional_geometry=True
    )
    artifacts = {artifact.partition_key: artifact}
    monkeypatch.setattr(
        policy_runtime, "_load_generation_artifacts", lambda _: artifacts
    )
    monkeypatch.setattr(
        policy_runtime, "_load_generation_rendering_selector", lambda _: None
    )
    monkeypatch.setattr(policy_runtime, "_custom_policy_names", dict)
    queries = [
        dict(embedding=e["embedding"], metadata=e["metadata"], current_settings={})
        for e in (examples[0], examples[-1])
    ]
    scalar = [
        policy_runtime.predict_with_artifacts(artifacts, None, **q) for q in queries
    ]
    batch = policy_runtime.predict_absolute_edits(queries, generation_id="offline")
    assert scalar[0].target["crop"]["left"] < scalar[1].target["crop"]["left"]
    for expected, actual in zip(scalar, batch, strict=True):
        assert actual.applied["crop"] == pytest.approx(expected.applied["crop"])
        assert actual.rendering_intent == expected.rendering_intent


def test_override_requires_absolute_gate_support():
    rows = policy_runtime._prepare_rows(_examples(24))
    curated, weights = policy_runtime._curate_bursts(rows)
    artifact = policy_runtime._fit_partition(
        curated, weights, generation_id="offline", seed=17
    )
    row = rows[0]
    distant = -row["normalized_embedding"]
    source, _ = policy_runtime._source_row(row["metadata"], distant)
    assert (
        policy_runtime.predict_partition_artifact(
            artifact,
            source=source,
            embedding=distant,
            metadata=row["metadata"],
            policy_override=artifact.policy_ids[0],
        )
        is None
    )


@pytest.mark.parametrize("outcome", ["succeeded", "canceled", "failed"])
def test_rebuild_worker_coalesces_and_releases_resources(
    policy_database, monkeypatch, outcome
):
    db = str(policy_database)
    monkeypatch.setattr(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        lambda **_kwargs: _examples(),
    )
    original = policy_runtime.rebuild_active_generation()["generation_id"]
    assert policy_runtime._rebuild_worker is None
    monkeypatch.setattr(policy_runtime, "_rebuild_requested", 0)
    monkeypatch.setattr(policy_runtime, "_rebuild_status", {})
    monkeypatch.setattr(policy_runtime, "_rebuild_operation_job_id", None)
    monkeypatch.setattr(policy_runtime, "_rebuild_worker", None)
    gate = operations.WorkflowMaintenanceGate()
    admission = operations.ResourceAdmission(
        {"cpu_prepare": 3, "training_upload": 1, "maintenance": 1},
        maintenance_gate=gate,
    )
    monkeypatch.setattr(operations, "admission", admission)
    idle = admission.snapshot()
    pressure = {"level": "normal"}
    monkeypatch.setattr(operations, "refresh_system_pressure", lambda: pressure)
    entered, release = threading.Event(), threading.Event()
    fit = policy_runtime._fit_partition
    attempts = []

    def controlled_fit(*args, **kwargs):
        attempts.append(kwargs["generation_id"])
        entered.set()
        assert release.wait(10)
        return fit(*args, **kwargs)

    monkeypatch.setattr(policy_runtime, "_fit_partition", controlled_fit)

    def run(expected):
        entered.clear()
        release.clear()
        job_id = policy_runtime.request_rebuild()["operation_job_id"]
        worker = policy_runtime._rebuild_worker
        try:
            assert entered.wait(10)
            assert operations.get_job(db, job_id)["state"] == "running"
            assert gate.snapshot()["maintenance_active"]
            assert admission.snapshot()["in_use"] == {
                "cpu_prepare": 2,
                "training_upload": 1,
                "maintenance": 1,
            }
            if expected == "canceled":
                operations.request_cancel(db, job_id)
            elif expected == "failed":
                pressure["level"] = "critical"
            elif outcome == "succeeded":
                for _ in range(3):
                    queued = policy_runtime.request_rebuild()
                    assert queued["operation_job_id"] == job_id
                    assert queued["phase"] == "waiting_for_current_rebuild"
                    assert policy_runtime._rebuild_worker is worker
        finally:
            release.set()
            worker.join(15)
        assert not worker.is_alive()
        assert policy_runtime._rebuild_worker is None
        assert policy_runtime._rebuild_operation_job_id is None
        assert admission.snapshot() == idle
        assert not gate.snapshot()["maintenance_active"]
        status = policy_runtime.discovery_status()
        job = operations.get_job(db, job_id)
        assert job["state"] == status["status"] == expected
        assert job["completed_at"] is not None
        assert not operations.list_active_jobs(db)
        if expected == "succeeded":
            assert job["details"]["generation"] == status["generation"]
            assert status["generation"]["generation_id"] == attempts[-1]
        elif expected == "failed":
            assert "memory" in job["error"]
        else:
            assert job["cancel_requested"]
        return job_id

    first = run(outcome)
    if outcome != "succeeded":
        assert policy_runtime.active_generation_id() == original
        pressure["level"] = "normal"
        assert run("succeeded") != first
        assert operations.get_job(db, first)["state"] == outcome
    # Three overlapping requests trigger just one follow-up fit. An interrupted
    # fit and its explicit retry likewise account for exactly two attempts.
    assert len(attempts) == 2
    assert policy_runtime.active_generation_id() == attempts[-1] != original


def test_cancel_during_estimator_fit_preserves_active_generation(
    policy_database, mocker
):
    examples = _examples()
    mocker.patch.object(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        return_value=examples,
    )
    original = policy_runtime.rebuild_active_generation()["generation_id"]
    event = threading.Event()
    factory = policy_runtime.default_estimator_factories()["reduced_rank_ridge"]
    fit_calls = []

    def tracked_factory():
        estimator = factory()
        fit = estimator.fit

        def tracked_fit(*args, **kwargs):
            fit_calls.append(1)
            result = fit(*args, **kwargs)
            event.set()
            return result

        mocker.patch.object(estimator, "fit", side_effect=tracked_fit)
        return estimator

    mocker.patch.object(
        policy_runtime,
        "default_estimator_factories",
        return_value={"reduced_rank_ridge": tracked_factory},
    )
    with pytest.raises(InterruptedError, match="canceled"):
        policy_runtime.rebuild_active_generation(cancel_requested=event.is_set)

    assert len(fit_calls) == 1
    model_dir = policy_database / policy_runtime.MODEL_DIRECTORY_NAME
    assert {path.name for path in model_dir.iterdir()} == {original}
    policy_runtime.invalidate_runtime_cache()
    assert (
        policy_runtime._load_active_artifacts().popitem()[1].generation_id == original
    )


def test_memory_pressure_during_fit_preserves_generation_and_allows_retry(
    policy_database, mocker
):
    examples = _examples()
    mocker.patch.object(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        return_value=examples,
    )
    original = policy_runtime.rebuild_active_generation()["generation_id"]
    event = threading.Event()
    factory = policy_runtime.default_estimator_factories()["reduced_rank_ridge"]
    fit_calls = []

    def tracked_factory():
        estimator = factory()
        fit = estimator.fit

        def tracked_fit(*args, **kwargs):
            fit_calls.append(1)
            result = fit(*args, **kwargs)
            event.set()
            return result

        mocker.patch.object(estimator, "fit", side_effect=tracked_fit)
        return estimator

    factories = mocker.patch.object(
        policy_runtime,
        "default_estimator_factories",
        return_value={"reduced_rank_ridge": tracked_factory},
    )

    def check_memory():
        if event.is_set():
            raise operations.ResourceBudgetExceeded("critical memory")

    with pytest.raises(operations.ResourceBudgetExceeded, match="critical memory"):
        policy_runtime.rebuild_active_generation(check_memory=check_memory)

    assert len(fit_calls) == 1
    model_dir = policy_database / policy_runtime.MODEL_DIRECTORY_NAME
    assert {path.name for path in model_dir.iterdir()} == {original}
    policy_runtime.invalidate_runtime_cache()
    assert (
        policy_runtime._load_active_artifacts().popitem()[1].generation_id == original
    )

    mocker.stop(factories)
    retry = policy_runtime.rebuild_active_generation()
    assert retry["generation_id"] != original
    policy_runtime.invalidate_runtime_cache()
    assert (
        policy_runtime._load_active_artifacts().popitem()[1].generation_id
        == retry["generation_id"]
    )


def test_memory_pressure_inside_policy_count_validation_propagates(mocker):
    checks = []

    def check_memory():
        checks.append(1)
        if len(checks) == 3:
            raise operations.ResourceBudgetExceeded("critical memory")

    def residual_labels(*args, **kwargs):
        kwargs["check_canceled"]()

    mocker.patch.object(
        policy_runtime, "_cross_fitted_residual_labels", side_effect=residual_labels
    )
    source = np.ones((24, 2))
    targets = np.ones((24, 1))
    with pytest.raises(operations.ResourceBudgetExceeded, match="critical memory"):
        policy_runtime._cross_validated_policy_count(
            source,
            targets,
            np.arange(24),
            np.ones(24),
            np.arange(2),
            expert_factory=lambda: None,
            seed=1,
            check_canceled=check_memory,
        )
    assert len(checks) == 3


def test_cancel_during_publication_rolls_back_examples(policy_database, mocker):
    examples = _examples()
    mocker.patch.object(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        return_value=examples,
    )
    original = policy_runtime.rebuild_active_generation()["generation_id"]
    connection = policy_store.connect_policy_store(str(policy_database))
    try:

        def snapshot():
            return dict(
                connection.execute(
                    "SELECT photo_id, target_values_json FROM policy_v2_examples"
                )
            )

        old_evidence = snapshot()
        examples[0]["metadata"]["canonical_settings"] = json.dumps({"exposure": 2.0})
        event = threading.Event()
        upsert = policy_store.upsert_policy_examples

        def cancel_after_upsert(*args, **kwargs):
            result = upsert(*args, **kwargs)
            event.set()
            return result

        mocker.patch.object(
            policy_store, "upsert_policy_examples", side_effect=cancel_after_upsert
        )
        replace_memberships = mocker.spy(policy_store, "replace_policy_memberships")
        with pytest.raises(InterruptedError, match="canceled"):
            policy_runtime.rebuild_active_generation(cancel_requested=event.is_set)

        replace_memberships.assert_not_called()
        assert snapshot() == old_evidence
        assert (
            policy_store.get_active_generation(connection)["generation_id"] == original
        )
    finally:
        connection.close()
    model_dir = policy_database / policy_runtime.MODEL_DIRECTORY_NAME
    assert {path.name for path in model_dir.iterdir()} == {original}
    policy_runtime.invalidate_runtime_cache()
    assert (
        policy_runtime._load_active_artifacts().popitem()[1].generation_id == original
    )


def test_cancel_during_mixture_expert_fit_stops_before_next_expert():
    from services.policy_discovery import PolicyMixture

    event = threading.Event()
    fit_calls = []

    class Expert:
        def fit(self, source, targets, *, sample_weight):
            fit_calls.append(1)
            self.target_count = targets.shape[1]
            event.set()
            return self

        def predict(self, source):
            return np.zeros((len(source), self.target_count))

    def check_canceled():
        if event.is_set():
            raise InterruptedError("canceled")

    source = np.column_stack((np.ones(12), np.arange(12) + 1.0))
    targets = np.arange(12, dtype=float).reshape(-1, 1)
    labels = np.repeat([0, 1], 6)
    mixture = PolicyMixture(
        n_policies=2, minimum_effective_samples=2, expert_factory=Expert
    )
    with pytest.raises(InterruptedError, match="canceled"):
        mixture.fit(
            source, targets, initial_labels=labels, check_canceled=check_canceled
        )
    assert len(fit_calls) == 1
