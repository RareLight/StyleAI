import pytest

from core.migrations import run_migrations
from services import operations
from styleai_server import app


def test_metadata_benchmark_is_an_allowed_operation_kind(mocker):
    app.config["TESTING"] = True
    created_job = {
        "job_id": "benchmark-1",
        "kind": "metadata_benchmark",
        "state": "queued",
    }
    mocker.patch("routes.operations.config.DB_PATH", "/catalog/styleai.db")
    create = mocker.patch(
        "routes.operations.operations.create_job", return_value=(created_job, True)
    )

    with app.test_client() as client:
        response = client.post(
            "/operations",
            json={
                "kind": "metadata_benchmark",
                "item_ids": ["bundled::model::photo-1"],
                "coalesce": False,
            },
        )

    assert response.status_code == 202
    assert response.get_json()["results"]["job"]["kind"] == "metadata_benchmark"
    assert create.call_args.kwargs["kind"] == "metadata_benchmark"


def test_operation_status_and_scoped_cancel(mocker):
    app.config["TESTING"] = True
    job = {
        "job_id": "job-1",
        "kind": "index",
        "state": "running",
        "cancel_requested": False,
    }
    mocker.patch("routes.operations.config.DB_PATH", "/catalog/styleai.db")
    get_job = mocker.patch("routes.operations.operations.get_job", return_value=job)
    cancel = mocker.patch(
        "routes.operations.operations.request_cancel",
        return_value={**job, "cancel_requested": True},
    )

    with app.test_client() as client:
        status_response = client.get("/operations/job-1")
        cancel_response = client.post("/operations/job-1/cancel")

    assert status_response.status_code == 200
    assert status_response.get_json()["results"]["job"]["job_id"] == "job-1"
    assert cancel_response.status_code == 202
    assert cancel_response.get_json()["results"]["job"]["cancel_requested"] is True
    get_job.assert_called_once_with("/catalog/styleai.db", "job-1", include_items=True)
    cancel.assert_called_once_with("/catalog/styleai.db", "job-1")


@pytest.fixture
def operation_client(tmp_path, mocker):
    db_path = str(tmp_path / "styleai.db")
    run_migrations(db_path)
    mocker.patch("routes.operations.config.DB_PATH", db_path)
    with app.test_client() as client:
        yield client, db_path


def _results(response, status=200):
    assert response.status_code == status
    body = response.get_json()
    assert body == {"results": body["results"], "error": None, "warning": None}
    return body["results"]


def test_completion_rejected_during_registration(operation_client):
    client, db_path = operation_client
    created = _results(
        client.post("/operations", json={"kind": "index", "registration_size": 2}), 202
    )
    job_id = created["job"]["job_id"]
    url = f"/operations/{job_id}"
    assert _results(client.post(f"{url}/register", json={"item_ids": ["a"]})) == {
        "status": "ok"
    }
    response = client.post(f"{url}/complete")
    assert response.status_code == 409
    assert response.get_json() == {
        "results": None,
        "error": "operation registration is incomplete",
        "warning": None,
    }
    stored = operations.get_job(db_path, job_id)
    assert stored["state"] == "registering"
    assert not stored["details"].get("submission_complete")
    assert stored["details"]["item_state_counts"] == {"queued": 1}


def test_submission_waits_for_lightroom_and_rejects_duplicate_final_receipt(
    operation_client,
):
    client, db_path = operation_client
    created = _results(
        client.post("/operations", json={"kind": "edit", "item_ids": ["a"]}), 202
    )
    assert created["status"] == "accepted"
    job_id = created["job"]["job_id"]
    url = f"/operations/{job_id}"
    submitted = _results(client.post(f"{url}/complete"))["job"]
    assert submitted["details"]["submission_complete"] is True
    assert submitted["state"] == "queued"
    assert submitted["completed_at"] is None

    backend_result = {"engine": "policy_v2", "confidence": 0.91}
    pending = {"item_id": "a", "state": "committing", "result": backend_result}
    ack = {"status": "ok", "job": {"job_id": job_id}}
    assert _results(client.post(f"{url}/items", json={"items": [pending]})) == ack
    waiting = _results(client.get(url))["job"]
    assert waiting == operations.get_job(db_path, job_id)
    assert waiting["state"] in operations.ACTIVE_STATES
    assert waiting["completed_at"] is None
    assert waiting["details"]["item_state_counts"] == {"committing": 1}

    receipt = {"items": [{"item_id": "a", "state": "succeeded"}]}
    assert _results(client.post(f"{url}/items", json=receipt)) == ack
    final = operations.get_job(db_path, job_id)
    assert final["state"] == "succeeded"
    assert final["completed_at"] is not None
    assert final["details"]["item_state_counts"] == {"succeeded": 1}
    assert final["items"][0]["result"] == backend_result

    duplicate = client.post(f"{url}/items", json=receipt)
    assert duplicate.status_code == 400
    assert duplicate.get_json() == {
        "results": None,
        "error": "terminal operation job items cannot be changed",
        "warning": None,
    }
    assert _results(client.post(f"{url}/complete"))["job"]["state"] == "succeeded"
    assert operations.get_job(db_path, job_id) == final


def test_cancel_during_lightroom_handoff_ignores_late_success(operation_client):
    client, db_path = operation_client
    created = _results(
        client.post("/operations", json={"kind": "metadata", "item_ids": ["a"]}), 202
    )
    job_id = created["job"]["job_id"]
    url = f"/operations/{job_id}"
    pending = {"items": [{"item_id": "a", "state": "committing"}]}
    _results(client.post(f"{url}/items", json=pending))
    canceled = _results(client.post(f"{url}/cancel"), 202)["job"]
    assert canceled["cancel_requested"] is True
    assert canceled["state"] == "canceled"
    stored = operations.get_job(db_path, job_id)
    assert stored["items"][0]["state"] == "canceled"
    assert stored["items"][0]["result"] == {}

    late = {
        "items": [{"item_id": "a", "state": "succeeded", "result": {"title": "late"}}]
    }
    assert _results(client.post(f"{url}/items", json=late))["status"] == "ok"
    assert _results(client.post(f"{url}/complete"))["job"]["state"] == "canceled"
    assert _results(client.get(url))["job"] == stored
    assert operations.get_job(db_path, job_id) == stored


@pytest.mark.parametrize("endpoint", ["", "/items", "/complete", "/cancel"])
def test_missing_job_returns_error_envelope(operation_client, endpoint):
    client, db_path = operation_client
    url = "/operations/missing" + endpoint
    data = {"items": [{"item_id": "a", "state": "succeeded"}]}
    response = client.post(url, json=data) if endpoint else client.get(url)
    assert response.status_code == 404
    assert response.get_json() == {
        "results": None,
        "error": "operation job not found: missing",
        "warning": None,
    }
    assert operations.get_job(db_path, "missing") is None
