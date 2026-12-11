"""Evaluate production editing policies on held-out local catalog examples."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import platform
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run burst-safe cross-validation against local StyleAI training "
            "examples without replacing the active model generation."
        )
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        required=True,
        help="Catalog-local styleai.db directory.",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--folds", type=int, default=3)
    parser.add_argument(
        "--max-examples-per-partition",
        type=int,
        help="Bounded validation sample size (defaults to the production value).",
    )
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument(
        "--catastrophic-error-threshold",
        type=float,
        help="Normalized error threshold (defaults to the production value).",
    )
    parser.add_argument(
        "--include-photo-ids",
        action="store_true",
        help="Include local photo IDs for the 20 worst predicted examples.",
    )
    parser.add_argument(
        "--shoot-manifest",
        type=Path,
        help="Local JSON manifest for chronological whole-shoot comparisons",
    )
    parser.add_argument("--holdout-shoots", type=int, default=1)
    parser.add_argument(
        "--suggest-shoots",
        type=Path,
        help="Write a draft shoot manifest to a new file and exit",
    )
    parser.add_argument(
        "--frozen-report",
        type=Path,
        help="Optional fixed baseline recipes from the same training set and split",
    )
    parser.add_argument(
        "--save-reference",
        type=Path,
        help="Save local per-photo reference recipes for a future comparison",
    )
    parser.add_argument(
        "--build-id", help="Exact build or commit that generated the reference"
    )
    parser.add_argument(
        "--baseline-checkout",
        type=Path,
        help="Fit and score the editing-policy reference in a separate local StyleAI Git checkout",
    )
    args = parser.parse_args()
    if args.frozen_report and args.baseline_checkout:
        parser.error("Select either --baseline-checkout or --frozen-report")
    if (
        args.save_reference or args.frozen_report or args.baseline_checkout
    ) and not args.shoot_manifest:
        parser.error("Snapshot options require --shoot-manifest")
    if bool(args.save_reference) != bool(args.build_id):
        parser.error("Use --save-reference together with --build-id")

    database_path = args.db_path.expanduser().resolve()
    if not database_path.is_dir():
        parser.error(f"database directory does not exist: {database_path}")
    original_argv = sys.argv
    try:
        # Bind config to this catalog, but do not let the server parser consume
        # this analysis command's evaluation-specific arguments.
        sys.argv = [original_argv[0], "--db-path", str(database_path)]
        from services import training
        from services.policy_catalog_evaluation import (
            DEFAULT_CATASTROPHIC_ERROR_THRESHOLD,
            DEFAULT_MAX_EXAMPLES_PER_PARTITION,
            evaluate_catalog_training_examples,
        )
    finally:
        sys.argv = original_argv
    raw_examples = training.list_training_examples_with_embeddings()
    if args.suggest_shoots:
        from services.policy_shoot_evaluation import suggest_manifest

        with args.suggest_shoots.open("x", encoding="utf-8") as out:
            json.dump(suggest_manifest(raw_examples), out, indent=2)
        return 0
    if args.shoot_manifest:
        from services.policy_shoot_evaluation import evaluate_shoots

        manifest = json.loads(args.shoot_manifest.read_text(encoding="utf-8"))
        report = evaluate_shoots(
            raw_examples,
            manifest,
            holdouts=args.holdout_shoots,
            seed=args.seed,
            capture_build=args.build_id,
            baseline_checkout=args.baseline_checkout,
            frozen=json.loads(args.frozen_report.read_text())
            if args.frozen_report
            else None,
        )
        output = (
            args.output
            or database_path
            / "evaluation_reports"
            / f"shoots-{report['manifest_fingerprint'][:12]}.json"
        )
        if args.save_reference:
            if output.resolve() == args.save_reference.resolve():
                parser.error(
                    "Use separate files for aggregate results and per-photo recipes"
                )
            _atomic_json(args.save_reference, report.pop("reference_snapshot"))
        _atomic_json(output, report)
        print(f"Shoot evaluation report: {output}")
        return 0
    report = evaluate_catalog_training_examples(
        raw_examples,
        requested_folds=args.folds,
        maximum_examples_per_partition=(
            args.max_examples_per_partition
            if args.max_examples_per_partition is not None
            else DEFAULT_MAX_EXAMPLES_PER_PARTITION
        ),
        seed=args.seed,
        catastrophic_error_threshold=(
            args.catastrophic_error_threshold
            if args.catastrophic_error_threshold is not None
            else DEFAULT_CATASTROPHIC_ERROR_THRESHOLD
        ),
        include_photo_ids=args.include_photo_ids,
    )
    report["generated_at_utc"] = datetime.now(UTC).isoformat()
    report["system"] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }
    output = args.output
    if output is None:
        output = (
            database_path
            / "evaluation_reports"
            / f"catalog-policy-{report['dataset_fingerprint'][:12]}.json"
        )
    else:
        output = output.expanduser().resolve()
    _atomic_json(output, report)

    fidelity = report["fidelity"]
    selective = report["selective_prediction"]
    print(f"Evaluation report: {output}")
    print(f"Dataset fingerprint: {report['dataset_fingerprint']}")
    print(
        "Coverage: "
        f"{selective['predicted_examples']}/{selective['evaluated_examples']} "
        f"({(selective['coverage'] or 0.0):.1%})"
    )
    normalized_rmse = fidelity["normalized_rmse"]
    print(
        "Normalized RMSE: "
        + (f"{normalized_rmse:.6f}" if normalized_rmse is not None else "n/a")
    )
    print(f"Catastrophic outliers: {fidelity['outliers']['count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
