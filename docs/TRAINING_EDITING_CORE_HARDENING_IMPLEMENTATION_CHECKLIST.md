# Training and Editing Core Hardening Implementation Checklist

Status: core implementation and automated validation complete; deferred
optimizations, catalog-baseline comparison, and Lightroom human gates remain.
This checklist is the source of truth for the end-to-end training and Apply My
Style hardening work identified by the August 2026 architecture review.
Preference evidence, Quick Refinement, Correction Validation, and inactive
feedback-derived candidates are intentionally not retrofitted into this
historical hardening scope; `STYLE_REFINEMENT_IMPLEMENTATION_CHECKLIST.md` owns
that work and must preserve the base-training, neutral-source, generation,
activation, and recovery contracts completed here.

## Product and validation boundaries

- [x] Preserve local-only operation and the catalog-local database boundary.
- [x] Preserve absolute-target, idempotent strength semantics.
- [x] Preserve burst-safe validation, ambiguity abstention, rendering-state
  readback, immutable inference history, and atomic generation activation.
- [x] Keep every behavior change backward-compatible at the HTTP boundary
  unless a versioned schema change is explicitly required.
- [x] Add focused regression tests before or with each behavior change.
- [x] Update user/developer documentation and all five Lightroom translations
  for visible behavior changes.
- [x] Record the exact Lightroom rerun required by each data/model change.

## 1. Normalize multi-output targets during model fitting

- [x] Add weighted robust target location and scale to the shared estimator
  standardizer, with finite nonzero fallbacks for constant targets.
- [x] Fit reduced-rank ridge, weighted PLS, multi-task Elastic Net, and the
  bounded nonlinear challenger in normalized target space.
- [x] Invert target scaling exactly during prediction and preserve artifact
  serialization compatibility for newly rebuilt generations.
- [x] Preserve the robust target-median baseline in Lightroom target units.
- [x] Add unit-invariance tests proving that multiplying one target by a large
  constant does not change normalized per-target accuracy.
- [x] Add constant-target, weighted-outlier, serialization, and candidate
  benchmark regression tests.
- [x] Bump the learned-policy algorithm version so old artifacts cannot be
  confused with normalized-target artifacts.
- [x] Document that existing catalogs must run **Styles & Training → Rebuild**.

## 2. Enforce genuinely target-independent source evidence

- [x] Centralize training source resolution through the canonical neutral-source
  service rather than duplicating RAW-preview extraction in the route.
- [x] Reject or explicitly exclude `lightroom_rendered_preview` evidence from
  learned policy fitting; never admit edited pixels as training features.
- [x] Do not store dummy embeddings as successful trainable examples.
- [x] Return a per-photo exclusion/error reason when a neutral source embedding
  cannot be produced.
- [x] Ensure readiness counts only neutral, stamped, finite embeddings with a
  usable target and non-panorama geometry.
- [x] Add RAW-preview success, rendered-fallback exclusion, decode failure,
  panorama, and stale/missing stamp tests.
- [x] Document that affected photos must run **Learn From My Edits** again; run
  **Prepare Photos** first only when canonical indexed evidence is missing or
  stale.

## 3. Separate source-photo identity from virtual-copy application identity

- [x] Persist generated recipe provenance without making an untouched source
  photo eligible for applied-edit outcome review.
- [x] Attach inference/application tracking metadata only to the Lightroom photo
  instance that actually received the edit.
- [x] Store catalog-local source-to-copy lineage in the application receipt or
  immutable application event without changing global photo identity.
- [x] Make recipe persistence return explicit success/error values; callers must
  not treat a logged internal failure as success.
- [x] Ensure virtual copies and originals cannot submit conflicting outcomes for
  the same inference.
- [ ] Add Lua validation fixtures/static checks for original-edit, virtual-copy,
  cancel, persistence failure, and outcome-selection behavior.
- [x] Keep virtual copies default-on on first launch, remember later selection,
  add accepted copies to the concise unique collection, and never focus it.

## 4. Eliminate quadratic operation-item lookup

- [x] Add indexed `get_job_item` and bounded `get_job_items` service APIs.
- [x] Fetch job headers with `include_items=false` at request boundaries.
- [x] Validate only the item IDs present in the current training/edit batch.
- [ ] Add a bulk item-state transition where it reduces connection churn while
  preserving per-item error and cancellation semantics.
- [x] Add query-shape/count tests demonstrating linear total work across many
  batches and preserving idempotent retry behavior.

## 5. Avoid unnecessary training extraction and inference

- [x] Add a preflight endpoint/service contract for existing IDs, operation
  state, file eligibility, and force-retrain behavior.
- [x] Run preflight before Lightroom creates/encodes JPEG previews.
- [x] Reuse a fully compatible canonical source embedding before recomputing.
- [x] Batch remaining neutral-source decode and SigLIP2 inference according to
  the pressure-aware GPU batch recommendation.
- [x] Batch Chroma upserts without unbounded in-memory accumulation.
  `/training/add-batch` now writes bounded groups of at most
  `TRAINING_WRITE_BATCH_SIZE` records per catalog_write window with single-row
  failure isolation. Existing examples and policies do not need to be rebuilt
  or resubmitted.
- [x] Remove histogram-signature, histogram-distance, and dominant-color
  training code, metadata fields, tests, and documentation references.
- [x] Retain only source exposure metrics that are consumed by production
  features, burst gates, or evaluation.

## 6. Publish one authoritative readiness contract

- [x] Replace raw-count thresholds with eligible examples per normalized
  profile/HDR partition and the production minimum partition size.
- [x] Return active generation ID/status, eligible partition counts, exclusions
  by reason, and a localized next action.
- [x] Remove the hard-coded Lightroom 5-example gate and legacy 10-example
  `has_enough_examples` interpretation.
- [x] Keep compatibility fields only where necessary and derive them from the
  authoritative contract.
- [x] Add cold-start, excluded-only, split-partition, ready-but-not-built, and
  active-generation tests.

## 7. Harden per-item batch fallback and extraction edge cases

- [x] Treat an individual prepared source with no embedding as unavailable and
  retry through the ordinary per-photo path.
- [x] Add mixed-success batch tests where exactly one source decode/model call
  fails.
- [x] Replace truthiness-based Color Grading fallback selection with explicit
  `None` handling so valid zero values survive.
- [x] Add zero hue, saturation, luminance, balance, and blending tests.

## 8. Pin each Apply My Style operation to one learned generation

- [x] Persist the selected generation ID and schema versions in operation job
  details on the first edit request.
- [x] Require every later batch/retry in that operation to load the pinned
  generation and reject incompatible changes safely.
- [x] Retain pinned retired artifacts while a nonterminal job references them.
- [x] Release/prune artifacts only after all referencing jobs are terminal.
- [x] Add concurrent activation, lost-response retry, cancellation, recovery,
  and prune tests.

## 9. Make burst coherence operation-wide and computationally useful

- [x] Add a lightweight EXIF/evidence prepass so temporal neighbors are packed
  together independent of Lightroom view order.
- [x] Preserve bounded memory with deterministic windows and boundary overlap;
  do not build a catalog-wide similarity matrix.
- [x] Carry boundary state across request batches so compatible burst members
  can continue a capped operation-scoped group where safe.
- [x] Vectorize independent policy inference by hard partition while preserving
  each member's own source features, selectors, calibrators, local correction,
  inference record, and Lightroom review.
- [x] Keep exact target reuse off by default until held-out and Lightroom human
  gates in the burst-coherence checklist pass.
- [x] Report actual avoided model work rather than counting classification alone.
  Current production diagnostics report zero avoided policy predictions. Source
  embeddings and the continuous calibrator calls are batched; each photo retains
  its own prediction.

## 10. Bound and cancel model rebuild work

- [x] Traverse Chroma examples in bounded pages and avoid duplicate full-catalog
  Python representations where possible.
- [x] Store normalized embedding arrays as float32 unless a measured numerical
  requirement needs float64 for a specific fit.
- [x] Add cancellation checks between pages, partitions, discovery iterations,
  cross-validation folds, candidate fits, persistence, and activation.
- [x] Keep the prior active generation untouched after cancellation or failure.
- [x] Extend pressure-aware limits to rebuild staging and final-fit memory.
- [x] Add large synthetic catalog, cancellation, memory-bound, and recovery tests.

### Rebuild responsiveness and memory follow-up

- [x] Commit the already-validated training-write batching separately from the
  rebuild changes (`b525d3a`). Release tags and version numbers are unchanged.
- [x] Propagate cooperative cancellation through row preparation, burst curation,
  estimator selection and cross-validation, mixture discovery and source gates,
  calibration and local correction, selector validation, and artifact staging.
  Stop at Python checkpoints; allow one in-flight native fit to finish.
- [x] Check cancellation during candidate staging and before activation. Verify
  cancellation after fitting starts and during publication with disposable tests;
  the previous generation, artifacts, and shared example evidence must survive.
  Publication remains atomic: an HTTP cancel request that arrives after SQLite
  acquires the publication write lock may not take effect before commit.
- [x] Profile process RSS and elapsed time for synthetic rebuilds at 2,048 and
  10,000 examples with 1,152-dimensional embeddings. Separate load/preparation,
  fitting, selector, staging, and publication; record the fixture, environment,
  and measurement limits. Choose the first memory optimization from the evidence
  rather than introducing a new memory ceiling in this change.
- [x] Run focused regressions, synthetic policy validation, and lint/format.
  No Lightroom rerun is needed: evidence and fit output are unchanged.
- [x] Standard backend suite: 749 passed. The index queue admission fixture now
  isolates the background worker; the Chroma restore fixture closes previous
  handles before binding a disposable database and verifies both restored and
  new IDs.

#### Rebuild memory baseline

Run from `server/`, once per size in a fresh process:

```sh
uv run --locked python scripts/profile_policy_rebuild_memory.py --examples 2048
uv run --locked python scripts/profile_policy_rebuild_memory.py --examples 10000
```

Baseline on `b525d3a`: macOS arm64, 32 GiB RAM, Python 3.12.16, two native
compute threads. Each run seeded disposable Chroma with deterministic 1,152-D
float32 vectors and four varying continuous targets in one SDR profile
partition. All examples were retained and both runs selected one policy.
Times exclude seeding and cleanup.

| Phase | 2,048 examples: peak MiB / seconds | 10,000 examples: peak MiB / seconds |
| --- | ---: | ---: |
| Baseline after seeding | 217.8 / — | 259.8 / — |
| Load | 312.1 / 0.167 | 411.0 / 0.785 |
| Prepare | 473.9 / 0.922 | 1,323.9 / 4.768 |
| Curate | 475.4 / 0.006 | 1,326.6 / 0.030 |
| Fit | 735.5 / 3.000 | 2,046.5 / 8.226 |
| Selector | 821.5 / 0.006 | 2,575.1 / 0.039 |
| Staging and other overhead | 883.8 / 0.137 | 2,575.1 / 0.514 |
| Publish | 883.8 / 0.965 | 2,880.0 / 4.726 |
| Whole rebuild | 883.8 / 5.203 | 2,880.0 / 19.088 |

RSS was sampled at phase boundaries and approximately every 10 ms. Peaks
include earlier allocations still resident and can miss brief spikes. Staging
is the time outside measured phase calls, including migrations, artifact
writes, and cleanup. This is not a memory ceiling or a prediction for real
catalogs, concurrent Lightroom/provider work, multiple partitions, or wider
target sets.

#### Bounded publication results (2026-11-22)

| Fixture | Baseline peak RSS | Bounded peak RSS | Rebuild time, baseline -> bounded |
| --- | ---: | ---: | ---: |
| 2,048 examples | 883.8 MiB | 748.8 MiB | 5.203 s -> 6.764 s |
| 10,000 examples | 2,880.0 MiB | 1,565.2-1,936.9 MiB | 19.088 s -> 23.365-45.303 s |

The 10,000-row recheck ran without the focused test suite and recorded
767.1 MiB during interleaved load/preparation, 1,549.5 MiB while fitting, and
1,565.2 MiB during publication (down from 2,880.0 MiB at publication). The
first run peaked during fitting instead. The range shows run-to-run variation;
these runs demonstrate lower memory use, not a speedup. All examples, one
partition, and one policy were retained at both sizes. The profiler exercises
the core rebuild without the live governor callback. The background rebuild
uses the existing critical-pressure signal at checkpoints; under critical
pressure it stops the candidate with a retryable error. There is no
catalog-size ceiling, corpus sampling, or mid-fit native preemption.
Publication writes groups of at most 256 inside one transaction; an HTTP cancel
blocked behind that transaction may arrive too late to stop commit.

- [x] First memory optimization: serialize and bind policy-example rows in
  bounded groups inside the existing activation transaction, without retaining
  a second full-catalog list of Python floats and JSON payloads. Re-run these
  fixtures to quantify the gain; verify publication rollback and identical
  stored values. Then profile remaining preparation and fitting allocations
  before setting pressure-aware limits.

Final paired synthetic parity against `b525d3a`: both revisions used the same
24-example synthetic fixture (seed 7, two folds, identical dataset fingerprint).
Normalized RMSE was 0.0095338749 and selective coverage 24/24 in both. The
stricter configuration of the labelled recommendation fixture produced 100%
membership precision and 0% cross-policy leakage on six selected candidates.
Both revisions rejected the one ambiguous candidate. The separate two-policy
script reproduced global/oracle normalized RMSE of 0.14636/0.00596; the bounded
scale benchmark passed at 600/2,048/10,000 examples. These are synthetic
regression checks, not Lightroom quality estimates or exact-reuse promotion
evidence.

### Implemented follow-up and acceptance checks

1. **Bound rebuild publication.** Keep array references until each example is
   serialized and bind examples and memberships in bounded groups. Publish all
   shared evidence and the active generation in one SQLite transaction. Test
   multiple groups, exact stored values, cancellation and rollback after a
   partial write. Re-run the 2,048- and 10,000-example RSS profiles.
2. **Limit rebuild memory under pressure.** Prepare rows directly from bounded
   Chroma pages rather than retaining a second full catalog. Use the existing
   memory-pressure governor at preparation and fit boundaries. Under critical
   pressure, stop safely, retain the active model, and give a retryable reason;
   do not silently sample or change the training corpus. Test a pressure change
   during a rebuild and recovery on retry. Document what one native fit can
   still allocate between checks.
3. **Verify generation and receipt lifecycle.** Exercise activation while a job
   is pinned, a lost response, cancellation, recovery, and artifact pruning.
   Verify original and virtual-copy receipt payloads in backend fixtures; the
   Lightroom outbox and actual Develop readback remain human gates. Verify
   bulk job-state updates at the existing seams; do not add a duplicate API.
4. **Carry bounded burst state across requests.** Scope overlap to one active
   operation and pinned generation, cap retained evidence, fail closed for
   stale or out-of-order requests, and never revise a published inference.
   Verify boundary continuity, caps, retries, cancellation, and isolation.
5. **Batch independent inference by rendering partition.** Preserve each
   photo's selector decisions, source features, local correction, policy
   abstention, target recipe, receipt, and review. Fall back to the independent
   path for failed or ineligible members. Compare the batched and independent
   outputs and keep exact target reuse disabled by default.
6. **Close automated and Lightroom gates.** Isolate the index queue and restore
   tests, run focused regressions and the standard suite, compare synthetic
   policy metrics, and validate plug-in packaging. Record the exact disposable
   Lightroom acceptance steps and distinguish them from future exact-reuse and
   Style Refinement promotion gates.

## 11. Remove dead or misleading Apply My Style controls

- [x] Remove **Apply Masks** from the Apply My Style options and per-photo review
  dialog.
- [x] Remove its preference, request option, recipe-application branch, visible
  strings, and outdated UI contract/checklist claims for this workflow.
- [x] Keep unrelated mask infrastructure intact if it is used by another
  product workflow; do not imply the learned policy supports masks.
- [x] Gate Profile/HDR Auto with the review dialog's global-edit selection, or
  expose a separate explicit rendering choice if future product requirements
  demand it.
- [x] Add Lightroom static validation for the simplified option/review state.

## 12. Documentation, evaluation, and release gates

- [x] Update Architecture, Plugin Guide, Developer Guide, troubleshooting, UI
  behavior contracts, and the burst-coherence checklist where behavior changed.
- [x] Synchronize English, Catalan, German, Spanish, and French resources.
- [x] Run focused policy model, training route/service, operation, style-edit,
  rendering, history, and recovery tests.
- [x] Run `bash server/scripts/lint_format.sh`.
- [x] Run `(cd server && uv run pytest test/)` or the repository-local equivalent.
- [x] Run `python scripts/validate_lrc_plugin.py`.
- [x] Run `python sync_translations.py` and verify no unintended resource drift.
- [x] Run policy evaluation scripts and compare normalized target error,
  selective coverage, membership precision, ambiguity abstention, and
  cross-policy leakage against the pre-change baseline.
- [ ] Perform Lightroom human checks for first-launch defaults, remembered
  preferences, virtual-copy lineage, collection placement/focus, cancellation,
  per-photo review, profile/HDR gating, and completion messaging.

2026-11-22 verification: the 749-test backend suite, Ruff, plug-in validator,
Luacheck, translation synchronization, disposable plug-in bundle packaging, and
git diff checks passed. StyLua was unavailable locally. macOS/Windows Lightroom
and full ZIP upgrade checks are still open in
[the human matrix](UI_HUMAN_TEST_MATRIX.md).

Validation note (2026-08-09): the repository lint wrapper could not initialize
the sandbox-inaccessible user uv cache. The installed Ruff executable was run
directly instead; `ruff check src test` and `ruff format --check src test` both
passed. The complete repository-local pytest run passed 458 tests. Synthetic
policy evaluation and the 600/2,048/10,000-example scaling benchmark completed;
a pre-change catalog baseline was not available for a before/after comparison.

## Lightroom rerun matrix

- Target normalization or applicability-model changes:
  **Styles & Training → Rebuild**.
- Neutral-source admission or source-stamp changes:
  **Learn From My Edits** again for affected photos; use **Prepare Photos** first
  when canonical indexed evidence is missing or stale.
- Operation lookup, UI, virtual-copy lineage, readiness presentation, and burst
  batching changes: no training rerun by themselves.

This pass changes batching and cancellation, not the source evidence or learned
model: no Prepare Photos, Learn From My Edits, or Rebuild Styles rerun is
required for existing catalogs.
