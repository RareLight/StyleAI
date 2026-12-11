from copy import deepcopy

import pytest

from services.policy_shoot_evaluation import evaluate_shoots
from test_policy_catalog_evaluation import _catalog_examples


def _data():
    data = _catalog_examples(56)
    manifest = {
        "photos": [
            dict(
                photo_id=row["photo_id"],
                source_id=row["photo_id"],
                shoot_id=f"shoot-{i // 14}",
                capture_time=100 + i * 60,
                starting_settings={"CameraProfile": "Adobe Color"},
                intent="color",
            )
            for i, row in enumerate(data)
        ]
    }
    return data, manifest


def test_chronological_shoot_candidates_and_stable_denominators():
    data, manifest = _data()
    del manifest["photos"][-1]["starting_settings"]
    report = evaluate_shoots(data, manifest)
    for candidate in report["candidates"].values():
        assert candidate["test"]["eligible"] == 14
        assert candidate["test"]["abstentions"]["unknown_starting_state"] == 1
        assert list(candidate["test_shoots"]) == ["shoot-3"]
        assert candidate["matched_admissions"]["eligible"] == 14
    reversed_manifest = {"photos": manifest["photos"][::-1]}
    replica = evaluate_shoots(data, reversed_manifest, candidates=["preset"])
    assert replica["manifest_fingerprint"] == report["manifest_fingerprint"]
    for result in (replica, report):
        result["candidates"]["preset"]["test"].pop("latency_ms_p50_p95")
    assert (
        replica["candidates"]["preset"]["test"]
        == report["candidates"]["preset"]["test"]
    )


@pytest.mark.parametrize("change", ["source", "duplicate", "burst", "overlap"])
def test_shoot_split_rejects_leakage(change):
    data, manifest = _data()
    items = manifest["photos"]
    if change == "source":
        items[-1]["source_id"] = items[0]["source_id"]
    elif change == "duplicate":
        items.append(deepcopy(items[0]))
    elif change == "burst":
        items[-1]["burst_id"] = items[0]["burst_id"] = "burst"
    else:
        items[-1]["capture_time"] = items[0]["capture_time"]
    with pytest.raises(ValueError):
        evaluate_shoots(data, manifest)


def test_frozen_abstentions_are_counted_without_changing_selection():
    data, manifest = _data()
    report = evaluate_shoots(data, manifest, candidates=["preset"])
    baseline = {
        key: report[key] for key in ("manifest_fingerprint", "training_fingerprint")
    }
    baseline.update(
        build="v2.7",
        predictions={
            row["photo_id"]: {"abstention_reason": "ambiguous_style"}
            for row in data[28:]
        },
    )
    repeat = evaluate_shoots(data, manifest, candidates=["preset"], frozen=baseline)
    metrics = repeat["candidates"]["frozen"]["test"]
    assert metrics["eligible"] == metrics["attempted"] == 14
    assert metrics["admitted"] == 0
    assert repeat["validation_selection"] == report["validation_selection"]
    baseline["training_fingerprint"] = "wrong"
    with pytest.raises(ValueError, match="different manifest or training set"):
        evaluate_shoots(data, manifest, candidates=["preset"], frozen=baseline)
