"""Tests for routes/db.py."""

from pathlib import Path

import pytest

from styleai_server import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_db_stats_returns_raw_stats(client, mocker):
    stats = {
        "photos": {"total": 3, "with_embedding": 2},
    }
    mocker.patch("routes.db.service_db.get_database_stats", return_value=stats)

    response = client.get("/db/stats")
    assert response.status_code == 200
    assert response.get_json().get("results") == stats


def test_db_stats_service_exception_returns_error(client, mocker):
    mocker.patch(
        "routes.db.service_db.get_database_stats",
        side_effect=RuntimeError("chroma unavailable"),
    )
    response = client.get("/db/stats")
    assert response.status_code == 500
    _json = response.get_json()
    payload = _json.get("results") if _json.get("results") is not None else _json
    assert "error" in payload
    assert "chroma unavailable" in payload["error"]


def test_restore_database_uses_guarded_service(client, mocker):
    restore = mocker.patch(
        "routes.db.service_db.restore_backup_archive",
        return_value={"success": True},
    )

    response = client.post("/db/restore", json={"archive_path": "/tmp/backup.zip"})

    assert response.status_code == 200
    assert response.get_json()["results"]["success"] is True
    restore.assert_called_once_with("/tmp/backup.zip")


def test_restore_database_requires_archive_path(client):
    response = client.post("/db/restore", json={})

    assert response.status_code == 400
    assert "archive_path" in response.get_json()["error"]


@pytest.mark.parametrize("path", [None, "  ", 42])
def test_backup_requires_destination_before_export(client, mocker, path):
    build = mocker.patch("routes.db.service_db.build_backup_zip")
    response = client.post("/db/backup", json={"output_path": path})
    assert response.status_code == 400
    assert "output_path" in response.get_json()["error"]
    build.assert_not_called()


@pytest.mark.parametrize("failure", [None, "copy", "replace"])
def test_backup_export_publishes_only_complete_output(
    client, mocker, tmp_path, failure
):
    archive = tmp_path / "archive.zip"
    archive.write_bytes(b"new snapshot")
    destination = tmp_path / "export.zip"
    destination.write_bytes(b"previous snapshot")
    unrelated = tmp_path / "export.zip.partial"
    unrelated.write_bytes(b"other export")
    mocker.patch(
        "routes.db.service_db.build_backup_zip",
        return_value=(str(archive), archive.name),
    )
    if failure == "copy":

        def partial_copy(source, path):
            Path(path).write_bytes(b"incomplete")
            raise OSError("disk full")

        mocker.patch("routes.db.shutil.copy2", side_effect=partial_copy)
    elif failure == "replace":
        mocker.patch("routes.db.os.replace", side_effect=OSError("read only"))

    response = client.post("/db/backup", json={"output_path": str(destination)})
    if failure:
        assert response.status_code == 500
        assert response.get_json()["error"]
        assert destination.read_bytes() == b"previous snapshot"
    else:
        assert response.status_code == 200
        assert response.get_json()["results"]["path"] == str(destination)
        assert destination.read_bytes() == b"new snapshot"
    assert set(tmp_path.iterdir()) == {destination, unrelated}
    assert unrelated.read_bytes() == b"other export"


@pytest.mark.parametrize("ids", [[], [""], ["   "], [None], [123], ["good", False]])
def test_prune_rejects_invalid_keep_set_before_backup(client, mocker, ids):
    backup = mocker.patch(
        "services.db.create_persistent_backup", side_effect=AssertionError
    )
    response = client.post("/db/prune", json={"valid_photo_ids": ids})
    assert response.status_code == 400
    assert response.get_json()["error"]
    backup.assert_not_called()


def test_prune_stops_if_backup_fails(client, mocker):
    mocker.patch(
        "services.db.create_persistent_backup", side_effect=OSError("disk full")
    )
    delete = mocker.patch("services.chroma.delete_image")
    prune = mocker.patch("services.training.prune_training_examples")
    mocker.patch("services.chroma.get_all_image_ids", return_value=["keep", "orphan"])
    response = client.post("/db/prune", json={"valid_photo_ids": ["keep"]})
    assert response.status_code == 500
    assert "backup" in response.get_json()["error"].lower()
    delete.assert_not_called()
    prune.assert_not_called()
