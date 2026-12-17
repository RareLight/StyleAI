# Lightroom Plug-in Guide

StyleAI's production entry point is **File → Plug-in Extras** in any Lightroom
module. The checked-in release exposes six commands.

## Prepare Photos

Creates local SigLIP2 visual embeddings, local-model metadata, or both. Scope
can be selected photos, the catalog, new/unprocessed photos, or previously
indexed photos. Metadata settings control generated fields,
append/replace behavior, optional review, keyword organization, prompt,
language, and local-only context.

Virtual copies are deduplicated by their stable source identity. Rerunning an
unchanged selection is a successful no-op and reports that its unique photos
are already complete. Canceling metadata work is scoped to that operation;
unrelated indexing and local-model work remain available.

## Learn From My Edits

Reads—but does not change—the Develop settings of eligible RAW/DNG photos.
Training stores target-independent source evidence and absolute targets, then
builds one validated policy generation after the full upload. Panoramas and
unsupported formats are excluded. Stable-ID preflight traverses large catalogs
in bounded pages and skips duplicate source instances, including virtual
copies. Preparing these photos first is unnecessary.

## Apply My Style

Uses SigLIP2 and learned policies; it does not use an LLM.
Controls include scope, 50/75/100% strength, profile and HDR Off/Suggest/Auto,
optional crop/straighten, virtual copies, and per-photo review.
At 100%, modeled sliders reach absolute learned targets regardless of existing
edits. Crop and straighten remain independent permissions: when enabled,
StyleAI applies each only when the learned policy is sufficiently confident
that the corresponding action is appropriate for that photo. Low-confidence
or incompatible photos are skipped.

Apply My Style first orders the operation by capture time, then sends bounded
groups to the local service without changing Lightroom's active collection.
StyleAI conservatively identifies likely burst members using capture
time, target-independent visual evidence, EXIF/source-exposure compatibility,
and the independently selected editing policy and rendering partition. A safe
member may be labelled **Coherent burst edit** in review, but it still keeps its
own source evidence, recipe history, crop/rotation decision, profile/HDR
decision, review choice, application receipt, and Develop readback. Unsafe or
ambiguous members use ordinary independent inference. There is no user setting
for this automatic optimization.

The stricter global-target reuse tier is implemented behind an internal service
release gate and is off by default until held-out and Lightroom validation
passes. When enabled for evaluation, it may share only an explicit continuous
tone/color/detail allowlist; it never shares white balance, crop, rotation,
profile, HDR, or sparse/structural families.

## Rate Selected AI Edits

Records Keep, Modified and Kept, or Reject for up to 100 tracked selected
photos. This action reads current modeled sliders and appends evaluation
history; it neither changes Develop settings nor automatically retrains.
StyleAI checks authoritative review history before opening the batch, skips
previously reviewed photos by default, and requires an explicit option to
record a corrected review. The completion summary separates new, corrected,
unchanged, skipped, and failed reviews.

Lightroom Smart Collections expose photographer-facing **StyleAI Edit
Applied**, **StyleAI Edit State**, and **StyleAI Edit Review** fields. Use
**StyleAI Edit Applied is Yes** for a durable collection of photos that have
received a StyleAI edit; modifying, reverting, or reviewing an edit does not
clear that historical marker. Internal inference and stable-photo identifiers
remain hidden from Smart Collection criteria.

Photographers do not need to run an external quality script or interpret an
aggregate report. Ratings are optional local review records and evaluation
evidence. The developer-only quality report and style-refinement prototype live
under **Help > Plug-in Extras** and do not change active styles.

## Styles & Training

Shows active policies, rendering partitions, example counts, evidence cues,
and descriptions. It can show policy/all training photos, rename a policy,
start Find More Training Examples, rebuild the active generation, or delete all
training data after confirmation.

## Find More Training Examples

Retrieves high-confidence catalog candidates, filters incompatible/ambiguous
photos and burst duplicates, and creates collections under **StyleAI → Training
Recommendations**. Helpful, redundant, and wrong-policy labels are
evaluation-only.

## Plug-in Manager

- **Status & Setup** shows service readiness, SigLIP2 and the saved metadata
  source. Open [Manage Local Models…](Help-Choosing-AI-Model) to install a
  built-in model, connect to a local API or turn off photo descriptions.
  Only the API option shows the URL, Model ID, optional masked key and
  **Test connection**. **Configured** confirms the saved settings. Use the
  test to check whether your server responds.

- **Styles:** factual training/policy summary and access to Styles & Training.
- **Data & Recovery:** reveal the catalog-local database, export/restore a
  validated backup, and clean records for removed photos. These maintenance
  actions run one at a time; completion appears as a prominent temporary
  Lightroom notification and remains visible inside Plug-In Manager.
- **Diagnostics:** hardware-load override and explicitly gated diagnostic image
  capture configuration, including its destination, Reveal, and safe Clear.
- **Updates / About:** automatic-update status and preference, versions, credits,
  and license links.

Use **Help → Plug-in Extras** for documentation, a manual update check,
support-report generation, the logs folder, and developer tools. The database
backup, restore, cleanup, and data-folder controls remain in **Data & Recovery**
because their catalog-local scope and status belong beside the database they
affect.

Each catalog must live in its own folder and owns the adjacent `styleai.db`.
Stable `globalPhotoId` values link Lightroom photos to local indexes, training,
recommendations, and history.
