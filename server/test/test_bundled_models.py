"""Exercise the Hub layout and service boundary with tiny, isolated fixtures."""

import hashlib
import io
import threading

import pytest
from PIL import Image

from services import vision_models as hub
from services.metadata import AnalysisService
from styleai_server import app


@pytest.fixture
def cache(tmp_path, monkeypatch):
    def artifact(name, data):
        return hub.Artifact(name, len(data), hashlib.sha256(data).hexdigest())

    model = hub.VisionModel(
        "3B",
        "a" * 40,
        artifact("weights.gguf", b"language"),
        artifact("mmproj.gguf", b"pixels"),
    )
    monkeypatch.setattr(hub.constants, "HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(hub, "MODELS", {"tiny": model})
    monkeypatch.setattr(hub, "_status", {"state": "idle", "total": 14, "progress": 0})
    root = tmp_path / ("models--" + model.repo.replace("/", "--"))
    (root / "blobs").mkdir(parents=True)
    (root / "snapshots" / model.revision).mkdir(parents=True)
    return root, model


def test_partial_cache_and_pinned_download(cache, mocker):
    root, model = cache
    (root / "blobs" / model.weights.sha256).write_bytes(b"language")
    assert hub.catalog()[0]["download_bytes"] == 6
    assert not hub.catalog()[0]["installed"]
    with pytest.raises(ValueError):
        hub.verified_pair("tiny")

    def fetch(repo_id, filename, revision, token, tqdm_class, force_download):
        assert (repo_id, revision, filename, token) == (
            model.repo,
            model.revision,
            model.projector.filename,
            False,
        )
        with tqdm_class(total=6, name="download") as progress:
            progress.update(6)
        (root / "snapshots" / revision / filename).write_bytes(b"pixels")

    download = mocker.patch.object(hub, "hf_hub_download", side_effect=fetch)
    hub._install("tiny")
    assert hub.download_status()["state"] == "completed"
    assert hub.catalog()[0]["installed"]
    hub._install("tiny")
    download.assert_called_once()
    projector = hub.verified_pair("tiny")[1]
    projector.write_bytes(b"broken")
    assert not hub.catalog()[0]["installed"]
    with pytest.raises(ValueError):
        hub.verified_pair("tiny")
    assert not download.call_args.kwargs["force_download"]
    hub._install("tiny")
    assert download.call_args.kwargs["force_download"]
    assert hub.catalog()[0]["installed"]


def test_preview_and_download_boundary(cache, mocker):
    service = AnalysisService()
    assert service.get_active_provider() == "bundled"
    service.set_active_provider("disabled")
    mocker.patch("routes.server.get_analysis_service", return_value=service)
    download = mocker.patch.object(hub, "hf_hub_download")
    with app.test_client() as client:
        preview = client.post("/models/preview", json={"provider": "bundled"})
        assert preview.get_json()["results"]["items"] == hub.catalog()
        assert service.get_active_provider() == "disabled"
        assert (
            client.post("/models/preview", json={"provider": "remote"}).status_code
            == 400
        )
        for body in (
            [],
            {"key": "../../file"},
            {"key": "tiny", "repo": "other"},
            {"key": []},
        ):
            assert client.post("/models/download", json=body).status_code == 400
        download.assert_not_called()
        service.set_active_provider("bundled")
        assert service.get_available_models() == {"bundled": []}
        started = threading.Event()
        release = threading.Event()

        def block(**kwargs):
            started.set()
            release.wait(timeout=5)
            raise OSError("offline")

        download.side_effect = block
        threads = []
        real_thread = threading.Thread

        def capture(**kwargs):
            threads.append(real_thread(**kwargs))
            return threads[-1]

        mocker.patch.object(hub.threading, "Thread", side_effect=capture)
        try:
            for _ in range(2):
                assert (
                    client.post("/models/download", json={"key": "tiny"}).status_code
                    == 200
                )
            assert started.wait(timeout=2)
            assert (
                client.get("/models/download").get_json()["results"]["state"]
                == "downloading"
            )
            assert len(threads) == 1
        finally:
            release.set()
            for thread in threads:
                thread.join(timeout=5)
        assert hub.download_status()["state"] == "failed"
        assert not hub.catalog()[0]["installed"]


def test_native_runtime_reuses_context_but_never_pixels(cache, mocker):
    root, model = cache
    for part, data in ((model.weights, b"language"), (model.projector, b"pixels")):
        (root / "blobs" / part.sha256).write_bytes(data)
    service = AnalysisService()
    assert service.get_available_models()["bundled"][0]["key"] == "tiny"
    runtime = mocker.patch("llama_cpp.Llama")
    handler = mocker.patch("llama_cpp.llama_chat_format.Qwen25VLChatHandler")
    complete = runtime.return_value.create_chat_completion
    complete.return_value = {
        "choices": [{"message": {"content": '{"caption":"A square"}'}}]
    }
    options = dict(
        provider="bundled",
        model="tiny",
        language="English",
        temperature=0.1,
        max_tokens=203,
        generate_keywords=False,
        generate_caption=True,
        generate_title=False,
        generate_alt_text=False,
        submit_folder_names=False,
        submit_keywords=False,
    )
    for color in ("red", "green"):
        stream = io.BytesIO()
        Image.new("RGB", (6, 6), color).save(stream, format="PNG")
        result = service.generate_metadata_single(color, stream.getvalue(), options)
        assert result.success and result.caption == "A square"
    handler.assert_called_once_with(
        clip_model_path=str(root / "blobs" / model.projector.sha256), verbose=False
    )
    runtime.assert_called_once()
    assert runtime.call_args.kwargs["model_path"] == str(
        root / "blobs" / model.weights.sha256
    )
    payloads = [call.kwargs for call in complete.call_args_list]
    assert len(payloads) == 2
    assert all(
        p["temperature"] == 0.1 and p["max_tokens"] == 203 and p["top_p"] == 0.9
        for p in payloads
    )
    assert payloads[0]["response_format"]["schema"]["required"] == ["caption"]
    urls = [p["messages"][1]["content"][1]["image_url"]["url"] for p in payloads]
    assert urls[0] != urls[1] and all(
        url.startswith("data:image/jpeg;base64,") for url in urls
    )
    service.set_active_provider("disabled")
    runtime.return_value.close.assert_called_once()
