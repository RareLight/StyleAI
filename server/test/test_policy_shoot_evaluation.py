from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from services import policy_frozen_reference, policy_runtime
from services.policy_shoot_evaluation import evaluate_shoots
from test_policy_catalog_evaluation import _catalog_examples
from test_policy_runtime import policy_database as policy_database


def _data():
    data = _catalog_examples(56)
    for i, row in enumerate(data):
        row["embedding"] = data[i % 12]["embedding"]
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
        assert candidate["test"]["known_partition_diagnostic"]["eligible"] == 1
        assert candidate["calibration"]["test"]["eligible"] == 14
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


def test_final_edit_cannot_change_validation_or_training_scales():
    import json

    rows, manifest = _data()
    before = evaluate_shoots(rows, manifest, candidates=["preset"])
    settings = json.loads(rows[-1]["metadata"]["canonical_settings"])
    settings["exposure"] = 9.0
    rows[-1]["metadata"]["canonical_settings"] = json.dumps(settings)
    after = evaluate_shoots(rows, manifest, candidates=["preset"])
    assert before["training_fingerprint"] == after["training_fingerprint"]
    assert before["validation_selection"] == after["validation_selection"]
    for report in (before, after):
        result = report["candidates"]["preset"]
        assert (
            result["test"]["fidelity"]["per_target"]["exposure"]["normalization_scale"]
            == result["validation"]["fidelity"]["per_target"]["exposure"][
                "normalization_scale"
            ]
        )
    assert (
        before["candidates"]["preset"]["test"]["fidelity"]
        != after["candidates"]["preset"]["test"]["fidelity"]
    )


def test_recipe_preserves_starting_nested_adjustments():
    from services.policy_shoot_evaluation import _apply_recipe

    start = {"hsl": {"red": {"hue": 1, "saturation": 2}, "blue": {"hue": 3}}}
    assert _apply_recipe(start, {"hsl": {"red": {"hue": 7}}}) == {
        "hsl": {"red": {"hue": 7, "saturation": 2}, "blue": {"hue": 3}}
    }
    assert start["hsl"]["red"]["hue"] == 1


def test_tuning_can_cancel_between_candidates():
    import numpy as np
    from services.policy_runtime import _cross_validated_estimator

    rng = np.random.default_rng(7)
    checks = iter([False, True])

    def check_canceled():
        if next(checks):
            raise InterruptedError("canceled")

    with pytest.raises(InterruptedError, match="canceled"):
        _cross_validated_estimator(
            rng.normal(size=(24, 5)),
            rng.normal(size=(24, 4)),
            np.arange(24) % 3,
            np.ones(24),
            tune_ridge=True,
            check_canceled=check_canceled,
        )


def test_snapshot_replays_same_recipes_and_geometry():
    rows, manifest = _data()
    initial = evaluate_shoots(
        rows, manifest, candidates=["reference"], capture_build="test-build"
    )
    result = evaluate_shoots(
        rows, manifest, candidates=["preset"], frozen=initial["reference_snapshot"]
    )
    reference = initial["candidates"]["reference"]["test"]
    replay = result["candidates"]["frozen"]["test"]
    assert reference["admitted"] > 0
    assert reference["fidelity"] == replay["fidelity"]
    assert reference["coverage"] == replay["coverage"]
    assert reference["intent_confusion"] == replay["intent_confusion"]


@pytest.fixture
def baseline_checkout(tmp_path, monkeypatch):
    # Keep Git entirely inside the fixture, including when run from a Git hook.
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    checkout = tmp_path / "baseline"
    source = Path(policy_runtime.__file__).resolve().parents[1]
    for module in source.rglob("*.py"):
        destination = checkout / "server" / "src" / module.relative_to(source)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(module, destination)

    # Make accidental imports from the parent checkout observable.
    with (checkout / "server/src/services/policy_runtime.py").open("a") as module:
        module.write(
            "\nfrom pathlib import Path\nPath(__file__).resolve().parents[3].joinpath('imported').touch()\n"
        )

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=checkout, text=True).strip()

    git("init", "--quiet", "--template=")
    git("add", "server/src")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "Synthetic evaluation reference",
    )
    return checkout, git("rev-parse", "HEAD")


def test_frozen_reference_rejects_missing_backend(tmp_path):
    with pytest.raises(ValueError, match="editing-policy backend"):
        policy_frozen_reference.run_frozen_reference(tmp_path, {}, [], [], 17)


def test_frozen_reference_rejects_dirty_backend(baseline_checkout):
    checkout, _ = baseline_checkout
    (checkout / "server/src/services/policy_runtime.py").write_text("# changed")
    with pytest.raises(ValueError, match="baseline source changes"):
        policy_frozen_reference.run_frozen_reference(checkout, {}, [], [], 17)


@pytest.mark.extended
def test_frozen_reference_child_predicts_held_out_photos_without_publication(
    baseline_checkout, policy_database, mocker
):
    checkout, commit = baseline_checkout
    rows, manifest = _data()
    mocker.patch.object(
        policy_runtime.training_service,
        "iter_training_examples_with_embeddings",
        return_value=rows[:12],
    )
    active = policy_runtime.rebuild_active_generation()["generation_id"]
    models = policy_database / policy_runtime.MODEL_DIRECTORY_NAME

    def snapshot():
        return {p: p.read_bytes() for p in models.rglob("*.joblib")}

    before = snapshot()
    assert before
    run = mocker.spy(policy_frozen_reference, "run_frozen_reference")
    del manifest["photos"][-1]["starting_settings"]
    report = evaluate_shoots(
        rows, manifest, candidates=["preset"], baseline_checkout=checkout
    )
    frozen = report["candidates"]["frozen"]
    assert (checkout / "imported").is_file()
    assert frozen["build"] == commit
    predictions = run.spy_return["predictions"]
    assert set(predictions) == {row["photo_id"] for row in rows[28:]}
    assert predictions[rows[-1]["photo_id"]] == {
        "abstention_reason": "unknown_starting_state"
    }
    for split in ("validation", "test"):
        assert frozen[split]["eligible"] == 14
        assert frozen[split]["admitted"] > 0
    policy_runtime.invalidate_runtime_cache()
    assert policy_runtime.active_generation_id() == active
    assert snapshot() == before
