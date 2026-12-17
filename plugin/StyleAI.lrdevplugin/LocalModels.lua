local UIFactory = require("UIFactory")
local LocalApiKey = require("LocalApiKey")
local LocalModels = {}

local function run(context)
	local p = LrBinding.makePropertyTable(context)
	local f, bind = LrView.osFactory(), LrView.bind
	local checking = LOC("$$$/StyleAI/common/Checking=Checking...")
	local refreshTitle = LOC("$$$/StyleAI/Models/Refresh=Refresh")
	local testTitle = LOC("$$$/StyleAI/Models/Test=Test connection")
	local empty = LOC("$$$/StyleAI/Models/Empty=No compatible models found")
	local failed = LOC("$$$/StyleAI/Models/Failed=Check the service, free disk space and connection, then retry.")
	local closed, revision = false, 0
	local models = {}
	p.source = prefs.activeMetadataProvider or Defaults.defaultMetadataProvider
	p.clipStatus = checking
	p.clipEnabled = false
	p.locked = false

	local function updateSelection()
		local item = models[p.model]
		p.needsDownload = item ~= nil and item.installed == false
		p.actionTitle = p.source == "custom" and testTitle or refreshTitle
		if p.needsDownload then
			p.actionTitle = LOC("$$$/StyleAI/Models/Download=Download ^1 GB",
				string.format("%.2f", item.download_bytes / 1e9))
		end
	end
	p:addObserver("model", updateSelection)

	local function refresh(wanted)
		revision = revision + 1
		local current, source = revision, p.source
		p.custom = source == "custom"
		p.bundled = source == "bundled"
		p.disabled = source == "disabled"
		p.apiKey = ""
		p.baseUrl = p.custom and (prefs.customBaseUrl or "http://127.0.0.1:8080/v1") or ""
		p.modelId = p.custom and (prefs.customModelId or "") or ""
		models = {}
		p.modelEnabled, p.actionEnabled = false, false
		p.items = { { title = checking, value = "" } }
		p.model, p.status = "", ""
		updateSelection()
		if p.custom then
			local key, err = LocalApiKey.read()
			p.apiKey, p.status = key or "", err or ""
			p.actionEnabled = true
			return
		end
		if source == "disabled" then
			p.items = { { title = LOC("$$$/StyleAI/PluginInfo/ProviderDisabled=Disabled"), value = "" } }
			return
		end
		local saved = wanted or prefs[source .. "ModelKey"] or prefs.modelKey
		LrTasks.startAsyncTask(function()
			local ok, result, err = LrTasks.pcall(SearchIndexAPI.previewModels, source)
			if closed or current ~= revision then return end
			local items, selected, firstReady = {}, nil, nil
			if ok and result and result.items then
				for _, item in ipairs(result.items) do
					local key = source .. "::" .. item.key
					local title = item.label or item.key
					if source == "bundled" then
						local size = string.format("%.2f", item.size_bytes / 1e9)
						title = item.installed and LOC("$$$/StyleAI/Models/Cached=^1 · Installed (^2 GB)", title, size)
							or LOC("$$$/StyleAI/Models/Size=^1 · ^2 GB", title, size)
					end
					models[key] = item
					table.insert(items, { title = title, value = key })
					if item.installed ~= false then firstReady = firstReady or key end
					if key == saved then selected = key end
				end
			else
				p.status = tostring(err or result or failed)
			end
			p.modelEnabled = #items > 0
			if #items == 0 then items[1] = { title = empty, value = "" } end
			p.items = items
			p.model = selected or firstReady or items[1].value
			p.actionEnabled = true
			updateSelection()
		end)
	end
	p:addObserver("source", function()
		refresh()
	end)

	local function clearTest()
		p.status = ""
	end
	p:addObserver("baseUrl", function()
		p.apiKey = ""
		clearTest()
	end)
	p:addObserver("apiKey", clearTest)
	p:addObserver("modelId", clearTest)

	local function modelAction()
		if p.custom then
			local url, id, key = p.baseUrl, p.modelId, p.apiKey
			p.locked, p.actionEnabled, p.status = true, false, checking
			LrTasks.startAsyncTask(function()
				local ok, result, err = LrTasks.pcall(SearchIndexAPI.testLocalEndpoint, url, id, key)
				if closed then return end
				p.locked, p.actionEnabled = false, true
				if p.baseUrl == url and p.modelId == id and p.apiKey == key then
					p.status = ok and result and result.success
						and LOC("$$$/StyleAI/Models/TestPassed=Connected. The model identified the sample color.")
						or tostring(err or result or failed)
				end
			end)
		elseif not p.needsDownload then
			refresh(p.model)
		else
			local selected, key = p.model, models[p.model].key
			p.locked, p.actionEnabled, p.modelEnabled = true, false, false
			p.status = checking
			LrTasks.startAsyncTask(function()
				local ok, success, problem = LrTasks.pcall(function()
					local status, err = SearchIndexAPI.modelDownload(key)
					while not closed and status and status.state == "downloading" and status.key == key do
						p.status = LOC("$$$/StyleAI/Models/Progress=Downloading and verifying… ^1%",
							tostring(math.floor(100 * status.progress / status.total)))
						LrTasks.sleep(1)
						if closed then return end
						status, err = SearchIndexAPI.modelDownload()
					end
					return status and status.key == key and status.state == "completed", err
				end)
				if closed then return end
				p.locked = false
				if ok and success then
					refresh(selected)
				else
					p.actionEnabled, p.modelEnabled = true, true
					p.status = tostring(problem or failed)
				end
			end)
		end
	end

	local function updateClip(install)
		p.clipEnabled = false
		p.clipStatus = install and LOC("$$$/StyleAI/Onboarding/DownloadingClip=Downloading (Check progress bar)...") or checking
		LrTasks.startAsyncTask(function()
			local ok, ready, err = LrTasks.pcall(install and SearchIndexAPI.startClipDownload or SearchIndexAPI.isClipReady)
			if closed then return end
			p.clipEnabled = not (ok and ready)
			p.clipStatus = ok and ready and LOC("$$$/StyleAI/Models/Ready=SigLIP2 · Installed")
				or (install and tostring(err or failed) or LOC("$$$/StyleAI/Models/Needed=SigLIP2 · Download required"))
		end)
	end
	updateClip(false)
	refresh()

	local function unlocked()
		return bind({ key = "locked", transform = function(v) return not v end })
	end
	-- Lightroom rows and columns only lay out children. Use real views for
	-- visibility and a shared parent view for the three radio buttons on macOS.
	local sources = { place = "vertical", spacing = f:control_spacing(), fill_horizontal = 1 }
	for _, item in ipairs(Defaults.metadataProviderItems) do
		table.insert(sources, f:radio_button({
			title = item.title, checked_value = item.value, value = bind("source"), enabled = unlocked(),
		}))
	end
	local function actions()
		return f:row({
			fill_horizontal = 1,
			f:push_button({ title = bind("actionTitle"), enabled = bind("actionEnabled"), action = modelAction }),
			f:static_text({ title = bind("status"), height_in_lines = 2, wrap = true, fill_horizontal = 1 }),
		})
	end
	local dialog = {
		title = LOC("$$$/StyleAI/Models/Title=Local Models"),
		actionVerb = LOC("$$$/StyleAI/common/Save=Save"),
		cancelVerb = LOC("$$$/StyleAI/common/Cancel=Cancel"),
		contents = UIFactory.DialogColumn(f, {
			bind_to_object = p,
			width = 640,
			UIFactory.SettingsGroup(f, {
				title = LOC("$$$/StyleAI/Models/Visual=Search and editing"),
				f:row({
					fill_horizontal = 1,
					f:static_text({ title = bind("clipStatus"), fill_horizontal = 1, wrap = true }),
					f:push_button({
						title = LOC("$$$/StyleAI/Onboarding/DownloadClip=Download SigLIP2 Model"),
						enabled = bind("clipEnabled"),
						action = function() updateClip(true) end,
					}),
				}),
				UIFactory.HelpText(f, { title = LOC("$$$/StyleAI/Onboarding/Step2Desc=SigLIP2 analyzes photos offline. Its full download is about 9.1 GB. Allow at least 12 GB free on the drive that stores your model cache.") }),
			}),
			UIFactory.SettingsGroup(f, {
				title = LOC("$$$/StyleAI/Models/Optional=Photo metadata (optional)"),
				UIFactory.HelpText(f, { title = LOC("$$$/StyleAI/Models/Intro=Describe existing photos with captions, titles, alt text and keywords.") }),
				f:view(sources),
				f:view({
					place = "overlapping", fill_horizontal = 1,
					f:view({
						visible = bind("bundled"), fill_horizontal = 1, spacing = f:control_spacing(),
						UIFactory.FormRow(f, {
							label = LOC("$$$/StyleAI/Models/Default=Default model"),
							f:popup_menu({
								value = bind("model"), items = bind("items"), fill_horizontal = 1, enabled = bind("modelEnabled"),
							}),
						}),
						actions(),
						UIFactory.HelpText(f, { title = LOC("$$$/StyleAI/Models/Cache=Uses the Hugging Face cache. Downloads include the matching image projector and continue if you close this window.") }),
					}),
					f:view({
						visible = bind("custom"), fill_horizontal = 1, spacing = f:control_spacing(),
						UIFactory.FormRow(f, {
							label = LOC("$$$/StyleAI/Models/BaseURL=API base URL"),
							labelWidth = LrView.share("localApiLabel"),
							f:edit_field({ value = bind("baseUrl"), immediate = true, fill_horizontal = 1, enabled = unlocked() }),
						}),
						UIFactory.FormRow(f, {
							label = LOC("$$$/StyleAI/Models/ModelID=Model ID"),
							labelWidth = LrView.share("localApiLabel"),
							f:edit_field({ value = bind("modelId"), immediate = true, fill_horizontal = 1, enabled = unlocked() }),
						}),
						UIFactory.FormRow(f, {
							label = LOC("$$$/StyleAI/Models/Key=API key (optional)"),
							labelWidth = LrView.share("localApiLabel"),
							f:password_field({ value = bind("apiKey"), immediate = true, fill_horizontal = 1, enabled = unlocked() }),
						}),
						actions(),
						UIFactory.HelpText(f, { title = LOC("$$$/StyleAI/Models/EndpointHint=Use a trusted server on this computer. Test sends a sample image. Lightroom stores the optional key securely. Clear the key and save to remove it.") }),
					}),
					f:view({
						visible = bind("disabled"), fill_horizontal = 1,
						UIFactory.HelpText(f, { title = LOC("$$$/StyleAI/PluginInfo/ProviderOff=Local metadata generation is disabled.") }),
					}),
				}),
			}),
		}),
	}

	while LrDialogs.presentModalDialog(dialog) == "ok" do
		-- Users installing only SigLIP2 can finish without choosing a metadata model.
		if p.source == "bundled" and prefs.activeMetadataProvider == "bundled"
			and not prefs.bundledModelKey and not p.locked and p.needsDownload then
			break
		end
		if p.source == "disabled" or p.custom or (p.modelEnabled and models[p.model] and not p.needsDownload) then
			local ok, result
			if p.custom then
				ok, result = LocalApiKey.activate(p.baseUrl, p.modelId, p.apiKey)
			else
				ok, result = SearchIndexAPI.setActiveMetadataProvider(p.source)
			end
			if ok and result and result.active_provider == p.source then
				prefs.activeMetadataProvider = p.source
				if p.source ~= "disabled" then
					local selected = p.custom and ("custom::" .. result.model_key) or p.model
					prefs[p.source .. "ModelKey"] = selected
					prefs.modelKey = selected
				end
				break
			end
			LrDialogs.message(dialog.title, ok and failed or tostring(result), "warning")
		else
			LrDialogs.message(dialog.title, LOC("$$$/StyleAI/Models/Choose=Select an installed model or disable metadata before saving."), "info")
		end
	end
	closed = true
end

function LocalModels.show(onClose)
	LrTasks.startAsyncTask(function()
		local ok, err = LrTasks.pcall(function()
			if Util.waitForServerDialog({ skipHealthCheck = true }) then
				LrFunctionContext.callWithContext("StyleAI Local Models", run)
			end
		end)
		if not ok then ErrorHandler.handleError(LOC("$$$/StyleAI/Models/Title=Local Models"), tostring(err)) end
		if onClose then onClose() end
	end)
end

return LocalModels
