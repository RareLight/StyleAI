# Prepare Photos: Visual Analysis and Metadata

Open **File → Plug-in Extras → Prepare Photos...** after selecting the photos
you want to process.

## Choose work

- **Analyze photos for StyleAI** creates a SigLIP2 embedding used by learned
  policy matching and training recommendations. StyleAI prefers the camera's
  embedded RAW preview so the visual evidence does not contain the Lightroom
  treatment it is trying to learn.
- **Generate keywords and descriptions** runs the [selected local model](Help-Choosing-AI-Model).
- Enabling both commits each photo's visual analysis before its metadata phase.

Choose selected photos, current view, all catalog photos, new/unprocessed
photos, or previously indexed photos. **Keep existing data** is the safe
default. **Replace selected StyleAI-generated data** reruns the enabled work;
it does not erase unrelated Lightroom metadata.

## Metadata Settings

This button appears when metadata generation is enabled.

**Metadata Output** controls keywords, title, caption, alt text, Lightroom
catalog writing, per-photo review, append/replace behavior, keyword hierarchy,
catalog keyword reuse, and bilingual synonyms.

**Model & Instructions** lets you choose a model from the saved source,
the output language and a prompt template. Built-in models also show
**Creativity**. When using a custom API, set sampling and output length
in your server. To change sources, download a model or edit a connection,
open [Manage Local Models…](Help-Choosing-AI-Model) in Plug-in Manager.

**Context** can provide GPS, existing Lightroom keywords, parent folder names,
or per-photo instructions. These values are sent only to the selected local
model. Per-photo instructions intentionally pause batch processing.

StyleAI describes each photo using its own pixels, even in a burst.
The results are text only. StyleAI never copies a photo’s caption, title,
alt text or complete keyword list to another photo.

Preparing training photos separately is not required. Learn From My Edits
collects its own source evidence; Prepare Photos is most important for the
catalog-wide visual index and optional metadata.

After StyleAI changes its embedding model or source-evidence schema, previously
indexed photos are automatically considered eligible for analysis again. Run
**Prepare Photos** with visual analysis enabled to refresh them in bounded GPU
batches; existing Lightroom metadata is not erased by the safe default.
