# Contributing to StyleAI

StyleAI is an AGPL-3.0 local-first Lightroom Classic plug-in. Read
[`AGENTS.md`](AGENTS.md) and the [architecture guide](docs/wiki/Architecture.md)
before changing behavior.

## Development setup

Requirements: Git, `uv`, Python 3.12+, and Lightroom Classic for integration
testing.

```sh
git clone https://github.com/YOUR_USERNAME/StyleAI.git
cd StyleAI
bash scripts/setup-local-uv-env.sh
```

The backend environment is locked by `server/pyproject.toml` and
`server/uv.lock`. Use `uv add`/`uv add --dev`; never add `requirements.txt`.

Register `plugin/StyleAI.lrdevplugin` through Plug-in Manager for source
testing. Support and developer actions live in **Help > Plug-in Extras**.
The package labels copy the same canonical plug-in.

## Implementation rules

- Keep the service loopback-only and catalog-local. Do not add cloud providers,
  remote hosts, telemetry, or cross-catalog routing. Keep optional local API
  keys in Lightroom encrypted storage and out of logs and job data.
- Put HTTP parsing in `server/src/routes`, business logic in `services`, and
  local metadata runtime integration in `providers`.
- Surface user errors in Lightroom through `ErrorHandler`; log Python
  exceptions through the configured logger with `exc_info=True`.
- Run long Lua work asynchronously with `LrTasks.pcall`; batch catalog writes
  and never yield inside a write transaction. The service watches for Lightroom
  exit independently. Do not register a Lightroom shutdown callback.
- Preserve durable operation jobs, resource admission, catalog ownership,
  atomic policy activation, immutable edit history, and the distinction between
  visual-index and training collections.
- Learned editing predicts absolute targets and abstains on ambiguity. Do not
  introduce genre taxonomies or keyword-based membership gates.
- Update tests when behavior changes and update user/architecture documentation
  in the same pull request.

## Validation

Install Lua and luac on PATH for full validation. CI selects Lua 5.1 and
checks both executables. The focused command accepts pytest paths, IDs and
filters relative to `server`. The other commands require all selected cases
to execute and fail on skips. Run from the repository root.

| When | Command | Checks |
| --- | --- | --- |
| Editing a feature | `uv run --project server --locked python server/scripts/check_suite.py focused test/test_routes_index_options.py` | One process, no coverage |
| Before committing and on PRs | `uv run --project server --locked python server/scripts/check_suite.py regression --base main` | Manifest, syntax, isolated Python and Lua tests, durations, coverage and missed changed lines |
| After major changes | `uv run --project server --locked python server/scripts/check_suite.py extended` | Regression plus marked stress, dependency and frozen comparison cases, synthetic policy evaluation and scaling |
| Before platform packaging | `uv run --project server --locked python server/scripts/check_suite.py release --lua51` | Extended plus a verified disposable plug-in package under Lua 5.1 |

Run `bash server/scripts/lint_format.sh`, `luacheck plugin/StyleAI.lrdevplugin`
and `stylua --check plugin/StyleAI.lrdevplugin` (StyLua 2.4.1). Changes to
editing policies or recommendations also require the extended gate.
**Server tests** validates the code. **Build test packages** adds temporary
downloads. To ship a version, follow the [release guide](docs/wiki/Developer-Guide.md#publish-a-version)
and run **Prepare new release**. Reserve `codex/release-v*` branches for that
workflow. Merging one into `main` starts **Create draft release**. Pushing a
matching version tag directly also starts it. Publication is always manual.

### Interpreting results

- The gate measures executable statements and branch outcomes in `server/src`
  separately. Initial minimums are 75% and 65%. Raise each in small increments
  after repeated stable runs towards 85% and 80%. Passing either percentage
  cannot compensate for missing the other. Use `--base REV` to list missed
  statements on edited lines. CI uses the PR base or previous main commit.
- Cover failure and recovery for every data mutation, even when the gate passes.
  Keep tests of distinct outcomes even if they cover the same lines. Prefer
  running Lua with controlled SDK boundaries to comparing source text.
- Inspect the slowest calls and grouped warnings in the job log. The repeated
  NumPy shape warning comes from joblib deserialization. Retest when updating
  the lockfile and keep new warnings visible. Reproduce intermittent failures
  with the failing node ID in focused mode, then with the original gate.
  Record both results and investigate differences in order, worker state or
  timing. A successful rerun alone does not resolve a failure.
- Use only synthetic inputs and disposable databases for automated checks.
  Separate real-catalog evaluators and live providers require explicit approval.
  For Lightroom acceptance, use **Help > Plug-in Extras > Developer: Run
  Automated Tests...** and [the manual matrix](docs/UI_HUMAN_TEST_MATRIX.md)
  in a disposable catalog. Check write transactions, active generation changes,
  exact Develop readback, cancellation, restart and backup recovery there.

## Documentation and localization

- Source wiki pages live in `docs/wiki/`; `Project-README.md` is generated from
  the root README by `bash scripts/build-wiki-pages.sh`.
- Wrap all user-visible Lua strings in `LOC()`.
- Keep `TranslatedStrings_en.txt`, `TranslatedStrings_ca.txt`,
  `TranslatedStrings_de.txt`, `TranslatedStrings_es.txt`, and
  `TranslatedStrings_fr.txt` synchronized. Run `python sync_translations.py`
  and the plug-in validator, then inspect any locale the sync helper does not
  update mechanically.

## Pull requests

Keep changes scoped, explain data or compatibility effects, list exact checks
run, and identify Lightroom-only validation that remains. Never include
catalog databases, photos, model caches, logs, diagnostic captures, or secrets.
