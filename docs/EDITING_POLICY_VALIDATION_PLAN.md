# Editing policy training and inference validation plan

Implementation and validation record, updated 2026-12-11. The baseline is `5dc06e8` on `local-runtimes`, with algorithm `editing-policy-v2.7` and target schema `policy-target-v4`. The question for a release is whether the photographer keeps more edits, with less correction, on a later shoot. Treat each candidate below as a separate change so we can attribute gains and roll back a losing candidate.

## 1. Correct crop targets first

- [x] In `services/policy_targets.py`, define a single neutral crop rectangle. Left and top are 0, right and bottom are 1, angle is 0. Use it when flattening applicability, filling absent coordinates in a dense training row, and interpolating from an absent current crop. Both the production partition fit and catalog evaluator call `default_flat_target_value`.
- [ ] Preserve the difference between “crop off” and missing evidence when the source can identify missing data. Keep rotation independent. After interpolation, verify the actual recipe has ordered edges within Lightroom bounds. If a predicted rectangle is invalid, omit that geometry, preserve the other valid edits, and record the reason. Keep an existing user crop when the model abstains on geometry.
- [ ] In `test_policy_targets.py`, exercise absent, explicit full-frame, partial, cropped, rotation-only, and invalid rectangles. In a mixed partition, verify the first two encodings produce identical training targets and evaluation errors. Exercise applicability just below and at the threshold, intermediate and full edit strength, and Lightroom write/readback on a virtual copy.
- [x] As a **separate experiment**, fit applicability on all eligible examples and regress crop edges only on applied, valid crops. Do the same independently for angle. For sparse support, abstain on that field. Compare false crops on uncropped photos, missed crops, crop intersection-over-union on cropped photos, and damage to existing crops. This experiment can be rejected independently of the neutral-value fix.

## 2. Build a whole-shoot benchmark before selecting a new model

Extend `server/scripts/evaluate_catalog_policies.py` and `services/policy_catalog_evaluation.py` with an explicit evaluation mode. Keep the existing burst-grouped, known-partition report available for diagnosis. Use an offline entry point that fits in-memory generations and calls the same rendering selection, effective partition lookup, assignment, correction, clamping and interpolation used by Apply My Style.

- [x] Accept a local manifest with a source identifier, shoot ID, capture time and optional intent label. A Lightroom collection can define a shoot. Where only timestamps exist, offer a proposed grouping that the photographer can correct. Keep all copies of a RAW, all members of a burst and all photos of a shoot in one split. Reject conflicting mappings. Report missing timestamps and excluded records. Order sessions chronologically, train on earlier sessions, validate on subsequent ones, and reserve the latest complete shoot(s) for a final comparison.
- [x] Split **before** deriving scales, fitting models, clustering residuals, selecting medoids, learning rendering state, or choosing confidence thresholds. Perform tuning only within the earlier shoots. For outer-test inference, supply the photo's pre-edit profile/HDR state, verified neutral preview features and starting recipe. The saved final profile, crop, sliders and preferred look are scoring labels. If the starting state is unknown, score the known-partition case separately and report the limitation.
- [x] Compare the frozen baseline, corrected baseline, weighted-median preset, and one candidate change at a time. Give each the same eligible photos, allowed inputs, hardware, and resource budget. Fit shared scoring scales on training data only. Evaluate profile/HDR selection separately from the continuous recipe. Record wrong partition, missing compatible artifact, ambiguous style, and declined geometry as distinct outcomes.
- [ ] Report eligible, attempted, admitted and abstained counts for each shoot. Report per-family error in slider units and normalized units, catastrophic outliers, crop failures, precision of labeled style assignments, cross-style leakage, and error versus coverage. Compare common admitted photos as well as each model's whole eligible set at matched coverage. Pair results by photo and summarize by shoot. Bootstrap shoots when there are enough independent sessions. A very small pilot should show counts and individual shoot outcomes.
- [ ] Test with deliberate traps: burst members and virtual copies spanning a split, a shoot with a unique profile, held-out extreme targets, unknown starting state, an all-abstention fold, a rare style, and two conflicting edits of the same source. Verify deterministic split fingerprints, training-only preprocessing, no published generation or catalog writes, and stable denominators when a model declines a photo. Include algorithm/schema versions, split fingerprint, candidate settings and seeds in the report.

## 3. Evaluate the estimator and the solver independently

**Ridge selection.** The current production factory fixes alpha at 1 and rank at 6. Add a bounded offline search using the existing weighted robust target scaling. Start with ranks 3, 6 and full, and alphas 0.1, 1 and 10 under the existing weight convention. Cap ranks by effective training dimensions and deduplicate equivalent candidates. Fit every scaler inside the training fold. Tie-break near-equivalent choices toward the simpler model using an inner-fold uncertainty rule. Persist the chosen rank, alpha, effective support, feature width and fold results in artifact diagnostics. Preserve the current 512-feature limit on Elastic Net for the comparison. Its synthetic win at 24 features does not establish its suitability at production width.

**Solver.** In `ReducedRankRidge.fit`, keep the existing choice between primal and dual systems. For positive alpha, use a Cholesky factorization and solve with multiple right-hand sides. Retain a stable fallback for singular, zero-penalty or failed factorizations. First prove equivalence to today's solver at fixed rank and alpha. Then measure tuning separately. Reuse each fold/alpha fit and output projection basis across ranks where practical.

**PLS weights.** Specify row weights as relative training mass: integer weights should reproduce repeated training rows, and multiplying all weights by a positive constant should preserve predictions. The current implementation centers before scaling rows by square-root weights, then calls a PLS routine that centers those rows again. Prototype weighted PLS2 using weighted centering, weighted cross-covariance, weighted score/loadings updates and deflation, with the intercept restored on the original scale. Stop when residual covariance or score variance vanishes. Compare uniform weights to a matched unweighted reference. If parity and stability cannot be established, exclude the candidate from new model selection until they can.

For an implementation reference, let `X` and `Y` be the weighted-centered, scaled training matrices and `W` the diagonal matrix of normalized positive row weights. Compute its products by row scaling. At each component take the leading left singular vector `v` of `Xᵀ W Y`, set `t = Xv` and `d = tᵀ W t`, and compute loadings `p = Xᵀ W t / d` and `q = Yᵀ W t / d`. Deflate both matrices by subtracting `t pᵀ` and `t qᵀ`. With columns collected in `V, P, Q`, predict in scaled coordinates using `V (Pᵀ V)⁺ Qᵀ`, then invert target scaling. For zero components return the fitted weighted target location. Keep the weights used for centering, scale estimates, and deflation consistent.

- [ ] In `test_policy_models.py` and `test_policy_runtime.py`, cover primal/dual parity, rank above target dimension, rank-deficient inputs, constant targets, very uneven weights, unit changes, row permutation, integer replication, fractional weights, common weight rescaling and prediction after serialization. Use float64 parity tolerances (initially relative 1e-7, absolute 1e-9 for well-conditioned fixtures). Check that fitted predictions stay finite and record the fallback on near-singular cases.
- [ ] Benchmark fixed-rank solver parity before the search, then benchmark total rebuild wall time, peak resident memory, artifact bytes, and single-photo and batch inference latency. Sweep example count, target width, and the real embedding width. Exercise both sides of the primal/dual crossover. Record BLAS threads, machine, and cold versus warm runs. Include the additional cost of model selection and test cancellation between candidates.

## 4. Test what helps recognize a look

- [ ] Keep the production cosine-distance gate on normalized SigLIP2 embeddings as the reference. In `policy_discovery.py` and `policy_runtime.py`, prototype a gate that adds a **separate** robustly scaled tonal/color distance using existing neutral-source luminance, contrast, highlight/shadow and warmth measurements. Compare embedding only, tone only, and combined. Normalize each distance against training support, use availability flags, and use the embedding path when measurements are absent. Tune the combination and rejection threshold only on inner training shoots. Preserve HDR/profile compatibility and the recommendation admission rules.
- [ ] Verify embedding-only parity when the tonal weight is zero, outlier rejection, independence from current sliders and generated tags, and handling of missing or constant measurements. Use same-subject/different-light and different-subject/similar-light fixtures. Measure whether extra correct admissions outweigh new wrong-look admissions. Check editing and recommendation paths separately, including policy-ID overrides and ambiguous cases.
- [ ] Diagnose intent separately. For a subset of mistakes, have the photographer mark “intended look was inferable,” “either look acceptable,” or “shoot/editorial choice.” If intent explains recurring failures, compare automatic selection with an explicit shoot-level choice or two suggested looks in a blinded task. Report assistance rate and user effort separately. Preserve abstention and compatibility checks. A UI change or a new image encoder is a later decision justified by these results.

## 5. Release decision and Lightroom reruns

Freeze scoring rules, target coverage, and a tolerable time/memory budget **before** revealing final-shoot results. A proposed promotion rule is lower family-balanced error at matched coverage, no new invalid recipes, no material increase in severe or wrong-look edits, acceptable rebuild cost on the target Mac, and a blind review favoring the candidate or showing less correction effort. Set tolerances with the photographer using baseline variation across shoots. Report inconclusive comparisons as such. A solver-only change can qualify on numerical parity and measured rebuild savings.

- [ ] Version changed target semantics and changed model behavior in `policy_targets.py` / `policy_runtime.py`. Persist all calibration and gate parameters. Test legacy artifact detection, a failed or canceled candidate rebuild preserving the prior generation, and reproducible inference after reload. Test upgrades with a disposable catalog before release.
- [ ] An accepted crop-target or estimator change that reuses verified source records calls for **Styles & Training → Rebuild**. A gate using the existing stored measurements also calls for a rebuild. If a later candidate changes required source evidence, run **Prepare Photos** where indexed evidence is missing or stale, then **Learn From My Edits** on the affected training photos. A planning document or offline benchmark requires no catalog rerun.

## What the photographer can do on the Mac

**Now:** pick a few complete shoots and keep their finished edits as references. A useful pilot is 4–6 shoots with distinct dates and lighting, with the latest 1–2 reserved for blind review. These are planning targets. If you have fewer, we can still find workflow errors and report shoot-by-shoot results. Include uncropped images, deliberate crops, mixed light, and at least one case where you intentionally gave similar photos different looks. Record Mac model, memory, Lightroom Classic version and approximate training-set size. The RAW files and catalog can stay on the Mac.

**Optional current baseline:** with the developer checkout on your Mac, use an isolated test catalog in its own folder, with its adjacent `styleai.db` containing earlier, photographer-edited training examples. The following existing command produces the *burst-grouped* baseline. Use a separate report filename for each build.

```sh
cd server
uv run python scripts/evaluate_catalog_policies.py \
  --db-path "/path/to/test-catalog/styleai.db" \
  --output "/tmp/styleai-baseline.json"
```

**When a candidate build is available:** use separate baseline and candidate test catalogs with identical earlier training examples. Keep complete holdout shoots out of **Learn From My Edits**. Save your finished references separately. For each held-out RAW, prepare identical virtual copies with the same pre-edit starting state, strength and profile/HDR settings. Apply baseline and candidate, record abstentions, randomize the A/B display order and hide the build identities until review is complete. Judge the fit to your intended look before consulting the reference. Record preferred side or tie, keep/modify/reject, rough correction time, and any severe error (especially crop, skin tone, blown highlights or wrong look). Verify actual Lightroom slider/geometry readback on discrepant cases.

**What to share:** per-shoot counts, coverage, anonymized A/B totals including ties, correction time, severe-error counts, build IDs, and a few descriptions of failures. Optional local reports can be reviewed before sharing. The split manifest, photo IDs, file paths, catalog, and RAW files can remain local. Wider release claims would need repeats across photographers and hardware.

## Cloud baseline and reproduction

Measured on the unchanged editing code at `5dc06e8`, Linux x86-64, Python 3.12.14, NumPy 2.5.5, SciPy 1.18.1 and scikit-learn 1.10.0 in an isolated environment. Recheck on the project's locked environment and target Mac before promotion. Commands below assume that project test dependencies are active, from the repository root.

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python -m pytest -o addopts= -q server/test/test_policy_*.py \
  server/test/test_rendering_state.py server/test/test_routes_style_edit.py \
  server/test/test_edit_burst_coherence.py server/test/test_edit_quality_evaluation.py \
  server/test/test_training.py server/test/test_routes_training.py
python server/scripts/evaluate_editing_policies.py --benchmark-estimators
python server/scripts/benchmark_policy_scaling.py
```

| Check | Observed baseline |
| --- | --- |
| Focused regression suite | 227 passed in 7.37 s. scikit-learn emitted 72 constant-residual PLS warnings and 50 classification-metric deprecation warnings. |
| Seed 17, one synthetic policy, five grouped folds, normalized RMSE | Target median 0.19690, rank-six ridge 0.07146, weighted PLS 0.11099, Elastic Net 0.00442, random-feature ridge 0.14948. |
| Bounded scaling benchmark at 10,000 synthetic records, 1,152 dimensions | Local validation 0.255 s for the capped 2,048-row bank. Screening 128 candidates for duplicates took 0.035 s. This benchmark measures selected operations within a rebuild/recommendation workflow. |
| Absent versus explicit neutral crop | Both applicability labels were 0. The dense edges were respectively `[1,1,1,1]` and `[0,0,1,1]` in left/top/right/bottom order. |
| Same linear fixture, seeds 17 / 29 / 43 | Rank-six ridge RMSE 0.07146 / 0.06516 / 0.06794. Full rank 0.00258 / 0.00217 / 0.00227. |
| Integer PLS weights versus repeated rows | Maximum absolute prediction difference 0.17696 on the probe below. |
| Same positive-definite solve, 600 examples × 1,152 features, 64 outputs | Median over five runs: pseudoinverse 98.7 ms, Cholesky 4.74 ms. Maximum absolute solution difference 7.46e-17. |

The crop and PLS probes characterize current discrepancies. The rank and solver experiments isolate numerical choices. The implementation and synthetic results are recorded below. Mac measurements and blinded Lightroom comparisons remain open.

<details>
<summary>Reproduce the four numerical probes</summary>

Run from the repository root with the same Python environment.

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH=server/src python - <<'PY'
import numpy as np
from scipy.linalg import cho_factor, cho_solve
from time import perf_counter
from services.policy_evaluation import grouped_policy_folds, make_synthetic_policy_dataset
from services.policy_models import ReducedRankRidge, WeightedPLS
from services.policy_targets import flatten_absolute_target, default_flat_target_value

edges = ("crop_left", "crop_top", "crop_right", "crop_bottom")
for crop in ({}, {"crop": dict(left=0, top=0, right=1, bottom=1)}):
    flat = flatten_absolute_target(crop, include_applicability=True)
    print("crop", flat["crop_is_applied"], [flat.get(k, default_flat_target_value(k)) for k in edges])

for seed in (17, 29, 43):
    d = make_synthetic_policy_dataset(seed=seed, n_policies=1)
    for rank in (6, None):
        pred = np.zeros_like(d.target_values)
        for tr, te in grouped_policy_folds(d, n_splits=5):
            fit = ReducedRankRidge(alpha=1, rank=rank).fit(d.source_features[tr], d.target_values[tr])
            pred[te] = fit.predict(d.source_features[te])
        print("ridge", seed, rank, np.sqrt(np.mean(((pred-d.target_values)/d.target_scales)**2)))

rng = np.random.default_rng(17)
x, y = rng.normal(size=(40, 8)), rng.normal(size=(40, 4))
w = rng.integers(1, 8, size=len(x))
p = WeightedPLS(n_components=3).fit(x, y, sample_weight=w).predict(x)
q = WeightedPLS(n_components=3).fit(x.repeat(w, axis=0), y.repeat(w, axis=0)).predict(x)
print("PLS max absolute difference", np.max(np.abs(p-q)))

rng = np.random.default_rng(17)
x, y = rng.normal(size=(600, 1152)), rng.normal(size=(600, 64))
g = x @ x.T + np.eye(len(x))
results = []
for solve in (lambda: np.linalg.pinv(g) @ y,
              lambda: cho_solve(cho_factor(g, check_finite=False), y, check_finite=False)):
    times = []
    for _ in range(5):
        start = perf_counter()
        result = solve()
        times.append(perf_counter()-start)
    print("solve median ms", 1000*np.median(times))
    results.append(result)
print("solve max absolute difference", np.max(np.abs(results[0]-results[1])))
PY
```

</details>

## Running the candidate comparison

The implementation on `local-runtimes` corrects the crop defaults, PLS weights and ridge solve on the ordinary rebuild path. The shoot benchmark compares six configurations (corrected reference, median preset, ridge search, conditional geometry, tonal distances alone and combined distances). The alternatives are evaluation candidates pending the Mac review above.

Create a local JSON manifest with a `photos` array. Each entry references a verified training example in the isolated evaluation catalog. Include every reviewed source in that catalog for offline scoring. Keep the holdouts out of production training when doing the separate Lightroom A/B review.

```json
{"photos":[{"photo_id":"catalog-photo-123","source_id":"original-raw-123","shoot_id":"session-01","capture_time":1794009600,"starting_settings":{"CameraProfile":"Adobe Color","HDREditMode":false},"intent":"warm-color"}]}
```

To generate an editable draft from capture times, pass `--suggest-shoots /path/to/new-manifest.json` with the same database argument. Review boundaries and add independently recorded pre-edit settings. Use Unix seconds, a shared source ID for virtual copies, and optionally a shared `burst_id`. Supply the actual pre-edit Lightroom settings and camera profile/HDR state. An omitted `starting_settings` is counted as unknown. Intent is optional and used only to score assignments. Use separate shoots for training, validation and the final holdout. Include at least two earlier training shoots to exercise grouped estimator tuning. The offline evaluator scores the latest shoot(s) and writes aggregate JSON without activating a generation.

```sh
cd server
uv run python scripts/evaluate_catalog_policies.py --db-path "/path/to/test-catalog/styleai.db" \
  --shoot-manifest "/path/to/shoots.json" --holdout-shoots 1 --output "/tmp/styleai-shoots.json"
```

To run the historical editing code directly, create a separate checkout with `git worktree add --detach ../StyleAI-v27 fa821cb` and pass `--baseline-checkout ../StyleAI-v27` (resolve the path relative to your working directory). The evaluator fits that version on the common earlier training sample in a separate process, then scores its recipes on the same validation and test photos. On the 100-record synthetic fixture v2.7 scored 0.08017 and admitted 20/20. The slight difference from the corrected reference does not establish a change in photographic quality.

To save a reproducible snapshot from a current build, add `--save-reference /path/to/reference.json --build-id <commit>`. This optional file contains local photo IDs and per-photo recipes. Aggregate reports omit these IDs. For a comparison with a saved snapshot, pass `--frozen-report /path/to/baseline.json`. The file must identify the baseline `build`, copy the report's `manifest_fingerprint` and `training_fingerprint`, and include a `predictions` object keyed by every validation and final photo ID. Each value contains either `abstention_reason` or the baseline's applied `recipe`, effective rendering state (`effective_state`), `policy_id`, `confidence`, and `entropy`. Capture those outputs with the baseline trained on the same earlier shoots. An optional `intent_by_policy` maps baseline policy IDs to training-set labels.

Run `python server/scripts/benchmark_policy_shoots.py --width 1152 --examples 100` for a synthetic end-to-end check. At seed 17 all six configurations admitted 20 of 20 final photos. The corrected reference scored 0.0802 normalized RMSE, the tuned search 0.0810, and the median preset 0.3495. These figures check execution and scoring. A decision about photographic preference requires the Lightroom comparison above.


The report includes a confidence cutoff chosen on the earlier validation shoot at the manifest's `target_coverage` (default 0.5), its realized final coverage, and an intent confusion table when labels are available. Photos without pre-edit settings stay in the end-to-end denominator. A separate known-partition diagnostic evaluates their continuous prediction using the recorded final rendering partition.

The benchmark accepts `--extra-targets 0..8` and `--repeats N`. The output records process-warm repetitions, training time, process memory sampled during fit, serialized bytes, and per-photo prediction latency. The Linux runs exercised 100 photos at embedding width 1,152 and 240 photos at width 8 with eight additional sliders, using one BLAS thread. Repeat on the target Mac to set release budgets. Complete the blind preference, correction-time, and Lightroom readback checks on a disposable catalog before promoting a candidate.
