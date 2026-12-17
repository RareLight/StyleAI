# Developer Guide

This guide describes the current StyleAI frontend/backend contract. Repository
rules in [`AGENTS.md`](../../AGENTS.md) are authoritative.

## Setup and packages

StyleAI requires Python 3.12+ and uses `uv` exclusively:

```sh
bash scripts/setup-local-uv-env.sh
cd server
uv run python scripts/download_models.py
```

The setup script installs a uv-managed Python in `server/.python-managed` and
creates `server/.venv` from `uv.lock`, including development dependencies. It
does not require Conda or system Python. The venv references that local Python;
keep both directories together and rerun the setup script after moving the
checkout. Both are ignored by Git. Use `--no-dev` for runtime dependencies only.

Building the pinned `llama-cpp-python` dependency from source requires a C++
toolchain (Xcode Command Line Tools on macOS or Visual Studio C++ Build Tools
on Windows). Frozen packages include the native libraries. The release smoke
test loads both llama.cpp and mtmd with an empty offline cache.

The checked-in `plugin/StyleAI.lrdevplugin` is the canonical deployed source.
It registers normal photography workflows under **File → Plug-in Extras** and
support/developer workflows under **Help → Plug-in Extras**. No toggle,
separate development plug-in, or separate database is required. Diagnostic
image capture remains an individual opt-in under Plug-in Manager → StyleAI →
Diagnostics and defaults off.

Generate a disposable package when needed with:

```sh
python scripts/package_lrc_plugin.py release
```

### Local metadata model benchmark

**Help → Plug-in Extras → Developer: Benchmark Local LLM Tagging &
Metadata...** compares local models from the saved source. Select photos before opening the dialog. StyleAI
creates a named collection under **StyleAI → Benchmarks** so you can revisit
the same set without changing Lightroom’s active source.

1. In **Models & Report**, select one or more models. Choose whether to warm
   each model up and whether to include thumbnails in the local HTML report.
2. In **Metadata Output**, choose the fields, language, keyword hierarchy,
   and optional context. All four output fields start enabled.
3. In **Prompt & Sampling**, review the shared prompt. Temperature and output
   limits are editable for built-in models. Custom APIs use their own defaults.
   Check the call estimate and choose **Run Benchmark**.

Use 24–32 varied photos for a normal comparison; eight is adequate for a smoke
test, while larger sets are better reserved for final long-run validation. The
dialog shows measured requests, excluded warm-ups, and total model calls, and
asks for confirmation above 32 photos. It never truncates or samples the frozen
Lightroom selection silently.

Do not confuse this with **Developer: Benchmark Indexing Throughput (256+
Photos)...**. That older utility deliberately needs a much larger set to
saturate Lightroom preview, embedding, worker, and batch pipelines; it does not
call a local LLM.

The workflow prepares each 1024-pixel Lightroom proxy once and reuses those
exact bytes for every model. It performs an optional excluded warm-up request,
runs models successively with effective LLM concurrency one, records normalized
metadata and timing per photo, and uses a catalog-local `metadata_benchmark`
operation for cancellation. It does not write generated titles, captions, alt
text, or keywords to Lightroom or either Chroma collection.

Each selected model runs once over the set. The provider controls speculative
decoding and any draft models. StyleAI uses ordinary inference without a
pairing check, decoding override, or extra baseline run. Provider-reported
token counters remain available in CSV and JSONL when supplied. Missing
counters do not imply a particular decoding mode.

When the run ends, StyleAI reveals `report.html` in the catalog folder under

```text
styleai.db/evaluation_reports/llm-metadata-<timestamp>/
  manifest.json
  results.jsonl
  comparison.csv
  summary.csv
  report.html
```

Open **report.html** in a browser. **Performance** shows measured timings,
successes, failures, and output checks. **Photo review** groups titles,
captions, alt text, and keywords from all models beside each photo. Use the
previous and next links to compare photos, or return to the performance table.
Warm-ups are excluded from the photo review and measured statistics.

By default, the self-contained HTML file includes one JPEG thumbnail per
reviewed photo, up to 480 pixels on the long side. It is derived from the
same proxy sent to the model, re-encoded without EXIF outside the timed call.
Treat the file as private. Clear **Include photo thumbnails in report.html**
before running for a text-only report. The CSV, JSONL, and manifest contain
no image data. If no thumbnail is available, the report keeps the model
results and labels the missing preview.

The manifest records the prompt, fixed settings, model order, stable photo IDs,
proxy dimensions, and runtime versions without absolute source paths or image
bytes. `results.jsonl` is flushed incrementally, so canceled and partially
failed runs remain inspectable. Human verification should compare the proxy
hash repeated for a photo across models and confirm catalog/Chroma metadata is
unchanged. The report writer validates its Lightroom SDK dependencies before
processing, uses `LrFileUtils` rather than restricted standard-Lua filesystem
calls, and records its implementation version in the manifest. Malformed model
responses and unexpected Lua errors fail with an actionable benchmark dialog;
they do not write generated metadata to Lightroom.

`summary.csv` uses explicit units for end-to-end throughput and latency:
photos/minute, images/second, seconds/image, photos/hour, projected hours for
1,000 and 10,000 photos, mean/median/p90/p95, standard deviation, and coefficient
of variation. These photo-level rates are the primary cross-backend comparison.
Token throughput remains available but is backend-specific. Each JSONL and CSV
result also contains deterministic contract checks for requested-field presence,
the 12-keyword limit, exact normalized duplicates, forbidden placeholders, text
length, and caption/alt-text lexical overlap. These checks describe output
discipline only; they are not visual-correctness or semantic-quality scores.

On macOS, `scripts/styleai-installer.sh redeploy` is a source-development tool.
Lightroom must be stopped. The command stops the recognized StyleAI process on
port 19819, stages and verifies a complete `StyleAI.lrdevplugin` copy, then
atomically replaces the Modules copy. On next launch, that development plug-in
resolves the current checkout's `server/src/styleai_server.py` and starts it
through `uv`. A packaged release instead launches its bundled backend binary.
Run `scripts/styleai-installer.sh verify` to compare the installed tree with the
canonical source without changing either copy. Install and redeploy also print
one deterministic SHA-256 fingerprint covering every relative path, file
content, symlink target, and empty directory in the complete plug-in tree. The
same fingerprint validation protects disposable packages, so stale files,
missing files, extra files, and mixed-version builds are visible immediately.

## Component boundaries

- Lua owns Lightroom selection, proxy export, progress, dialogs, catalog
  metadata, collections, virtual copies, and Develop application.
- `server/src/routes` owns request validation and response serialization.
- `server/src/services` owns durable jobs, admission, image processing,
  persistence, training, policy inference, recommendations, and evaluation.
- `server/src/providers` contains the built-in and custom vision adapters.
  Learned editing is LLM-free.

REST is fixed to `127.0.0.1:19819`. Responses use:

```json
{"results": {}, "error": null, "warning": null}
```

Substantive requests refresh the backend idle timer when they start and again
when their response completes. This prevents a single long local-model or ML
request from exhausting the idle window while it is still doing useful work.
Lightweight `/ping`, `/health`, and status polling remain excluded so they do
not keep an otherwise orphaned backend alive.

New endpoints must preserve this envelope and catalog ownership checks. The
main API groups are `/initialize`, `/operations`, `/index*`,
`/metadata/generate_batch`, `/training*`, `/styles*`, `/style_edit*`, `/db*`,
and service health/lifecycle routes.

## Catalog identity and storage

The active catalog's parent directory contains `styleai.db`; keep each catalog
in its own directory. One backend process may bind to only one database path.
The database contains a generated `catalog_database_id` used to reject backup
marker mismatches; it is not Lightroom's catalog UUID. Stable global photo IDs
link Lightroom photos to backend records.

```text
styleai.db/
  chroma.sqlite3                  Chroma metadata/index database
  <Chroma segment files>          image_embeddings and edit_training vectors
  styles.sqlite                   jobs, policies, reviews, history, ownership
  policy_v2_models/<generation>/  immutable joblib artifacts
  evaluation_reports/             local evaluation output when requested
```

Never join the two Chroma collections implicitly or treat their counts as
interchangeable. Traverse large collections with `count()` and bounded pages.

SQLite schema changes use `server/src/migrations/versions/00X_*.py`. Define
`upgrade(conn)` and keep migrations forward-only and idempotent where practical.
Packaged builds must include this directory; missing migration modules make a
clean frozen database unusable.

## Lightroom concurrency and teardown

- Capture target photos before opening a modal dialog.
- Run long work in `LrTasks.startAsyncTask` and use `LrTasks.pcall` for normal
  asynchronous error boundaries.
- Never yield inside `withWriteAccessDo` or `withPrivateWriteAccessDo`. Perform
  one catalog write transaction per batch.
- During long loops outside transactions, macOS needs
  `LrTasks.yield(); LrTasks.sleep(0.01)`.
- `WorkCoordinator.lua` bounds Lightroom export, backend request, catalog-write,
  and Develop/UI lanes across simultaneous user workflows.
- Do not query a newly created collection set in its creation transaction;
  track it in memory until commit.

StyleAI deliberately does not register `LrShutdownApp`. Lightroom 15.5 can
deadlock while dispatching a shutdown callback's completion function, even when
the callback performs no cleanup. A plug-in launched backend runs with
`--lightroom-managed`: it verifies a Lightroom Classic owner process before
binding catalog state, then an independent watcher rechecks that pinned owner
every second and exits when it disappears — even while work is live. Shutdown
is bounded: cancellation is set immediately, a cleanup worker makes a
best-effort pass at interrupted session state and owned markers, and a deadline
thread force-exits the process after five seconds plus a short response flush;
a marker that outlives the deadline is retained for conservative recovery.
Managed backends load SigLIP2 lazily on first use. Manually started backends
keep the idle fallback: unload idle SigLIP2 weights after 10 minutes and exit
after 10 request-idle minutes when no live operation/admission/index work
exists.
Explicit developer redeploy uses `scripts/server.sh stop`, which cancels,
requests shutdown, verifies the port, and escalates only against a recognized
StyleAI PID.

On macOS, the plug-in writes a one-shot `launchd` job plist into the catalog
folder and bootstraps it with a unique label (`RunAtLoad=true`,
`KeepAlive=false`) for the development virtualenv, `uv run`, and
packaged-binary variants alike. This
keeps the backend lifetime and signal ownership independent of Lightroom while
passing the exact catalog `--db-path` and `--lightroom-managed` on every
launch; nothing restarts the service automatically, so **Repair** performs an
explicit shutdown plus start. The backend also converts `SIGTERM` into its
bounded shutdown path so a process-manager stop records session state and
removes only its owned lifecycle markers.

## Durable operations and resource admission

Indexing, metadata, training/discovery, recommendations, and editing create
catalog-local operation jobs. Each photo has its own state. A backend result
that still needs a Lightroom metadata or Develop handoff remains nonterminal;
Lightroom records the final success, failure, or cancellation.

Acquire all required resources atomically through
`services.operations.admission`. Accelerator and local-LLM capacity are
process-wide, so starting several Lightroom tasks does not multiply model
concurrency. Indexing and tagging requests queue; local LLM concurrency is one
by default. Catalog writes are short critical sections. Maintenance uses a
writer-preferring barrier that drains inference-to-commit work before backup,
restore, prune, reset, migration, or policy activation.

Plug-In Manager's Data & Recovery controls add a UI-level single-flight guard:
export, restore, and prune disable together before asynchronous work starts and
report completion through both a temporary Lightroom bezel and a durable inline
summary. File/archive selection and destructive confirmation run while Plug-In
Manager owns focus so macOS cannot hide them behind the parent window. Backend
maintenance admission remains authoritative.

Training operation fingerprints use the sorted, complete deduplicated source-ID
set plus an explicit fingerprint schema, scope, and force-retrain state. The
fingerprint includes examples preflight currently considers complete, while job
items contain only examples that actually need work. Training keeps coalescing
disabled, so the fingerprint provides deterministic audit/retry identity without
attaching two active training requests to one job.

Hardware detection sets startup maxima. Apple Silicon limits account for
unified memory; the runtime pressure governor can lower CPU, GPU batch,
in-flight image bytes, and queue use under pressure. Explicit `STYLEAI_*`
environment values are advanced overrides, not normal product settings.

For Pillow inputs, call `thumbnail()` before `convert("RGB")` to avoid decoding
a full-resolution RGB allocation. Keep tokenizer fallback separate from vision
weight loading so model initialization cannot happen twice.

## Prepare Photos and local metadata

Visual analysis creates canonical, target-independent SigLIP2 embeddings in
`image_embeddings`. Embedded RAW previews are preferred for embeddings while
the Lightroom-rendered proxy remains the input to local-LLM captions and
keywords. Each vector carries a source fingerprint plus provenance, model,
preprocessing, schema, and source-metric fields. Editing treats any incomplete
or mismatched stamp as a cache miss. If analysis and metadata are requested
together, the photo's embedding must commit before its metadata phase begins.

Lua sends metadata through `/metadata/generate_batch`. Every accepted item
retains its own image bytes until its own vision inference finishes. Burst or
similarity information may improve scheduling, but complete keywords, title,
caption, and alt text must never be cloned between photos. Missing pixels must
fail closed or use an explicitly text-only operation.

The metadata route propagates the durable operation ID into every worker item.
It checks scoped cancellation while waiting for an upstream embedding, during
resource admission, and before queued local-model inference. Canceling closes
submission, releases cached image bytes, and prevents late results from
changing canceled operation items. The process-wide watchdog remains reserved
for service shutdown.

The built-in provider runs llama.cpp inside the backend. `POST /models/preview`
lists one source without changing the active provider. `POST /models/download`
accepts only a curated key. `GET /models/download` reports progress. Verify the
repository revision, file sizes, and both SHA-256 hashes in
`services/vision_models.py` when changing the catalog. The runtime loads only
on inference and releases its context on model change, provider switch or idle
unload.

The optional `custom` source accepts a loopback HTTP `base_url` and explicit
`model_id`. The optional `api_key` is stored using LrPasswords, sent over
loopback to activate or test the endpoint, and used as a Bearer token.
Only **Test connection** and inference send requests to the custom server.
The chat body contains only `model`, `messages` and `response_format`.
`POST /models/test` builds a synthetic sample inside the service. The model
key binds the normalized endpoint and exact ID to prevent queued work moving
to a different endpoint. Only the original ID goes into the outgoing chat
request. See [the endpoint contract](Help-Choosing-AI-Model#server-requirements).

Diagnostic image capture requires the explicit Capture
opt-in, is created lazily, and is bounded by group count and bytes.

## Editing-policy training

`Learn From My Edits` accepts RAW/DNG photos, extracts target-independent source
evidence plus absolute Develop targets, and excludes panoramas. It uploads
bounded chunks and performs one rebuild only after the complete upload. A
stable-ID preflight prevents exporting examples already stored unless the user
requested an update. Lightroom deduplicates source IDs and sends preflight in
bounded pages, so the endpoint's per-request limit is not a catalog ceiling.
Compatible canonical vectors are reused. An explicit update may also reuse the
existing `edit_training` RAW-preview vector and source metrics when its complete
contract stamp and current RAW-file fingerprint match. This is a bounded batch
lookup, not trust-by-photo-ID; changed or incomplete evidence falls back to RAW
extraction and pressure-aware batched SigLIP2 inference.

Within compatible HDR/profile partitions, burst groups preserve validation
boundaries. Production chooses among the stable baseline, reduced-rank ridge,
weighted PLS, and eligible multi-task Elastic Net. Policy identity begins with
grouped out-of-fold target residual behavior; normalized source embeddings then
establish whether a component is recognizable. Genre, lighting, keywords,
camera, and lens do not define styles.

All multi-output estimators fit robustly normalized target coordinates and
invert that transform at prediction time. This prevents Kelvin, crop, or other
large-unit targets from dominating small-unit controls. Rebuilding is required
when the policy algorithm version changes.

Experts and policy-local residual correction are retained only after material
held-out improvement with adequate support and stable selective coverage. Large
validation searches use bounded deterministic burst-safe samples; the selected
global model still fits all curated examples.

Build a full inactive generation, validate relational rows and artifacts, and
activate it atomically. A failed build leaves the previous generation active.
Custom names, recommendation feedback, and edit history are generation-
independent.

## Rendering state and edit application

HDR and camera profile are separate categorical decisions. Their selectors use
target-independent embedded RAW previews and catalog-observed, camera-compatible
profiles. **Suggest** and **Auto** use different gates; Auto requires stricter
burst-preserving precision/uncertainty evidence, an exact continuous artifact
for the effective rendering state, and exact Lightroom readback. Profile
selection conditions on effective HDR.

Auto application writes HDR/profile first, reads it back, and aborts slider
application on substitution or mismatch. The Lightroom 15.5 Nikon Z7 capability
study verified custom profile/HDR application and restoration; Undo worked,
while Redo did not survive the SDK transaction sequence. Do not promise or
simulate Redo. Use the developer capability spike on disposable virtual copies
when validating a new Lightroom version, camera/profile family, or unavailable-
profile behavior.

The policy predicts absolute targets. Application uses
`current + strength * (target - current)`, so full strength equals the learned
target and repeated full-strength application is idempotent. Clamp to supported
Lightroom and learned bounds. Ambiguous membership, missing partitions, or
insufficient target-independent evidence abstains instead of falling back to an
LLM or unrelated policy.

Apply My Style uses the versioned multipart `style-edit-batch-v1` contract.
Lua capture-time-orders the operation and submits groups through one bounded
producer. Temporal continuity may extend a request to 64 photos while backend
accelerator work remains pressure-batched. The backend
business rules live in `services.edit_burst_coherence`; the route validates
catalog-local operation membership and per-item contracts. Candidate grouping
uses the 10-second/0.05 ceilings, bounded transitive components, and a
deterministic visual medoid. It never uses filenames, ratings, picks, keywords,
or current edits as membership evidence.

Every member first receives the ordinary production prediction. Moderate
members must independently agree on policy and effective rendering partition;
strict members additionally require RAW-preview provenance and tighter visual,
temporal, exposure, and color agreement. Exact reuse copies only
`GLOBAL_TARGET_REUSE_ALLOWLIST`, then re-interpolates from that member's current
settings. `STYLEAI_EDIT_BURST_COHERENCE=0` is the immediate kill switch.
`STYLEAI_EDIT_BURST_EXACT_REUSE=1` is an internal evaluation gate and must not
be enabled for release until the held-out and Lightroom checklist passes.

The first accepted request pins the operation job to one generation and schema
set. Retries and later chunks load that active-or-retired generation; pruning
cannot remove it until the operation becomes terminal.

## Recommendations and feedback

Recommendation generation runs as a cancellable background operation. One
batched Chroma query retrieves bounded neighborhoods around policy medoids.
Hard incompatibilities, existing examples, panoramas, rejected photos,
near-duplicates, and ambiguous matches are removed before burst deduplication.
Coverage, diversity, rating, and pick status rank only admitted members.

The Lightroom assistant stores a bounded review snapshot. **Helpful Example**,
**Fits, But Redundant**, and **Not This Policy** labels are durable evaluation
evidence; they never change the active model or thresholds automatically.

## Edit history, Undo, and explicit outcomes

Before returning a recipe, the backend stores an immutable inference containing
generation/policy/schema provenance, modeled keys, pre-edit fingerprint, and
absolute target. Lightroom appends idempotent application and readback events.

Reconciliation compares only modeled sliders and records observable
`reverted`/`diverged` states. It does not infer why a state changed or convert
Undo into a quality label. **Rate Selected AI Edits** explicitly appends
`accepted`, `rejected`, or `modified_and_kept` with a fresh readback. Rejections
are preference evidence, never numeric regression targets.

## Quality and performance evaluation

The same applied-edit assessment is available inside Lightroom through
**Help > Plug-in Extras > Developer: Evaluate Applied Edit Quality...**. The
Lightroom command and CLI below share one evaluator and write reusable,
versioned reports under `styleai.db/evaluation_reports`. Both paths are
evaluation-only: they do not retrain, change thresholds, or activate a policy.

```sh
cd server
uv run python scripts/evaluate_editing_policies.py
uv run python scripts/benchmark_policy_scaling.py
uv run python scripts/evaluate_catalog_policies.py --db-path /path/to/styleai.db
uv run python scripts/evaluate_applied_edits.py --db-path /path/to/styleai.db
uv run python scripts/export_policy_recommendation_reviews.py \
  --db-path /path/to/styleai.db --output /path/to/reviews.json
uv run python scripts/calibrate_policy_recommendations.py /path/to/reviews.json
```

Synthetic fixtures validate mathematical recovery and invariants. Catalog
evaluation performs burst-safe held-out fitting in memory and does not replace
the active generation. Recommendation and outcome calibration reports are
versioned, local, and evaluation-only. Applied-edit quality schema v2 includes
burst tier coverage, fallback reasons, policy/partition leakage, geometry
disagreement, and per-tier delivered-target corrections.

### Developer style-refinement spike

**Developer: Test Style Refinement...** is currently limited to QR-1/CV-1
evidence collection. Prepare two disposable virtual copies carrying the same
tracked StyleAI inference ID for every comparison, select all prepared copies,
and run the command from **Help > Plug-in Extras**. Quick Refinement compares
two bounded strengths along the existing learned target direction. Correction
Validation admits only a fresh readback matching an explicit Modified-and-Kept
outcome. The command restores both copies after each modal comparison and saves
choices locally; it does not build or activate a refined model yet. Do not use
originals or retained working copies for this developer gate.

Before handoff, run:

```sh
bash server/scripts/lint_format.sh
uv run --project server --locked python server/scripts/check_suite.py regression
```

Tests must use isolated temporary databases and mocked network/provider
boundaries. The regression command requires Lua and luac. CI uses Lua 5.1.
See `CONTRIBUTING.md` for focused, extended and release gates. For UI or
catalog changes, use the canonical plug-in, run its Lightroom tests from
Help > Plug-in Extras and follow `docs/UI_HUMAN_TEST_MATRIX.md` in a disposable
catalog.

## Release and documentation discipline

### Test a build

In [Actions](https://github.com/RareLight/StyleAI/actions), choose **Build test
packages → Run workflow** and select a branch. Open the finished run and
download the ZIPs under **Artifacts** within 14 days. The version stays the
same. Pushes to `dev` do this automatically.

### Publish a version

1. Merge the changes you want to ship into `main`. Ordinary merges run checks
   and leave the version alone.
2. Choose **Actions → Prepare new release → Run workflow** on `main`. Pick
   **patch** for fixes, **minor** for features, **major** for a new major
   version, or **custom** for an exact higher number. Choose **stable** for
   normal releases. For example, **minor** takes `0.8.2` to `0.9.0`.
3. Follow the run summary link to the pull request (PR) proposing the version
   change. Click **Create pull request** if prompted. Review the version files,
   approve pending checks if requested, and merge once checks pass.
4. **Create draft release** tags the merged commit, runs tests, builds both
   platforms and verifies their checksums. Open [Releases](https://github.com/RareLight/StyleAI/releases),
   edit the draft, review the notes and test both downloads before clicking
   **Publish release**. A green build can still be an unpublished draft.

**Testing a candidate?** Choose **rc** to create a prerelease like `v0.9.0-rc.1`.
Next, choose **continue-rc** with **rc** for another candidate or **stable**
to finish `v0.9.0`. Candidate users should download the final ZIP manually
because the plug-in compares only the three numbers.

**Runner unavailable?** Open the failed **Create draft release** run and
choose **Re-run all jobs**. This rebuilds the same commit. Never move its
tag. If the code needs a fix, merge it and prepare a newer version.

### Build an Apple silicon release locally

On a native Apple silicon Mac with `uv`, Git, and both `lua` and `luac` on
`PATH`, run from the checkout:

```sh
bash scripts/build-local-release.sh
```

This installs the locked development dependencies, validates the plug-in,
builds the backend in a temporary directory, and writes a ZIP and SHA-256
checksum to `dist/release/`. Before packaging, the smoke test verifies the
frozen child owns the connection, initializes a disposable catalog, and checks
that Chroma and all source migrations are present. It does not download models
or send a shutdown request to the service port. Port 19819
must be free for the smoke test; quit Lightroom and stop any existing StyleAI
service first. The default filename includes the Git commit and `-dirty` when
there are uncommitted changes. The plug-in's displayed version is taken from the
checked-in source; the filename does not change it.

To choose a label and destination:

```sh
bash scripts/build-local-release.sh --version v0.8.2 --output dist/release
```

Labels beginning with `v` must match the checked-in backend tag, including
any prerelease suffix. The validator also checks the plug-in, project and
lockfile versions. Existing archives with the same name are replaced. Keep enough
free disk space for the frozen backend and archive. Builds are unsigned and not
notarized. Upload the resulting ZIP and checksum to a GitHub release manually
when distributing a local build. The macOS script cannot build Windows binaries;
use the Windows CI job or build on a Windows x64 machine.

To package an already frozen backend on either platform:

```sh
python scripts/package_release.py --backend dist/styleai-server --platform macos-arm64 --version build-identifier
```

Use `windows-x64` on Windows. Archives contain the complete canonical plug-in,
backend, installation instructions, and license. Test on clean target machines
with Lightroom before publishing; the smoke test does not exercise Lightroom or
OS security dialogs.

Wiki sources live in `docs/wiki`. `Project-README.md` is generated from the root
README; run `bash scripts/build-wiki-pages.sh` after changing it. Keep all five
translation files synchronized and report any required Lightroom action after
changing data, features, or learned-model contracts.
