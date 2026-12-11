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


def _fit(training, options, seed):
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
    artifacts, samples, selector_rows, style_labels = {}, {}, [], {}
    for key, group in sorted(partitions.items()):
        curated, w = runtime._curate_bursts(group)
        subset = runtime._bounded_group_sample(
            np.asarray([r["burst_group_id"] for r in curated])
        )
        curated, w = [curated[i] for i in subset], w[subset]
        samples[key] = curated, w
        if len(curated) < runtime.MIN_PARTITION_EXAMPLES:
            continue
        for row in curated:
            row["validation_group"] = by_photo[row["photo_id"]]["shoot_id"]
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


def _evaluate(frame, artifacts, selector, scales, labels, frozen=None):
    records = []
    for item, row in frame:
        entry = {"id": row["photo_id"], "shoot": item["shoot_id"], "reason": None}
        records.append(entry)
        start = item.get("starting_settings")
        if not isinstance(start, dict):
            entry["reason"] = "unknown_starting_state"
            continue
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
                rendering_intent={"effective": saved["effective_state"]},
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
        starting = runtime.training_service.normalize_develop_settings_for_style(start)
        final = {**starting, **result.applied}
        final["crop"] = {**starting.get("crop", {}), **result.applied.get("crop", {})}
        predicted = flatten_absolute_target(final, include_applicability=True)
        # Lightroom keeps the starting values for controls omitted from a recipe.
        current = flatten_absolute_target(
            runtime.training_service.normalize_develop_settings_for_style(start),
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
    return {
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
        "missed_crops": sum(r["crop_decision"] == (False, True) for r in admitted),
        "declined_geometry": sum(r["geometry_declined"] for r in admitted),
        "labeled_assignments": sum("intent_match" in r for r in admitted),
        "wrong_look_assignments": sum(r.get("intent_match") is False for r in admitted),
        "crop_iou": [r["crop_iou"] for r in admitted if "crop_iou" in r],
        "fidelity": fidelity,
    }


def evaluate_shoots(
    raw_examples,
    manifest,
    *,
    holdouts=1,
    seed=17,
    candidates=tuple(CANDIDATES),
    frozen=None,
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
        "training_fingerprint": sha256(
            json.dumps(
                sorted(
                    [
                        (
                            row["photo_id"],
                            row["metadata"]["source_embedding_fingerprint"],
                            row["flat_target"],
                            row["source"].tolist(),
                            row["partition_key"],
                        )
                        for _, row in frames["train"]
                    ]
                ),
                sort_keys=True,
            ).encode()
        ).hexdigest(),
        "algorithm": runtime.POLICY_ALGORITHM_VERSION,
        "target_schema": runtime.TARGET_SCHEMA_VERSION,
        "seed": seed,
        "holdout_shoots": holdouts,
        "exclusions": exclusions,
        "candidates": {},
    }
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
            split: _evaluate(frames[split], artifacts, selector, scales, labels)
            for split in ("validation", "test")
        }
        timings["prediction_seconds"] = perf_counter() - start
        predictions[name] = records["test"]
        report["candidates"][name] = {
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
            "test": _summary(results["test"], scales),
            "validation": _summary(results["validation"], scales),
        }
    # Preselect using the earlier validation shoot; held-out metrics never enter the decision.
    target_coverage = manifest.get("target_coverage", 0.5)
    if not isinstance(target_coverage, (float, int)) or not 0 < target_coverage <= 1:
        raise ValueError("target_coverage must be in (0, 1]")
    qualifying = {}
    for name in candidates:
        result = report["candidates"][name]
        validation = result["validation"]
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
