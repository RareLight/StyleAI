# StyleAI UI Behavior Contracts

This is the current UI-to-behavior contract, based on Lua orchestration and
backend request parsing. The completed implementation checklists are historical
records; this document and the code define current behavior.

## Production navigation

The canonical cross-module entry point is **File > Plug-in Extras**.

| Command | Backing task | User-visible outcome |
| --- | --- | --- |
| Prepare Photos... | `TaskAnalyzeAndIndex.lua` | Visual analysis, local metadata generation, or both |
| Learn From My Edits... | `TaskTrainFromEdits.lua` | Save eligible RAW/DNG edits as training examples and rebuild once after upload |
| Apply My Style... | `TaskAiEditPredictive.lua` / `AiEditAction.lua` | Infer and optionally review/apply learned Develop edits |
| Rate Selected AI Edits... | `TaskReviewAIEditOutcome.lua` | Persist explicit evaluation-only outcomes for at most 100 tracked photos; authoritative preflight skips reviewed edits by default and requires an explicit override to append a corrected review |
| Styles & Training... | `TaskStyleCatalog.lua` | Browse, rename, reveal, and rebuild learned styles |
| Find More Training Examples... | `TaskDiscoverUpgradeCandidates.lua` | Review policy-specific candidate photos and record evaluation-only feedback |

The canonical plug-in registers one-shot support actions and developer
workflows under **Help > Plug-in Extras**. Documentation, manual update checks,
support-report generation, and the logs folder live there instead of appearing
as Plug-in Manager buttons. Developer tools remain separate from the six normal
photography workflows under **File > Plug-in Extras**. There is one canonical
build and no Developer Options or Debug Options wrapper preference.

**Benchmark Local LLM Tagging & Metadata...**
snapshots the current photo selection before opening its dialog, creates a
uniquely named collection under **StyleAI → Benchmarks**, prepares each proxy
once, and runs the same bytes successively through each selected local
model. The dialog separates **Models & Report**, **Metadata Output**, and
**Prompt & Sampling** and keeps the estimated call count visible. Temperature
and token controls appear for built-in models only. The custom API uses
server defaults. Each model can have one excluded warm-up.
Generated fields are never written to Lightroom, Chroma, or learned
editing state. Incremental JSONL plus comparison CSV, summary CSV, manifest, and
HTML reports are written beneath the catalog-local
`styleai.db/evaluation_reports` directory and revealed when the run finishes or
stops with partial results. The revealed `report.html` groups results by photo
and includes embedded, EXIF-free thumbnails by default. The user can turn
thumbnails off for the run. Image data stays out of the other report files.

The separate **Benchmark Indexing Throughput (256+ Photos)...** command is a
pipeline-saturation tool for preview, embedding, worker, and batch-size
permutations. Its 256-photo minimum does not apply to the local LLM benchmark.

**Developer: Evaluate Applied Edit Quality...** runs the same catalog-local,
versioned evaluator as `server/scripts/evaluate_applied_edits.py`. It creates a
durable cancellable job, shows a bounded plain-language summary, and can reveal
the complete JSON beneath `styleai.db/evaluation_reports`. It is strictly
evaluation-only and never retrains, activates, or calibrates a style.

**Developer: Test Style Refinement...** is a pre-release QR-1/CV-1 rendering
spike. It accepts exactly two selected disposable virtual copies for each
tracked inference, applies blinded continuous-global variants, shows the two
Lightroom previews side by side, and restores both copies after every choice.
Choices are append-only catalog-local evidence. The workflow cannot build or
activate a model and is not a production File-menu command.

## Control-to-behavior mapping

### Prepare Photos

| UI choice | Preference / request behavior | Side effect |
| --- | --- | --- |
| Analyze photos for StyleAI | `enableEmbeddings`; legacy `indexingMode` remains synchronized | Commits local image embeddings before dependent metadata work |
| Generate keywords and descriptions | `enableMetadata`, selected local `modelKey` | Uses the batch metadata endpoint only |
| Scope | `indexScope` / `scope` | Resolves selected, catalog, missing, or indexed photos through existing selection logic |
| Keep or replace StyleAI data | `regenerateMetadata`; replacement forces `appendMetadata=false` | Controls reprocessing and generated-field replacement |
| Generated fields | `generateKeywords`, `generateTitle`, `generateCaption`, `generateAltText` | Controls catalog/backend metadata fields |
| Write to Lightroom / review | `saveDataToCatalog`, `enableValidation` | Controls catalog handoff and per-photo metadata review |
| Append or replace generated fields | `appendMetadata` | Preserves existing metadata or replaces only generated target fields |
| Keyword organization | hierarchy, catalog-structure, bilingual preferences | Changes generated keyword organization only |
| Context | GPS, existing keywords, folder name, photo instructions | Used only for the selected local model |

The primary Prepare Photos window remains compact. **Metadata Settings...**
opens the generated-field, catalog-writing, local-model, prompt, and context
controls in a focused secondary dialog only when metadata generation is
selected. Canceling that secondary dialog restores its entry-state values;
preferences are still written only when the primary Prepare Photos action is
confirmed.

The dialog rejects an empty task selection, metadata generation without a
local model, and metadata generation with no output fields. `replaceSS` and the
top-level keyword behavior remain compatibility-reserved pending a product
decision.

Prepare Photos deduplicates stable source IDs before creating an operation.
When every unique photo is already complete, it performs no preview/export or
backend work and shows a successful already-complete message. Live success and
failure captions derive from mutually exclusive operation-item counts plus
preflight-complete or unresolved photos.

### Learn From My Edits

Scope and `forceRetrain` (now labeled **Update previously learned examples**)
map to the existing training operation. Eligibility remains RAW/DNG-only.
Selection snapshots, bounded preflight/upload chunks, stable-source
deduplication, durable operation items, cancellation, and the single final
rebuild/activation sequence are unchanged.

When updating an existing example, training reuses its stored RAW-preview
vector and complete source metrics only if the full schema/model/preprocessing
stamp and current RAW-file fingerprint still match. Changed, stale, incomplete,
or non-RAW evidence is recomputed. This avoids repeated RAW extraction and
SigLIP inference without weakening the neutral-source contract.

### Apply My Style

| UI choice | Effective behavior |
| --- | --- |
| Scope | Uses the selection snapshot captured before the modal opens |
| Style strength | Interpolates current settings toward learned absolute targets |
| Profile / HDR Off, Suggest, Auto | Preserves separate evidence and compatibility gates |
| Create virtual copies | Applies to copies in a uniquely named `StyleAI <YYMMDD-HHMMSS>` collection when enabled; defaults on unless an existing preference says otherwise. The completion dialog names the collection without making it Lightroom's active source. |
| Review each proposed edit | Opens the existing per-photo review flow; defaults on |
| Allow crop / straighten | Separate opt-in controls; both default off. Enabling either permits, but does not force, that action: independently learned crop/rotation applicability must reach the conservative inference gate. |
| Burst coherence | Automatic and conservative; no permanent preference. Bounded ordered batches may show “Coherent burst edit” after temporal, visual, EXIF/source, policy, and rendering-partition checks. Every photo retains per-photo review, geometry/rendering decisions, history, receipts, and readback. Unsafe members fall back independently. |

The trained workflow requires the local service and SigLIP2, but no
metadata model. Inference history, application events,
idempotent full-strength behavior, clamps, and catalog write transactions are
unchanged.

The production service kill switch `STYLEAI_EDIT_BURST_COHERENCE=0` restores
the independent path without changing stored preferences or schemas. The
stricter `global_target_reuse` implementation is disabled by default and can be
enabled only for developer evaluation with
`STYLEAI_EDIT_BURST_EXACT_REUSE=1`.

### Review and maintenance

- Metadata review preserves keyword selection, edited generated text,
  de-cluttered comparison, save/discard behavior, and catalog writes.
- Edit review preserves the global-edit choice and exposes recipe details as
  read-only bounded content.
- Edit outcome labels never Undo Develop settings and remain evaluation-only.
- Find More Training Examples resolves recommendations before constructing its
  window. Empty results use a compact informational state; populated results
  retain filtering, policy details, Library selection, and all three
  evaluation-only feedback labels.
- Rebuild creates and validates a replacement generation; the active generation
  remains available unless activation succeeds.
- Training deletion removes saved training examples and learned styles only.
- Database backup/restore does not back up or restore Lightroom catalogs,
  photo files, or Develop edits.

### Plugin Manager

- Status & Setup reports the background service, SigLIP2, and
  optional metadata source without relying on color alone.
- Manage Local Models offers built-in llama.cpp, a manually configured
  loopback API or Disabled as mutually exclusive radio buttons. Only the
  custom API reveals URL, model ID, masked optional key and Test connection.
  The server controls runtime defaults. Test uses a synthetic sample. Save
  commits validated settings. Cancel leaves the previous configuration intact.
- Repair Background Service starts an offline service or restarts a reachable
  one; it does not delete catalog-local data.
- The Styles summary reports factual saved-example and active-style counts.
  Training deletion is available only in Styles & Training maintenance.
- Data & Recovery retains validated backup export, same-catalog restore with
  rollback, and removed-photo cleanup with a pre-cleanup backup.
- Database statistics remain available to diagnostics and tests but are not a
  user-facing Plugin Manager action.
- Preview acquisition is automatic and falls back to Lightroom export after
  failures or repeated timeouts.
- Processing-load overrides live in Diagnostics and map to automatic,
  lower-resource, or faster operation. Maximum is no longer a user-facing
  choice.
- Diagnostics retains the explicit capture opt-in, destination, Reveal, and
  safe Clear controls because those actions configure and manage that setting.
- Updates retains automatic-check configuration and status; manual checks are
  launched from Help > Plug-in Extras.
- Support reports launched from Help contain system details and available
  StyleAI logs, never the Lightroom catalog or original photos.

## Debug capture contract

Diagnostic LLM image capture is authorized only when the explicit
`captureLlmInputs` checkbox is true; it defaults false. The plug-in transmits
both backend authorization fields from that one opt-in, and the backend ignores
a legacy audit flag without `diagnostic_mode`.

The destination is created lazily on first authorized capture. Defaults use the
platform support/state directory, retention is bounded to 50 request groups and
512 MiB, and Clear removes only recognized StyleAI capture groups. Clearing the checkbox stops capture immediately.

## Preference cleanup classification

| Preference / state | Classification | Treatment |
| --- | --- | --- |
| `captureLlmInputs`, `captureLlmInputsPath` | Active | Explicit diagnostic capture opt-in and destination |
| `debugMode`, `enableDeveloperOptions` | Obsolete | Wrapper toggles removed; existing stored values are ignored |
| `auditLlmInputs`, `auditLlmInputsPath` | Migration-only | Never migrate enabled state; retain old path once |
| `usePreviewThumbnails` | Compatibility-reserved, ignored by current UI orchestration | Preview acquisition is automatic with export fallback |
| `exportSize`, `exportQuality` | Compatibility-reserved, currently unused | Removed from Plugin Manager state; defaults retained to avoid upgrade churn |
| `indexingBatchSize` | Compatibility-reserved, currently unused by UI orchestration | Removed from Plugin Manager state and Prepare writes |
| `forceFreshPreviews` | Ineffective | Removed from the UI; existing stored value is ignored |
| legacy adjustment-group and composition-mode UI preferences | Ineffective for the retained predictive form | Removed from dialog state; supported request fields remain visible |
| `replaceSS` | Hidden-active / unresolved | Behavior preserved; no new control added |
| `useTopLevelKeyword`, `topLevelKeyword` | Active compatibility behavior / unresolved | Behavior preserved pending product direction |

## Layout exceptions

Most containers, long text, and editors use horizontal/vertical fill and all
content-heavy dialogs are resizable. Workflow dialogs begin at a bounded
reading width (normally 620 points, with wider list/editor workspaces at
660–740 points) and may expand when resized. This explicit initial width is
required because Lightroom calculates modal geometry from each child's
unwrapped intrinsic width; `wrap` plus `fill_horizontal` alone does not bound a
long localized sentence or popup menu.

Supporting descriptions use Lightroom's regular system text by default rather
than forcing the small caption style. Native controls still inherit the host OS
and Lightroom text metrics. Explicit dimensions remain only for:

- bounded initial dialog reading widths and popup menus;
- bounded photo previews;
- bounded prompt, log, recipe, keyword, and metadata scrollers;
- compact sliders and numeric values;
- learned-style `simple_list`, because Lightroom's mixed
  control width sharing is unreliable across platforms.

These exceptions require visual verification in Lightroom on macOS Tahoe or
newer and Windows scaling configurations before release.
