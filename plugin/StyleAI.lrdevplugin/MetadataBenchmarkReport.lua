local Report = {}
Report.IMPLEMENTATION_VERSION = 9

local function roundTo(value, decimalPlaces)
	local factor = 10 ^ (decimalPlaces or 0)
	if value >= 0 then
		return math.floor(value * factor + 0.5) / factor
	end
	return math.ceil(value * factor - 0.5) / factor
end

local function roundTimingValues(timing)
	local rounded = {}
	for key, value in pairs(timing or {}) do
		if type(value) == "number" and string.match(tostring(key), "_ms$") then
			rounded[key] = roundTo(value, 0)
		elseif
			type(value) == "number"
			and (
				string.match(tostring(key), "_seconds$")
				or string.match(tostring(key), "_minutes$")
				or string.match(tostring(key), "_per_second$")
				or string.match(tostring(key), "_per_minute$")
			)
		then
			rounded[key] = roundTo(value, 1)
		else
			rounded[key] = value
		end
	end
	return rounded
end

local function sdkFunction(owner, ownerName, methodName)
	if type(owner) ~= "table" or type(owner[methodName]) ~= "function" then
		return nil, ownerName .. "." .. methodName .. " is unavailable in this Lightroom runtime"
	end
	return owner[methodName]
end

local function protectedCall(fn, ...)
	if type(LrTasks) ~= "table" or type(LrTasks.pcall) ~= "function" then
		return false, "LrTasks.pcall is unavailable in this Lightroom runtime"
	end
	local argumentCount = select("#", ...)
	local first, second = ...
	return LrTasks.pcall(function()
		if argumentCount == 0 then
			return fn()
		end
		if argumentCount == 1 then
			return fn(first)
		end
		return fn(first, second)
	end)
end

local function fileExists(path)
	local exists, err = sdkFunction(LrFileUtils, "LrFileUtils", "exists")
	if not exists then
		return false, err
	end
	local callOk, result = protectedCall(exists, path)
	if not callOk then
		return false, tostring(result)
	end
	return result ~= nil and result ~= false
end

local function writeAll(path, data, mode)
	local file, err = io.open(path, mode or "w")
	if not file then
		return false, err
	end
	local callOk, writeError = protectedCall(function()
		file:write(data)
		file:flush()
		file:close()
	end)
	if not callOk then
		protectedCall(function()
			file:close()
		end)
		return false, tostring(writeError)
	end
	return true
end

local function encodePretty(value)
	if type(JSON) ~= "table" or type(JSON.encode_pretty) ~= "function" then
		return nil, "JSON.encode_pretty is unavailable"
	end
	local callOk, encoded = protectedCall(function()
		-- Align keys so the bundled encoder never builds an invalid %0s format on newer Lua.
		return JSON:encode_pretty(value, nil, { pretty = true, indent = "  ", align_keys = true })
	end)
	if not callOk then
		return nil, tostring(encoded)
	end
	if type(encoded) ~= "string" then
		return nil, "JSON.encode_pretty returned no data"
	end
	return encoded
end

local function replaceFile(temporary, path)
	local move = type(LrFileUtils) == "table" and LrFileUtils.move or nil
	if type(move) == "function" then
		local callOk, moveResult = protectedCall(move, temporary, path)
		local destinationExists = fileExists(path)
		local temporaryExists = fileExists(temporary)
		if destinationExists and not temporaryExists then
			return true
		end

		if destinationExists then
			local delete = type(LrFileUtils.delete) == "function" and LrFileUtils.delete or nil
			if delete then
				protectedCall(delete, path)
			end
			callOk, moveResult = protectedCall(move, temporary, path)
			destinationExists = fileExists(path)
			temporaryExists = fileExists(temporary)
			if destinationExists and not temporaryExists then
				return true
			end
		end
		if not callOk then
			log:error("Benchmark manifest move failed; using copy fallback: " .. tostring(moveResult))
		end
	end

	-- Some Lightroom/Lua combinations omit LrFileUtils.move. Copying the completed
	-- temporary file and then deleting it is a safe compatibility fallback.
	local copy, copyError = sdkFunction(LrFileUtils, "LrFileUtils", "copy")
	local delete, deleteError = sdkFunction(LrFileUtils, "LrFileUtils", "delete")
	if not copy then
		return false, copyError
	end
	if not delete then
		return false, deleteError
	end
	if fileExists(path) then
		local deleteOk, result = protectedCall(delete, path)
		if not deleteOk then
			return false, tostring(result)
		end
		if fileExists(path) then
			return false, "Could not replace the existing benchmark manifest"
		end
	end
	local copyOk, result = protectedCall(copy, temporary, path)
	if not copyOk then
		return false, tostring(result)
	end
	if not fileExists(path) then
		return false, "Benchmark manifest copy did not create its destination"
	end
	local deleteOk, result = protectedCall(delete, temporary)
	if not deleteOk then
		return false, tostring(result)
	end
	if fileExists(temporary) then
		return false, "Could not remove the temporary benchmark manifest"
	end
	return true
end

local function writeJsonAtomic(path, value)
	local temporary = path .. ".tmp"
	local encoded, encodeError = encodePretty(value)
	if not encoded then
		return false, encodeError
	end
	local ok, err = writeAll(temporary, encoded, "w")
	if not ok then
		return false, err
	end
	return replaceFile(temporary, path)
end

local function csvCell(value)
	local text = tostring(value == nil and "" or value)
	return '"' .. text:gsub('"', '""') .. '"'
end

local function html(value)
	return tostring(value == nil and "" or value)
		:gsub("&", "&amp;")
		:gsub("<", "&lt;")
		:gsub(">", "&gt;")
		:gsub('"', "&quot;")
		:gsub("'", "&#39;")
end

local function flattenKeywords(value, output, path)
	output = output or {}
	path = path or {}
	if type(value) == "string" then
		table.insert(output, value)
	elseif type(value) == "table" then
		if value.name then
			table.insert(output, tostring(value.name))
		else
			local numeric = #value > 0
			if numeric then
				for _, child in ipairs(value) do
					flattenKeywords(child, output, path)
				end
			else
				local keys = {}
				for key in pairs(value) do
					table.insert(keys, tostring(key))
				end
				table.sort(keys)
				for _, key in ipairs(keys) do
					flattenKeywords(value[key], output, path)
				end
			end
		end
	end
	return output
end

local function percentile(values, fraction)
	if #values == 0 then
		return nil
	end
	local sorted = {}
	for i, value in ipairs(values) do
		sorted[i] = value
	end
	table.sort(sorted)
	local index = math.max(1, math.min(#sorted, math.ceil(#sorted * fraction)))
	return sorted[index]
end

local function mergeEvidence(current, value)
	if value == nil then
		return current
	end
	if current == nil then
		return value
	end
	if current == value then
		return current
	end
	return "mixed"
end

local function modelKey(result)
	return tostring(result.provider or "") .. "::" .. tostring(result.model or "")
end

function Report.new(reportDirectory, manifest)
	local runtimeOk, runtimeError = Report.validateRuntime()
	if not runtimeOk then
		return nil, runtimeError
	end
	if type(reportDirectory) ~= "string" or reportDirectory == "" then
		return nil, "Benchmark report directory is missing"
	end
	if type(manifest) ~= "table" then
		return nil, "Benchmark report manifest is missing"
	end
	if not fileExists(reportDirectory) then
		local createDirectories = LrFileUtils.createAllDirectories
		local callOk, created = protectedCall(createDirectories, reportDirectory)
		if not callOk or created == false or not fileExists(reportDirectory) then
			return nil, "Could not create benchmark report directory: " .. tostring(created)
		end
	end
	local self = {
		directory = reportDirectory,
		manifest = manifest,
		results = {},
		thumbnails = {},
		manifestPath = LrPathUtils.child(reportDirectory, "manifest.json"),
		jsonlPath = LrPathUtils.child(reportDirectory, "results.jsonl"),
		comparisonPath = LrPathUtils.child(reportDirectory, "comparison.csv"),
		summaryPath = LrPathUtils.child(reportDirectory, "summary.csv"),
		htmlPath = LrPathUtils.child(reportDirectory, "report.html"),
	}
	manifest.state = manifest.state or "preparing"
	manifest.completed_results = 0
	local ok, err = writeJsonAtomic(self.manifestPath, manifest)
	if not ok then
		return nil, err
	end
	local jsonlOk, jsonlErr = writeAll(self.jsonlPath, "", "w")
	if not jsonlOk then
		return nil, jsonlErr
	end
	return self
end

function Report.validateRuntime()
	local requirements = {
		{ LrTasks, "LrTasks", "pcall" },
		{ LrFileUtils, "LrFileUtils", "exists" },
		{ LrFileUtils, "LrFileUtils", "createAllDirectories" },
		{ LrFileUtils, "LrFileUtils", "copy" },
		{ LrFileUtils, "LrFileUtils", "delete" },
		{ LrPathUtils, "LrPathUtils", "child" },
		{ LrDate, "LrDate", "currentTime" },
	}
	for _, requirement in ipairs(requirements) do
		local _, err = sdkFunction(requirement[1], requirement[2], requirement[3])
		if err then
			return false, err
		end
	end
	if type(io) ~= "table" or type(io.open) ~= "function" then
		return false, "io.open is unavailable in this Lightroom runtime"
	end
	if type(JSON) ~= "table" or type(JSON.encode) ~= "function" or type(JSON.encode_pretty) ~= "function" then
		return false, "The benchmark JSON encoder is unavailable"
	end
	return true
end

function Report.updateManifest(self, updates)
	for key, value in pairs(updates or {}) do
		self.manifest[key] = value
	end
	self.manifest.completed_results = #self.results
	return writeJsonAtomic(self.manifestPath, self.manifest)
end

function Report.append(self, result)
	if type(self) ~= "table" or type(self.results) ~= "table" then
		return false, "Benchmark report is not initialized"
	end
	if type(result) ~= "table" then
		return false, "Benchmark result is not an object"
	end
	self.appendSequence = (self.appendSequence or 0) + 1
	if result.photo_id == nil or tostring(result.photo_id) == "" then
		result.photo_id = "missing-photo-id-" .. tostring(self.appendSequence)
		result.warning = result.warning or "The local model response omitted the benchmark photo ID"
	end
	-- Only the local HTML review contains pixels. Detach before JSONL encoding.
	local thumbnail = result.thumbnail_jpeg
	result.thumbnail_jpeg = nil
	if
		(self.manifest.settings or {}).include_thumbnails
		and not result.warmup
		and type(thumbnail) == "string"
		and thumbnail:match("^/9j/[A-Za-z0-9+/]+=*%s*$")
	then
		self.thumbnails[result.photo_id] = self.thumbnails[result.photo_id] or thumbnail
	end
	if type(result.timing) ~= "table" then
		result.timing = {}
	end
	result.timing = roundTimingValues(result.timing)
	if result.proxy ~= nil and type(result.proxy) ~= "table" then
		result.proxy = nil
	end
	if result.status == nil then
		result.status = result.error and "failed" or "succeeded"
	end
	table.insert(self.results, result)
	local file, err = io.open(self.jsonlPath, "a")
	if not file then
		table.remove(self.results)
		return false, err
	end
	local callOk, encoded = protectedCall(function()
		return JSON:encode(result)
	end)
	if not callOk or type(encoded) ~= "string" then
		file:close()
		table.remove(self.results)
		return false, "Could not encode benchmark result: " .. tostring(encoded)
	end
	local writeOk, writeError = protectedCall(function()
		file:write(encoded, "\n")
		file:flush()
		file:close()
	end)
	if not writeOk then
		protectedCall(function()
			file:close()
		end)
		table.remove(self.results)
		return false, tostring(writeError)
	end
	self.manifest.completed_results = #self.results
	return true
end

local function writeComparison(self)
	local headers = {
		"photo_id",
		"source_photo_id",
		"filename",
		"provider",
		"model",
		"vision_input_present",
		"failure_stage",
		"failure_category",
		"failure_reason",
		"lmstudio_sdk_version",
		"load_context_length",
		"draft_model_used",
		"status",
		"warmup",
		"keywords",
		"title",
		"caption",
		"alt_text",
		"error",
		"warning",
		"retry_count",
		"input_tokens",
		"output_tokens",
		"total_ms",
		"inference_ms",
		"tokens_per_second",
		"total_draft_tokens",
		"accepted_draft_tokens",
		"rejected_draft_tokens",
		"ignored_draft_tokens",
		"draft_acceptance_rate",
		"proxy_sha256",
		"proxy_bytes",
		"structured_output_valid",
		"all_requested_fields_present",
		"keyword_count",
		"distinct_keyword_count",
		"keyword_limit_compliant",
		"duplicate_keyword_count",
		"forbidden_placeholder_count",
		"caption_word_count",
		"alt_text_word_count",
		"caption_alt_text_lexical_overlap",
		"caption_alt_text_excessive_overlap",
	}
	local rows = { table.concat(headers, ",") }
	for _, result in ipairs(self.results) do
		local timing = result.timing or {}
		local proxy = result.proxy or {}
		local inference = result.inference or {}
		local contract = result.contract_metrics or {}
		local keywords = table.concat(flattenKeywords(result.keywords), "; ")
		local values = {
			result.photo_id,
			result.source_photo_id,
			result.filename,
			result.provider,
			result.model,
			inference.vision_input_present,
			inference.failure_stage,
			inference.failure_category,
			inference.failure_reason,
			inference.lmstudio_sdk_version,
			(inference.load_config or {}).context_length,
			inference.used_draft_model,
			result.status,
			result.warmup == true,
			keywords,
			result.title,
			result.caption,
			result.alt_text,
			result.error,
			result.warning,
			result.retry_count,
			result.input_tokens,
			result.output_tokens,
			timing.benchmark_item_total_ms,
			timing.inference_ms,
			timing.tokens_per_second,
			inference.total_draft_tokens,
			inference.accepted_draft_tokens,
			inference.rejected_draft_tokens,
			inference.ignored_draft_tokens,
			inference.draft_acceptance_rate,
			proxy.sha256,
			proxy.byte_count,
			contract.structured_output_valid,
			contract.all_requested_fields_present,
			contract.keyword_count,
			contract.distinct_keyword_count,
			contract.keyword_limit_compliant,
			contract.duplicate_keyword_count,
			contract.forbidden_placeholder_count,
			contract.caption_word_count,
			contract.alt_text_word_count,
			contract.caption_alt_text_lexical_overlap,
			contract.caption_alt_text_excessive_overlap,
		}
		local encoded = {}
		-- Optional fields leave holes, so ipairs(values) would truncate the row.
		for i = 1, #headers do
			encoded[i] = csvCell(values[i])
		end
		table.insert(rows, table.concat(encoded, ","))
	end
	return writeAll(self.comparisonPath, table.concat(rows, "\n") .. "\n", "w")
end

local function summarize(self)
	local groups = {}
	for _, result in ipairs(self.results) do
		local key = modelKey(result)
		groups[key] = groups[key]
			or {
				provider = result.provider,
				model = result.model,
				success = 0,
				failed = 0,
				latencies = {},
				tokensPerSecond = {},
				inputTokens = 0,
				outputTokens = 0,
				visionInputPresent = nil,
				failureStage = nil,
				failureCategory = nil,
				failureReason = nil,
				lmstudioSdkVersion = nil,
				warmup_ms = nil,
				warmup_status = nil,
				contractCount = 0,
				structuredOutputValid = 0,
				allRequestedFieldsPresent = 0,
				keywordLimitCompliant = 0,
				keywordTotal = 0,
				duplicateKeywordCount = 0,
				forbiddenPlaceholderCount = 0,
				excessiveOverlapCount = 0,
			}
		local group = groups[key]
		local inference = result.inference or {}
		group.failureStage = group.failureStage or inference.failure_stage
		group.failureCategory = group.failureCategory or inference.failure_category
		group.failureReason = group.failureReason or inference.failure_reason
		if result.warmup == true then
			group.warmup_status = result.status
			group.warmup_ms = tonumber((result.timing or {}).benchmark_item_total_ms)
		else
			local contract = result.contract_metrics or {}
			if next(contract) ~= nil then
				group.contractCount = group.contractCount + 1
				if contract.structured_output_valid == true then
					group.structuredOutputValid = group.structuredOutputValid + 1
				end
				if contract.all_requested_fields_present == true then
					group.allRequestedFieldsPresent = group.allRequestedFieldsPresent + 1
				end
				if contract.keyword_limit_compliant == true then
					group.keywordLimitCompliant = group.keywordLimitCompliant + 1
				end
				if contract.caption_alt_text_excessive_overlap == true then
					group.excessiveOverlapCount = group.excessiveOverlapCount + 1
				end
				group.keywordTotal = group.keywordTotal + (tonumber(contract.keyword_count) or 0)
				group.duplicateKeywordCount = group.duplicateKeywordCount
					+ (tonumber(contract.duplicate_keyword_count) or 0)
				group.forbiddenPlaceholderCount = group.forbiddenPlaceholderCount
					+ (tonumber(contract.forbidden_placeholder_count) or 0)
			end
			if result.status == "succeeded" then
				group.success = group.success + 1
			else
				group.failed = group.failed + 1
			end
			local timing = result.timing or {}
			if tonumber(timing.benchmark_item_total_ms) then
				table.insert(group.latencies, tonumber(timing.benchmark_item_total_ms))
			end
			if tonumber(timing.tokens_per_second) and tonumber(timing.tokens_per_second) > 0 then
				table.insert(group.tokensPerSecond, tonumber(timing.tokens_per_second))
			end
			group.inputTokens = group.inputTokens + (tonumber(result.input_tokens) or 0)
			group.outputTokens = group.outputTokens + (tonumber(result.output_tokens) or 0)
			group.visionInputPresent = mergeEvidence(group.visionInputPresent, inference.vision_input_present)
			group.lmstudioSdkVersion = group.lmstudioSdkVersion or inference.lmstudio_sdk_version
			if tonumber(inference.total_draft_tokens) and tonumber(inference.accepted_draft_tokens) then
				group.totalDraftTokens = (group.totalDraftTokens or 0) + tonumber(inference.total_draft_tokens)
				group.acceptedDraftTokens = (group.acceptedDraftTokens or 0) + tonumber(inference.accepted_draft_tokens)
			end
		end
	end
	local summaries = {}
	for key, group in pairs(groups) do
		local total = 0
		for _, value in ipairs(group.latencies) do
			total = total + value
		end
		local count = #group.latencies
		local mean = count > 0 and total / count or nil
		local variance = 0
		if mean then
			for _, value in ipairs(group.latencies) do
				variance = variance + ((value - mean) ^ 2)
			end
			variance = variance / count
		end
		local standardDeviation = mean and math.sqrt(variance) or nil
		local photosPerMinute = total > 0 and count * 60000 / total or nil
		local photosPerHour = photosPerMinute and photosPerMinute * 60 or nil
		table.insert(summaries, {
			model_key = key,
			provider = group.provider,
			model = group.model,
			vision_input_present = group.visionInputPresent,
			failure_stage = group.failureStage,
			failure_category = group.failureCategory,
			failure_reason = group.failureReason,
			lmstudio_sdk_version = group.lmstudioSdkVersion,
			success_count = group.success,
			failure_count = group.failed,
			attempted_count = group.success + group.failed,
			success_rate = (group.success + group.failed) > 0
					and roundTo(group.success / (group.success + group.failed), 3)
				or nil,
			total_ms = roundTo(total, 0),
			mean_ms = mean and roundTo(mean, 0) or nil,
			median_ms = count > 0 and roundTo(percentile(group.latencies, 0.5), 0) or nil,
			p90_ms = count > 0 and roundTo(percentile(group.latencies, 0.9), 0) or nil,
			p95_ms = count > 0 and roundTo(percentile(group.latencies, 0.95), 0) or nil,
			standard_deviation_ms = standardDeviation and roundTo(standardDeviation, 0) or nil,
			coefficient_of_variation = standardDeviation and mean > 0 and roundTo(standardDeviation / mean, 3) or nil,
			photos_per_minute = photosPerMinute and roundTo(photosPerMinute, 1) or nil,
			images_per_second = photosPerMinute and roundTo(photosPerMinute / 60, 1) or nil,
			seconds_per_image = mean and roundTo(mean / 1000, 1) or nil,
			photos_per_hour = photosPerHour and roundTo(photosPerHour, 1) or nil,
			projected_1000_photos_hours = photosPerHour and roundTo(1000 / photosPerHour, 1) or nil,
			projected_10000_photos_hours = photosPerHour and roundTo(10000 / photosPerHour, 1) or nil,
			structured_output_valid_rate = group.contractCount > 0
					and roundTo(group.structuredOutputValid / group.contractCount, 3)
				or nil,
			all_requested_fields_present_rate = group.contractCount > 0
					and roundTo(group.allRequestedFieldsPresent / group.contractCount, 3)
				or nil,
			keyword_limit_compliance_rate = group.contractCount > 0
					and roundTo(group.keywordLimitCompliant / group.contractCount, 3)
				or nil,
			mean_keyword_count = group.contractCount > 0 and roundTo(group.keywordTotal / group.contractCount, 1)
				or nil,
			duplicate_keyword_count = group.duplicateKeywordCount,
			forbidden_placeholder_count = group.forbiddenPlaceholderCount,
			caption_alt_text_excessive_overlap_count = group.excessiveOverlapCount,
			median_tokens_per_second = #group.tokensPerSecond > 0
					and roundTo(percentile(group.tokensPerSecond, 0.5), 1)
				or nil,
			input_tokens = group.inputTokens,
			output_tokens = group.outputTokens,
			draft_acceptance_rate = (group.totalDraftTokens or 0) > 0
					and roundTo(group.acceptedDraftTokens / group.totalDraftTokens, 3)
				or nil,
			total_draft_tokens = group.totalDraftTokens,
			accepted_draft_tokens = group.acceptedDraftTokens,
			warmup_ms = group.warmup_ms and roundTo(group.warmup_ms, 0) or nil,
			warmup_status = group.warmup_status,
		})
	end
	table.sort(summaries, function(a, b)
		return a.model_key < b.model_key
	end)
	return summaries
end

local function writeSummary(self, summaries)
	local headers = {
		"provider",
		"model",
		"vision_input_present",
		"failure_stage",
		"failure_category",
		"failure_reason",
		"lmstudio_sdk_version",
		"success_count",
		"failure_count",
		"attempted_count",
		"success_rate",
		"total_ms",
		"mean_ms",
		"median_ms",
		"p90_ms",
		"p95_ms",
		"standard_deviation_ms",
		"coefficient_of_variation",
		"photos_per_minute",
		"images_per_second",
		"seconds_per_image",
		"photos_per_hour",
		"projected_1000_photos_hours",
		"projected_10000_photos_hours",
		"structured_output_valid_rate",
		"all_requested_fields_present_rate",
		"keyword_limit_compliance_rate",
		"mean_keyword_count",
		"duplicate_keyword_count",
		"forbidden_placeholder_count",
		"caption_alt_text_excessive_overlap_count",
		"median_tokens_per_second",
		"input_tokens",
		"output_tokens",
		"draft_acceptance_rate",
		"total_draft_tokens",
		"accepted_draft_tokens",
		"warmup_ms",
		"warmup_status",
	}
	local rows = { table.concat(headers, ",") }
	for _, summary in ipairs(summaries) do
		local encoded = {}
		for i, key in ipairs(headers) do
			encoded[i] = csvCell(summary[key])
		end
		table.insert(rows, table.concat(encoded, ","))
	end
	return writeAll(self.summaryPath, table.concat(rows, "\n") .. "\n", "w")
end

local reportHead = [[<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<style>
*{box-sizing:border-box}
body{font:16px/1.5 system-ui,sans-serif;background:#f5f6f8;color:#192630;margin:0 auto;max-width:1500px;padding:2vw 3vw;overflow-wrap:anywhere}
a{color:#00605e;text-underline-offset:3px}
h1,h2,h3,p,dl,dd,figure{margin:0}
h1{font-size:clamp(1.4rem,3vw,2rem);letter-spacing:-.025em}
h2{font-size:1.3rem;margin-top:1.5rem}
h3{font-size:1rem}
p,small,nav{color:#506273}
.scroll,article{background:white;border:1px solid #d8e0e6;border-radius:12px;padding:1rem}
.scroll{overflow-x:auto;margin:.75rem 0;padding:0}
table{width:100%;text-align:right;font-size:.9rem;font-variant-numeric:tabular-nums;border-collapse:collapse}
th,td{padding:.75rem;border-bottom:1px solid #e4e9ef;vertical-align:top}
thead th{background:#e4efef;color:#1a4f53;min-width:6rem}
th:first-child{text-align:left;min-width:13rem}
section{display:grid;grid-template-columns:minmax(230px,31%) minmax(0,1fr);gap:1.2rem;padding:1.5rem 0;border-top:1px solid #cbd5dd;break-inside:avoid}
figure{align-self:start;position:sticky;top:1rem}
img{width:100%;max-height:64vh;object-fit:contain;border-radius:10px;background:#1e252d;display:block;margin-top:.75rem}
nav{display:flex;flex-wrap:wrap;gap:1rem;font-size:.9rem;margin:.4rem 0}
.outputs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,305px),1fr));gap:1rem}
dt{font-size:.82rem;font-weight:650;color:#386367;margin-top:.8rem}
dd{white-space:pre-wrap}
.tag{display:inline-block;background:#eaf2f3;border-radius:6px;padding:.15rem .5rem;margin:.2rem .3rem 0 0;font-size:.9rem;max-width:100%}
.error{color:#a53018}
@media(max-width:740px){section{grid-template-columns:1fr}figure{position:static}body{padding:1rem}}
@media print{figure{position:static}nav{display:none}.scroll{overflow:visible}table{font-size:9pt}th,td{padding:.2rem;min-width:0!important}}
</style>]]

function Report.stateLabel(state)
	local states = {
		completed = LOC("$$$/StyleAI/MetadataBenchmark/Completed=Completed"),
		partial = LOC("$$$/StyleAI/MetadataBenchmark/Partial=Partial results"),
		canceled = LOC("$$$/StyleAI/MetadataBenchmark/Canceled=Canceled"),
		failed = LOC("$$$/StyleAI/MetadataBenchmark/FailedCount=Failed"),
	}
	return states[state] or state
end

local function writeHtml(self, summaries)
	local byPhoto, photoOrder = {}, {}
	for _, result in ipairs(self.results) do
		if not result.warmup then
			if not byPhoto[result.photo_id] then
				byPhoto[result.photo_id] = { filename = result.filename, results = {} }
				table.insert(photoOrder, result.photo_id)
			end
			table.insert(byPhoto[result.photo_id].results, result)
		end
	end
	local manifest = self.manifest
	local settings = manifest.settings or {}
	local title = html(LOC("$$$/StyleAI/MetadataBenchmark/LlmTitle=Local LLM Tagging & Metadata Benchmark"))
	local performance = html(LOC("$$$/StyleAI/MetadataBenchmark/Performance=Performance"))
	local review = html(LOC("$$$/StyleAI/MetadataBenchmark/Review=Photo review"))
	local unavailable = html(LOC("$$$/StyleAI/common/Unavailable=Unavailable"))
	local failed = html(LOC("$$$/StyleAI/MetadataBenchmark/FailedCount=Failed"))
	local parts = { reportHead }
	local function add(markup)
		parts[#parts + 1] = markup
	end
	add("<title>StyleAI · " .. title .. "</title></head><body id='top'>")
	add(
		"<h1>"
			.. title
			.. "</h1><p><strong>"
			.. html(Report.stateLabel(manifest.state))
			.. "</strong> · "
			.. html(manifest.collection_name)
			.. " · "
			.. html(settings.language)
			.. "</p>"
	)
	if manifest.run_error then
		add('<p class="error">' .. html(manifest.run_error) .. "</p>")
	end
	if not manifest.proxy_consistency then
		add(
			'<p class="error">'
				.. html(
					LOC(
						"$$$/StyleAI/MetadataBenchmark/Mismatch=Some models received different images for the same photo. Check manifest.json before comparing results."
					)
				)
				.. "</p>"
		)
	end
	add('<nav><a href="#review">' .. review .. " ↓</a></nav><h2>" .. performance .. "</h2>")
	add('<div class="scroll"><table><thead><tr>')
	local columns = {
		{ "model", LOC("$$$/StyleAI/MetadataBenchmark/ModelColumn=Model") },
		{ "success_count", LOC("$$$/StyleAI/MetadataBenchmark/Success=Succeeded") },
		{ "failure_count", LOC("$$$/StyleAI/MetadataBenchmark/FailedCount=Failed") },
		{ "warmup_ms", LOC("$$$/StyleAI/MetadataBenchmark/WarmupTime=Warm-up (ms)") },
		{ "median_ms", LOC("$$$/StyleAI/MetadataBenchmark/Median=Median (ms)") },
		{ "p95_ms", LOC("$$$/StyleAI/MetadataBenchmark/P95=P95 (ms)") },
		{ "seconds_per_image", LOC("$$$/StyleAI/MetadataBenchmark/Seconds=s/photo") },
		{ "photos_per_minute", LOC("$$$/StyleAI/MetadataBenchmark/PerMinute=Photos/min") },
		{ "photos_per_hour", LOC("$$$/StyleAI/MetadataBenchmark/PerHour=Photos/h") },
		{ "all_requested_fields_present_rate", LOC("$$$/StyleAI/MetadataBenchmark/CompleteFields=All fields present") },
	}
	if settings.generate_keywords then
		table.insert(
			columns,
			{ "keyword_limit_compliance_rate", LOC("$$$/StyleAI/MetadataBenchmark/Limit=Within tag limit") }
		)
	end
	for _, column in ipairs(columns) do
		add("<th>" .. html(column[2]) .. "</th>")
	end
	add("</tr></thead><tbody>")
	for _, summary in ipairs(summaries) do
		add("<tr><th>" .. html(summary.provider) .. " · " .. html(summary.model) .. "</th>")
		for i = 2, #columns do
			local key = columns[i][1]
			local value = summary[key]
			if key == "warmup_ms" and summary.warmup_status == "failed" then
				add('<td class="error">' .. failed .. "</td>")
			elseif value and key:match("_rate$") then
				add("<td>" .. html(roundTo(value * 100, 1)) .. "%</td>")
			else
				add("<td>" .. html(value or "—") .. "</td>")
			end
		end
		add("</tr>")
	end
	add(
		"</tbody></table></div><p>"
			.. html(
				LOC(
					"$$$/StyleAI/MetadataBenchmark/Reading=Timings exclude warm-ups. P95 is the time within which 95% of measured calls finished. See summary.csv and comparison.csv for more detail."
				)
			)
			.. "</p>"
	)
	add('<h2 id="review">' .. review .. " · " .. #photoOrder .. "</h2>")
	add(
		"<p>"
			.. html(
				LOC(
					"$$$/StyleAI/MetadataBenchmark/ReviewHelp=Compare the descriptions and tags with the image. Automatic checks only measure output format and completeness."
				)
			)
			.. "</p>"
	)
	local fields = {
		{ "title", LOC("$$$/StyleAI/PluginInfoDialogSections/title=Title") },
		{ "caption", LOC("$$$/StyleAI/PluginInfoDialogSections/caption=Caption") },
		{ "alt_text", LOC("$$$/StyleAI/PluginInfoDialogSections/alttext=Alt Text") },
		{ "keywords", LOC("$$$/StyleAI/PluginInfoDialogSections/keywords=Keywords") },
	}
	for index, photoId in ipairs(photoOrder) do
		local photo = byPhoto[photoId]
		local filename = html(photo.filename or photoId)
		add(
			'<section id="photo-'
				.. index
				.. '"><figure><h3>'
				.. index
				.. " / "
				.. #photoOrder
				.. " · "
				.. filename
				.. "</h3><nav>"
		)
		if index > 1 then
			add(
				'<a href="#photo-'
					.. (index - 1)
					.. '">← '
					.. html(LOC("$$$/StyleAI/MetadataBenchmark/Previous=Previous"))
					.. "</a>"
			)
		end
		add('<a href="#top">' .. performance .. "</a>")
		if index < #photoOrder then
			add(
				'<a href="#photo-'
					.. (index + 1)
					.. '">'
					.. html(LOC("$$$/StyleAI/MetadataBenchmark/Next=Next"))
					.. " →</a>"
			)
		end
		add("</nav>")
		if self.thumbnails[photoId] then
			add(
				'<img loading="lazy" alt="'
					.. filename
					.. '" src="data:image/jpeg;base64,'
					.. self.thumbnails[photoId]
					.. '">'
			)
		elseif settings.include_thumbnails then
			add("<p>" .. html(LOC("$$$/StyleAI/MetadataBenchmark/NoThumbnail=Thumbnail unavailable")) .. "</p>")
		end
		add('</figure><div class="outputs">')
		for _, result in ipairs(photo.results) do
			local timing = result.timing or {}
			add("<article><h3>" .. html(result.provider) .. " · " .. html(result.model) .. "</h3>")
			if timing.benchmark_item_total_ms then
				add("<small>" .. html(timing.benchmark_item_total_ms) .. " ms</small>")
			end
			if (tonumber(result.retry_count) or 0) > 0 then
				add(
					"<small> · "
						.. html(LOC("$$$/StyleAI/MetadataBenchmark/Retries=Retries ^1", tostring(result.retry_count)))
						.. "</small>"
				)
			end
			if result.warning then
				add("<p>" .. html(result.warning) .. "</p>")
			end
			if result.status ~= "succeeded" then
				add('<p class="error">' .. failed .. " · " .. html(result.error) .. "</p>")
			else
				add("<dl>")
				for _, field in ipairs(fields) do
					local key = field[1]
					if settings["generate_" .. key] ~= false then
						add("<dt>" .. html(field[2]) .. "</dt><dd>")
						if key == "keywords" then
							local tags = flattenKeywords(result.keywords)
							if #tags == 0 then
								add(unavailable)
							end
							for _, tag in ipairs(tags) do
								add('<span class="tag">' .. html(tag) .. "</span>")
							end
						else
							local value = result[key]
							add(value and value ~= "" and html(value) or unavailable)
						end
						add("</dd>")
					end
				end
				add("</dl>")
			end
			add("</article>")
		end
		add("</div></section>")
	end
	add("</body></html>")
	return writeAll(self.htmlPath, table.concat(parts, "\n"), "w")
end

function Report.finalize(self, state, extraManifest)
	self.manifest.state = state
	self.manifest.completed_at = LrDate.currentTime()
	for key, value in pairs(extraManifest or {}) do
		self.manifest[key] = value
	end
	local proxiesByPhoto = {}
	local inputProxies = {}
	local proxyMismatches = {}
	for _, result in ipairs(self.results) do
		if result.warmup ~= true and type(result.proxy) == "table" then
			local prior = proxiesByPhoto[result.photo_id]
			if not prior then
				prior = {
					photo_id = result.photo_id,
					source_photo_id = result.source_photo_id,
					sha256 = result.proxy.sha256,
					byte_count = result.proxy.byte_count,
					width = result.proxy.width,
					height = result.proxy.height,
					format = result.proxy.format,
				}
				proxiesByPhoto[result.photo_id] = prior
				table.insert(inputProxies, prior)
			elseif prior.sha256 ~= result.proxy.sha256 or prior.byte_count ~= result.proxy.byte_count then
				table.insert(proxyMismatches, {
					photo_id = result.photo_id,
					expected_sha256 = prior.sha256,
					observed_sha256 = result.proxy.sha256,
				})
			end
		end
	end
	self.manifest.input_proxies = inputProxies
	self.manifest.proxy_consistency = #proxyMismatches == 0
	self.manifest.proxy_mismatches = proxyMismatches
	local summaries = summarize(self)
	local ok, err = writeComparison(self)
	if not ok then
		return false, err
	end
	ok, err = writeSummary(self, summaries)
	if not ok then
		return false, err
	end
	ok, err = writeHtml(self, summaries)
	if not ok then
		return false, err
	end
	return writeJsonAtomic(self.manifestPath, self.manifest)
end

return Report
