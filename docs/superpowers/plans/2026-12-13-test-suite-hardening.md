# StyleAI test suite hardening implementation checklist

**Goal** — Prevent false success in destructive actions, protect boundaries missed by mocks, and shorten the feedback loop.

**Scope** — December 13 audit of `453b0d1`. Baseline 787 local cases, 769 passing and 18 skipped in CI, 77.57% Python statements and 67.20% branch outcomes. The route inventory guides prioritization. Compatibility aliases alone do not each require new tests.

**Approach** — Use the existing Flask client, pytest, pytest-cov, xdist, temporary SQLite and Chroma stores, synthetic images and subprocess Lua harnesses. Keep the workflow definitions thin and reuse the same checks locally and on GitHub.

## Global constraints

Follow AGENTS.md. Use isolated local fixtures, Python 3.12+ and the locked server environment. Never access live providers or a real catalog. Never ship test hooks. No new package manager or telemetry. Work on codex/test-suite-hardening. Use the [validation commands](../../../CONTRIBUTING.md#validation) from the repository root. Preserve existing coverage of independent failure cases. No automatic publication.

## Review focus

A read failure must differ from end of collection. A pinned job must never switch models silently. A late completion cannot override cancellation. A stale or missing photo must never borrow another photo's metadata. Missing Lua must fail the required gate.

### 1. Protect generation pinning, rebuilds and offline evaluation

- [x] In `server/test/test_policy_runtime.py`, use temporary real generations, pin a job on A, publish B, invalidate caches, and predict with pinned A. Check active B stays active. Exercise missing, incompatible and mismatched artifacts with no silent fallback.
- [x] In the same file, hold a rebuild with events, submit overlapping requests and verify coalescing. Exercise cancellation, critical pressure, retry, terminal ledger state and resource release. Keep the real worker and admission, with a controlled fit. Join workers and restore globals.
- [x] Extend `server/test/test_policy_shoot_evaluation.py` to run the frozen reference child process on synthetic data in a clean disposable local Git reference. Verify identity, prediction IDs, rejection of invalid or dirty references and no active model mutation. No network. Keep the existing snapshot checks.
- [x] Run both files. Limit production edits to proven failures in the corresponding policy services with a red test first. Report the result.

### 2. Exercise indexing, EXIF and operation handoff

- [x] Replace the ineffective fallback in `server/test/test_service_index.py`. Exercise real metadata processing with two synthetic images, failing one parse. Verify metadata isolation by photo, embedding-only bypass and no live I/O. Add real IPTC, GPS and malformed JPEG coverage in `server/test/test_exif.py`.
- [x] Exercise `/index/check-unprocessed` with native and global IDs, stale, absent, current and metadata-only rows, shuffled responses and the 2000-ID boundary. Compare decisions with actual processing using isolated doubles only at storage and inference boundaries. Use `server/test/test_routes_index_batch_base64.py` or `test_service_index.py`.
- [x] Extend `server/test/test_routes_operations.py` to drive actual persisted jobs through premature submission completion, pending Lightroom handoff, final and duplicate receipts, missing jobs and cancellation. Check envelopes and durable states.
- [x] Run affected files. Limit production changes to proven failures with a red test first. Report the result.

### 3. Replace fragile assertions and reduce slow test work

- [x] Replace Python pagination simulation and redundant literal checks in `server/test/test_lua_workflow_contracts.py` with executable cases in `test_lua_training_preflight.py`. Cover empty, single, exact and over-page input, 5000 and 5001, order and deduplication. Preserve behavioral protection and useful static guardrails. Replace brittle checks for benchmark behavior where practical using an executable Lua harness.
- [x] Convert repetitive conversions in `test_routes_index_options.py` to named pytest parameters, preserving all meaningful inputs. In `test_service_metadata.py` replace the real retry sleep and verify delay, count and final result.
- [x] In `test_operations.py` synchronize on actual waiters, propagate thread failures, and keep a small deterministic regression plus a 25-iteration stress case marked `extended`. In `test_server_lifecycle.py` isolate the heavy tokenizer import, retain a real API import smoke marked `extended`, and keep the real stalled-process deadline test.
- [x] Run the affected tests including extended. No product changes.

### 4. Fail closed on destructive operations

- [x] Reproduce Chroma failures during the first and subsequent reads via both DELETE routes in `server/test/test_routes_training.py`. Cover backup failure, empty and multipage success, failed deletes, retry and search isolation.
- [x] Consolidate aliases in `server/src/routes/training.py`. Fix `server/src/services/training.py` to report partial failure, require bounded verified progress and preserve the recovery backup. Ensure stale policies cannot serve after partial deletion.
- [x] Combine duplicate stats checks in `server/test/test_routes_db.py`. Exercise real export success, failed copy or publication, cleanup and destination preservation, empty prune and failed backup. Verify actual recovery with an isolated catalog.
- [x] Run focused route, training and catalog recovery checks, including proof that the original failure is caught.

### 5. Run consistent local and CI gates

- [x] Add focused, regression, extended and release validation commands under `server/scripts`. Keep an easy single-process path and duration reporting. Keep all core regressions in PRs. Exercise expensive stress and scaling checks separately.
- [x] Implement tested independent statement and branch floors of 75% and 65% using coverage JSON. Publish missed changed lines, timings, skips and coverage. Make unexpected skips fail the required run. Document progressive targets of 85% and 80% after stable measurements.
- [x] Install and verify Lua and luac 5.1 in `.github/workflows/server-tests.yml`. Include packaging, translation, installer, spec and tooling changes. Remove duplicate branch lint during PRs. Ensure release validation runs before publication and provide opt-in extended runs.
- [x] Update `CONTRIBUTING.md` and link this checklist in `docs/README.md`. Include warning triage, repeat failures, branch thresholds, release and human acceptance procedures. Keep release builds identical.
- [x] Run gate self-tests including negative cases, Ruff, Lua syntax, manifest and lint, whole regression and extended suites, synthetic ML checks and disposable packaging. Record timings and remaining external checks.

## Acceptance

- [x] Review the integrated changes and verify the working tree contains only intended changes.
- [x] Record evidence and any remaining operator-only gates explicitly. Live Lightroom acceptance and signed publication require separate authorization.

## Verification record

December 13, 2026 on macOS arm64, Python 3.12.16 and Lua 5.1.5. The times below are single pytest runs. They exclude validation scripts, packaging and CI setup.

| Gate | Passed | Skips | Pytest time | Statements | Branch outcomes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Focused option parsing | 32 | 0 | 0.36 s | off | off |
| Regression | 859 | 0 | 19.29 s | 80.37% | 70.13% |
| Release including extended | 862 | 0 | 21.11 s | 80.54% | 70.22% |

- The focused command took 0.71 s including startup. Regression includes a two-iteration contention case and the real shutdown deadline. Extended adds 25 iterations, the real OpenCLIP import and the frozen reference comparison. Keep the full regression on pull requests. The measurements do not establish a whole-suite speedup.
- The new deletion cases initially produced eight failures. Both aliases reported success on first and later read failures. The corrected service fails before policy reset on an unreadable first page and reports verified progress on later failures. A real temporary Chroma store recovered both training rows and the active generation from backup after a forced failure halfway through deletion. Search data survived. Cross-store deletion can still require a retry or restore.
- Release executed 11,585 of 14,384 statements and 3,573 of 5,088 branch outcomes. All 35 changed executable statements under `server/src` ran against base `453b0d1`. The EXIF module went from 16 to 143 executed statements out of 164. After consolidating both training aliases, 24 of 74 decorated handler bodies still had no executed statements. Future risk reviews should prioritize single-example deletion, metadata removal, style reset and update handling.
- The two grouped warning sources were joblib's NumPy array shape assignment (1,014 deprecations) and physical CPU detection falling back to logical cores (three warnings). Both remain visible. Recheck compatibility on dependency updates.
- The synthetic evaluation completed with 240 examples and 120 burst groups. Normalized RMSE was 0.14636 for the global baseline and 0.00596 for the oracle partitions. Scaling completed at 600, 2,048 and 10,000 examples. These are fixture results only.
- Ruff lint and format, actionlint, StyLua 2.4.1, Luacheck, syntax, manifest and disposable plug-in validation passed. The 45 cases in the `test_lua*.py` files also passed under Lua 5.5.1. Translation sync on a disposable copy left all five locales unchanged.
- The disposable ad hoc macOS backend passed frozen startup, plug-in version and migration checks. The release archive passed SHA-256 verification and ZIP integrity testing. No installation or publication took place.

## Outside local validation

Hosted Ubuntu CI, Windows freezing, distribution signing and notarization remain unverified. Live Lightroom, real providers and user catalogs were excluded. Use the [manual matrix](../../UI_HUMAN_TEST_MATRIX.md) in a disposable catalog for Lightroom acceptance when authorized. No schema, model, grouping, EXIF extraction or source evidence changed.
