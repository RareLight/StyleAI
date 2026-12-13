from types import SimpleNamespace
from unittest.mock import patch

from services.style_engine import (
    StyleEngineResult,
    _canonical_to_edit_recipe,
    generate_style_edit,
    generate_style_edit_batch,
)


def test_canonical_recipe_preserves_all_absolute_target_families():
    recipe = _canonical_to_edit_recipe(
        {
            "exposure": 0.35,
            "sharpen_detail": 40.0,
            "white_balance": "As Shot",
            "crop": {"left": 0.1, "right": 0.9},
            "tone_curve_highlights": 15.0,
            "tone_curve": {"point_curve": {"master": [0.0, 0.0, 255.0, 255.0]}},
        }
    )

    assert recipe["global"]["exposure"] == 0.35
    assert recipe["global"]["sharpen_detail"] == 40.0
    assert recipe["global"]["white_balance"] == "As Shot"
    assert recipe["global"]["crop"] == {"left": 0.1, "right": 0.9}
    assert recipe["global"]["tone_curve"]["highlights"] == 15.0


@patch("services.style_engine.policy_runtime.predict_absolute_edit")
@patch("services.style_engine.policy_runtime.has_active_generation", return_value=True)
@patch("services.style_engine.training_service.compute_exposure_metrics")
def test_generate_style_edit_uses_active_policy_without_legacy_blending(
    mock_exposure,
    _mock_active,
    mock_predict,
):
    mock_exposure.return_value = {"exp_luminance_mean": 0.5}
    mock_predict.return_value = SimpleNamespace(
        policy_id="policy-1",
        policy_name="Soft Contrast",
        confidence=0.92,
        applied={"exposure": 0.35},
        example_count=18,
    )

    result = generate_style_edit(
        "target",
        b"preview",
        clip_embedding=[1.0, 0.0],
        current_settings={"Exposure2012": -2.0},
        style_strength=1.0,
    )

    assert isinstance(result, StyleEngineResult)
    assert result.engine == "policy_v2"
    assert result.confidence == 0.92
    assert result.recipe["global"]["exposure"] == 0.35
    mock_predict.assert_called_once()


@patch("services.style_engine.policy_runtime.predict_absolute_edit")
@patch("services.style_engine.policy_runtime.has_active_generation", return_value=True)
@patch("services.style_engine.training_service.compute_exposure_metrics")
def test_generate_style_edit_never_switches_models_at_an_example_count_threshold(
    mock_exposure,
    _mock_active,
    mock_predict,
):
    mock_exposure.return_value = {}
    mock_predict.return_value = SimpleNamespace(
        policy_id="policy-1",
        policy_name="Stable Policy",
        confidence=0.9,
        applied={"exposure": 0.2},
        example_count=800,
    )

    result = generate_style_edit(
        "target",
        b"preview",
        clip_embedding=[1.0, 0.0],
        camera_profile="Adobe Color",
    )

    assert result.engine == "policy_v2"
    mock_predict.assert_called_once()


@patch("services.style_engine.policy_runtime.has_active_generation", return_value=False)
def test_generate_style_edit_requires_active_policy(_mock_active):
    result = generate_style_edit("target", b"preview")

    assert result.engine == "none"
    assert result.abstention_reason == "model_unavailable"
    assert "No trained editing-policy generation" in result.warning


@patch(
    "services.style_engine.policy_runtime.has_compatible_policy_partition",
    return_value=False,
)
@patch("services.style_engine.policy_runtime.predict_absolute_edit", return_value=None)
@patch("services.style_engine.policy_runtime.has_active_generation", return_value=True)
@patch("services.style_engine.training_service.compute_exposure_metrics")
def test_generate_style_edit_explains_unsupported_rendering_partition(
    mock_exposure,
    _mock_active,
    _mock_predict,
    _mock_partition,
):
    mock_exposure.return_value = {}

    result = generate_style_edit(
        "target",
        b"preview",
        clip_embedding=[1.0, 0.0],
        camera_profile="Nikon Z7 AgX (Contrast)",
        is_hdr=True,
    )

    assert result.engine == "none"
    assert result.abstention_reason == "unsupported_rendering_partition"
    assert "HDR photos using Nikon Z7 AgX (Contrast)" in result.warning
    assert "Learn From My Edits" in result.warning


def test_generate_style_edit_batch_isolates_rows_and_preserves_inputs(mocker):
    mocker.patch(
        "services.style_engine.policy_runtime.has_active_generation", return_value=True
    )
    prediction = SimpleNamespace(
        policy_id="policy-1",
        policy_name="Learned",
        confidence=0.9,
        applied={"exposure": 0.4},
        target={"exposure": 0.6},
        example_count=12,
        generation_id="generation",
    )
    runtime = mocker.patch(
        "services.style_engine.policy_runtime.predict_absolute_edits",
        return_value=[prediction, ValueError("injected row failure")],
    )
    inputs = [
        {
            "photo_id": "a",
            "image_bytes": b"preview-a",
            "clip_embedding": [1.0, 0.0],
            "source_metrics": {"exp_luminance_mean": 0.2},
            "current_settings": {"Exposure2012": 1.0},
            "style_strength": 0.5,
            "camera_profile": "Profile A",
        },
        {
            "photo_id": "b",
            "image_bytes": b"preview-b",
            "clip_embedding": [0.0, 1.0],
            "source_metrics": {"exp_luminance_mean": 0.7},
            "current_settings": {"Exposure2012": -1.0},
            "style_strength": 1.0,
            "camera_profile": "Profile B",
        },
        {"photo_id": "c", "image_bytes": b"preview-c", "clip_embedding": None},
        {
            "photo_id": "d",
            "image_bytes": b"preview-d",
            "clip_embedding": [1.0],
            "source_metrics": 3,
        },
    ]
    results = generate_style_edit_batch(inputs, generation_id="generation")
    assert [result.engine for result in results] == [
        "policy_v2",
        "error",
        "none",
        "error",
    ]
    assert results[2].abstention_reason == "source_embedding_unavailable"
    assert results[0].recipe["global"]["exposure"] == 0.4
    queries = runtime.call_args.args[0]
    assert runtime.call_args.kwargs == {"generation_id": "generation"}
    assert [query["metadata"]["camera_profile"] for query in queries] == [
        "Profile A",
        "Profile B",
    ]
    assert [query["strength"] for query in queries] == [0.5, 1.0]
    assert queries[0]["metadata"]["exp_luminance_mean"] == 0.2
    assert queries[1]["current_settings"] == {"Exposure2012": -1.0}


def test_generate_style_edit_batch_checks_model_availability_once(mocker):
    available = mocker.patch(
        "services.style_engine.policy_runtime.has_active_generation", return_value=False
    )
    runtime = mocker.patch(
        "services.style_engine.policy_runtime.predict_absolute_edits"
    )
    results = generate_style_edit_batch(
        [
            {"photo_id": "a", "image_bytes": b"a", "clip_embedding": [1.0]},
            {"photo_id": "b", "image_bytes": b"b", "clip_embedding": [1.0]},
        ],
        generation_id="generation",
    )
    assert [result.abstention_reason for result in results] == [
        "model_unavailable",
        "model_unavailable",
    ]
    available.assert_called_once_with()
    runtime.assert_not_called()
