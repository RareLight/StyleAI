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

from providers.local_chat import LocalChatProvider
from styleai_server import app
from services.metadata import AnalysisService, METADATA_PROVIDER_LABELS


@pytest.mark.skipif(not shutil.which("lua"), reason="lua interpreter unavailable")
def test_lightroom_provider_defaults_and_stale_preferences():
    plugin = Path(__file__).resolve().parents[2] / "plugin" / "StyleAI.lrdevplugin"
    script = r"""
function LOC(s) return s:match("=(.*)") end
local prefs = {metadataProviderItems = {{value = "removed"}}}
function import() return {prefsForPlugin = function() return prefs end} end
local settings = require("SettingsManager")
settings.initializeDefaults()
assert(prefs.activeMetadataProvider == "bundled")
for _, item in ipairs(Defaults.metadataProviderItems) do
    print(item.value)
    prefs.activeMetadataProvider = nil
    prefs.modelKey = item.value .. "::vision"
    settings.initializeDefaults()
    assert(prefs.activeMetadataProvider == item.value)
end
for _, old in ipairs({"ollama","lmstudio","axengine","unsloth","llamacpp","mlxvlm"}) do
    prefs.activeMetadataProvider = old
    settings.initializeDefaults()
    assert(prefs.activeMetadataProvider=="disabled")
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


@pytest.mark.skipif(not shutil.which("lua"), reason="lua interpreter unavailable")
def test_local_models_modal_cancel_save_install_and_disable():
    plugin = Path(__file__).resolve().parents[2] / "plugin" / "StyleAI.lrdevplugin"
    script = r"""
unpack = unpack or table.unpack
function LOC(s, arg1, arg2)
    return s:match("=(.*)"):gsub("%^1", arg1 or ""):gsub("%^2", arg2 or "")
end
function import(name) return _G[name] end
require("Defaults")
prefs = {activeMetadataProvider="disabled"}
Util = {waitForServerDialog=function() return true end}
LrTasks = {startAsyncTask=function(fn) fn() end, pcall=pcall, sleep=function() end}
LrFunctionContext = {callWithContext=function(_, fn) fn({}) end}
LrBinding = {makePropertyTable=function()
    local observers, data = {}, {}
    data.addObserver = function(_, key, fn) observers[key] = fn end
    return setmetatable({}, {__index=data, __newindex=function(self,k,v)
        data[k]=v
        if observers[k] then observers[k](self,k,v) end
    end})
end}
local action, secret, stored = nil, "dummy-key", ""
LrPasswords = {
    retrieve=function(slot) return stored end,
    store=function(slot,value) stored=value end,
}
local factory = setmetatable({control_spacing=function() return 5 end}, {
    __index=function(_,kind) return function(_,opts)
        opts.kind = kind
        if kind=="push_button" and opts.title=="actionTitle" then action=opts.action end
        return opts
    end end
})
LrView = {bind=function(key) return key end, share=function(key) return key end, osFactory=function() return factory end}
ErrorHandler = {handleError=function(_,err) error(err) end}
local installed, active, count = false, nil, 0
SearchIndexAPI = {
    isClipReady=function() return true end,
    previewModels=function(source)
        if source=="bundled" then
            return {items={{key="small",label="Small",installed=installed,download_bytes=1e9,size_bytes=1e9}}}
        end
        return {items={{key="other"},{key="selected"}}}
    end,
    setActiveMetadataProvider=function(source,url,id,key)
        if source=="custom" then
            if id=="invalid" then return false,"invalid" end
            assert(key==secret or key=="")
            assert(url=="http://localhost:1234/v1" and id=="exact")
        end
        active=source
        return true,{active_provider=source,model_key="bound:exact"}
    end,
    testLocalEndpoint=function(url,id,key)
        assert(key==secret and stored=="")
        assert(url=="http://localhost:1234/v1" and id=="exact")
        return {success=true}
    end,
    modelDownload=function(key)
        if key then
            assert(key=="small")
            count=count+1
            return {key=key,state="downloading",progress=0,total=1}
        end
        installed=true
        return {key="small",state="completed"}
    end,
}
local manager = require("LocalModels")
LrDialogs={presentModalDialog=function(dialog)
    local p=dialog.contents.bind_to_object
    local radios, fields = {}, {}
    local function inspect(view, parent)
        if view.kind=="view" and view.visible then parent=view.visible end
        if view.kind=="radio_button" then
            assert(view.value=="source")
            radios[view.checked_value]=true
        elseif view.kind=="edit_field" or view.kind=="password_field" then
            assert(parent=="custom" and view.immediate)
            fields[view.value]=view.kind
        elseif view.kind=="popup_menu" then
            assert(parent=="bundled" and view.value=="model")
        end
        for _,child in ipairs(view) do inspect(child,parent) end
    end
    inspect(dialog.contents)
    assert(radios.bundled and radios.custom and radios.disabled)
    assert(fields.apiKey=="password_field" and fields.baseUrl and fields.modelId)
    assert(p.source=="disabled" and p.disabled and not p.custom and not p.bundled)
    p.source="bundled"
    assert(p.bundled and not p.custom and not p.disabled)
    assert(p.needsDownload and p.model=="bundled::small")
    return "cancel"
end}
manager.show()
assert(active==nil and count==0 and prefs.modelKey==nil)
LrDialogs.presentModalDialog=function(dialog)
    local p=dialog.contents.bind_to_object
    p.source="bundled"
    action()
    assert(p.modelEnabled and not p.needsDownload and not p.locked)
    return "ok"
end
manager.show()
assert(active=="bundled" and count==1 and prefs.bundledModelKey=="bundled::small")
assert(prefs.activeMetadataProvider==active and prefs.modelKey==prefs.bundledModelKey)
LrDialogs.presentModalDialog=function(dialog)
    local p=dialog.contents.bind_to_object
    p.source="custom"
    assert(p.custom and p.actionEnabled and not p.modelEnabled)
    p.baseUrl, p.modelId="http://localhost:1234/v1","exact"
    p.apiKey=secret
    action()
    assert(p.status:find("Connected") and active=="bundled")
    return "ok"
end
manager.show()
assert(active=="custom" and prefs.customModelKey=="custom::bound:exact")
local keyStore = require("LocalApiKey")
assert(keyStore.read()==secret)
for _,value in pairs(prefs) do assert(not tostring(value):find(secret,1,true)) end
assert(not keyStore.activate(prefs.customBaseUrl,"invalid","replacement"))
assert(keyStore.read()==secret)
local store = LrPasswords.store
LrPasswords.store=function(slot,value)
    store(slot,value)
    if value:find("replacement") then error("write failed") end
end
assert(not keyStore.activate(prefs.customBaseUrl,"exact","replacement"))
assert(keyStore.read()==secret)
LrPasswords.store=store
LrDialogs.presentModalDialog=function(dialog)
    local p=dialog.contents.bind_to_object
    assert(p.apiKey==secret)
    p.baseUrl="http://localhost:1235/v1"
    assert(p.apiKey=="")
    p.apiKey="other"
    p.source="bundled"
    assert(p.apiKey=="")
    return "cancel"
end
manager.show()
assert(keyStore.read()==secret)
LrDialogs.presentModalDialog=function(dialog)
    dialog.contents.bind_to_object.apiKey=nil
    return "ok"
end
manager.show()
assert(keyStore.read()=="" and stored=="" and not prefs.customHasKey)
LrDialogs.presentModalDialog=function(dialog)
    local p=dialog.contents.bind_to_object
    assert(p.custom and p.modelId=="exact" and p.baseUrl=="http://localhost:1234/v1")
    p.source="disabled"
    assert(not p.custom and p.modelId=="" and p.baseUrl=="")
    assert(not p.modelEnabled and not p.actionEnabled and p.model=="")
    return "ok"
end
manager.show()
assert(prefs.activeMetadataProvider=="disabled" and active=="disabled")
"""
    subprocess.run(["lua", "-e", script], cwd=plugin, check=True)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "http://127.0.0.1",
        "http://127.0.0.1:19819/v1",
        "https://api.example.com:443/v1",
        "http://192.168.1.5:8000/v1",
        "http://127.0.0.1.example.com:8000",
        "http://127.0.0.1:8000@host:80",
        "http://user:pass@localhost:8888",
        "http://localhost:0",
        "http://localhost:65536",
        "http://[::2]:8888",
        "http://localhost:8888/v1?key=secret",
        "http://localhost:8888/v1#x",
        "http://127.0.0.1:8888/../api",
        "http://localhost:8888/%2e",
        "http://localhost:8888\\@host",
    ],
)
def test_reject_nonlocal_and_ambiguous_addresses(url):
    with pytest.raises(ValueError):
        LocalChatProvider(url, "vision")


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://localhost:4321", "http://127.0.0.1:4321/v1"),
        ("http://[::1]:8080/api/v1/", "http://[::1]:8080/api/v1"),
        ("http://127.0.0.1:5000/v1/chat/completions", "http://127.0.0.1:5000/v1"),
    ],
)
def test_custom_posts_exact_manual_id_and_own_image(mocker, url, expected):
    service = AnalysisService()
    key = service.set_active_provider(
        "custom", base_url=url, model_id="publisher/vision:latest"
    )
    provider = service.providers["custom"]
    fetch = mocker.patch.object(provider.session, "request")
    assert service.get_available_models()["custom"][0]["key"] == key
    fetch.assert_not_called()
    assert not provider.session.trust_env
    fetch.return_value = _reply()
    source = io.BytesIO()
    Image.new("RGB", (10, 10), "green").save(source, format="PNG")
    options = dict(
        provider="custom",
        model=key,
        language="English",
        temperature=0.1,
        generate_caption=True,
        generate_keywords=False,
        generate_title=False,
        generate_alt_text=False,
        submit_keywords=False,
        submit_folder_names=False,
    )
    result = service.generate_metadata_single("photo", source.getvalue(), options)
    assert result.success and result.caption == "red"
    fetch.assert_called_once()
    assert fetch.call_args.args == ("POST", expected + "/chat/completions")
    assert fetch.call_args.kwargs["allow_redirects"] is False
    assert "Authorization" not in fetch.call_args.kwargs["headers"]
    payload = fetch.call_args.kwargs["json"]
    assert set(payload) == {"model", "messages", "response_format"}
    assert payload["model"] == "publisher/vision:latest"
    assert payload["response_format"]["json_schema"]["schema"]["required"] == [
        "caption"
    ]
    assert _pixel(payload)[1] > 100
    other = service.set_active_provider(
        "custom", base_url="http://localhost:1234", model_id=payload["model"]
    )
    assert key != other
    mocker.patch("time.sleep")
    new = mocker.patch.object(service.providers["custom"].session, "request")
    assert not service.generate_metadata_single(
        "photo", source.getvalue(), options
    ).success
    new.assert_not_called()


def _pixel(payload):
    url = payload["messages"][1]["content"][1]["image_url"]["url"]
    prefix, encoded = url.split(",", 1)
    assert prefix == "data:image/jpeg;base64"
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        return image.getpixel((0, 0))


def _reply(status=200, caption="red"):
    response = Response()
    response.status_code = status
    response._content = json.dumps(
        {"choices": [{"message": {"content": json.dumps({"caption": caption})}}]}
    ).encode()
    response._content_consumed = True
    return response


def test_manual_configuration_probe_and_restart(mocker):
    service = AnalysisService()
    mocker.patch("routes.server.get_analysis_service", return_value=service)
    fetch = mocker.patch("requests.sessions.Session.request", return_value=_reply())
    endpoint = {"base_url": "http://localhost:9999/v1", "model_id": "vision"}
    config = {"provider": "custom", **endpoint}
    with app.test_client() as client:
        preview = client.post("/models/preview", json=config).get_json()["results"]
        assert preview["items"][0]["label"] == "vision"
        assert service.get_active_provider() == "bundled"
        assert (
            client.post(
                "/models/test", json={**endpoint, "image": "forbidden"}
            ).status_code
            == 400
        )
        fetch.assert_not_called()
        assert client.post("/models/test", json=endpoint).status_code == 200
        assert _pixel(fetch.call_args.kwargs["json"])[0] > 240
        assert service.get_active_provider() == "bundled"
        key = client.post("/metadata/provider", json=config).get_json()["results"][
            "model_key"
        ]
        assert key == preview["items"][0]["key"]
        assert service.get_active_provider() == "custom"
        for changes in (
            {"model_id": ""},
            {"base_url": "http://remote:8080"},
            {"api_key": "secret\r\nBad: header"},
            {"provider": "lmstudio"},
        ):
            assert (
                client.post(
                    "/metadata/provider", json={**config, **changes}
                ).status_code
                == 400
            )
            assert service.providers["custom"].key == key
        fresh = AnalysisService()
        mocker.patch("routes.server.get_analysis_service", return_value=fresh)
        result = client.post("/models", json=config).get_json()["results"]
        assert result["models"]["custom"] == preview["items"]
        assert fresh.get_health_status()["llm_providers"]["custom"] == "configured"
        fetch.assert_called_once()


def test_local_key_is_header_only_and_server_owns_runtime_defaults(mocker, caplog):
    secret = "private-local-test-token"
    service = AnalysisService()
    mocker.patch("routes.server.get_analysis_service", return_value=service)
    fetch = mocker.patch("requests.sessions.Session.request", return_value=_reply())
    endpoint = dict(
        base_url="http://localhost:8800/v1", model_id="vision", api_key=secret
    )
    with app.test_client() as client:
        for path, body in (
            ("/models/preview", {"provider": "custom", **endpoint}),
            ("/metadata/provider", {"provider": "bundled", **endpoint}),
            ("/models/test", {**endpoint, "base_url": "http://remote:8800"}),
            ("/models/test", {**endpoint, "api_key": secret + "\n"}),
        ):
            assert client.post(path, json=body).status_code == 400
        config = {"provider": "custom", **endpoint}
        for path in ("/metadata/provider", "/models"):
            response = client.post(path, json=config)
            assert response.status_code == 200 and secret not in response.text
        fetch.assert_not_called()
        assert client.post("/models/test", json=endpoint).status_code == 200
        provider = service.providers["custom"]
        assert secret not in provider.key
        image = io.BytesIO()
        Image.new("RGB", (10, 10), "green").save(image, format="PNG")
        options = dict(
            provider="custom",
            model=provider.key,
            language="English",
            temperature=0.4,
            max_tokens=100,
            generate_caption=True,
            generate_keywords=False,
            generate_title=False,
            generate_alt_text=False,
            submit_keywords=False,
            submit_folder_names=False,
        )
        assert service.generate_metadata_single(
            "photo", image.getvalue(), options
        ).success
        assert fetch.call_count == 2
        for call in fetch.call_args_list:
            assert call.kwargs["headers"]["Authorization"] == "Bearer " + secret
            assert call.kwargs["allow_redirects"] is False
            assert set(call.kwargs["json"]) == {"model", "messages", "response_format"}
            assert secret not in json.dumps(call.kwargs["json"])
        fetch.return_value = _reply(401, secret)
        response = client.post("/models/test", json=endpoint)
        assert response.status_code == 502 and "401" in response.text
        assert secret not in response.text and secret not in caplog.text
        fetch.return_value = _reply()
        assert (
            client.post(
                "/metadata/provider", json={**config, "api_key": ""}
            ).status_code
            == 200
        )
        assert service.generate_metadata_single(
            "photo", image.getvalue(), options
        ).success
        assert "Authorization" not in fetch.call_args.kwargs["headers"]


@pytest.mark.parametrize("status", [200, 302, 401, 500])
def test_probe_rejects_redirects_errors_and_wrong_sample(mocker, status):
    fetch = mocker.patch(
        "requests.sessions.Session.request", return_value=_reply(status, "blue")
    )
    with app.test_client() as client:
        response = client.post(
            "/models/test",
            json={"base_url": "http://localhost:8080", "model_id": "test"},
        )
    assert response.status_code == 502
    assert fetch.call_args.kwargs["allow_redirects"] is False
    fetch.assert_called_once()


@pytest.mark.skipif(not shutil.which("lua"), reason="lua interpreter unavailable")
def test_lightroom_key_sent_only_for_custom_setup_and_test():
    plugin = Path(__file__).resolve().parents[2] / "plugin" / "StyleAI.lrdevplugin"
    script = r"""
local endpoint = "http://127.0.0.1:8010/v1"
local secret, stored = "testkey", ""
prefs = {activeMetadataProvider="custom"}
function LOC(s) return s:match("=(.*)") end
function import(name) return _G[name] end
LrTasks={pcall=pcall}
LrDate={currentTime=os.time}
LrPasswords={store=function(_,v) stored=v end, retrieve=function() return stored end}
LrApplication={activeCatalog=function() return {getPath=function() return "test" end} end}
LrPathUtils={child=function(_,file) return file end,parent=function() return "." end}
log={trace=function() end, error=error}
JSON=require("JSON")
local last, calls
calls=0
LrHttp={post=function(url,body)
    calls=calls+1
    last=JSON:decode(body)
    assert(not url:find(secret))
    return '{"results":{"active_provider":"custom","model_key":"abc"}}',200
end}
local api=require("APISearchIndex")
local keys=require("LocalApiKey")
assert(keys.activate(endpoint,"vision",secret))
assert(last.api_key==secret)
api.previewModels("custom")
assert(last.api_key==nil)
api.testLocalEndpoint(endpoint,"vision","draft")
assert(last.api_key=="draft" and keys.read()==secret)
api.getModels()
assert(last.api_key==secret)
prefs.customBaseUrl=endpoint.."/different"
local result,err=api.getModels()
assert(not result and err and calls==4)
prefs.activeMetadataProvider="bundled"
api.getModels()
assert(last.api_key==nil and calls==5)
"""
    subprocess.run(["lua", "-e", script], cwd=plugin, check=True)
