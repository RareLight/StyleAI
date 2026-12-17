import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from providers.base import MetadataGenerationResponse
from services.metadata import AnalysisService
from services.metadata_benchmark import (
    calculate_contract_metrics,
    inspect_proxy,
    round_benchmark_timings,
    run_benchmark_batch,
)
from styleai_server import app


def _jpeg_bytes(color=(20, 40, 60)):
    buffer = io.BytesIO()
    Image.new("RGB", (12, 8), color).save(buffer, format="JPEG", quality=80)
    return buffer.getvalue()


def _options():
    return {
        "provider": "bundled",
        "model": "vision:test",
        "language": "English",
        "temperature": 0.1,
        "generate_keywords": True,
        "generate_caption": True,
        "generate_title": True,
        "generate_alt_text": True,
        "submit_keywords": False,
        "submit_folder_names": False,
    }


def test_inspect_proxy_returns_reproducible_non_pixel_provenance():
    image = _jpeg_bytes()

    first = inspect_proxy(image)
    second = inspect_proxy(image)

    assert first == second
    assert first["width"] == 12
    assert first["height"] == 8
    assert first["byte_count"] == len(image)
    assert len(first["sha256"]) == 64
    assert "image" not in first


def test_benchmark_service_returns_outputs_without_index_service(mocker):
    analysis = mocker.Mock()
    analysis.providers = {"bundled": object()}
    analysis.get_active_provider.return_value = "bundled"
    analysis.generate_metadata_single.return_value = MetadataGenerationResponse(
        uuid="photo-1",
        success=True,
        keywords=["Dog", "Golden Retriever"],
        title="Running Retriever",
        caption="A retriever runs through a park.",
        alt_text="A golden retriever runs across a green park.",
        input_tokens=120,
        output_tokens=30,
        retry_count=1,
        timing={"inference_ms": 250.0},
        inference={
            "used_draft_model": "draft:test",
            "total_draft_tokens": 20,
            "accepted_draft_tokens": 15,
        },
    )

    results = run_benchmark_batch(
        [
            {
                "photo_id": "photo-1",
                "source_photo_id": "stable-photo-1",
                "filename": "one.jpg",
                "image_data": _jpeg_bytes(),
                "decode_ms": 1.25,
            }
        ],
        _options(),
        analysis_service=analysis,
    )

    assert results[0]["status"] == "succeeded"
    assert results[0]["keywords"] == ["Dog", "Golden Retriever"]
    assert results[0]["retry_count"] == 1
    assert results[0]["timing"]["inference_ms"] == 250
    assert results[0]["timing"]["base64_decode_ms"] == 1
    assert results[0]["timing"]["proxy_inspection_ms"] >= 0
    assert results[0]["timing"]["benchmark_item_total_ms"] >= 0
    assert results[0]["source_photo_id"] == "stable-photo-1"
    assert "benchmark_variant" not in results[0]
    assert "thumbnail_jpeg" not in results[0]
    assert results[0]["inference"]["accepted_draft_tokens"] == 15
    assert results[0]["proxy"]["width"] == 12
    assert results[0]["contract_metrics"]["all_requested_fields_present"] is True
    assert results[0]["contract_metrics"]["keyword_count"] == 2
    analysis.generate_metadata_single.assert_called_once()


def test_benchmark_timing_precision_uses_units():
    assert round_benchmark_timings(
        {
            "inference_ms": 123.6,
            "provider_seconds": 12.25,
            "tokens_per_second": 7.654,
            "photos_per_minute": 3.456,
            "input_tokens": 42,
        }
    ) == {
        "inference_ms": 124,
        "provider_seconds": 12.3,
        "tokens_per_second": 7.7,
        "photos_per_minute": 3.5,
        "input_tokens": 42,
    }


def test_contract_metrics_are_separate_deterministic_output_checks():
    response = SimpleNamespace(
        success=True,
        keywords=["Dog", " dog ", "None"],
        title="A dog running",
        caption="A golden dog runs through the green park",
        alt_text="A golden dog runs through the green park",
    )

    metrics = calculate_contract_metrics(response, _options())

    assert metrics == {
        "structured_output_valid": True,
        "all_requested_fields_present": True,
        "keyword_count": 3,
        "distinct_keyword_count": 2,
        "keyword_limit": 12,
        "keyword_limit_compliant": True,
        "duplicate_keyword_count": 1,
        "forbidden_placeholder_count": 1,
        "caption_word_count": 8,
        "alt_text_word_count": 8,
        "caption_alt_text_lexical_overlap": 1.0,
        "caption_alt_text_excessive_overlap": True,
    }


def test_benchmark_service_publishes_each_item_before_inference(mocker):
    analysis = mocker.Mock()
    analysis.providers = {"bundled": object()}
    analysis.get_active_provider.return_value = "bundled"
    analysis.generate_metadata_single.return_value = MetadataGenerationResponse(
        uuid="photo", success=True
    )
    started = []
    items = [
        {"photo_id": "photo-1", "image_data": _jpeg_bytes()},
        {"photo_id": "photo-2", "image_data": _jpeg_bytes()},
    ]

    run_benchmark_batch(
        items,
        _options(),
        analysis_service=analysis,
        on_item_started=lambda item, index, total: started.append(
            (item["photo_id"], index, total)
        ),
    )

    assert started == [("photo-1", 1, 2), ("photo-2", 2, 2)]


def test_benchmark_service_honors_scoped_cancellation():
    cancel_signal = SimpleNamespace(is_set=lambda: True)

    try:
        run_benchmark_batch(
            [
                {
                    "photo_id": "photo-1",
                    "filename": "one.jpg",
                    "image_data": _jpeg_bytes(),
                }
            ],
            _options(),
            analysis_service=SimpleNamespace(
                providers={"bundled": object()},
                get_active_provider=lambda: "bundled",
            ),
            cancel_signal=cancel_signal,
        )
    except InterruptedError as exc:
        assert "canceled" in str(exc)
    else:
        raise AssertionError("benchmark service ignored cancellation")


def test_benchmark_service_does_not_fallback_to_another_provider():
    analysis = SimpleNamespace(providers={"custom": object()})

    try:
        run_benchmark_batch([], _options(), analysis_service=analysis)
    except ValueError as exc:
        assert "provider is unavailable" in str(exc)
    else:
        raise AssertionError("benchmark accepted an unavailable provider")


@pytest.fixture
def bundled_selected(mocker):
    """Benchmark requests must match the user's explicit runtime selection."""
    service = AnalysisService()
    service.set_active_provider("bundled")
    mocker.patch("routes.metadata_benchmark.get_analysis_service", return_value=service)


def test_benchmark_route_returns_standard_non_persisting_results(
    mocker, bundled_selected
):
    app.config["TESTING"] = True
    generated = [
        {
            "photo_id": "photo-1",
            "filename": "one.jpg",
            "status": "succeeded",
            "provider": "bundled",
            "model": "vision:test",
            "proxy": {"sha256": "a" * 64, "byte_count": 10},
            "keywords": ["Dog"],
            "title": "Dog",
            "caption": "A dog.",
            "alt_text": "A dog outdoors.",
            "input_tokens": 10,
            "output_tokens": 4,
            "retry_count": 0,
            "timing": {"benchmark_item_total_ms": 20.0},
        }
    ]
    run = mocker.patch(
        "routes.metadata_benchmark.run_benchmark_batch", return_value=generated
    )
    payload = base64.b64encode(_jpeg_bytes()).decode("ascii")

    with app.test_client() as client:
        response = client.post(
            "/metadata_benchmark/run_batch",
            json={
                "tasks": [
                    {
                        "photo_id": "photo-1",
                        "source_photo_id": "stable-photo-1",
                        "filename": "one.jpg",
                        "image": payload,
                        "options": {
                            "provider": "custom",
                            "model": "wrong-model",
                            "user_context": "snowy trail",
                        },
                    }
                ],
                "options": {
                    **_options(),
                    "temperature": "0.1",
                },
            },
        )

    assert response.status_code == 200
    body = response.get_json()
    assert body["error"] is None
    assert body["results"]["success_count"] == 1
    assert body["results"]["items"][0]["keywords"] == ["Dog"]
    assert body["results"]["items"][0]["timing"]["admission_wait_ms"] >= 0
    run.assert_called_once()
    decoded_item = run.call_args.args[0][0]
    assert decoded_item["source_photo_id"] == "stable-photo-1"
    assert decoded_item["decode_ms"] >= 0
    assert decoded_item["options"]["provider"] == "bundled"
    assert decoded_item["options"]["model"] == "vision:test"
    assert decoded_item["options"]["user_context"] == "snowy trail"


def test_operation_backed_route_persists_status_but_not_generated_metadata(
    mocker, bundled_selected
):
    app.config["TESTING"] = True
    payload = base64.b64encode(_jpeg_bytes()).decode("ascii")
    result = {
        "photo_id": "photo-1",
        "source_photo_id": "stable-1",
        "filename": "one.jpg",
        "status": "succeeded",
        "provider": "bundled",
        "model": "vision:test",
        "proxy": {"sha256": "a" * 64, "byte_count": 10},
        "keywords": ["Private Output"],
        "title": "Private Title",
        "caption": "Private Caption",
        "alt_text": "Private Alt Text",
        "input_tokens": 10,
        "output_tokens": 4,
        "retry_count": 0,
        "timing": {},
    }
    mocker.patch("routes.metadata_benchmark.config.DB_PATH", "/catalog/styleai.db")
    mocker.patch(
        "routes.metadata_benchmark.operations.get_job",
        return_value={
            "job_id": "job-1",
            "kind": "metadata_benchmark",
            "state": "queued",
            "cancel_requested": False,
        },
    )
    mocker.patch(
        "routes.metadata_benchmark.operations.get_job_items",
        return_value=[{"item_id": "model::photo-1"}],
    )
    mocker.patch(
        "routes.metadata_benchmark.operations.JobCancelSignal",
        return_value=SimpleNamespace(is_set=lambda: False),
    )
    set_job = mocker.patch("routes.metadata_benchmark.operations.set_job_state")
    set_items = mocker.patch("routes.metadata_benchmark.operations.set_item_states")

    def run_with_progress(items, options, **kwargs):
        kwargs["on_item_started"](items[0], 1, 1)
        return [result]

    mocker.patch(
        "routes.metadata_benchmark.run_benchmark_batch", side_effect=run_with_progress
    )
    set_item = mocker.patch("routes.metadata_benchmark.operations.set_item_state")

    with app.test_client() as client:
        response = client.post(
            "/metadata_benchmark/run_batch",
            json={
                "job_id": "job-1",
                "tasks": [
                    {
                        "photo_id": "photo-1",
                        "source_photo_id": "stable-1",
                        "operation_item_id": "model::photo-1",
                        "model_index": 2,
                        "photo_index": 14,
                        "filename": "one.jpg",
                        "image": payload,
                    }
                ],
                "options": _options(),
            },
        )

    assert response.status_code == 200
    terminal_updates = set_items.call_args_list[-1].args[2]
    assert terminal_updates == [
        {"item_id": "model::photo-1", "state": "succeeded", "error": None}
    ]
    set_item.assert_called_once_with(
        "/catalog/styleai.db", "job-1", "model::photo-1", "running"
    )
    assert set_job.call_args_list[-1].kwargs["details"] == {
        "current_model_index": 2,
        "current_photo_index": 14,
    }
    assert "Private Output" in response.get_data(as_text=True)


def test_benchmark_route_rejects_duplicate_photos_and_oversized_batches(
    mocker, bundled_selected
):
    app.config["TESTING"] = True
    payload = base64.b64encode(_jpeg_bytes()).decode("ascii")
    task = {"photo_id": "same", "filename": "one.jpg", "image": payload}
    options = _options()
    mocker.patch("routes.metadata_benchmark.run_benchmark_batch")

    with app.test_client() as client:
        duplicate = client.post(
            "/metadata_benchmark/run_batch",
            json={"tasks": [task, task], "options": options},
        )
        oversized = client.post(
            "/metadata_benchmark/run_batch",
            json={
                "tasks": [
                    {**task, "photo_id": f"photo-{index}"} for index in range(13)
                ],
                "options": options,
            },
        )

    assert duplicate.status_code == 400
    assert "duplicate" in duplicate.get_json()["error"]
    assert oversized.status_code == 413
    assert "limited to 12" in oversized.get_json()["error"]


def test_benchmark_ignores_legacy_decoding_options_and_requests_thumbnail(
    mocker, bundled_selected
):
    run = mocker.patch("routes.metadata_benchmark.run_benchmark_batch", return_value=[])
    legacy = {
        "benchmark_variant": "speculative",
        "draft_model": "draft:test",
        "speculation_mode": "full_draft",
    }
    task = {
        "photo_id": "photo-1",
        "image": base64.b64encode(_jpeg_bytes()).decode("ascii"),
        "options": legacy,
        "include_thumbnail": True,
    }
    with app.test_client() as client:
        response = client.post(
            "/metadata_benchmark/run_batch",
            json={"tasks": [task], "options": {**_options(), **legacy}},
        )
    assert response.status_code == 200
    items, options = run.call_args.args
    assert not legacy.keys() & options.keys()
    assert not legacy.keys() & items[0]["options"].keys()
    assert items[0]["include_thumbnail"] is True


def test_requested_thumbnail_uses_own_proxy_without_exif_or_input_changes(mocker):
    analysis = mocker.Mock()
    analysis.providers = {"bundled": object()}
    analysis.get_active_provider.return_value = "bundled"
    analysis.generate_metadata_single.return_value = MetadataGenerationResponse(
        uuid="photo", success=True
    )
    proxy = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "private description"
    Image.new("RGB", (960, 640), "red").save(proxy, format="JPEG", exif=exif)
    items = [
        {"photo_id": "a", "image_data": proxy.getvalue(), "include_thumbnail": True},
        {"photo_id": "b", "image_data": _jpeg_bytes(), "include_thumbnail": True},
        {"photo_id": "c", "image_data": _jpeg_bytes()},
    ]
    a, b, c = run_benchmark_batch(items, _options(), analysis_service=analysis)
    assert (
        analysis.generate_metadata_single.call_args_list[0].args[1] == proxy.getvalue()
    )
    assert "thumbnail_jpeg" not in c
    for result, size in [(a, (320, 480)), (b, (12, 8))]:
        data = base64.b64decode(result["thumbnail_jpeg"], validate=True)
        assert b"private description" not in data
        with Image.open(io.BytesIO(data)) as thumb:
            assert thumb.format == "JPEG"
            assert thumb.size == size
            assert not thumb.getexif()


def test_preview_error_preserves_metadata_and_inference_time(mocker):
    service = mocker.Mock()
    service.providers = {"bundled": object()}
    service.get_active_provider.return_value = "bundled"
    service.generate_metadata_single.return_value = MetadataGenerationResponse(
        uuid="photo", success=True, caption="Still available"
    )
    clock = mocker.patch("services.metadata_benchmark.time", autospec=True)
    clock.perf_counter.side_effect = [0.0, 0.125, 1.0, 1.25]
    mocker.patch(
        "services.metadata_benchmark._review_thumbnail", side_effect=OSError("bad jpeg")
    )
    (result,) = run_benchmark_batch(
        [{"photo_id": "photo", "image_data": _jpeg_bytes(), "include_thumbnail": True}],
        _options(),
        analysis_service=service,
    )
    assert "thumbnail_jpeg" not in result
    assert result["status"] == "succeeded"
    assert result["caption"] == "Still available"
    assert result["timing"]["benchmark_item_total_ms"] == 250
