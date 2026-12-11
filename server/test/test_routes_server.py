"""Tests for routes/server.py — covers B1 (clip_error reporting) and /ping."""

import pytest
from unittest.mock import MagicMock

from styleai_server import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_ping_returns_pong(client):
    response = client.get("/ping")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "pong"


def test_substantive_request_refreshes_idle_window_at_start_and_completion(
    client, mocker
):
    begin_request = mocker.patch("styleai_server.server_lifecycle.begin_client_request")
    end_request = mocker.patch("styleai_server.server_lifecycle.end_client_request")
    mocker.patch(
        "routes.server.service_version.get_backend_version_info",
        return_value={"backend_version": "0.8.1-test", "hardware_profile": {}},
    )

    response = client.get("/version")

    assert response.status_code == 200
    begin_request.assert_called_once_with()
    end_request.assert_called_once_with()


def test_liveness_request_does_not_extend_idle_window(client, mocker):
    begin_request = mocker.patch("styleai_server.server_lifecycle.begin_client_request")
    end_request = mocker.patch("styleai_server.server_lifecycle.end_client_request")

    response = client.get("/ping")

    assert response.status_code == 200
    begin_request.assert_not_called()
    end_request.assert_not_called()


def test_version_returns_backend_version(client, mocker):
    mocker.patch(
        "routes.server.service_version.get_backend_version_info",
        return_value={"backend_version": "0.8.1-test", "hardware_profile": {}},
    )
    response = client.get("/version")
    assert response.status_code == 200
    _json = response.get_json()
    payload = _json.get("results") if _json.get("results") is not None else _json
    assert "backend_version" in payload


def test_models_returns_enriched_descriptors(client, mocker):
    analysis = MagicMock()
    analysis.get_available_models.return_value = {
        "lmstudio": [
            {
                "key": "publisher/model@q4_k_m",
                "label": "Model — Q4_K_M · GGUF · publisher",
            }
        ]
    }
    analysis.get_available_draft_models.return_value = {
        "lmstudio": [{"key": "publisher/draft@q4", "label": "Draft — Q4 · publisher"}]
    }
    analysis.get_unavailable_speculation_models.return_value = {"lmstudio": []}
    analysis.get_active_provider.return_value = "lmstudio"
    mocker.patch("routes.server.get_analysis_service", return_value=analysis)

    response = client.get("/models")

    assert response.status_code == 200
    assert response.get_json()["results"] == {
        "models": {
            "lmstudio": [
                {
                    "key": "publisher/model@q4_k_m",
                    "label": "Model — Q4_K_M · GGUF · publisher",
                }
            ]
        },
        "draft_models": {
            "lmstudio": [
                {"key": "publisher/draft@q4", "label": "Draft — Q4 · publisher"}
            ]
        },
        "unavailable_speculation": {"lmstudio": []},
        "active_provider": "lmstudio",
    }


def test_models_post_sets_and_filters_to_requested_provider(client, mocker):
    analysis = MagicMock()
    analysis.get_available_models.return_value = {"ollama": []}
    analysis.get_available_draft_models.return_value = {"ollama": []}
    analysis.get_unavailable_speculation_models.return_value = {"ollama": []}
    analysis.get_active_provider.return_value = "ollama"
    mocker.patch("routes.server.get_analysis_service", return_value=analysis)

    response = client.post("/models", json={"provider": "ollama"})

    assert response.status_code == 200
    analysis.set_active_provider.assert_called_once_with("ollama", ax_model_root=None)
    assert response.get_json()["results"]["active_provider"] == "ollama"


def test_metadata_provider_endpoint_sets_active_provider(client, mocker):
    analysis = MagicMock()
    analysis.get_active_provider.return_value = "axengine"
    mocker.patch("routes.server.get_analysis_service", return_value=analysis)

    response = client.post("/metadata/provider", json={"provider": "axengine"})

    assert response.status_code == 200
    analysis.set_active_provider.assert_called_once_with("axengine", ax_model_root=None)
    catalog = response.get_json()["results"]
    assert catalog["active_provider"] == "axengine"
    assert {i["value"] for i in catalog["provider_items"]} == set(
        catalog["supported_providers"]
    )
    assert {"value": "unsloth", "title": "Unsloth Desktop"} in catalog["provider_items"]


def test_metadata_provider_endpoint_rejects_invalid_provider(client, mocker):
    analysis = MagicMock()
    analysis.set_active_provider.side_effect = ValueError(
        "unsupported metadata provider"
    )
    mocker.patch("routes.server.get_analysis_service", return_value=analysis)

    response = client.post("/metadata/provider", json={"provider": "remote"})

    assert response.status_code == 400
    assert "unsupported" in response.get_json()["error"]


def test_health_reports_clip_error_when_set(client, mocker):
    """Regression for B1: when load_model fails, _model_load_error must be exposed via /health."""
    import server_lifecycle

    mocker.patch.object(server_lifecycle, "model", None)
    mocker.patch.object(server_lifecycle, "_model_load_error", "boom: weights missing")

    mock_analysis = MagicMock()
    mock_analysis.get_health_status.return_value = {}
    mocker.patch("routes.server.get_analysis_service", return_value=mock_analysis)

    response = client.get("/health")
    assert response.status_code == 200
    _json = response.get_json()
    data = _json.get("results") if _json.get("results") is not None else _json
    assert data["clip_model"] == "failed"
    assert data["clip_error"] == "boom: weights missing"


def test_health_reports_no_error_when_healthy(client, mocker):
    import server_lifecycle

    mocker.patch.object(server_lifecycle, "model", object())
    mocker.patch.object(server_lifecycle, "_model_load_error", None)

    mock_analysis = MagicMock()
    mock_analysis.get_health_status.return_value = {}
    mocker.patch("routes.server.get_analysis_service", return_value=mock_analysis)

    response = client.get("/health")
    assert response.status_code == 200
    _json = response.get_json()
    data = _json.get("results") if _json.get("results") is not None else _json
    assert data["clip_model"] == "loaded"
    assert data["clip_error"] is None


def test_cancel_discards_pending_queue_work(client, mocker):
    import server_lifecycle

    mock_discard = mocker.patch(
        "services.index.discard_pending_index_queue", return_value=3
    )
    clear_cache = mocker.patch("services.image_cache.clear", return_value=2)
    server_lifecycle.GLOBAL_CANCEL_EVENT.clear()

    response = client.post("/cancel_all_tasks")

    assert response.status_code == 200
    assert response.get_json()["results"] == {
        "status": "Canceled active tasks.",
        "discarded": 3,
        "released_cached_images": 2,
    }
    assert server_lifecycle.GLOBAL_CANCEL_EVENT.is_set()
    mock_discard.assert_called_once()
    clear_cache.assert_called_once()
    server_lifecycle.GLOBAL_CANCEL_EVENT.clear()


def test_shutdown_delegates_to_bounded_lifecycle(client, mocker):
    request_shutdown = mocker.patch("routes.server.server_lifecycle.request_shutdown")

    response = client.post("/shutdown")

    assert response.status_code == 200
    assert response.get_json()["results"] == {"status": "Server is shutting down..."}
    request_shutdown.assert_called_once()


def test_debug_capture_info_uses_standard_envelope(client, mocker, tmp_path):
    get_info = mocker.patch(
        "services.audit.get_capture_info",
        return_value={"capture_count": 0, "bytes": 0, "path": str(tmp_path)},
    )

    response = client.get("/debug/captures", query_string={"path": str(tmp_path)})

    assert response.status_code == 200
    assert response.get_json() == {
        "results": {"capture_count": 0, "bytes": 0, "path": str(tmp_path)},
        "error": None,
        "warning": None,
    }
    get_info.assert_called_once_with(str(tmp_path))


def test_debug_capture_clear_deletes_only_via_audit_service(client, mocker, tmp_path):
    clear = mocker.patch(
        "services.audit.clear_diagnostic_captures",
        return_value={"capture_count": 0, "bytes": 0, "deleted_files": 3},
    )

    response = client.post("/debug/captures", json={"path": str(tmp_path)})

    assert response.status_code == 200
    assert response.get_json()["results"]["deleted_files"] == 3
    clear.assert_called_once_with(str(tmp_path))


def test_initialize_rejects_switching_to_a_second_catalog(client, mocker, tmp_path):
    from services.chroma import CatalogOwnershipError

    mocker.patch(
        "services.chroma.ensure_db_path",
        side_effect=CatalogOwnershipError("already bound to a different catalog"),
    )

    response = client.post(
        "/initialize", json={"db_path": str(tmp_path / "styleai.db")}
    )

    assert response.status_code == 409
    assert "already bound" in response.get_json()["error"]


def test_requests_are_rejected_while_shutdown_is_pending(client, mocker):
    import server_lifecycle

    version = mocker.patch("routes.server.service_version.get_backend_version_info")
    discard = mocker.patch("services.index.discard_pending_index_queue")
    server_lifecycle.GLOBAL_SHUTDOWN_EVENT.set()
    server_lifecycle.GLOBAL_CANCEL_EVENT.set()

    response = client.post("/clear_cancel_tasks")
    assert response.status_code == 503
    assert response.get_json()["error"] == "Backend is shutting down"
    assert server_lifecycle.GLOBAL_CANCEL_EVENT.is_set()
    discard.assert_not_called()

    response = client.get("/version")
    assert response.status_code == 503
    version.assert_not_called()

    response = client.get("/ping")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "pong"

    shutdown = mocker.patch("routes.server.server_lifecycle.request_shutdown")
    response = client.post("/shutdown")
    assert response.status_code == 200
    shutdown.assert_called_once()
