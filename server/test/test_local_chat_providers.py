"""Offline checks for user-managed vision servers."""

import base64
import io
import json
from pathlib import Path
import shutil
import subprocess

from PIL import Image
import pytest
from requests import Response

from providers.local_chat import ExternalVisionProvider
from services.metadata import AnalysisService, METADATA_PROVIDER_LABELS


VISION = {"input_modalities": ["text", "image"], "output_modalities": ["text"]}
TEXT = {"input_modalities": ["text"], "output_modalities": ["text"]}


@pytest.mark.skipif(not shutil.which("lua"), reason="lua interpreter unavailable")
def test_lightroom_provider_defaults_and_stale_preferences():
    plugin = Path(__file__).resolve().parents[2] / "plugin" / "StyleAI.lrdevplugin"
    script = r"""
function LOC(s) return s:match("=(.*)") end
local prefs = {metadataProviderItems = {{value = "removed"}}}
function import() return {prefsForPlugin = function() return prefs end} end
local settings = require("SettingsManager")
settings.initializeDefaults()
assert(prefs.activeMetadataProvider == "ollama")
for _, item in ipairs(Defaults.metadataProviderItems) do
    print(item.value)
    prefs.activeMetadataProvider = nil
    prefs.modelKey = item.value .. "::vision"
    settings.initializeDefaults()
    assert(prefs.activeMetadataProvider == item.value)
end
prefs.activeMetadataProvider = "removed"
prefs.modelKey = "removed::vision"
settings.initializeDefaults()
assert(prefs.activeMetadataProvider == "disabled")
prefs.activeMetadataProvider = nil
settings.initializeDefaults()
assert(prefs.activeMetadataProvider == "disabled")
"""
    values = subprocess.check_output(["lua", "-e", script], cwd=plugin, text=True)
    assert set(values.splitlines()) == set(METADATA_PROVIDER_LABELS)


@pytest.mark.parametrize(
    "provider_id,base_url,selected,excluded",
    [
        (
            "llamacpp",
            "http://127.0.0.1:8080/v1",
            {"architecture": VISION},
            {"architecture": TEXT},
        ),
        (
            "unsloth",
            "http://127.0.0.1:8888/v1",
            {"owned_by": "unsloth-studio", "loaded": True, "architecture": VISION},
            {"owned_by": "unsloth-studio", "loaded": False, "architecture": VISION},
        ),
        ("mlxvlm", "http://127.0.0.1:8081/v1", {"loaded": True}, {"loaded": False}),
    ],
)
def test_selected_runtime_tags_photo(mocker, provider_id, base_url, selected, excluded):
    mocker.patch("time.sleep")
    for provider in ("OllamaProvider", "LMStudioProvider", "AXEngineProvider"):
        mocker.patch(f"services.metadata.{provider}")
    service = AnalysisService()
    provider = service.providers[provider_id]
    model = "local/vision-model"
    catalog = {"data": [{"id": model, **selected}, {"id": "other", **excluded}]}
    completion = {
        "choices": [
            {
                "message": {
                    "content": '{"caption":"A red square.","keywords":["Square","Red"]}'
                }
            }
        ]
    }
    uploaded = []

    def respond(method, url, **kwargs):
        assert provider.session.trust_env is False
        assert kwargs["allow_redirects"] is False
        if method == "GET":
            assert url == base_url + "/models"
            body = catalog
        else:
            assert (method, url) == ("POST", base_url + "/chat/completions")
            uploaded.append(kwargs["json"])
            body = completion
        response = Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        response._content_consumed = True
        return response

    mocker.patch.object(provider.session, "request", side_effect=respond)
    service.set_active_provider(provider_id)
    assert service.get_available_models() == {
        provider_id: [{"key": model, "label": model}]
    }
    source = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(source, format="PNG")
    options = dict(
        provider=provider_id,
        model=model,
        language="English",
        temperature=0.1,
        submit_keywords=False,
        submit_folder_names=False,
        generate_caption=True,
        generate_title=False,
        generate_alt_text=False,
        generate_keywords=True,
    )
    result = service.generate_metadata_single("my-photo", source.getvalue(), options)
    assert result.success and result.caption == "A red square."
    assert result.keywords == ["Square", "Red"]
    assert result.uuid == "my-photo"
    (payload,) = uploaded
    assert payload["model"] == model
    assert payload["response_format"]["json_schema"]["schema"]["required"] == [
        "caption",
        "keywords",
    ]
    url = payload["messages"][1]["content"][1]["image_url"]["url"]
    prefix, encoded = url.split(",", 1)
    assert prefix == "data:image/jpeg;base64"
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as img:
        assert img.getpixel((0, 0))[0] > 250

    # A stale selection cannot trigger a load, or send a photo to a text model.
    result = service.generate_metadata_single(
        "my-photo", source.getvalue(), {**options, "model": "other"}
    )
    assert not result.success
    assert len(uploaded) == 1

    completion["choices"][0]["message"]["content"] = "{}"
    assert not service.generate_metadata_single(
        "my-photo", source.getvalue(), options
    ).success


@pytest.mark.parametrize("vision,expected", [(True, ["local"]), (False, [])])
def test_older_single_model_llama_server(mocker, vision, expected):
    provider = ExternalVisionProvider("llamacpp")
    fetch = mocker.patch.object(
        provider,
        "_request_json",
        side_effect=[
            {"data": [{"id": "local"}]},
            {"modalities": {"vision": vision}},
        ],
    )
    assert provider.list_available_models() == expected
    assert fetch.call_args.args == ("GET", "/props")


def test_unsloth_props_bound_to_resident_local_model(mocker):
    provider = ExternalVisionProvider("unsloth")
    resident = {"owned_by": "unsloth-studio", "loaded": True}
    cards = [
        {**resident, "id": "main"},
        {**resident, "id": "second"},
        {**resident, "id": "unloaded", "loaded": False, "architecture": VISION},
        {**resident, "id": "alias", "alias_for": "main", "architecture": VISION},
        {**resident, "id": "external::upstream::vision", "architecture": VISION},
        {**resident, "id": "foreign", "owned_by": "connection", "architecture": VISION},
        {**resident, "id": "tts", "task": "text-to-speech", "architecture": VISION},
        {**resident, "id": "text", "architecture": TEXT},
    ]

    def serve(method, path, **kwargs):
        if path == "/v1/models":
            return {"data": cards}
        assert (method, path) == ("GET", "/props")
        return {"model_path": "main", "modalities": {"vision": True}}

    fetch = mocker.patch.object(provider, "_request_json", side_effect=serve)
    assert provider.list_available_models() == ["main"]
    assert fetch.call_count == 2
    cards[0]["loaded"] = False
    with pytest.raises(ValueError, match="available"):
        provider._resolve_model("main")


@pytest.mark.parametrize("status", [401, 302])
def test_unsloth_inaccessible_catalog_never_sends_photo(mocker, status):
    provider = ExternalVisionProvider("unsloth")
    response = Response()
    response.status_code = status
    response._content = b"{}"
    response._content_consumed = True
    fetch = mocker.patch.object(provider.session, "request", return_value=response)
    assert not provider.is_available()
    with pytest.raises(RuntimeError):
        provider._resolve_model("main")
    assert all(call.args[0] == "GET" for call in fetch.call_args_list)
