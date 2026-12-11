"""Exercise complete offline fits and inference at configurable embedding widths."""

import argparse
import json
import os
import platform
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def fixture(n, width, seed, stamps, extra_targets):
    rng = np.random.default_rng(seed)
    prototypes = rng.normal(size=(2, width))
    rows, manifest = [], []
    for i in range(n):
        group = i % 2
        light = float(rng.uniform(0.05, 0.95))
        photo = f"sample-{i}"
        embedding = prototypes[group] + rng.normal(0, 0.1, width)
        starts = {"CameraProfile": "Adobe Color", "HDREditMode": False}
        crop = (
            {"left": 0.07, "right": 0.94, "top": 0.1, "bottom": 0.97} if group else {}
        )
        target = {"exposure": 1 - light, "contrast": 5 + 20 * group, "crop": crop}
        extra = (
            "highlights",
            "shadows",
            "whites",
            "blacks",
            "texture",
            "clarity",
            "vibrance",
            "saturation",
        )
        target.update(
            {
                key: (j + 1) * (light - 0.5)
                for j, key in enumerate(extra[:extra_targets])
            }
        )
        metadata = {
            **stamps,
            "source_provenance": "raw_preview",
            "source_embedding_provenance": "raw_preview",
            "source_embedding_fingerprint": photo,
            "verified_raw_training_source": True,
            "camera_profile": "Adobe Color",
            "camera_model": "test",
            "camera_make": "test",
            "capture_time": 100 + i * 60,
            "exp_luminance_mean": light,
            "canonical_settings": json.dumps(target),
        }
        rows.append(
            {"photo_id": photo, "embedding": embedding.tolist(), "metadata": metadata}
        )
        manifest.append(
            {
                "photo_id": photo,
                "source_id": photo,
                "shoot_id": f"session-{min(i * 5 // n, 4)}",
                "capture_time": metadata["capture_time"],
                "starting_settings": starts,
                "intent": str(group),
            }
        )
    return rows, {"photos": manifest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=int, default=100)
    parser.add_argument("--width", type=int, default=1152)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--extra-targets",
        type=int,
        choices=range(9),
        default=0,
        help="Additional Develop sliders",
    )
    parser.add_argument(
        "--repeats", type=int, default=1, help="Repeat fits in the same process"
    )
    parser.add_argument(
        "--baseline-checkout",
        type=Path,
        help="Include a frozen local Git checkout in the comparison",
    )
    args = parser.parse_args()
    if args.examples < 25 or args.width < 1 or args.repeats < 1:
        parser.error("Need at least 25 examples, one feature, and one repetition")
    sys.argv = [sys.argv[0], "--db-path", ":memory:"]
    from services.source_embeddings import _METADATA_KEYS
    from services.policy_shoot_evaluation import evaluate_shoots

    rows, manifest = fixture(
        args.examples, args.width, args.seed, _METADATA_KEYS, args.extra_targets
    )
    runs = []
    for index in range(args.repeats):
        report = evaluate_shoots(
            rows, manifest, seed=args.seed, baseline_checkout=args.baseline_checkout
        )
        runs.append(
            {
                "iteration": index + 1,
                "process_warm": index > 0,
                "candidates": {
                    name: result["timings"]
                    for name, result in report["candidates"].items()
                    if "timings" in result
                },
            }
        )
    report["benchmark"] = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "examples": args.examples,
        "embedding_width": args.width,
        "extra_targets": args.extra_targets,
        "threads": {
            name: os.environ.get(name)
            for name in (
                "OPENBLAS_NUM_THREADS",
                "OMP_NUM_THREADS",
                "MKL_NUM_THREADS",
                "VECLIB_MAXIMUM_THREADS",
            )
        },
        "runs": runs,
    }
    if args.output:
        args.output.write_text(json.dumps(report, indent=2, allow_nan=False))
    for name, candidate in report["candidates"].items():
        print(
            name,
            candidate["test"]["admitted"],
            "/",
            candidate["test"]["eligible"],
            candidate["test"]["fidelity"]["normalized_rmse"],
            candidate.get("timings", {}),
        )


if __name__ == "__main__":
    main()
