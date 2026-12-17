# LLM Metadata Benchmark Implementation Checklist

> Historical implementation record. The named provider integrations and
> proposed standalone server below have been superseded. StyleAI now runs
> llama.cpp in process or uses one manually configured loopback API. See
> [model setup](wiki/Help-Choosing-AI-Model.md) and the
> [current benchmark protocol](wiki/Developer-Guide.md#local-metadata-model-benchmark).

## Product boundary and acceptance criteria

- [x] Register the workflow in the canonical plug-in under Lightroom's
      **Help > Plug-in Extras** menu, separate from normal File-menu workflows.
- [x] Snapshot the selected photos before opening any modal dialog and reject an
      empty selection.
- [x] Create one uniquely named regular collection under `StyleAI → Benchmarks`
      for the frozen benchmark set without changing Lightroom's active source.
- [x] Select one or more vision models from the active local provider
      (Ollama, LM Studio, or AX Engine).
- [x] Hold the prompt, output fields, language, temperature, keyword hierarchy,
      and optional context controls constant across selected models.
- [x] Prepare each Lightroom-rendered JPEG proxy once and reuse the exact bytes
      for every model. Record a proxy fingerprint and byte count.
- [x] Never write benchmark titles, captions, alt text, or keywords to the
      Lightroom catalog, `image_embeddings`, `edit_training`, styles SQLite
      tables, or learned model artifacts.
- [x] Keep all provider calls loopback/local and retain the standard response
      envelope and operation-scoped cancellation behavior.
- [x] Persist partial output incrementally and reveal the report folder in
      Finder or Explorer after success, cancellation, or partial failure.

## Reproducibility and benchmark protocol

- [x] Assign a report schema version and a unique run ID.
- [x] Record plug-in/backend versions, platform, machine summary, selected model
      names, exact system prompt, normalized output contract, generation
      settings, and context flags.
- [ ] Add immutable provider-reported model digests when Ollama and LM Studio
      expose a consistent local identity contract; exact model names are
      recorded today.
- [x] Preserve a deterministic photo order and record stable photo IDs and
      display filenames without absolute source paths.
- [x] Record the exact proxy fingerprint, dimensions, and byte size used for
      each photo so input equality can be audited.
- [x] Perform one excluded warm-up request per model and report cold/warm timing
      separately. Make warm-up behavior explicit in the manifest.
- [ ] When repeat trials are implemented, rotate or deterministically randomize
      model order and record the order and seed. The current single-trial
      workflow records its fixed order.
- [x] Keep default LLM concurrency at one. Record effective concurrency and do
      not mix concurrency tuning into model-quality comparisons.
- [x] Record retries and failures explicitly rather than silently blending them
      into successful inference timing.

## Backend service and HTTP boundary

- [x] Add a dedicated benchmark service that reuses normal provider prompt,
      schema, response parsing, and normalization behavior but performs no
      indexing or database writes.
- [x] Add a bounded `POST /metadata_benchmark/run_batch` endpoint accepting at
      most 12 inline JPEG items and one provider/model configuration.
- [x] Validate request shape, unique photo IDs, image byte budget, provider,
      model, output selection, and benchmark operation ownership.
- [x] Add `metadata_benchmark` to the operation registry and represent each
      model/photo pair with a composite operation item ID.
- [x] Acquire accelerator, LLM, CPU-preparation, and image-byte resources
      atomically through the existing admission controller.
- [x] Return one result per photo containing status, normalized keywords, title,
      caption, alt text, warning/error, retry count, token usage, and timing.
- [x] Measure admission wait, decode/preparation, provider request, and total
      server duration. Preserve provider-specific upload/model-load/inference,
      first-token, and throughput metrics when the SDK exposes them.
- [x] Ensure cancellation marks unfinished operation items and releases all
      resources without affecting unrelated jobs.
- [x] Add route, service, privacy, cancellation, limit, malformed-input, and
      no-persistence tests.

## Lightroom orchestration

- [x] Add `TaskMetadataBenchmark.lua` as a thin async entry point and keep
      workflow logic in a reusable `MetadataBenchmark.lua` module.
- [x] Reuse `PhotoSelector.snapshotSelectedPhotos`, standardized photo IDs,
      EXIF/context helpers, and `WorkCoordinator` export/request/catalog-write
      lanes.
- [x] Provide a resizable configuration dialog with a multi-select model list,
      benchmark-set summary, generated-field switches, prompt, language,
      temperature, context switches, and warm-up option. The catalog-local
      report destination is fixed and revealed after the run.
- [x] Default all generated fields on and use the shipped metadata prompt
      without changing the user's normal Prepare Photos preferences.
- [x] Create and populate the benchmark collection in a single bounded catalog
      write transaction; do not query a collection set created in that same
      transaction.
- [x] Prepare bounded proxies before model execution, yielding outside catalog
      transactions and cleaning temporary exports after the final model.
- [x] Start one durable operation containing all model/photo pair item IDs and
      use its ID for status, cancellation, and recovery.
- [x] Run selected models successively, batch photos within the endpoint limit,
      update progress by model/photo pair, and continue past isolated failures.
- [x] On cancellation, stop submitting new batches, request scoped backend
      cancellation, finalize the partial report, and leave the frozen Lightroom
      collection intact.

## Reports and qualitative comparison

- [x] Create a unique report directory beneath the catalog-local
      `styleai.db/evaluation_reports` directory.
- [x] Write `manifest.json` atomically and update its run state as the benchmark
      progresses.
- [x] Append one self-contained record per model/photo result to
      `results.jsonl`, flushing after every record or completed batch.
- [x] Generate `summary.csv` with per-model success/failure counts, total time,
      cold-start time, steady-state mean/median/p90/p95 latency, photos/minute,
      token totals, and median tokens/second where available.
- [x] Generate `comparison.csv` with one model/photo row and complete normalized
      metadata fields suitable for spreadsheet analysis.
- [x] Generate a self-contained escaped `report.html` that groups outputs by
      photo and compares models side by side. Embed a re-encoded thumbnail
      by default, with a per-run option to omit images.
- [x] Clearly label partial/canceled runs, failed images, retries, unavailable
      timing fields, and excluded warm-up samples.
- [x] Reserve a schema-compatible optional blinded-review section for later
      ratings of correctness, specificity, search usefulness, alt-text quality,
      and hallucination severity.
- [x] Exclude absolute source paths, full proxies, existing private metadata,
      prompts supplied for individual photos, and unbounded provider logs from
      reports unless a future explicit diagnostic opt-in is added.

## Developer packaging, localization, and documentation

- [x] Add a literal developer Help-menu registration to the canonical manifest.
- [x] Keep the existing embedding throughput benchmark as a separate command
      with an unambiguous title.
- [x] Add every visible string to English, Catalan, German, Spanish, and French
      resources and run translation synchronization.
- [x] Update UI behavior contracts and the developer guide with the benchmark's
      non-persistence, privacy, report, and cancellation contracts.
- [x] Add packaging tests proving every compatibility package contains the same
      developer Help commands.

## Automated validation

- [x] Run focused backend service/route tests.
- [x] Run Lua workflow and package contract tests.
- [x] Run the repository's Ruff lint and format checks (`ruff check src test` and
      `ruff format --check src test`, the checks in `lint_format.sh`).
- [x] Run the complete server test suite in the existing Python 3.12 environment
      (`536 passed`; equivalent test target to `uv run pytest test/`).
- [x] Run `python scripts/validate_lrc_plugin.py`.
- [x] Run `python sync_translations.py` and confirm no unsynchronized resources.
- [x] Build both disposable packages and inspect their manifests.

## Provider-managed decoding and photo review (schema v3)

- [x] Use the ordinary local vision inference path once per model and photo.
      Leave drafting and speculative decoding to the provider. Keep standalone
      sidecars out of model selection and omit pairing and baseline controls.
- [x] Keep optional provider counters as observations. Never infer a mode from
      a filename, missing counters, or the mere presence of a model.
- [x] Separate models and report options, metadata output, and prompt and
      sampling settings. Show a live count of calls across tabs.
- [x] Create a bounded, oriented JPEG without EXIF from each measured proxy
      outside the timed inference. Request it only until one is received for
      the photo. Keep pixels out of the manifest, JSONL, and both CSV files.
- [x] Group by run photo ID, escape model output, distinguish missing previews
      and failed requests, and exclude warm-up outputs from review.
- [x] Write every comparison CSV column even when earlier metrics are absent.

## August 2026 external benchmark-review backlog

The external review was prepared without repository access. The items below
reconcile its useful recommendations with the implementation above; they are a
backlog, not instructions to bypass StyleAI's local-only/provider boundaries.

### Completed or already covered

- [x] Preserve provider-reported token counts, SDK version, load context and
      classified failures where available.
- [x] Preserve identical prepared proxy bytes per photo/model within a run and
      record hashes, dimensions, byte counts, deterministic order, prompt,
      output contract, sampling overrides, concurrency, and warm-up policy.
- [x] Report photo-level throughput with explicit units: photos/minute,
      images/second, seconds/image, photos/hour, and projected hours for 1,000
      and 10,000 photos. Keep tokens/second labelled as backend-specific.
- [x] Report mean, median, p90, p95, standard deviation, coefficient of
      variation, completion rate, warm-up timing, and total item timing.
- [x] Add per-result and aggregate automated contract metrics for structured
      response success, requested-field presence, the 12-keyword limit, exact
      normalized duplicates, forbidden placeholders, caption/alt-text word
      counts, and excessive lexical overlap. Keep these separate from human
      visual-quality judgments.
- [x] Record proxy mismatches instead of silently treating changed inputs as
      comparable.

### Next coherent implementation slices

- [ ] Add a durable, privacy-preserving `reviews.jsonl` (or equivalent) plus a
      report review UI for per-photo/model correctness, specificity, search
      usefulness, alt-text quality, hallucination severity, optional preference,
      and notes. Preserve blinded labels and never mix human scores with contract
      metrics. The current manifest only reserves this schema; no score-writing
      path exists.
- [ ] Add repeat-trial definitions, deterministic alternating/randomized model
      order with a recorded seed, and warnings for small samples, reloads,
      incomplete warm-up, background concurrency, and possible thermal drift.
- [ ] Add a cross-report comparator that admits rows only when model artifact,
      prompt/settings/output contract, source photo ID, proxy hash, and proxy
      dimensions match. Report exact match, normalized keyword-set overlap,
      lexical field stability, output-length variation, and latency variation as
      consistency—not semantic correctness.
- [ ] Preserve more provider-supplied identity fields when reliable: exact local
      artifact/revision, dense versus MoE, total/active parameters, projector or
      vision-sidecar identity, backend/runtime version, flash-attention state,
      package size, and expert settings. Mark unavailable fields unknown; do not
      infer them from marketing names.
- [ ] Add an explainable Pareto comparison using completion, photo throughput,
      latency distribution, human quality, consistency, contract compliance, and
      model size. Do not collapse these into an opaque universal score.
- [ ] Add optional user-specified library-size projections without changing the
      fixed benchmark workload.

### Explicitly deferred or constrained

- [ ] Record additional phase timings only when Ollama or LM Studio supplies
      reliable measurements. Never manufacture vision-prefill, queue, upload,
      prefill, or decode phases by subtraction without an `estimated` label.
- [ ] Treat the suggested model matrix as a manual experiment proposal. StyleAI
      will not download models, alter LM Studio, or start long benchmarks without
      explicit user action.

#### Built-in local tagging on Apple silicon

- [ ] **Deferred pilot.** Consider an optional StyleAI-managed `llama.cpp`
      provider for Prepare Photos. The proposed Mac release would bundle a
      pinned `llama-server` executable and its native libraries. StyleAI would
      start its own loopback process on demand alongside the existing choice
      of user-managed runtimes.
- [ ] **Model setup.** Evaluate one recommended vision model for the pilot.
      Gemma 3 4B IT and Qwen2.5-VL 7B Instruct are benchmark candidates.
      Plug-in Manager would show the download size and let the photographer
      download the matching GGUF weights and vision projector from Hugging Face.
      Review the licenses, pin the revision and checksums, and retain verified
      files across plug-in upgrades.
- [ ] **Release decision.** On a clean Apple silicon Mac, verify the full path
      from installation to the first tagged photo without Terminal or separate
      runtime setup. Check signing and notarization, recovery from an interrupted
      download, and offline tagging after setup. On the lowest-memory Mac under
      consideration, record peak memory, per-photo latency, and Lightroom
      responsiveness. Compare keyword and caption quality on the same frozen
      photos with an externally managed runtime. Use those results to decide
      whether to ship the pilot. Windows packaging and additional models are
      later decisions.

## Required human validation

- [ ] Compare at least two models with the same provider settings. Confirm one
      measured result per photo and model, plus optional excluded warm-ups.
- [ ] Check preview orientation, tag and caption accuracy, next/previous links,
      thumbnail opt-out, and partial reports in a local browser.
- [ ] Confirm provider-managed acceleration requires no StyleAI configuration
      or intervention when counters are absent.

## Optional direct MLX## Optional direct MLX fallback

- [x] Assess the public `mlx-vlm` Python API for local model loading, images,
      prompt templates, generation, and speculative drafters.
- [x] Reject imports from LM Studio's private versioned backend directories;
      they are not a stable StyleAI dependency surface.
- [ ] Add `mlx-vlm` as a macOS/Apple-Silicon-only managed dependency after the
      release packaging and lockfile are restored and validated.
- [ ] Implement it as an explicitly selected local provider in a terminable
      worker process with one-model caching, bounded local paths, cancellation,
      memory cleanup, structured-output normalization, and the existing global
      accelerator/local-LLM admission claim.
- [ ] Add compatibility probes and end-to-end tests before offering an explicit
      “Retry with MLX-VLM” action. Never fail over automatically after LM Studio
      has partially loaded a model, because that can double accelerator memory.
- [ ] From **Help > Plug-in Extras**, choose a mixed 24–32 photo set and verify the
      uniquely named collection contains exactly the frozen selection without
      becoming Lightroom's active source.
- [ ] Run at least two vision-capable local model variants and confirm identical
      proxies/photo order, successive model execution, responsive cancellation,
      and no Lightroom or Chroma metadata mutation.
- [ ] Inspect Finder/Explorer reveal behavior and JSONL, CSV, and HTML reports
      after complete, partial-failure, and canceled runs.
- [ ] Compare backend/provider timing with LM Studio or Ollama diagnostics and
      confirm cold-start versus steady-state labeling is credible.
- [ ] Verify dialog layout and localized strings on macOS and Windows scaling.
