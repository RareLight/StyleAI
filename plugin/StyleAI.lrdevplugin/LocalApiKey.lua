-- Keep the endpoint and its token together in Lightroom's encrypted storage.
-- A preferences restore or URL edit must never send the token to another port.
local LocalApiKey = {}
local slot = "StyleAI.customVision"
local problem = LOC("$$$/StyleAI/Models/KeyError=Lightroom could not access the saved API key. Check password storage or enter the key again.")

function LocalApiKey.read()
	if not prefs.customHasKey then return "" end
	local ok, value = LrTasks.pcall(function()
		return import("LrPasswords").retrieve(slot)
	end)
	if ok and type(value) == "string" then
		local url, key = value:match("^([^\n]+)\n(.+)$")
		if url == prefs.customBaseUrl and key then return key end
	end
	return nil, problem
end

local function write(url, key)
	local ok, verified = LrTasks.pcall(function()
		local passwords = import("LrPasswords")
		local value = key ~= "" and (url .. "\n" .. key) or ""
		passwords.store(slot, value)
		return (passwords.retrieve(slot) or "") == value
	end)
	return ok and verified
end

function LocalApiKey.activate(url, modelId, key)
	-- A cleared Lightroom text field can be nil. Never fall back to the
	-- previous endpoint for a draft that has just been cleared.
	url, modelId, key = url or "", modelId or "", key or ""
	local previous = LocalApiKey.read()
	if not previous and key == "" then return false, problem end
	local changed = previous ~= key or (key ~= "" and url ~= prefs.customBaseUrl)
	if changed and not write(url, key) then
		if previous then write(prefs.customBaseUrl, previous) end
		return false, problem
	end
	local ran, ok, result = LrTasks.pcall(SearchIndexAPI.setActiveMetadataProvider, "custom", url, modelId, key)
	if not ran or not ok or not result or result.active_provider ~= "custom" or not result.model_key then
		if changed and previous and not write(prefs.customBaseUrl, previous) then return false, problem end
		return false, ran and type(result) == "string" and result or problem
	end
	prefs.customHasKey = key ~= ""
	prefs.customBaseUrl = url
	prefs.customModelId = modelId
	return true, result
end

return LocalApiKey
