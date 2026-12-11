"""Exercise complete offline fits and inference at configurable embedding widths."""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def fixture(n, width, seed, stamps):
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
            "canonical_settings": json.dumps(
                {"exposure": 1 - light, "contrast": 5 + 20 * group, "crop": crop}
            ),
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
    args = parser.parse_args()
    if args.examples < 25 or args.width < 1:
        parser.error("Need at least 25 examples and one feature")
    sys.argv = [sys.argv[0], "--db-path", ":memory:"]
    from services.source_embeddings import _METADATA_KEYS
    from services.policy_shoot_evaluation import evaluate_shoots

    rows, manifest = fixture(args.examples, args.width, args.seed, _METADATA_KEYS)
    report = evaluate_shoots(rows, manifest, seed=args.seed)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2, allow_nan=False))
    for name, candidate in report["candidates"].items():
        print(
            name,
            candidate["test"]["admitted"],
            "/",
            candidate["test"]["eligible"],
            candidate["test"]["fidelity"]["normalized_rmse"],
            candidate["timings"],
        )


if __name__ == "__main__":
    main()
