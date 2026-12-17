# Documentation Maintenance

This repository uses docs-as-code for user, developer, and GitHub Wiki
documentation. Documentation must describe reachable production behavior; old
implementation plans must be marked as completed records rather than current
architecture.

## Implementation and release-gate checklists

- [Test suite hardening checklist](superpowers/plans/2026-12-13-test-suite-hardening.md) records the coverage audit, regression gates and recovery tests.
- [Editing policy training and inference validation plan](EDITING_POLICY_VALIDATION_PLAN.md)
  records the ML audit baselines, proposed implementation, whole-shoot benchmark,
  and blind Lightroom review protocol.
- [`INDEXING_RECOVERY_AUDIT_IMPLEMENTATION_CHECKLIST.md`](INDEXING_RECOVERY_AUDIT_IMPLEMENTATION_CHECKLIST.md)
  tracks the stable-ID, cancellation, bounded training-preflight, progress,
  validation, and repository-cleanup fixes identified by the August 2026
  indexing recovery audit.
- [`APPLY_STYLE_BURST_COHERENCE_IMPLEMENTATION_CHECKLIST.md`](APPLY_STYLE_BURST_COHERENCE_IMPLEMENTATION_CHECKLIST.md)
  tracks the implemented conservative batching/coherence foundation and the
  remaining held-out and human release gates for exact target reuse.

## Local photo descriptions

- [Choosing a Local Metadata Model](wiki/Help-Choosing-AI-Model.md) covers
  built-in llama.cpp, the shared Hugging Face cache and manual local APIs.
- [Lightroom validation](UI_HUMAN_TEST_MATRIX.md#local-models) covers source
  switching, model downloads, authentication and captioning checks.

## Source of truth

- Repository/agent contracts live in `README.md`, `CONTRIBUTING.md`,
  `PRIVACY.md`, and `AGENTS.md`.
- Current architecture and user guides live in `docs/wiki/`.
- UI behavior contracts and human validation live in `docs/UI_*`.
- JSON evaluation contracts live in `docs/schemas/`.
- Every Markdown file in `docs/wiki/` is published; `Home.md` is the wiki home.
- `Project-README.md` is generated from `/README.md`; component documentation is
  maintained directly in `docs/wiki/`.

## Automated publishing

The workflow `.github/workflows/publish-wiki.yml` publishes docs to the repository wiki:

- Triggered on push to `main` when docs or README files change
- Can also be started manually via `workflow_dispatch`

## Local regeneration and checks

You can run the publisher script manually if you have push access:

```bash
bash scripts/publish-wiki.sh
```

Regenerate README-derived wiki pages after changing the root README:

```bash
bash scripts/build-wiki-pages.sh
```

Before handoff, inspect repository links and stale terminology, run the plug-in
validator, and run code validation appropriate to any behavior documented in
the same change. Publishing requires:

- `GITHUB_REPOSITORY` (for example `RareLight/StyleAI`)
- `GITHUB_TOKEN` with write access to the wiki
