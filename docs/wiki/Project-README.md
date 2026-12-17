# Project README

> Auto-generated from `README.md`. Do not edit this page manually.

<div align="center">
  <h1>StyleAI</h1>
  <p><b>A local-first photography assistant for Adobe Lightroom Classic.</b></p>

  [![Lua](https://img.shields.io/badge/Lua-2C2D72?style=for-the-badge&logo=lua&logoColor=white)]()
  [![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)]()
  [![Downloads](https://img.shields.io/github/downloads/RareLight/StyleAI/total?style=for-the-badge&label=Downloads)](https://github.com/RareLight/StyleAI/releases)
</div>

## What StyleAI does

StyleAI learns how a photographer edits, applies those decisions to new RAW or
DNG photos, builds a local visual index, and can generate Lightroom metadata.
Photo analysis, learned editing, and catalog storage run on the user's machine.
An optional local model describes existing photos with captions, titles,
alt text and keywords. It does not create images.

StyleAI does not support cloud AI providers or remote backend servers. The
service listens only on `127.0.0.1:19819`, and each Lightroom catalog owns one
adjacent `styleai.db`. Keep each catalog in its own folder so this path remains
one-to-one.

## Main workflows

Use **File → Plug-in Extras** in Lightroom Classic:

- **Prepare Photos...** creates SigLIP2 visual embeddings and optionally writes
  local-model keywords, titles, captions, and alt text.
- **Learn From My Edits...** learns absolute Develop targets from edited RAW and
  DNG examples. Training photos do not need to be prepared first.
- **Apply My Style...** selects a high-confidence learned policy, predicts
  absolute targets, and can conservatively suggest or apply HDR/profile choices.
  Ambiguous photos are left unchanged.
- **Rate Selected AI Edits...** records explicit, evaluation-only outcomes.
- **Styles & Training...** inspects, names, rebuilds, or deletes learned styles.
- **Find More Training Examples...** creates Lightroom collections of
  high-confidence photos that improve policy coverage.

## Choose a local model

Open **Plug-in Manager → StyleAI → Manage Local Models…**. SigLIP2 powers
search and learned editing. Under **Photo metadata (optional)**, select
one of three options and click **Save**.

- **StyleAI · Built-in llama.cpp** runs Qwen2.5-VL 3B or 7B in StyleAI.
  It reuses verified files in your Hugging Face cache. Download missing
  files from the dialog.
- **Local OpenAI-compatible API (advanced)** reveals the API base URL,
  Model ID and optional API key. Your server must accept images and return
  structured text. Your server controls sampling and output length.
- **Disabled** turns off captions and other generated metadata. Search and
  learned editing remain available.

See [Choosing a Local Metadata Model](https://github.com/RareLight/StyleAI/wiki/Help-Choosing-AI-Model)
for disk requirements, local server setup and connection testing.

## Install and start

Download the archive for Apple silicon macOS or Windows x64 from
[GitHub Releases](https://github.com/RareLight/StyleAI/releases), extract it to
a permanent folder, and add `StyleAI.lrplugin` in Lightroom Classic's **File →
Plug-in Manager**. Keep the adjacent `styleai-server` folder in place.

Follow the [installation instructions](https://github.com/RareLight/StyleAI/blob/main/docs/INSTALL.md) for first-time setup,
unsigned builds, updates, and removal. Source developers should read the
[Developer Guide](https://github.com/RareLight/StyleAI/blob/main/docs/wiki/Developer-Guide.md) and [contribution guide](https://github.com/RareLight/StyleAI/blob/main/CONTRIBUTING.md). To create an
Apple silicon distribution locally, run `bash scripts/build-local-release.sh`;
see the Developer Guide for prerequisites and release options.

## Architecture

- **Frontend:** Lua 5.1 and the Lightroom Classic SDK own UI, selection,
  metadata, collections, and Develop application.
- **Backend:** Python 3.12+, Flask/Waitress, and durable catalog-local jobs own
  image analysis, admission, training, prediction, and persistence.
- **Vision:** SigLIP2 through OpenCLIP/PyTorch.
- **Storage:** isolated Chroma visual/training collections plus transactional
  SQLite policy, recommendation, operation, and edit-history state.
- **Local metadata:** bundled llama.cpp or a loopback-only Chat Completions API.

See [Architecture](https://github.com/RareLight/StyleAI/wiki/Architecture),
[Privacy](https://github.com/RareLight/StyleAI/blob/main/PRIVACY.md), and the
[StyleAI Wiki](https://github.com/RareLight/StyleAI/wiki).

## License and credits

StyleAI is released under [AGPL-3.0](https://github.com/RareLight/StyleAI/blob/main/LICENSE).
It originated as a fork of
LrGeniusAI by Bastian Machek and has been extensively refactored and expanded by
Anna Grunseth and open-source contributors. See
[Credits](https://github.com/RareLight/StyleAI/wiki/Credits).
