"""Fit a comparison build in its own interpreter using identical offline training rows."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def run_frozen_reference(checkout, samples, training, probes, seed):
    checkout = Path(checkout).resolve()
    src = checkout / "server" / "src"
    if not (src / "services" / "policy_runtime.py").is_file():
        raise ValueError(
            "A baseline checkout must contain the StyleAI editing-policy backend"
        )
    build = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if subprocess.check_output(
        ["git", "-C", str(checkout), "status", "--porcelain", "--", "server/src"]
    ):
        raise ValueError(
            "Commit or restore baseline source changes to identify the exact build"
        )
    intent = {row["photo_id"]: item.get("intent") for item, row in training}
    partitions = [
        [
            {
                "photo_id": r["photo_id"],
                "metadata": r["metadata"],
                "embedding": r["normalized_embedding"].tolist(),
                "burst": r["burst_group_id"],
                "weight": float(w),
                "intent": intent[r["photo_id"]],
                "shoot": r["validation_group"],
            }
            for r, w in zip(rows, weights, strict=True)
        ]
        for rows, weights in samples.values()
        if rows
    ]
    with TemporaryDirectory(prefix="styleai-baseline-") as tmp:
        request = Path(tmp) / "request.json"
        out = Path(tmp) / "result.json"
        request.write_text(
            json.dumps({"partitions": partitions, "probes": probes, "seed": seed})
        )
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                str(src),
                str(request),
                str(out),
            ],
            cwd=tmp,
            check=True,
        )
        result = json.loads(out.read_text())
    result["build"] = build
    return result


def _worker():
    import numpy as np
    from unittest.mock import patch

    src, request, out = sys.argv[1:]
    sys.path.insert(0, src)
    sys.argv = [sys.argv[0], "--db-path", str(Path(out).parent)]
    from services import policy_runtime as engine
    from services.rendering_state import fit_rendering_selector

    data = json.loads(Path(request).read_text())
    artifacts, selector_rows, labels = {}, [], {}
    for partition in data["partitions"]:
        rows = engine._prepare_rows(partition)
        if len(rows) != len(partition):
            raise ValueError("Baseline rejected training rows used by the candidate")
        if len(rows) < engine.MIN_PARTITION_EXAMPLES:
            continue
        for row, sample in zip(rows, partition, strict=True):
            row["burst_group_id"] = sample["burst"]
            row["validation_group"] = sample["shoot"]
        key = rows[0]["partition_key"]
        artifact = engine._fit_partition(
            rows,
            np.asarray([x["weight"] for x in partition]),
            generation_id="offline",
            seed=data["seed"],
        )
        artifacts[key] = artifact
        selector_rows.extend(
            [{**r, "burst_group_id": r["validation_group"]} for r in rows]
        )
        intents = {x["photo_id"]: x["intent"] for x in partition}
        for policy, members in zip(
            artifact.policy_ids, artifact.example_photo_ids, strict=True
        ):
            votes = Counter(intents[p] for p in members if intents[p]).most_common(2)
            if votes and (len(votes) == 1 or votes[0][1] > votes[1][1]):
                labels[policy] = votes[0][0]
    selector = fit_rendering_selector(selector_rows, generation_id="offline")
    predictions = {}
    # Bind only storage access. The historical build performs its own feature
    # construction, assignment, prediction, validation and interpolation.
    with (
        patch.object(engine, "_load_active_artifacts", return_value=artifacts),
        patch.object(
            engine, "_load_generation_rendering_selector", return_value=selector
        ),
        patch.object(engine, "_custom_policy_names", return_value={}),
    ):
        for p in data["probes"]:
            if not isinstance(p["start"], dict):
                predictions[p["photo_id"]] = {
                    "abstention_reason": "unknown_starting_state"
                }
                continue
            try:
                result = engine.predict_absolute_edit(
                    embedding=p["embedding"],
                    metadata=p["metadata"],
                    current_settings=p["start"],
                    profile_mode="auto",
                    hdr_mode="auto",
                    source_provenance="raw_preview",
                )
            except ValueError:
                predictions[p["photo_id"]] = {
                    "abstention_reason": "invalid_baseline_recipe"
                }
                continue
            if result is None:
                predictions[p["photo_id"]] = {
                    "abstention_reason": "missing_partition"
                    if engine.hard_partition_key(p["metadata"]) not in artifacts
                    else "ambiguous_style"
                }
            else:
                predictions[p["photo_id"]] = {
                    "recipe": result.applied,
                    "policy_id": result.policy_id,
                    "confidence": result.confidence,
                    "entropy": result.entropy,
                    "effective_state": result.rendering_intent["effective"],
                    "geometry_abstention_reason": result.rendering_intent.get(
                        "geometry_abstention_reason"
                    ),
                }
    Path(out).write_text(
        json.dumps(
            {"intent_by_policy": labels, "predictions": predictions}, allow_nan=False
        )
    )


if __name__ == "__main__":
    _worker()
