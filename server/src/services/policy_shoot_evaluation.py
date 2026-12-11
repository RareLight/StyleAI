"""Offline forward-in-time evaluation of editing recipes on complete shoots."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
import pickle
import threading
from types import SimpleNamespace
import psutil
from time import perf_counter

import numpy as np

from . import policy_runtime as runtime
from .policy_catalog_evaluation import (
    _PredictionRow,
    _score_predictions,
    _target_scales,
)
from .policy_targets import (
    CROP_NEUTRAL,
    default_flat_target_value,
    flatten_absolute_target,
)
from .rendering_state import (
    fit_rendering_selector,
    rendering_state_from_settings,
    states_equal,
)

CANDIDATES = {
    "reference": {},
    "preset": {"median_only": True},
    "ridge_search": {"tune_ridge": True},
    "conditional_geometry": {"conditional_geometry": True},
    "tone_only": {"tone_weight": 1.0},
    "tone_combined": {"tone_weight": 0.5},
}


def suggest_manifest(raw_examples, gap_hours=4):
    """Suggest sessions for human correction; never derive a starting recipe from final edits."""
    rows = runtime._prepare_rows(raw_examples)

    def order(row):
        t = runtime._capture_time(row["metadata"])
        return (math.inf if t is None else t, row["photo_id"])

    photos, previous, shoot = [], None, 0
    for row in sorted(rows, key=order):
        t = runtime._capture_time(row["metadata"])
        if t is not None and (previous is None or t - previous > gap_hours * 3600):
            shoot += 1
        photos.append(
            {
                "photo_id": row["photo_id"],
                "source_id": row["metadata"]["source_embedding_fingerprint"],
                "shoot_id": f"shoot-{shoot:03d}" if t is not None else "unknown",
                "capture_time": t,
                "starting_settings": None,
            }
        )
        previous = t
    return {"photos": photos}


def _split(rows, manifest, holdouts):
    entries = manifest.get("photos")
    if not isinstance(entries, list) or not entries or holdouts < 1:
        raise ValueError("Supply photos and at least one held-out shoot")
    by_id = {}
    ownership = {}
    times = defaultdict(list)
    for item in entries:
        photo = item["photo_id"]
        shoot = item["shoot_id"]
        source = item["source_id"]
        if not all(isinstance(v, str) and v.strip() for v in (photo, shoot, source)):
            raise ValueError("Photo, source, and shoot IDs must be nonempty strings")
        if photo in by_id or ownership.setdefault(source, shoot) != shoot:
            raise ValueError("Duplicate photo or source assigned to multiple shoots")
        if (
            item.get("burst_id")
            and ownership.setdefault(("burst", item["burst_id"]), shoot) != shoot
        ):
            raise ValueError("A burst spans shoots")
        t = item.get("capture_time")
        if t is not None:
            if not isinstance(t, (int, float)) or not math.isfinite(t):
                raise ValueError("capture_time must be finite Unix seconds")
            times[shoot].append(t)
        by_id[photo] = item
    selected = []
    seen = set()
    for row in rows:
        photo = row["photo_id"]
        if photo not in by_id:
            continue
        if photo in seen:
            raise ValueError("Duplicate training photo")
        seen.add(photo)
        item = by_id[photo]
        stamp = row["metadata"]["source_embedding_fingerprint"]
        if (
            ownership.setdefault(("fingerprint", stamp), item["shoot_id"])
            != item["shoot_id"]
        ):
            raise ValueError("Copies of a verified source span shoots")
        if item.get("capture_time") is None:
            continue
        selected.append((item, row))
    # Exclude time-overlapping shoots: no train or validation frame may be later
    # than a frame in the following split.
    ordered = sorted(times, key=lambda shoot: (min(times[shoot]), shoot))
    if len(ordered) < holdouts + 2:
        raise ValueError(
            "Need earlier training shoots, a validation shoot and final holdouts"
        )
    validation = ordered[-holdouts - 1]
    splits = {
        s: (
            "test"
            if s in ordered[-holdouts:]
            else "validation"
            if s == validation
            else "train"
        )
        for s in ordered
    }
    for first, second in (("train", "validation"), ("validation", "test")):
        if max(max(times[s]) for s in ordered if splits[s] == first) >= min(
            min(times[s]) for s in ordered if splits[s] == second
        ):
            raise ValueError("Overlapping capture times across splits")
    by_split = defaultdict(list)
    recent = []
    for item, row in sorted(selected, key=lambda pair: pair[0]["capture_time"]):
        t = item["capture_time"]
        name = splits[item["shoot_id"]]
        recent = [(pt, group, vec) for pt, group, vec in recent if t - pt <= 10]
        if any(
            group != name and vec @ row["normalized_embedding"] >= 0.95
            for _, group, vec in recent
        ):
            raise ValueError("A temporal/visual burst spans evaluation splits")
        recent.append((t, name, row["normalized_embedding"]))
        by_split[name].append((item, row))
    if any(not by_split[name] for name in ("train", "validation", "test")):
        raise ValueError("Every split needs usable verified training records")
    return by_split, {
        "missing_capture_time": sum(i.get("capture_time") is None for i in entries),
        "unavailable_records": len(by_id.keys() - seen),
        "unlisted_verified_records": len(rows) - len(seen),
    }


def _training_samples(training):
    partitions = defaultdict(list)
    by_photo = {}
    for entry, row in training:
        row = dict(row)
        row["metadata"] = {
            **row["metadata"],
            "capture_time": entry["capture_time"],
            "rendering_state": row["rendering_state"],
        }
        row["partition_key"] = runtime.hard_partition_key(row["metadata"])
        partitions[row["partition_key"]].append(row)
        by_photo[row["photo_id"]] = entry
    samples = {}
    for key, group in sorted(partitions.items()):
        curated, w = runtime._curate_bursts(group)
        subset = runtime._bounded_group_sample(
            np.asarray([r["burst_group_id"] for r in curated])
        )
        curated, w = [curated[i] for i in subset], w[subset]
        for row in curated:
            row["validation_group"] = by_photo[row["photo_id"]]["shoot_id"]
        samples[key] = curated, w
    return samples, by_photo


def _fit(training, options, seed):
    samples, by_photo = _training_samples(training)
    artifacts, selector_rows, style_labels = {}, [], {}
    for key, (curated, w) in samples.items():
        if len(curated) < runtime.MIN_PARTITION_EXAMPLES:
            continue
        artifact = runtime._fit_partition(
            curated, w, generation_id="offline", seed=seed, **options
        )
        artifacts[key] = artifact
        for policy, members in zip(
            artifact.policy_ids, artifact.example_photo_ids, strict=True
        ):
            votes = Counter(
                by_photo[p]["intent"] for p in members if by_photo[p].get("intent")
            )
            if (
                votes
                and len([n for n in votes.values() if n == max(votes.values())]) == 1
            ):
                style_labels[policy] = votes.most_common(1)[0][0]
        selector_rows.extend(
            [{**r, "burst_group_id": r["validation_group"]} for r in curated]
        )
    return (
        artifacts,
        fit_rendering_selector(selector_rows, generation_id="offline"),
        _target_scales(samples),
        style_labels,
    )


def _known_partition(row, artifacts, scales):
    artifact = artifacts.get(
        runtime.hard_partition_key(
            {**row["metadata"], "rendering_state": row["rendering_state"]}
        )
    )
    if artifact is None:
        return None
    result = runtime.predict_partition_artifact(
        artifact,
        source=row["source"],
        metadata=row["metadata"],
        embedding=row["normalized_embedding"],
    )
    if result is None:
        return None
    keys = result.flat_target.keys() & scales.keys()
    return _PredictionRow(
        row["photo_id"],
        result.confidence,
        result.entropy,
        {k: row["flat_target"].get(k, default_flat_target_value(k)) for k in keys},
        {k: result.flat_target[k] for k in keys},
    )


def _apply_recipe(current, recipe):
    final = dict(current)
    for key, value in recipe.items():
        if isinstance(value, dict) and isinstance(current.get(key), dict):
            final[key] = _apply_recipe(current[key], value)
        else:
            final[key] = value
    return final


def _starting_metadata(row, start):
    # Remove final rendering labels; only a supplied starting state is observable.
    meta = dict(row["metadata"])
    for key in (
        "camera_profile",
        "is_hdr",
        "develop_settings",
        "canonical_settings",
        "rendering_state_json",
    ):
        meta.pop(key, None)
    state = rendering_state_from_settings(
        start,
        camera_make=meta.get("camera_make"),
        camera_model=meta.get("camera_model"),
    )
    meta.update(
        rendering_state=state,
        camera_profile=state["profile"]["display_name"],
        is_hdr=state["is_hdr"],
    )
    return meta


def _evaluate(frame, artifacts, selector, scales, labels, frozen=None, capture=False):
    records = []
    for item, row in frame:
        entry = {"id": row["photo_id"], "shoot": item["shoot_id"], "reason": None}
        records.append(entry)
        start = item.get("starting_settings")
        if not isinstance(start, dict):
            entry["reason"] = "unknown_starting_state"
            if frozen is None:
                entry["known_partition"] = _known_partition(row, artifacts, scales)
            continue
        meta = _starting_metadata(row, start)
        started = perf_counter()
        if frozen is not None:
            saved = frozen[row["photo_id"]]
            if saved.get("abstention_reason"):
                entry["reason"] = saved["abstention_reason"]
                continue
            result = SimpleNamespace(
                applied=saved["recipe"],
                confidence=saved["confidence"],
                entropy=saved["entropy"],
                policy_id=saved["policy_id"],
                rendering_intent={
                    "effective": saved["effective_state"],
                    "geometry_abstention_reason": saved.get(
                        "geometry_abstention_reason"
                    ),
                },
            )
        else:
            result = runtime.predict_with_artifacts(
                artifacts,
                selector,
                embedding=row["normalized_embedding"],
                metadata=meta,
                current_settings=start,
                profile_mode="auto",
                hdr_mode="auto",
                source_provenance="raw_preview",
            )
            entry["latency_ms"] = (perf_counter() - started) * 1000
        if result is None:
            entry["reason"] = (
                "missing_partition"
                if runtime.hard_partition_key(meta) not in artifacts
                else "ambiguous_style"
            )
            continue
        if capture:
            entry["snapshot"] = {
                "recipe": result.applied,
                "confidence": result.confidence,
                "entropy": result.entropy,
                "policy_id": result.policy_id,
                "effective_state": result.rendering_intent["effective"],
                "geometry_abstention_reason": result.rendering_intent.get(
                    "geometry_abstention_reason"
                ),
            }
        starting = runtime.training_service.normalize_develop_settings_for_style(start)
        final = _apply_recipe(starting, result.applied)
        predicted = flatten_absolute_target(final, include_applicability=True)
        # Lightroom keeps the starting values for controls omitted from a recipe.
        current = flatten_absolute_target(
            starting,
            include_applicability=True,
        )
        predicted = {
            k: predicted.get(k, current.get(k, default_flat_target_value(k)))
            for k in scales
        }
        actual = {
            k: row["flat_target"].get(k, default_flat_target_value(k)) for k in scales
        }
        entry["prediction"] = _PredictionRow(
            row["photo_id"], result.confidence, result.entropy, actual, predicted
        )
        entry["changed_existing_crop"] = current.get("crop_is_applied", 0) == 1 and any(
            abs(
                predicted.get("crop_" + key, neutral)
                - current.get("crop_" + key, neutral)
            )
            > 1e-4
            for key, neutral in CROP_NEUTRAL.items()
        )
        entry["crop_decision"] = (
            predicted.get("crop_is_applied", 0) >= 0.7,
            actual.get("crop_is_applied", 0) >= 0.7,
        )
        entry["rendering_match"] = states_equal(
            result.rendering_intent["effective"], row["rendering_state"]
        )
        entry["geometry_declined"] = bool(
            result.rendering_intent.get("geometry_abstention_reason")
        )
        if item.get("intent") and result.policy_id in labels:
            entry["intent_match"] = item["intent"] == labels[result.policy_id]
            entry["intent_pair"] = (item["intent"], labels[result.policy_id])
        crop = result.applied.get("crop", {})
        truth = row["canonical_target"].get("crop", {})
        if row["flat_target"].get("crop_is_applied") and all(
            k in truth for k in CROP_NEUTRAL
        ):
            bounds = {
                k: crop.get(k, current.get("crop_" + k, v))
                for k, v in CROP_NEUTRAL.items()
            }

            def area(rect):
                return max(0, rect["right"] - rect["left"]) * max(
                    0, rect["bottom"] - rect["top"]
                )

            intersect = {
                k: (max if k in ("left", "top") else min)(truth[k], bounds[k])
                for k in CROP_NEUTRAL
            }
            overlap = area(intersect)
            entry["crop_iou"] = overlap / max(
                area(truth) + area(bounds) - overlap, 1e-12
            )
    return records


def _summary(records, scales):
    admitted = [r for r in records if "prediction" in r]
    fidelity = _score_predictions(
        [r["prediction"] for r in admitted],
        scales=scales,
        catastrophic_error_threshold=0.5,
        include_photo_ids=False,
    )
    latencies = [r["latency_ms"] for r in records if "latency_ms" in r]
    labeled = [r["intent_match"] for r in admitted if "intent_match" in r]
    diagnostic = [
        r["known_partition"] for r in records if r.get("known_partition") is not None
    ]
    confusion = defaultdict(Counter)
    for r in admitted:
        if "intent_pair" in r:
            intended, assigned = r["intent_pair"]
            confusion[intended][assigned] += 1
    return {
        "known_partition_diagnostic": {
            "eligible": sum("known_partition" in r for r in records),
            "predicted": len(diagnostic),
            "fidelity": _score_predictions(
                diagnostic,
                scales=scales,
                catastrophic_error_threshold=0.5,
                include_photo_ids=False,
            ),
        },
        "intent_confusion": {name: dict(counts) for name, counts in confusion.items()},
        "wrong_rendering_state": sum(not r["rendering_match"] for r in admitted),
        "eligible": len(records),
        "attempted": sum(r["reason"] != "unknown_starting_state" for r in records),
        "latency_ms_p50_p95": np.percentile(latencies, [50, 95]).tolist()
        if latencies
        else [],
        "membership_precision": float(np.mean(labeled)) if labeled else None,
        "admitted": len(admitted),
        "coverage": len(admitted) / max(len(records), 1),
        "abstentions": dict(Counter(r["reason"] for r in records if r["reason"])),
        "rendering_matches": sum(r["rendering_match"] for r in admitted),
        "false_crops": sum(r["crop_decision"] == (True, False) for r in admitted),
        "changed_existing_crops": sum(r["changed_existing_crop"] for r in admitted),
        "missed_crops": sum(r["crop_decision"] == (False, True) for r in admitted),
        "declined_geometry": sum(r["geometry_declined"] for r in admitted),
        "labeled_assignments": sum("intent_match" in r for r in admitted),
        "wrong_look_assignments": sum(r.get("intent_match") is False for r in admitted),
        "crop_iou": [r["crop_iou"] for r in admitted if "crop_iou" in r],
        "fidelity": fidelity,
    }


def _training_fingerprint(training):
    digest = sha256()
    for _, row in sorted(training, key=lambda item: item[1]["photo_id"]):
        identity = [
            row["photo_id"],
            row["metadata"]["source_embedding_fingerprint"],
            row["canonical_target"],
            row["rendering_state"],
            row["categories"],
        ]
        digest.update(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        )
        digest.update(np.asarray(row["source"], dtype="<f8").tobytes())
    return digest.hexdigest()


def evaluate_shoots(
    raw_examples,
    manifest,
    *,
    holdouts=1,
    seed=17,
    candidates=tuple(CANDIDATES),
    frozen=None,
    capture_build=None,
    baseline_checkout=None,
):
    if not candidates or len(set(candidates)) != len(candidates):
        raise ValueError("Select distinct candidates for evaluation")
    rows = runtime._prepare_rows(raw_examples)
    frames, exclusions = _split(rows, manifest, holdouts)
    fingerprint = sha256(
        json.dumps(
            sorted(manifest["photos"], key=lambda item: item["photo_id"]),
            sort_keys=True,
        ).encode()
    ).hexdigest()
    report = {
        "schema_version": "styleai-shoot-evaluation-v1",
        "manifest_fingerprint": fingerprint,
        "training_fingerprint": _training_fingerprint(frames["train"]),
        "algorithm": runtime.POLICY_ALGORITHM_VERSION,
        "target_schema": runtime.TARGET_SCHEMA_VERSION,
        "seed": seed,
        "holdout_shoots": holdouts,
        "exclusions": exclusions,
        "candidates": {},
    }
    target_coverage = manifest.get("target_coverage", 0.5)
    if not isinstance(target_coverage, (float, int)) or not 0 < target_coverage <= 1:
        raise ValueError("target_coverage must be in (0, 1]")
    predictions = {}
    for name in candidates:
        opts = CANDIDATES[name]
        start = perf_counter()
        process = psutil.Process()
        rss = [process.memory_info().rss]
        stop = threading.Event()

        def sample_memory():
            while not stop.wait(0.05):
                rss[0] = max(rss[0], process.memory_info().rss)

        sampler = threading.Thread(target=sample_memory)
        sampler.start()
        try:
            artifacts, selector, scales, labels = _fit(frames["train"], opts, seed)
        finally:
            stop.set()
            sampler.join()
        timings = {
            "fit_seconds": perf_counter() - start,
            "sampled_process_peak_mib": max(rss[0], process.memory_info().rss) / 2**20,
            "serialized_bytes": len(pickle.dumps((artifacts, selector), protocol=5)),
        }
        start = perf_counter()
        records = {
            split: _evaluate(
                frames[split],
                artifacts,
                selector,
                scales,
                labels,
                capture=bool(capture_build) and name == "reference",
            )
            for split in ("validation", "test")
        }
        if capture_build and name == "reference":
            report["reference_snapshot"] = {
                "build": capture_build,
                "manifest_fingerprint": fingerprint,
                "training_fingerprint": report["training_fingerprint"],
                "intent_by_policy": labels,
                "predictions": {
                    r["id"]: r.get("snapshot", {"abstention_reason": r["reason"]})
                    for group in records.values()
                    for r in group
                },
            }
        timings["prediction_seconds"] = perf_counter() - start
        ordered_confidences = sorted(
            (
                r["prediction"].confidence
                for r in records["validation"]
                if "prediction" in r
            ),
            reverse=True,
        )
        needed = math.ceil(target_coverage * len(records["validation"]))
        threshold = (
            ordered_confidences[needed - 1]
            if len(ordered_confidences) >= needed
            else None
        )

        def at_threshold(split):
            return _summary(
                [
                    {
                        "id": r["id"],
                        "shoot": r["shoot"],
                        "reason": "below_calibrated_confidence",
                    }
                    if threshold is not None
                    and "prediction" in r
                    and r["prediction"].confidence < threshold
                    else r
                    for r in records[split]
                ],
                scales,
            )

        predictions[name] = records["test"]
        report["candidates"][name] = {
            "calibration": {
                "target_coverage": target_coverage,
                "minimum_confidence": threshold,
                "validation": at_threshold("validation"),
                "test": at_threshold("test"),
            },
            "options": opts,
            "timings": timings,
            "validation": _summary(records["validation"], scales),
            "test": _summary(records["test"], scales),
            "test_shoots": {
                shoot: _summary(
                    [r for r in records["test"] if r["shoot"] == shoot], scales
                )
                for shoot in sorted({r["shoot"] for r in records["test"]})
            },
            "estimator_selection": {
                key: art.validation["estimator_selection"]
                for key, art in artifacts.items()
            },
        }
    if baseline_checkout is not None:
        if frozen is not None:
            raise ValueError("Choose a baseline checkout or saved predictions")
        from .policy_frozen_reference import run_frozen_reference

        samples, _ = _training_samples(frames["train"])
        probes = [
            {
                "photo_id": r["photo_id"],
                "embedding": r["normalized_embedding"].tolist(),
                "start": item.get("starting_settings"),
                "metadata": _starting_metadata(r, item["starting_settings"])
                if isinstance(item.get("starting_settings"), dict)
                else {},
            }
            for split in ("validation", "test")
            for item, r in frames[split]
        ]
        frozen = run_frozen_reference(
            baseline_checkout, samples, frames["train"], probes, seed
        )
        frozen.update(
            manifest_fingerprint=fingerprint,
            training_fingerprint=report["training_fingerprint"],
        )
    if frozen is not None:
        if (
            frozen.get("manifest_fingerprint") != fingerprint
            or frozen.get("training_fingerprint") != report["training_fingerprint"]
        ):
            raise ValueError(
                "Frozen baseline belongs to a different manifest or training set"
            )
        expected = {
            r["photo_id"] for split in ("validation", "test") for _, r in frames[split]
        }
        if set(frozen["predictions"]) != expected or not frozen.get("build"):
            raise ValueError(
                "Frozen baseline must identify a build and account for all held-out photos"
            )
        results = {
            split: _evaluate(
                frames[split],
                {},
                None,
                scales,
                frozen.get("intent_by_policy", {}),
                frozen["predictions"],
            )
            for split in ("validation", "test")
        }
        predictions["frozen"] = results["test"]
        report["candidates"]["frozen"] = {
            "build": frozen["build"],
            "test_shoots": {
                shoot: _summary(
                    [r for r in results["test"] if r["shoot"] == shoot], scales
                )
                for shoot in sorted({r["shoot"] for r in results["test"]})
            },
            "test": _summary(results["test"], scales),
            "validation": _summary(results["validation"], scales),
        }
    # Preselect using the earlier validation shoot; held-out metrics never enter the decision.
    qualifying = {}
    for name in candidates:
        result = report["candidates"][name]
        validation = result["calibration"]["validation"]
        families = validation["fidelity"]["per_family"].values()
        if validation["coverage"] >= target_coverage and families:
            qualifying[name] = float(np.mean([f["normalized_rmse"] for f in families]))
    report["validation_selection"] = {
        "target_coverage": target_coverage,
        "selected": min(qualifying, key=qualifying.get) if qualifying else None,
    }
    admitted = [
        {r["id"] for r in records if "prediction" in r}
        for records in predictions.values()
    ]
    common = set.intersection(*admitted)
    n = min(map(len, admitted))
    for name, records in predictions.items():
        ranked = sorted(
            (r for r in records if "prediction" in r),
            key=lambda r: (-r["prediction"].confidence, r["id"]),
        )
        report["candidates"][name]["common_admissions"] = _summary(
            [r for r in ranked if r["id"] in common], scales
        )
        matched = _summary(ranked[:n], scales)
        matched["eligible"] = len(records)
        matched["coverage"] = n / max(len(records), 1)
        report["candidates"][name]["matched_admissions"] = matched
        report["candidates"][name]["risk_coverage"] = [
            {
                "coverage": count / len(records),
                "normalized_rmse": _summary(ranked[:count], scales)["fidelity"][
                    "normalized_rmse"
                ],
            }
            for count in sorted(
                {math.ceil(len(ranked) * fraction) for fraction in (0.25, 0.5, 0.75, 1)}
            )
        ]

    if "reference" in predictions:
        rng = np.random.default_rng(seed)
        for name, records in predictions.items():
            base = {r["id"]: r for r in predictions["reference"] if "prediction" in r}
            deltas = defaultdict(list)
            for row in records:
                if row["id"] not in base or "prediction" not in row:
                    continue
                score = _summary([row], scales)["fidelity"]["normalized_rmse"]
                baseline = _summary([base[row["id"]]], scales)["fidelity"][
                    "normalized_rmse"
                ]
                deltas[row["shoot"]].append(score - baseline)
            means = np.array([np.mean(x) for x in deltas.values()])
            report["candidates"][name]["paired_shoot_error_delta"] = {
                "shoots": len(means),
                "per_shoot": {key: float(np.mean(v)) for key, v in deltas.items()},
                "bootstrap_95_interval": np.quantile(
                    [rng.choice(means, len(means)).mean() for _ in range(1000)],
                    [0.025, 0.975],
                ).tolist()
                if len(means) >= 5
                else None,
            }
    return report
