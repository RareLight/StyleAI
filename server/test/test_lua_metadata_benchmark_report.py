"""Exercise the real Lua report writer with synthetic local model results."""

import base64
import csv
import io
import json
from pathlib import Path
import shutil
import subprocess

from PIL import Image
import pytest


PLUGIN = Path(__file__).resolve().parents[2] / "plugin" / "StyleAI.lrdevplugin"
LUA = shutil.which("lua")
pytestmark = pytest.mark.skipif(not LUA, reason="lua interpreter unavailable")

SDK = """
JSON = require("JSON")
local Report = require("MetadataBenchmarkReport")
function LOC(string) return string:match("=(.*)") end
LrTasks = {pcall = pcall}
LrDate = {currentTime = os.time}
LrPathUtils = {child = function(dir, name) return dir .. "/" .. name end}
-- Simulate Lightroom without LrFileUtils.move.
LrFileUtils = {
    exists = function(path)
        if path == "." then return true end
        local file = io.open(path)
        if file then file:close() return true end
    end,
    createAllDirectories = error,
    copy = function(source, destination)
        local input = assert(io.open(source))
        local output = assert(io.open(destination, "w"))
        assert(output:write(input:read("*a")))
        input:close()
        output:close()
    end,
    delete = os.remove,
}
"""


def _run_lua(tmp_path, body, inputs=None):
    subprocess.run(
        [
            LUA,
            "-e",
            f"package.path = {str(PLUGIN / '?.lua')!r} .. ';' .. package.path\n"
            + SDK
            + body,
        ],
        check=True,
        input=json.dumps(inputs),
        text=True,
        cwd=tmp_path,
        timeout=10,
    )


def _jpeg(color):
    output = io.BytesIO()
    Image.new("RGB", (12, 8), color).save(output, format="JPEG")
    return base64.b64encode(output.getvalue()).decode("ascii")


@pytest.mark.parametrize("thumbnails", [True, False])
def test_local_photo_review_and_sparse_csv(tmp_path, thumbnails):
    red, blue = _jpeg("red"), _jpeg("blue")
    script = r"""
LrFileUtils.move = os.rename
local inputs = JSON:decode(io.read("*a"))
local report = assert(Report.new(".", {
    collection_name = "A & B",
    settings = {include_thumbnails = inputs.enabled, generate_keywords = true},
}))
local function append(id, model, thumbnail, warmup, failure)
    assert(Report.append(report, {
        photo_id = id, filename = 'same<name>".jpg', provider = "local", model = model,
        warmup = warmup, thumbnail_jpeg = thumbnail, error = failure,
        caption = warmup and "warm-up only" or id .. "<script>alert(1)</script>",
        keywords = {animals = {{name = "Dog & cat"}, "Pet"}},
        title = "Portrait", alt_text = "Two pets", timing = {benchmark_item_total_ms = warmup and 999 or 75},
        contract_metrics = {caption_alt_text_excessive_overlap = false},
    }))
end
append("warm", "one", inputs.blue, true)
append("first", "one", inputs.red)
append("second", "one", inputs.blue)
append("first", "two", nil)
append("second", "two", nil, false, "Error <test>")
append("third", "two", '/9j/abc" onerror="bad')
assert(Report.finalize(report, "partial"))
"""
    _run_lua(tmp_path, script, {"enabled": thumbnails, "red": red, "blue": blue})
    review = (tmp_path / "report.html").read_text()
    assert "Partial results" in review and "warm-up only" not in review
    assert "same&lt;name&gt;&quot;.jpg" in review and "<script>" not in review
    assert "Error &lt;test&gt;" in review and "onerror" not in review
    assert "Dog &amp; cat" in review and "Two pets" in review and "Portrait" in review
    _, first, second, third = review.split('<section id="photo-')
    assert first.count("first&lt;script&gt;") == 2
    assert first.count("<article>") == second.count("<article>") == 2
    assert "second&lt;script&gt;" in second
    if thumbnails:
        assert review.count("data:image/jpeg;base64,") == 2
        assert red in first and blue in second and "Thumbnail unavailable" in third
    else:
        assert "<img " not in review and "Thumbnail unavailable" not in review
    for filename in ("manifest.json", "results.jsonl", "comparison.csv", "summary.csv"):
        text = (tmp_path / filename).read_text()
        assert red not in text and blue not in text and "thumbnail_jpeg" not in text
    with (tmp_path / "comparison.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 6
    assert rows[1]["caption"] == "first<script>alert(1)</script>"
    assert float(rows[1]["total_ms"]) == 75
    assert rows[1]["caption_alt_text_excessive_overlap"] == "false"
    with (tmp_path / "summary.csv").open(newline="") as stream:
        one, two = csv.DictReader(stream)
    assert one["success_count"] == "2" and float(one["median_ms"]) == 75
    assert float(one["warmup_ms"]) == 999 and two["failure_count"] == "1"


@pytest.mark.parametrize("method", ["copy", "delete"])
def test_report_rejects_missing_file_support_before_writing(tmp_path, method):
    _run_lua(
        tmp_path,
        f"""
LrFileUtils.{method} = nil
local report, err = Report.new(".", {{}})
assert(not report and err:find("LrFileUtils.{method}", 1, true), err)
""",
    )
    assert not list(tmp_path.iterdir())


def test_report_surfaces_sdk_copy_exception(tmp_path):
    _run_lua(
        tmp_path,
        """
LrFileUtils.copy = function() error("copy failed") end
local report, err = Report.new(".", {})
assert(not report and err:find("copy failed", 1, true), err)
""",
    )
    assert not (tmp_path / "manifest.json").exists()


@pytest.mark.parametrize("second_hash", ["original", "changed"])
def test_report_proxy_consistency_and_measured_rates(tmp_path, second_hash):
    _run_lua(
        tmp_path,
        f"local secondHash = '{second_hash}'\n"
        """
local report = assert(Report.new(".", {
    report_writer_version = Report.IMPLEMENTATION_VERSION,
    settings = {generate_keywords = true},
}))
local function append(id, model, hash, compliant)
    assert(Report.append(report, {
        photo_id = id, provider = "local", model = model,
        proxy = {sha256 = hash, byte_count = 200},
        timing = {benchmark_item_total_ms = 1999.7, tokens_per_second = 8.36},
        inference = {lmstudio_sdk_version = "fixture", total_draft_tokens = 4, accepted_draft_tokens = 3},
        contract_metrics = {keyword_limit_compliant = compliant},
    }))
end
append("p1", "first", "original", true)
append("p2", "first", "other", false)
append("p1", "second", secondHash, true)
for i = 1, 2 do
    assert(Report.append(report, {
        provider = "local", model = "second", error = "missing ID",
        inference = {failure_category = "invalid_response"}
    }))
end
assert(Report.finalize(report, "partial"))
""",
    )

    assert not (tmp_path / "manifest.json.tmp").exists()
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["report_writer_version"] >= 9
    assert manifest["completed_results"] == 5
    assert manifest["proxy_consistency"] is (second_hash == "original")
    assert [row["photo_id"] for row in manifest["input_proxies"]] == ["p1", "p2"]
    if second_hash == "original":
        assert not manifest["proxy_mismatches"]
    else:
        assert manifest["proxy_mismatches"] == [
            {
                "photo_id": "p1",
                "expected_sha256": "original",
                "observed_sha256": "changed",
            }
        ]
    rows = [
        json.loads(line)
        for line in (tmp_path / "results.jsonl").read_text().splitlines()
    ]
    assert rows[0]["timing"] == {
        "benchmark_item_total_ms": 2000,
        "tokens_per_second": 8.4,
    }
    assert len({row["photo_id"] for row in rows[-2:]}) == 2
    assert all(
        row["photo_id"].startswith("missing-photo-id-") and row["warning"]
        for row in rows[-2:]
    )
    with (tmp_path / "comparison.csv").open(newline="") as stream:
        comparison = list(csv.DictReader(stream))
    assert comparison[-1]["failure_category"] == "invalid_response"
    assert comparison[0]["lmstudio_sdk_version"] == "fixture"
    assert "draft_model_requested" not in comparison[0]
    with (tmp_path / "summary.csv").open(newline="") as stream:
        summaries = {row["model"]: row for row in csv.DictReader(stream)}
    first = summaries["first"]
    assert first["lmstudio_sdk_version"] == "fixture"
    assert summaries["second"]["failure_category"] == "invalid_response"
    assert "draft_model_requested" not in first
    assert float(first["draft_acceptance_rate"]) == 0.75
    assert float(first["keyword_limit_compliance_rate"]) == 0.5
    assert float(first["photos_per_minute"]) == 30
    assert float(first["images_per_second"]) == 0.5
    assert float(first["seconds_per_image"]) == 2
    assert float(first["photos_per_hour"]) == 1800
    assert float(first["projected_1000_photos_hours"]) == 0.6
