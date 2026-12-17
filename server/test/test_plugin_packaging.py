import json
import os
import plistlib
import re
import runpy
import shutil
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "package_lrc_plugin.py"
FINGERPRINT_SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "plugin_tree_fingerprint.py"
PLUGIN_VALIDATOR_SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "validate_lrc_plugin.py"
PLUGIN_ROOT = REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin"
LUA = shutil.which("lua")


def _load_packager():
    spec = spec_from_file_location("styleai_plugin_packager", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_fingerprinter():
    spec = spec_from_file_location(
        "styleai_plugin_tree_fingerprint", FINGERPRINT_SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_plugin_validator():
    spec = spec_from_file_location(
        "styleai_plugin_validator", PLUGIN_VALIDATOR_SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_package_modes_copy_the_same_canonical_manifest(tmp_path):
    packager = _load_packager()
    source_manifest = (packager.SOURCE_PLUGIN / "Info.lua").read_text(encoding="utf-8")
    release = packager.build_package("release", tmp_path / "StyleAI.lrplugin")
    developer = packager.build_package(
        "developer", tmp_path / "StyleAI-dev.lrdevplugin"
    )

    release_manifest = (release / "Info.lua").read_text(encoding="utf-8")
    developer_manifest = (developer / "Info.lua").read_text(encoding="utf-8")
    assert "LrShutdownApp" not in release_manifest
    assert "LrShutdownApp" not in developer_manifest
    assert not (release / "ShutdownApp.lua").exists()
    assert not (developer / "ShutdownApp.lua").exists()
    assert "LrHelpMenuItems" in release_manifest
    assert "LrHelpMenuItems" in developer_manifest
    support_tasks = {
        "TaskOpenDocumentation.lua": "LrHttp.openUrlInBrowser",
        "TaskCheckUpdates.lua": "UpdateCheck.checkForNewVersion",
        "TaskGenerateSupportReport.lua": "TaskDiagnostics.generateReport",
        "TaskOpenLogsFolder.lua": "LrShell.revealInShell",
    }
    for task, expected_action in support_tasks.items():
        assert task in release_manifest
        assert task in developer_manifest
        assert expected_action in (release / task).read_text(encoding="utf-8")
    for task in (
        "TaskAutomatedTests.lua",
        "TaskBenchmark.lua",
        "TaskMetadataBenchmark.lua",
        "TaskRenderingStateCapabilitySpike.lua",
        "TaskReconcileAIEditState.lua",
        "TaskEvaluateAppliedEditQuality.lua",
        "TaskStyleRefinement.lua",
    ):
        assert task in release_manifest
        assert task in developer_manifest
        task_source = (release / task).read_text(encoding="utf-8")
        assert "DeveloperOptions" not in task_source
        assert "LrTasks.startAsyncTask" in task_source
    assert release_manifest == developer_manifest == source_manifest
    source_fingerprint = packager.plugin_tree_fingerprint(packager.SOURCE_PLUGIN)
    assert packager.plugin_tree_fingerprint(release) == source_fingerprint
    assert packager.plugin_tree_fingerprint(developer) == source_fingerprint
    assert not (release / "BuildConfig.lua").exists()
    assert not (developer / "BuildConfig.lua").exists()
    assert not (release / "DeveloperOptions.lua").exists()
    assert (packager.SOURCE_PLUGIN / "Info.lua").read_text(
        encoding="utf-8"
    ) == source_manifest


def test_plugin_tree_fingerprint_covers_paths_contents_and_empty_directories(tmp_path):
    fingerprinter = _load_fingerprinter()
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "empty").mkdir()
    (second / "empty").mkdir()
    (first / "Info.lua").write_bytes(b"return { VERSION = 1 }")
    (second / "Info.lua").write_bytes(b"return { VERSION = 1 }")

    original = fingerprinter.plugin_tree_fingerprint(first)
    assert fingerprinter.plugin_tree_fingerprint(second) == original

    (second / "Info.lua").write_bytes(b"return { VERSION = 2 }")
    assert fingerprinter.plugin_tree_fingerprint(second) != original
    (second / "Info.lua").write_bytes(b"return { VERSION = 1 }")
    (second / "empty").rmdir()
    assert fingerprinter.plugin_tree_fingerprint(second) != original
    (second / "empty").mkdir()
    (second / "Info.lua").rename(second / "Manifest.lua")
    assert fingerprinter.plugin_tree_fingerprint(second) != original


def test_ai_edit_workflow_keeps_operation_alive_and_isolates_virtual_copies():
    source = (
        REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin" / "AiEditAction.lua"
    ).read_text(encoding="utf-8")

    # A live Lightroom review/export pause must not look like an orphaned backend.
    assert "SearchIndexAPI.getOperation(operationId, false)" in source
    assert "for _ = 1, 30 do" in source
    # A failed batch is terminal at the batch boundary, not retried once per photo.
    assert "elseif ok and apiOk then" in source
    assert "Do not multiply it into one doomed single-photo retry per image" in source
    # Lightroom can automatically add a new copy to the viewed collection. The
    # workflow records source membership before creation, merges the settled
    # copy membership later, and removes inherited standard/published membership.
    assert "local function appendRemovableCollections" in source
    capture_position = source.index(
        "appendRemovableCollections(photo, inheritedCollections, seenCollections)"
    )
    create_position = source.index("catalog:createVirtualCopies(", capture_position)
    assert capture_position < create_position
    assert "settled post-creation membership read" in source
    assert "photo:getContainedCollections()" in source
    assert "photo:getContainedPublishedCollections()" in source
    assert "inheritedCollection:removePhotos({ editCopy })" in source
    # A deliberate backend abstention is acknowledged as a successful skip, so
    # unsupported rendering partitions do not fail the entire edit operation.
    assert 'apiResponse.status == "skipped"' in source
    assert 'finishOperationItem(photoIdsByIndex[index], "succeeded", nil)' in source
    assert "SkipDetails=Skipped details:" in source


def test_edit_metadata_and_review_workflow_expose_user_facing_statuses_only():
    plugin = REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin"
    provider = (plugin / "MetadataProvider.lua").read_text(encoding="utf-8")
    review = (plugin / "TaskReviewAIEditOutcome.lua").read_text(encoding="utf-8")

    for field_id, title in (
        ("aiEditApplied", "StyleAI Edit Applied"),
        ("aiEditState", "StyleAI Edit State"),
        ("aiEditReview", "StyleAI Edit Review"),
    ):
        field_start = provider.index(f'id = "{field_id}"')
        field_end = provider.index("\n\t\t},", field_start)
        field = provider[field_start:field_end]
        assert title in field
        assert "searchable = true" in field
        assert "browsable = true" in field

    for field_id in ("aiEditStatus", "aiEditInferenceId", "keywords", "globalPhotoId"):
        field_start = provider.index(f'id = "{field_id}"')
        field_end = provider.index("\n\t\t},", field_start)
        field = provider[field_start:field_end]
        assert "searchable = false" in field
        assert "browsable = false" in field

    assert "getStyleEditOutcomeStatuses" in review
    assert "includePreviouslyReviewed" in review
    assert "Previously reviewed photos are skipped by default" in review
    assert '"aiEditReview"' in review
    assert "reviewDisplayValue(stored.outcome)" in review


def test_metadata_contract_requires_per_field_versions(tmp_path):
    validator = _load_plugin_validator()
    source_plugin = REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin"
    provider = (source_plugin / "MetadataProvider.lua").read_text(encoding="utf-8")
    plugin = tmp_path / "StyleAI.lrdevplugin"
    plugin.mkdir()
    (plugin / "MetadataProvider.lua").write_text(provider, encoding="utf-8")

    assert validator.check_metadata_contract_versions(plugin) == []

    unversioned_change = provider.replace("searchable = true", "searchable = false", 1)
    (plugin / "MetadataProvider.lua").write_text(unversioned_change, encoding="utf-8")
    errors = validator.check_metadata_contract_versions(plugin)
    assert any(
        "aiLastRun" in error and "changed without a new version" in error
        for error in errors
    )


def test_developer_evaluation_and_refinement_workflows_remain_safe_and_separate():
    plugin = REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin"
    manifest = (plugin / "Info.lua").read_text(encoding="utf-8")
    evaluation = (plugin / "TaskEvaluateAppliedEditQuality.lua").read_text(
        encoding="utf-8"
    )
    refinement = (plugin / "TaskStyleRefinement.lua").read_text(encoding="utf-8")
    manager = (plugin / "DevelopEditManager.lua").read_text(encoding="utf-8")

    assert "Developer: Evaluate Applied Edit Quality..." in manifest
    assert "Developer: Test Style Refinement..." in manifest
    assert "TaskEvaluateAppliedEditQuality.lua" in manifest
    assert "TaskStyleRefinement.lua" in manifest
    assert "LrTasks.startAsyncTask" in evaluation
    assert "evaluateAppliedEdits" in evaluation
    assert "LrTasks.startAsyncTask" in refinement
    assert 'photo:getRawMetadata("isVirtualCopy") == true' in refinement
    assert "restoreCopies" in refinement
    assert "recordStyleRefinementChoice" in refinement
    assert "finalizeStyleRefinementSession" in refinement
    assert "applyPreviewRecipe" in manager
    preview_start = manager.index("function DevelopEditManager.applyPreviewRecipe")
    preview_source = manager[preview_start:]
    assert "persistEditRecipe" not in preview_source


def test_macos_development_backend_is_detached_from_lightroom():
    api_source = (
        REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin" / "APISearchIndex.lua"
    ).read_text(encoding="utf-8")

    assert "launchctl bootstrap" in api_source
    assert '"gui/$(id -u)"' in api_source
    assert "launchctl submit" not in api_source
    assert "kickstart" not in api_source
    assert "styleai-server-launch.plist" in api_source
    assert 'nextServerLaunchLabel("dev")' in api_source
    assert 'nextServerLaunchLabel("session")' in api_source
    assert "serverLaunchSequence" in api_source
    assert "LrDate.currentTime()" in api_source
    assert "<key>RunAtLoad</key>" in api_source
    assert "<key>KeepAlive</key>" in api_source
    assert "<true/>" in api_source
    assert "<false/>" in api_source
    assert 'LrPathUtils.child(devServerDir, ".venv")' in api_source
    assert "venvPython," in api_source
    assert "devServerScript," in api_source
    assert '"--db-path",' in api_source
    assert "dbPath," in api_source
    assert '"--lightroom-managed"' in api_source
    assert (
        'PATH=\\"$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH\\"'
        in api_source
    )


def test_macos_launch_plist_parse_is_one_shot():
    api_source = (
        REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin" / "APISearchIndex.lua"
    ).read_text(encoding="utf-8")

    run_at_load_at = api_source.index("<key>RunAtLoad</key>")
    assert api_source.index("<true/>") > run_at_load_at
    keep_alive_at = api_source.index("<key>KeepAlive</key>")
    assert api_source.index("<false/>") > keep_alive_at


def test_packaged_launch_agent_plist_is_one_shot_and_managed():
    plist_path = REPOSITORY_ROOT / "installers" / "macos" / "com.styleai.server.plist"
    plist = plistlib.loads(plist_path.read_bytes())

    assert plist["RunAtLoad"] is False
    assert plist["KeepAlive"] is False
    assert plist["ProgramArguments"] == [
        "/Applications/StyleAI/Server/styleai-server",
        "--lightroom-managed",
    ]


def test_repair_restart_explicitly_stops_and_relaunches_backend():
    api_source = (
        REPOSITORY_ROOT / "plugin" / "StyleAI.lrdevplugin" / "APISearchIndex.lua"
    ).read_text(encoding="utf-8")

    restart_start = api_source.index("function SearchIndexAPI.restartBackend()")
    restart_end = api_source.index(
        "function SearchIndexAPI.repairBackend()", restart_start
    )
    restart_body = api_source[restart_start:restart_end]

    assert "SearchIndexAPI.shutdownServer()" in restart_body
    assert "SearchIndexAPI.startServer(" in restart_body
    assert "readyTimeoutSeconds = 120" in restart_body
    assert "ENDPOINTS.RESTART" not in restart_body
    assert "pingServer()" not in restart_body


@pytest.mark.skipif(LUA is None, reason="lua interpreter is not available")
def test_macos_launch_writes_one_shot_jobs_for_every_variant(tmp_path):
    repo = tmp_path / "cat's & <repo>"
    plugin_dir = repo / "plugin" / "StyleAI.lrdevplugin"
    plugin_dir.mkdir(parents=True)
    server_dir = repo / "server"
    server_dir.mkdir()
    catalog_dirs = {}
    for name in ("venv", "uv", "system", "local"):
        catalog_dir = tmp_path / f"cat's & <{name}>"
        catalog_dir.mkdir()
        catalog_dirs[name] = catalog_dir

    def lua_string(value):
        return json.dumps(str(value))

    script = (
        """
local pluginDir = __PLUGIN_DIR__
local devServerDir = __DEV_SERVER_DIR__
local currentCatalogPath
local stub = { command = nil, exists = {} }
MAC_ENV = true
WIN_ENV = false
_PLUGIN = { path = pluginDir }
log = setmetatable({}, { __index = function() return function(...) end end })
LOC = function(value) return value end
os.time = function() return 1700000000 end
LrDate = { currentTime = function() return 1700000000.5 end }
LrPathUtils = {
    child = function(a, b) return tostring(a) .. "/" .. tostring(b) end,
    parent = function(p) return (tostring(p):gsub("/[^/]+$", "")) end,
    getStandardFilePath = function() return "/nonexistent-home" end,
}
LrApplication = {
    activeCatalog = function()
        return { getPath = function() return currentCatalogPath end }
    end,
}
LrFileUtils = {
    exists = function(path) return stub.exists[path] == true end,
    delete = function(path) return os.remove(path) ~= nil end,
}
LrTasks = {
    execute = function(command) stub.command = command return 0 end,
    startAsyncTask = function(fn) fn() end,
    pcall = function(fn, ...) return pcall(fn, ...) end,
    sleep = function() end,
    yield = function() end,
}
LrHttp = {}
LrShell = {}
JSON = { encode = function() return "{}" end, decode = function() return {} end }
local realRequire = require
require = function(name) return rawget(_G, name) or {} end
local api = dofile(__API_PATH__)
require = realRequire
local pingQueue = {}
api.pingServer = function()
    if #pingQueue > 0 then return table.remove(pingQueue, 1) end
    return true
end
api.initializeCatalog = function() return true end
Info = { MAJOR = 0, MINOR = 8, REVISION = 2, BUILD = 20261118 }
local runningBuild = Info.BUILD
api.checkVersionCompatibility = function()
    return {
        compatible = true,
        reason = "exact version match",
        backend_version = "0.8.2",
        backend_build = runningBuild,
    }
end
local function plistLabel(path)
    local f = io.open(path, "r")
    if not f then return nil end
    local body = f:read("*a")
    f:close()
    return body:match("<key>Label</key>%s*<string>([^<]+)</string>")
end
local function runStart(name, catalogDir)
    currentCatalogPath = catalogDir .. "/catalog.lrcat"
    pingQueue = { false }
    stub.command = nil
    local started = api.startServer({ readyTimeoutSeconds = 5 })
    print("RESULT[" .. name .. "]=" .. tostring(started))
    print("CMD[" .. name .. "]=" .. tostring(stub.command))
    print("LABEL[" .. name .. "]=" .. tostring(
        plistLabel(catalogDir .. "/styleai-server-launch.plist")))
end
local devScript = devServerDir .. "/src/styleai_server.py"
local devVenv = devServerDir .. "/.venv/bin/python"
stub.exists = { [devScript] = true, [devVenv] = true }
runStart("venv", __CAT_VENV__)
runStart("venv2", __CAT_VENV__)
stub.exists = { [devScript] = true }
runStart("uv", __CAT_UV__)
stub.exists = { ["/Applications/StyleAI/Server/styleai-server"] = true }
runStart("system", __CAT_SYS__)
local localBinary = LrPathUtils.parent(pluginDir) .. "/styleai-server/styleai-server"
stub.exists = {
    [localBinary] = true,
    ["/Applications/StyleAI/Server/styleai-server"] = true,
    [devScript] = true,
}
runStart("local", __CAT_LOCAL__)

local lockPath = __CAT_LOCAL__ .. "/styleai-server.lock"
local lockFile = assert(io.open(lockPath, "w"))
lockFile:write("ts=" .. tostring(os.time()))
lockFile:close()
stub.exists[lockPath] = true
local clock = os.time()
local previousTime = os.time
local previousCurrentTime = LrDate.currentTime
local previousSleep = LrTasks.sleep
os.time = function() return clock end
LrDate.currentTime = function() return clock + 0.5 end
LrTasks.sleep = function() clock = clock + 1 end
pingQueue = { false, false }
stub.command = nil
assert(api.startServer({ readyTimeoutSeconds = 5, lockStaleSeconds = 1 }))
assert(stub.command and stub.command:find("launchctl bootstrap", 1, true))
assert(not io.open(lockPath, "r"))

-- Lightroom quit during launch, then reopened 31 seconds after acquiring
-- the lock. The old managed server exited with its owner. The new one
-- needs another 25 seconds after bootstrap to become ready.
local previousPing = api.pingServer
local previousExecute = LrTasks.execute
local function interruptedLaunch(age)
    local file = assert(io.open(lockPath, "w"))
    file:write("ts=" .. tostring(clock - age))
    file:close()
end
for _, start in ipairs({api.startServer, api.repairBackend}) do
    local began = clock
    local bootstrapped
    interruptedLaunch(31)
    api.pingServer = function()
        return bootstrapped ~= nil and clock >= bootstrapped + 25
    end
    LrTasks.execute = function(command)
        if command:find("launchctl bootstrap", 1, true) then
            assert(not bootstrapped, "duplicate bootstrap")
            bootstrapped = clock
            return 0
        end
        return 1
    end
    assert(start(), "abandoned startup lock prevented relaunch")
    assert(bootstrapped and bootstrapped >= began + 89)
    assert(not io.open(lockPath, "r"))
end

-- Repair joins the same startup. Its original timeout can pass while the
-- previous lock expires and the new service starts, without a second launch.
interruptedLaunch(5)
local bootstrapped
local realPcall = LrTasks.pcall
LrTasks.pcall = function(fn, ...) return true, fn(...) end -- yieldable SDK call
LrTasks.execute = function(command)
    assert(command:find("launchctl bootstrap", 1, true) and not bootstrapped)
    bootstrapped = clock
    return 0
end
api.pingServer = function() return bootstrapped and clock >= bootstrapped + 25 end
local startup = coroutine.create(function() assert(api.startServer()) end)
LrTasks.sleep = function()
    if coroutine.running() == startup then return coroutine.yield() end
    clock = clock + 1
    assert(coroutine.resume(startup))
end
assert(coroutine.resume(startup))
assert(api.repairBackend(), "repair abandoned the active startup")
assert(coroutine.status(startup) == "dead")
LrTasks.pcall = realPcall
LrTasks.sleep = function() clock = clock + 1 end

-- A still-starting server can become available while we wait. Reuse
-- that server and leave the other attempt's lock alone.
interruptedLaunch(1)
local availableAt = clock + 3
api.pingServer = function() return clock >= availableAt end
LrTasks.execute = function() error("unexpected launch") end
assert(api.repairBackend())
assert(os.remove(lockPath))
api.pingServer = previousPing
LrTasks.execute = previousExecute
stub.exists[lockPath] = nil
os.time = previousTime
LrDate.currentTime = previousCurrentTime
LrTasks.sleep = previousSleep

local stopCalls = 0
api.shutdownServer = function(options)
    assert(options.gracefulOnly)
    stopCalls = stopCalls + 1
    runningBuild = Info.BUILD
    return true
end
api.initializeCatalog = function(path)
    assert(path == __CAT_LOCAL__ .. "/styleai.db")
    return true
end
runningBuild = 20260808
assert(not api.ensureVersionCompatibility())
assert(api.startServer())
assert(stopCalls == 1)
assert(plistLabel(__CAT_LOCAL__ .. "/styleai-server-launch.plist"))

runningBuild = Info.BUILD + 1
assert(not api.startServer())
assert(stopCalls == 1)
runningBuild = 20260808
api.initializeCatalog = function() return false, "Other catalog" end
local ready, problem = api.startServer()
assert(not ready and problem == "Other catalog")
assert(stopCalls == 1)

LrTasks.execute = function(command)
    if command:find("xattr -r", 1, true)
        and command:find("com.apple.quarantine", 1, true) then return 0 end
    return 1
end
local diagnostics = api.diagnoseStartupFailure()
assert(diagnostics.binaryQuarantined and not diagnostics.portBusy)
assert(api.getStartupFailureHint(diagnostics):find("Open Anyway", 1, true))

local shutdownResult = false
local startCalls = 0
local startOpts = nil
api.shutdownServer = function() return shutdownResult end
api.startServer = function(opts)
    startCalls = startCalls + 1
    startOpts = opts
    return true
end
local failedResult, failedError = api.restartBackend()
print("REPAIR_FAIL=" .. tostring(failedResult) .. "|"
    .. tostring(startCalls) .. "|" .. tostring(failedError))
shutdownResult = true
local okResult = api.restartBackend()
print("REPAIR_OK=" .. tostring(okResult) .. "|" .. tostring(startCalls)
    .. "|" .. tostring(startOpts and startOpts.readyTimeoutSeconds))
""".replace("__PLUGIN_DIR__", lua_string(plugin_dir))
        .replace("__DEV_SERVER_DIR__", lua_string(server_dir))
        .replace("__API_PATH__", lua_string(PLUGIN_ROOT / "APISearchIndex.lua"))
        .replace("__CAT_VENV__", lua_string(catalog_dirs["venv"]))
        .replace("__CAT_UV__", lua_string(catalog_dirs["uv"]))
        .replace("__CAT_SYS__", lua_string(catalog_dirs["system"]))
        .replace("__CAT_LOCAL__", lua_string(catalog_dirs["local"]))
    )
    completed = subprocess.run(
        [LUA, "-e", script], capture_output=True, text=True, timeout=60
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout
    output = completed.stdout

    def field(name):
        match = re.search(rf"^{re.escape(name)}=(.*)$", output, re.MULTILINE)
        assert match is not None, output
        return match.group(1)

    for name in ("venv", "venv2", "uv", "system", "local"):
        assert field(f"RESULT[{name}]") == "true", output

    dev_label = re.compile(r"com\.styleai\.server\.dev\.1700000000500\.\d+")
    session_label = re.compile(r"com\.styleai\.server\.session\.1700000000500\.\d+")
    assert dev_label.fullmatch(field("LABEL[venv]"))
    assert dev_label.fullmatch(field("LABEL[venv2]"))
    assert field("LABEL[venv]") != field("LABEL[venv2]")
    assert session_label.fullmatch(field("LABEL[system]"))
    assert session_label.fullmatch(field("LABEL[local]"))

    db_paths = {name: str(catalog_dirs[name] / "styleai.db") for name in catalog_dirs}
    for name in ("venv", "uv", "system", "local"):
        plist_path = catalog_dirs[name] / "styleai-server-launch.plist"
        quoted = "'" + str(plist_path).replace("'", "'\\''") + "'"
        assert field(f"CMD[{name}]") == (f'launchctl bootstrap "gui/$(id -u)" {quoted}')
        plist = plistlib.loads(plist_path.read_bytes())
        assert plist["RunAtLoad"] is True
        assert plist["KeepAlive"] is False
        arguments = plist["ProgramArguments"]
        if name == "venv":
            assert arguments == [
                str(server_dir / ".venv" / "bin" / "python"),
                str(server_dir / "src" / "styleai_server.py"),
                "--db-path",
                db_paths["venv"],
                "--lightroom-managed",
            ]
            assert plist["EnvironmentVariables"]["KMP_DUPLICATE_LIB_OK"] == "TRUE"
            assert "PATH" in plist["EnvironmentVariables"]
        elif name == "uv":
            assert arguments[:2] == ["/bin/bash", "-c"]
            assert "exec uv run python src/styleai_server.py" in arguments[2]
        else:
            binary = (
                "/Applications/StyleAI/Server/styleai-server"
                if name == "system"
                else str(plugin_dir.parent / "styleai-server" / "styleai-server")
            )
            assert arguments == [
                binary,
                "--db-path",
                db_paths[name],
                "--lightroom-managed",
            ]
            assert plist["EnvironmentVariables"]["KMP_DUPLICATE_LIB_OK"] == "TRUE"

    fake_bin = tmp_path / "fakehome" / ".local" / "bin"
    fake_bin.mkdir(parents=True)
    uv_capture = tmp_path / "uv-argv.txt"
    uv_stub = fake_bin / "uv"
    uv_stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$STYLEAI_UV_CAPTURE"\n')
    uv_stub.chmod(0o755)
    environment = dict(os.environ)
    environment["HOME"] = str(fake_bin.parent.parent)
    environment["STYLEAI_UV_CAPTURE"] = str(uv_capture)
    uv_script = plistlib.loads(
        (catalog_dirs["uv"] / "styleai-server-launch.plist").read_bytes()
    )["ProgramArguments"][2]
    launched = subprocess.run(
        ["/bin/bash", "-c", uv_script],
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert launched.returncode == 0, launched.stderr
    assert uv_capture.read_text().splitlines() == [
        "run",
        "python",
        "src/styleai_server.py",
        "--db-path",
        db_paths["uv"],
        "--lightroom-managed",
    ]

    failed = field("REPAIR_FAIL").split("|")
    assert failed == ["false", "0", "Backend shutdown failed"]
    repaired = field("REPAIR_OK").split("|")
    assert repaired == ["true", "1", "120"]


def test_release_archive_contains_complete_plugin_backend_and_instructions(tmp_path):
    import hashlib
    import zipfile

    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "styleai-server").write_text("fake executable")
    (backend / "styleai-server").chmod(0o755)
    (backend / "library.dat").write_text("runtime")
    versions = backend / "_internal/migrations/versions"
    (versions / "__pycache__").mkdir(parents=True)
    (versions / "007_schema.py").write_bytes(b"# migration")
    (versions / "__pycache__/001_removed.pyc").write_bytes(b"builder path")
    (versions / "008_stale.pyc").write_bytes(b"stale")
    output = tmp_path / "output"
    result = subprocess.run(
        [
            "python3",
            str(REPOSITORY_ROOT / "scripts/package_release.py"),
            "--backend",
            str(backend),
            "--platform",
            "macos-arm64",
            "--version",
            "build-test",
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    archive = output / "StyleAI-macos-arm64-build-test.zip"
    with zipfile.ZipFile(archive) as zf:
        for source in PLUGIN_ROOT.rglob("*"):
            if source.is_file():
                assert (
                    zf.read(
                        "StyleAI.lrplugin/" + source.relative_to(PLUGIN_ROOT).as_posix()
                    )
                    == source.read_bytes()
                )
        assert zf.read("styleai-server/library.dat") == b"runtime"
        prefix = "styleai-server/_internal/migrations/versions/"
        assert [n for n in zf.namelist() if n.startswith(prefix)] == [
            prefix + "007_schema.py"
        ]
        assert zf.read(prefix + "007_schema.py") == b"# migration"
        assert zf.getinfo("styleai-server/styleai-server").external_attr >> 16 & 0o111
        assert "INSTALL.md" in zf.namelist()
        assert "LICENSE" in zf.namelist()
    assert (output / (archive.name + ".sha256")).read_text().split()[
        0
    ] == hashlib.sha256(archive.read_bytes()).hexdigest()


def test_release_archive_rejects_missing_backend_and_unsafe_version(tmp_path):
    script = REPOSITORY_ROOT / "scripts/package_release.py"
    backend = tmp_path / "backend"
    backend.mkdir()
    command = [
        "python3",
        str(script),
        "--backend",
        str(backend),
        "--platform",
        "windows-x64",
        "--version",
    ]
    assert subprocess.run(command + ["test"], capture_output=True).returncode != 0
    (backend / "styleai-server.exe").write_bytes(b"binary")
    assert subprocess.run(command + ["../escape"], capture_output=True).returncode != 0


@pytest.mark.parametrize("status", ["Accepted", "Invalid"])
def test_notarized_archive_is_only_published_after_acceptance(
    tmp_path, monkeypatch, status
):
    monkeypatch.syspath_prepend(str(REPOSITORY_ROOT / "scripts"))
    import package_release

    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "styleai-server").write_bytes(b"test binary")
    output = tmp_path / "output"
    archive = output / "StyleAI-macos-arm64-test.zip"
    monkeypatch.setattr(package_release, "sys", SimpleNamespace(platform="darwin"))

    def submit(args, **kwargs):
        assert kwargs["check"]
        assert args[:3] == ["xcrun", "notarytool", "submit"]
        assert Path(args[3]).is_file()
        assert args[4:] == [
            "--keychain-profile",
            "test-profile",
            "--wait",
            "--output-format",
            "json",
        ]
        assert not archive.exists()
        return SimpleNamespace(stdout=json.dumps({"status": status, "id": "test-id"}))

    monkeypatch.setattr(package_release.subprocess, "run", submit)
    if status == "Accepted":
        assert (
            package_release.package_release(
                backend, "macos-arm64", "test", output, notary_profile="test-profile"
            )
            == archive
        )
        assert archive.is_file()
    else:
        with pytest.raises(RuntimeError, match="test-id: Invalid"):
            package_release.package_release(
                backend, "macos-arm64", "test", output, notary_profile="test-profile"
            )
        assert not archive.exists()


def test_packager_rejects_source_ancestor():
    packager = _load_packager()
    with pytest.raises(ValueError):
        packager.build_package("release", packager.SOURCE_PLUGIN.parent)


def test_local_release_builder_validates_options_before_building():
    script = REPOSITORY_ROOT / "scripts" / "build-local-release.sh"
    help_result = subprocess.run(
        ["bash", str(script), "--help"], capture_output=True, text=True
    )
    assert help_result.returncode == 0
    assert "--version" in help_result.stdout
    invalid = subprocess.run(
        ["bash", str(script), "--version"], capture_output=True, text=True
    )
    assert invalid.returncode != 0
    assert "Missing value" in invalid.stderr


@pytest.mark.skipif(os.name == "nt", reason="macOS builder uses POSIX tools")
@pytest.mark.parametrize(
    ("missing", "identity", "notary_profile", "version"),
    [
        ("lua", "", "", "-preview"),
        ("luac", "", "", "-preview"),
        (None, "", "", "-preview"),
        (None, "Apple Development: Local Test", "", "-preview"),
        (None, "", "test-notary-profile", "-preview"),
        (None, "", "", "local-signed"),
        (None, "Apple Development: Local Test", "", "local-signed"),
        (None, "", "test-notary-profile", "local-signed"),
        (None, "Apple Development: Local Test", "test-notary-profile", "local-signed"),
    ],
)
def test_release_builder_preflight_and_label_forwarding(
    tmp_path, missing, identity, notary_profile, version
):
    # No real uv sync, freezer, or listener. Use the real final argument parser.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("dirname", "mktemp", "rm", "mkdir", "touch"):
        (bin_dir / name).symlink_to(shutil.which(name))
    for name in ("lua", "luac"):
        if name != missing:
            (bin_dir / name).symlink_to(shutil.which("true"))
    for name, body in {
        "git": """
test "$1" = config && test "$2" = --local && test "$6" = styleai.developmentIdentity || exit 1
echo "$LOCAL_FINGERPRINT"
""",
        "uname": 'if [ "$1" = "-s" ]; then echo Darwin; else echo arm64; fi',
        "uv": """
touch "$UV_CALLED"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --distpath)
            distpath="$2"
            shift 2
            test "$1" = "--workpath"
            shift 2
            test "${STYLEAI_MACOS_CODESIGN_IDENTITY:-}" = "$EXPECTED_LOCAL_SIGNING"
            if [ "$EXPECTED_LOCAL_MODE" = "1" ]; then
                test "$#" -eq 2
                test "$1" = "--"
                test "$2" = "--local-sign"
            else
                test "$#" -eq 0
            fi
            mkdir -p "$distpath/styleai-server"
            touch "$distpath/styleai-server/styleai-server"
            exit
            ;;
        scripts/package_release.py) exec "$PYTHON" "$@" ;;
    esac
    shift
done
""",
    }.items():
        (bin_dir / name).write_text("#!/bin/sh\nset -eu\n" + body)
        (bin_dir / name).chmod(0o755)
    marker = tmp_path / "uv-called"
    output = tmp_path / "release output"
    environment = {
        **os.environ,
        "PATH": str(bin_dir),
        "UV_CALLED": str(marker),
        "PYTHON": sys.executable,
        "LOCAL_FINGERPRINT": "A" * 40,
        "EXPECTED_LOCAL_SIGNING": "A" * 40 if version == "local-signed" else identity,
        "EXPECTED_LOCAL_MODE": "1" if version == "local-signed" else "0",
    }
    environment.pop("STYLEAI_MACOS_CODESIGN_IDENTITY", None)
    environment.pop("STYLEAI_MACOS_NOTARY_PROFILE", None)
    if identity:
        environment["STYLEAI_MACOS_CODESIGN_IDENTITY"] = identity
    if notary_profile:
        environment["STYLEAI_MACOS_NOTARY_PROFILE"] = notary_profile
    result = subprocess.run(
        [
            "/bin/bash",
            str(REPOSITORY_ROOT / "scripts/build-local-release.sh"),
            "--version",
            version,
            "--output",
            str(output),
        ],
        env=environment,
        capture_output=True,
        text=True,
    )
    if missing:
        assert result.returncode != 0
        assert f"{missing} is required" in result.stderr
        assert not marker.exists()
    elif version == "local-signed" and (identity or notary_profile):
        assert result.returncode == 2
        assert "For local-signed" in result.stderr
        assert (
            "unset STYLEAI_MACOS_CODESIGN_IDENTITY and STYLEAI_MACOS_NOTARY_PROFILE"
            in result.stderr
        )
        assert not marker.exists()
    elif notary_profile:
        assert result.returncode != 0
        assert "Developer ID Application" in result.stderr
        assert not marker.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (output / f"StyleAI-macos-arm64-{version}.zip").is_file()
        assert (output / f"StyleAI-macos-arm64-{version}.zip.sha256").is_file()


def _run_signing_spec(monkeypatch, *, argv=(), identity=None, security_run=None):
    installer = ModuleType("PyInstaller")
    installer.__path__ = []
    utils = ModuleType("PyInstaller.utils")
    utils.__path__ = []
    hooks = ModuleType("PyInstaller.utils.hooks")
    hooks.collect_data_files = lambda _name: []
    hooks.collect_dynamic_libs = lambda name: [("libllama.dylib", name + "/lib")]
    hooks.copy_metadata = lambda _name: []
    monkeypatch.setitem(sys.modules, "PyInstaller", installer)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils", utils)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    monkeypatch.setattr(sys, "argv", ["styleai_server.spec", *argv])
    if identity is None:
        monkeypatch.delenv("STYLEAI_MACOS_CODESIGN_IDENTITY", raising=False)
    else:
        monkeypatch.setenv("STYLEAI_MACOS_CODESIGN_IDENTITY", identity)

    def unexpected_security(*_args, **_kwargs):
        pytest.fail("default or explicit signing must not query Keychain")

    monkeypatch.setattr(subprocess, "run", security_run or unexpected_security)
    analysis = SimpleNamespace(
        pure=[], zipped_data=[], scripts=[], binaries=[], datas=[]
    )
    exe_kwargs = []

    def exe(*_args, **kwargs):
        exe_kwargs.append(kwargs)
        return object()

    runpy.run_path(
        str(REPOSITORY_ROOT / "styleai_server.spec"),
        init_globals={
            "Analysis": lambda *_args, **_kwargs: analysis,
            "PYZ": lambda *_args, **_kwargs: object(),
            "EXE": exe,
            "COLLECT": lambda *_args, **_kwargs: object(),
        },
    )
    return exe_kwargs


def _assert_keychain_query(command, kwargs):
    assert command == [
        "/usr/bin/security",
        "find-identity",
        "-v",
        "-p",
        "codesigning",
    ]
    assert kwargs == {"capture_output": True, "text": True, "check": True}


def test_local_sign_spec_selects_only_valid_apple_development(monkeypatch, capsys):
    development_hash = "a" * 20 + "B" * 20
    distribution_hash = "B" * 40
    revoked_hash = "C" * 40

    def security(command, **kwargs):
        _assert_keychain_query(command, kwargs)
        assert "STYLEAI_MACOS_CODESIGN_IDENTITY" not in os.environ
        return SimpleNamespace(
            stdout=(
                f'  1) {development_hash} "Apple Development: Local Tester (TEAM123)"\n'
                f'  2) {distribution_hash} "Developer ID Application: Local Tester (TEAM123)"\n'
                f'  3) {revoked_hash} "Apple Development: Revoked (TEAM123)" (CSSMERR_TP_CERT_REVOKED)\n'
                "     1 valid identities found\n"
            )
        )

    exe_kwargs = _run_signing_spec(
        monkeypatch, argv=("--local-sign",), security_run=security
    )
    assert len(exe_kwargs) == 1
    assert exe_kwargs[0]["codesign_identity"] == development_hash
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


@pytest.mark.parametrize("case", ["none", "ineligible", "multiple"])
def test_local_sign_spec_rejects_missing_or_ambiguous_identity(
    monkeypatch, capsys, case
):
    first_hash = "D" * 40
    second_hash = "E" * 40
    if case == "none":
        output = "     0 valid identities found\n"
    elif case == "ineligible":
        output = (
            f'  1) {first_hash} "Developer ID Application: Example (TEAM123)"\n'
            f'  2) {second_hash} "Apple Development: Revoked (TEAM123)" (CSSMERR_TP_CERT_REVOKED)\n'
        )
    else:
        output = (
            f'  1) {first_hash} "Apple Development: One (TEAM123)"\n'
            f'  2) {second_hash} "Apple Development: Two (TEAM123)"\n'
        )

    def security(command, **kwargs):
        _assert_keychain_query(command, kwargs)
        return SimpleNamespace(stdout=output)

    with pytest.raises(SystemExit) as caught:
        _run_signing_spec(monkeypatch, argv=("--local-sign",), security_run=security)
    message = str(caught.value)
    if case == "multiple":
        assert "Multiple valid Apple Development signing identities found" in message
        assert "git config --local styleai.developmentIdentity" in message
    else:
        assert message == (
            "No valid Apple Development signing identity found in macOS Keychain. "
            "Create one in Xcode and retry."
        )
    captured = capsys.readouterr()
    assert first_hash not in message + captured.out + captured.err
    assert second_hash not in message + captured.out + captured.err


def test_local_sign_uses_configured_fingerprint_even_with_identical_names(monkeypatch):
    chosen = "A" * 40
    other = "B" * 40

    def security(command, **kwargs):
        _assert_keychain_query(command, kwargs)
        return SimpleNamespace(
            stdout=(
                f'  1) {other} "Apple Development: Tester (TEAM123)"\n'
                f'  2) {chosen} "Apple Development: Tester (TEAM123)"\n'
            )
        )

    exe = _run_signing_spec(
        monkeypatch,
        argv=("--local-sign",),
        identity=chosen.lower(),
        security_run=security,
    )
    assert exe[0]["codesign_identity"] == chosen


@pytest.mark.parametrize("configured", ["A" * 6, "B" * 40, "C" * 40, "D" * 40])
def test_local_sign_never_falls_back_from_invalid_preference(monkeypatch, configured):
    def security(command, **kwargs):
        _assert_keychain_query(command, kwargs)
        return SimpleNamespace(
            stdout=(
                f'  1) {"A" * 40} "Apple Development: Tester (TEAM123)"\n'
                f'  2) {"B" * 40} "Developer ID Application: Tester (TEAM123)"\n'
                f'  3) {"C" * 40} "Apple Development: Old (TEAM123)" (CSSMERR_TP_CERT_REVOKED)\n'
            )
        )

    with pytest.raises(SystemExit, match="configured signing fingerprint") as caught:
        _run_signing_spec(
            monkeypatch,
            argv=("--local-sign",),
            identity=configured,
            security_run=security,
        )
    assert configured not in str(caught.value)


@pytest.mark.parametrize("failure", ["os_error", "nonzero"])
def test_local_sign_spec_reports_keychain_failure(monkeypatch, capsys, failure):
    fake_hash = "F" * 40

    def security(command, **kwargs):
        _assert_keychain_query(command, kwargs)
        if failure == "os_error":
            raise OSError(fake_hash)
        raise subprocess.CalledProcessError(1, command, output=fake_hash)

    with pytest.raises(SystemExit) as caught:
        _run_signing_spec(monkeypatch, argv=("--local-sign",), security_run=security)
    assert (
        str(caught.value)
        == "Could not read code-signing identities from macOS Keychain."
    )
    captured = capsys.readouterr()
    assert fake_hash not in str(caught.value) + captured.out + captured.err


@pytest.mark.parametrize("identity", [None, "", "Explicit Developer ID"])
def test_spec_default_and_explicit_signing_do_not_query_keychain(monkeypatch, identity):
    exe_kwargs = _run_signing_spec(monkeypatch, identity=identity)
    assert len(exe_kwargs) == 1
    assert exe_kwargs[0]["codesign_identity"] == (identity or None)
