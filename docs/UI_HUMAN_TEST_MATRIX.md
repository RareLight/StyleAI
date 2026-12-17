# StyleAI UI Human Test Matrix

Use a backed-up disposable Lightroom Classic catalog. Do not confirm deletion,
pruning, or restore actions against the production catalog.

## Local models

1. Open **Manage Local Models…** from Plug-in Manager and from onboarding.
   Check that labels, long names, download sizes and status messages fit on
   both platforms. Changing the source and choosing Cancel keeps the saved
   model. Confirm only one radio button is selected. The URL, model ID,
   masked API key and Test appear only in custom mode. Change the URL and
   check that the key clears. Save a disposable key, reopen and verify
   masking, then clear it, save, and verify unauthenticated access. Check
   that Prepare Photos and the benchmark hide custom API sampling controls.
2. With an empty test cache, download the smaller bundled model. Check progress,
   close and reopen the dialog, then save the installed model. Restart offline.
   Confirm the model is still offered and no second download is required.
3. Generate captions for two visually different images in Prepare Photos.
   Check that each caption describes its own photo. Confirm that the benchmark
   lists only installed choices. Configure a local API in a test environment.
   Confirm Test connection sends only the synthetic sample and Prepare Photos
   uses the saved model ID after restarting the service. Verify that a saved
   legacy provider becomes Disabled without contacting another app.
4. Disable metadata and verify that search and learned editing still work.

## Learned editing and release acceptance

Use the exact plug-in and backend build being evaluated on macOS and Windows.
A ZIP from an older tag does not contain later development work. For the upgrade
gate, use each platform's complete matching ZIP and follow
[Install and Upgrade](INSTALL.md#upgrade-an-existing-installation). Record OS,
Lightroom version, package identity, and test result. Keep the previous plug-in
bundle and a backup beside (not inside) the disposable catalog folder. RAW
evidence requires SigLIP2, ExifTool, and RAW/DNG originals; learned edits need no
LLM. Only the metadata write check needs a local metadata provider.

1. **Prepare a known-good baseline.** In disposable catalog A, import at least
   12 edited RAW/DNG photos with one rendering profile/HDR state and distinct
   capture groups (use more than 12 so burst curation cannot leave you short).
   Keep a few compatible RAWs out of training as Apply My Style controls.
   Include an edited virtual copy paired with its original in the same
   selection. Run **Learn From My Edits** and wait for an active style. Expect
   one saved example per underlying source and a duplicate-source notice; try
   learning a separate virtual-copy-only source and confirm the usable example
   and style count. Record the visible style and example counts. This setup is
   for the test catalog only.
2. **Cancel a rebuild.** Keep the working style active. Run Learn From My Edits
   on a fresh batch and cancel its progress after the caption reaches Building
   editing policies, not while exporting/uploading. Saved examples can remain;
   apply to one held-out control to verify the previous style works. Then choose
   Styles & Training > Rebuild Styles and verify successful completion and one
   usable result. A native fit may finish first; if the run already activated,
   enlarge the disposable fixture and retry earlier.
3. **Check independent recipes across batch boundaries.** In Apply My Style,
   select a long RAW burst plus nearby non-burst controls in mixed Grid order.
   Run with review on and copies on. Compare matched policy,
   suggested settings, crop/rotation, and profile/HDR decisions against a few of
   the same photos reviewed singly from identical starting settings. No
   incompatible or ambiguous photo should receive a neighbor's recipe. To
   exercise continuation rather than just the 16-photo cap, include three
   isolated earlier photos so the first 64-photo upload ends partway through a
   burst group, and enough later burst members from the same profile/HDR state.
   Missing time/EXIF, mixed profile/HDR and bracketed controls must not inherit
   a recipe. Use the Off, Suggest and Auto checks in section 5; cancel the
   progress once some edits are applied and verify completion counts and
   untouched photos. Not every 64-photo fixture is eligible; if no boundary is
   observed, record the continuation check as inconclusive.
4. **Check identity, receipts, and outcomes.** On copies first, accept one review,
   cancel another, and verify the accepted copy (not the original) has the edit,
   appears in the new collection, and can be rated. Confirm the collection is
   not automatically focused. On a separate disposable original, disable copies,
   accept one edit, and verify readback and rating attach to that photo. Reopen
   Apply My Style and check the copies preference is remembered. Exercise
   **Rate Selected AI Edits** on the actual edited photo with an explicit
   outcome; merely undoing or changing a slider must not record a preference.
   To exercise recovery, if you can interrupt a disposable run after a Develop
   edit is visible but before its history is acknowledged, restart the service
   and reselect the source original. The old receipt should synchronize before
   another recipe is requested. If you cannot hit that timing window, mark
   interruption/replay as untested, not passed. For confirmed receipt replay use
   the same source original after restarting; verify no second virtual copy or
   application record for the interrupted edit before starting any new recipe.
   Stop before accepting a new review. Do not force-quit Lightroom or
   fault-inject against a real catalog.

   Generation activation while a job is pinned, forced lost-response retry,
   delayed cancellation, recovery, and retired-artifact protection are covered
   by disposable backend integration tests. Do not deliberately prune an active
   Lightroom catalog to repeat them. For optional local diagnosis, the read-only
   loopback `GET /operations` and `GET /operations/<job_id>?include_items=false`
   report job state; after first edit response, `details.generation_id` should
   stay fixed until terminal.
5. **Check catalog isolation and ZIP upgrade.** Create disposable catalog B in
   a different folder. Switch A to B and check Plug-in Manager reports B's own
   adjacent `styleai.db` and does not expose A's styles or data. Switch B back
   to A, confirm A data reappears, and repeat after upgrade; use Data & Recovery
   > Export Backup before upgrading. In A, run
   **Prepare Photos** with a local provider on a few disposable photos and
   verify only requested metadata fields are written and Lightroom remains
   responsive. Install the complete ZIP as documented and reopen both test
   catalogs; verify attachment, preserved styles/history, and one editing run.
   For optional restore testing, restore only the matching backup into the
   disposable catalog, and never confirm a restore or prune in a production
   catalog.

Keep exact burst target reuse and Style Refinement promotion disabled for this
acceptance pass. Those have separate held-out and Lightroom decision gates.

## 1. Release navigation and Settings & Status

1. Install/reload the plugin and open **File > Plug-in Extras** from both the
   Library and Develop modules.
2. Confirm the six production commands appear in the documented order, all
   dialog-opening commands use ellipses, no duplicates appear in Export, and no
   developer commands appear in this menu. Under **Help > Plug-in Extras**,
   confirm documentation, manual update check, support report, logs, and the
   developer commands appear, with no corresponding launch buttons in Plug-in
   Manager.
3. Open Plugin Manager and verify the Status & Setup, Styles, Data & Recovery,
   Diagnostics, Updates, and About sections appear in that order. Confirm
   overall, background service, SigLIP2, optional metadata model,
   learned-style counts, versions, and the abbreviated catalog-local data path
   are readable without relying on color.
4. Resize the Plugin Manager pane narrow and wide. Verify paths and explanatory
   text wrap or elide without pushing buttons off-screen.
5. With the service running, confirm Repair Background Service is hidden. Stop
   the service, reopen Plugin Manager, confirm Repair appears, and verify it
   restores service readiness without losing settings.
6. Verify Reveal Data Folder, Export Backup, Restore Backup, Clean Up Removed
   Photos, Repair Background Service when applicable, credits, and license
   remain reachable from their contextual Plug-in Manager sections. Verify
   documentation, Check for Updates, Generate Support Report, and Open Logs
   Folder from Help > Plug-in Extras. Confirm no database-statistics,
   preview-source, legacy restart, or training-deletion control remains in
   Plug-in Manager.
7. Open Styles & Training from Plugin Manager. Confirm Delete All Training Data
   appears only in its maintenance area and its scope is clear.
8. Verify the processing choices are Automatic, Lower Resource Use, and Faster,
   and that diagnostic capture remains unchecked by default.
9. Open every destructive confirmation and cancel it. Confirm the exact scope
   is stated and no data changes.

## 2. Diagnostic capture

1. Start from an upgraded preference set with legacy `auditLlmInputs=true` and
   a legacy destination. Confirm capture loads off while the old destination is
   retained.
2. With capture off, run metadata generation through both metadata sources.
   Confirm no default diagnostic directory is created and no files are written.
3. Enable capture. Generate metadata and verify each accepted photo creates its
   own original diagnostic image in the displayed local destination.
4. Confirm Reveal opens the destination. Create an unrelated file there, use
   Clear, and verify captured groups are removed while the unrelated file
   remains.
6. Clear the capture checkbox and run metadata again. Confirm capture stops
   immediately.

## 3. Prepare Photos

1. Test Analyze only, metadata only, and both. Compare task behavior with
   `UI_BEHAVIOR_CONTRACTS.md`.
2. Verify neither task can proceed, metadata cannot proceed without a local
   model or output field, and missing/unprocessed scope cannot select Replace.
3. Test selected, entire catalog, missing, and indexed scopes.
4. Test keep/replace StyleAI data and catalog append/replace on known metadata.
   Verify only the selected generated fields are replaced.
5. Toggle metadata off and confirm the primary window remains compact. Toggle
   it on, open Metadata Settings, and verify output, model/instructions, and
   context tabs are available without enlarging the primary window.
6. Test prompt add, rename, delete, duplicate/blank rejection, restore Default,
   and Cancel. Confirm canceling Metadata Settings restores its entry-state
   values and canceling Prepare Photos does not save prompt edits.
7. Test long prompt text, long model names, long paths, hierarchy options,
   bilingual keywords, and per-photo context reuse.
8. Confirm the initial window uses a compact reading width, the Scope menu does
   not span the window, status text wraps, and resizing wider does not disturb
   alignment.
9. Rerun a fully complete selection and confirm it reports a successful no-op
   with deduplicated unique counts and performs no preview extraction.
10. Include originals plus virtual copies and verify progress/final totals do
    not double-count them or any local/backend failure.
11. Cancel while metadata waits for embeddings and while a local-model batch is
    active. Confirm a second operation proceeds without restarting the service.

## 4. Learn From My Edits

1. Test selected and catalog scopes with a mix of RAW, DNG, JPEG, TIFF,
   video, panorama, and already-learned photos.
2. Confirm the selection snapshot survives focus changes caused by the modal.
3. Test **Update previously learned examples** off and on.
4. Confirm the introduction and supporting text use readable regular system
   text, wrap within the initial window, and do not force a screen-wide modal.
5. Observe preparation, upload, policy fitting, validation/activation, success,
   failure, and cancellation states. Confirm exactly one rebuild follows a
   completed upload and the previous generation remains active on failure.
6. Test more than 5,000 eligible source IDs and originals with virtual copies.
   Confirm preflight continues in bounded pages and reports skipped duplicate
   source instances without rejecting the workflow.

## 5. Apply My Style and review

1. Verify scope/count appears first and that virtual copies, per-photo review,
   crop, and straighten match existing effective preferences. Confirm no learned
   mask control appears.
2. Confirm virtual copies default on for a fresh preference set, then confirm
   both enabling and disabling the option persist after a completed dialog.
   Crop and straighten should still default off.
3. Exercise profile/HDR Off, Suggest, and Auto without a local metadata LLM;
   trained editing should remain available when SigLIP2 is ready.
4. For all safety combinations, compare the bound summary with the actual
   target (original/copy), review behavior, crop, and rotation.
5. Verify recipe details are read-only and scrollable; the global choice and
   match text are understandable without color.
6. Test Apply, cancel/discard, Lightroom Undo, history reconciliation, and
   explicit accepted/modified/not-useful outcomes on no more than 100 selected
   tracked photos.
7. Confirm Rate Selected AI Edits opens at a compact reading width with a clear
   Outcome section and no single line determines screen-wide geometry.
8. With virtual copies enabled, confirm edits affect only the copies, every
   created copy appears in one new uniquely named `StyleAI <YYMMDD-HHMMSS>`
   collection, the completion dialog names it, and Lightroom does not switch
   the active source to that collection.
9. Train with a representative mix of uncropped, cropped-only, rotated-only,
   and cropped-and-rotated photos. With both permissions enabled, confirm crop
   and rotation are independently omitted unless their learned applicability
   gate passes; enabling either option must not force that action on every photo.
10. Compare independent (`STYLEAI_EDIT_BURST_COHERENCE=0`) and optimized runs
    on sports, wildlife, event, panning, bracketed, lighting-transition,
    subject-entry/exit, crop-change, and mixed-camera sequences. Confirm only
    admitted members show the localized coherent-burst context.
11. Confirm burst members retain their own review choice, crop/rotation,
    profile/HDR, virtual copy, application receipt, Develop readback,
    progress/error accounting, and source order. Cancel during an in-flight
    batch and verify already applied handoffs finish while new work stops.
12. **Optional separate approved evaluation, not this acceptance pass:** With
    Developer Options enabled, enable
    `STYLEAI_EDIT_BURST_EXACT_REUSE=1` and compare its output with independent
    inference. Confirm white balance, geometry, profile/HDR, and sparse
    families remain photo-specific; test cached/uncached RAW previews, missing
    previews, large bursts, and constrained/critical memory pressure.

## 6. Styles & Training

1. Verify empty, loading, populated, filtered, rebuild-running, rebuild-failed,
   and large-style-list states.
2. Confirm filtering preserves a valid deterministic selection.
3. Verify name, rendering partition/profile, examples, policy type, evidence
   cues, and description are readable at narrow and wide sizes.
4. Test Show Photos, Show All Photos, Rename, Find More Training Examples,
   candidate collection creation, and all three evaluation-only feedback labels.
5. Confirm custom names survive rebuild and feedback does not automatically
   change thresholds or active models.
6. Verify Find More Training Examples uses a compact informational window when
   no styles need examples. With populated recommendations, verify the shorter
   list, details-first flow, and Candidate Review actions remain usable.

## 7. Platform and accessibility matrix

Repeat the layout pass for every supported language and with deliberately long
paths, model names, prompt names, filenames, status errors, and descriptions.

| Platform | Required configurations |
| --- | --- |
| macOS Tahoe or newer | Light, dark, increased contrast; small laptop; scaled display; external display; move dialogs between displays |
| Windows 11 | 100%, 125%, 150%, and 200% scaling; light and dark |

For each configuration, check keyboard traversal, button reachability,
regular-size supporting text, wrapped text, bounded popup
menus, clipped controls, overlapping controls, scroller access, dialog resize
behavior, and status meaning without color.

## 8. Developer-tools smoke suite

Open **Help > Plug-in Extras**, confirm the support and developer commands
appear, then run
**Developer: Run Automated Tests...**. Record Lightroom version, operating
system, display scale, language, pass/fail totals, and the first error for any
failure. Confirm the normal **File > Plug-in Extras** workflow menu remains
unchanged.

Run **Developer: Evaluate Applied Edit Quality...** with empty evidence, fewer
than 30 reviews, and at least 30 reviews in one generation. Compare its counts
with the CLI report from the same frozen database, reveal and validate the JSON,
cancel an active run, and confirm a concurrent restore waits safely. Quit
Lightroom during evaluation and confirm shutdown remains prompt.

For **Developer: Test Style Refinement...**, use only disposable virtual
copies: prepare exactly two copies carrying the same tracked inference ID for
each comparison. Test Quick Refinement and Correction Validation, all five
choice labels, the optional keepable signal, Save and Exit, an interrupted
session, and an active-generation change. Verify A/B identity is not disclosed,
the two previews start from equivalent unmodeled settings, every choice commits
once, and both copies return exactly to their captured Develop settings after
Save, Skip, exit, and error. Confirm originals, retained working copies,
training examples, active policy artifacts, and File-menu workflows remain
unchanged. Quit Lightroom while the comparison dialog is open and verify no
shutdown hook or backend job prevents prompt exit.
