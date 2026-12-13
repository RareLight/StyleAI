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


def _jpeg(color):
    output = io.BytesIO()
    Image.new("RGB", (12, 8), color).save(output, format="JPEG")
    return base64.b64encode(output.getvalue()).decode("ascii")


@pytest.mark.skipif(not LUA, reason="lua interpreter unavailable")
@pytest.mark.parametrize("thumbnails", [True, False])
def test_local_photo_review_and_sparse_csv(tmp_path, thumbnails):
    red, blue = _jpeg("red"), _jpeg("blue")
    script = r"""
JSON = require("JSON")
local Report = require("MetadataBenchmarkReport")
function LOC(string) return string:match("=(.*)") end
LrTasks = {pcall = pcall}
LrDate = {currentTime = os.time}
LrPathUtils = {child = function(dir, name) return dir .. "/" .. name end}
LrFileUtils = {
    exists = function(path)
        if path == "." then return true end
        local handle = io.open(path)
        if handle then handle:close() return true end
    end,
    createAllDirectories = error, move = os.rename, copy = error, delete = os.remove,
}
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
    subprocess.run(
        [
            LUA,
            "-e",
            f"package.path = {str(PLUGIN / '?.lua')!r} .. ';' .. package.path\n"
            + script,
        ],
        check=True,
        input=json.dumps({"enabled": thumbnails, "red": red, "blue": blue}),
        text=True,
        cwd=tmp_path,
    )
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
