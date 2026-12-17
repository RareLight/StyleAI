# StyleAI Privacy and Data Handling

**Last updated:** December 17, 2026

StyleAI is local-first. Photos, previews, catalog metadata, embeddings, learned
editing policies, recommendations, and edit history are processed and stored on
the same computer as Lightroom Classic.

## Local processing boundary

- The StyleAI service listens only on `127.0.0.1:19819`.
- Visual analysis and learned editing use local SigLIP2/PyTorch inference.
- Metadata generation runs in the service with bundled llama.cpp or through
  a manually configured OpenAI-compatible API on the same computer. StyleAI
  does not discover other applications or follow inference redirects.
  **Test connection** sends a synthetic sample and a fixed prompt. Only use
  a server that keeps all processing local.
- The optional local API key is encrypted by Lightroom using OS services.
  The plug-in passes it to the local StyleAI backend for configuration or a
  connection test. The backend keeps it in memory for the selected endpoint
  and uses Bearer authentication. Clear the key field and save to remove it.
  Switching to built-in or disabled keeps the encrypted key for later use.
- StyleAI contains no analytics, usage telemetry, or advertising trackers.

StyleAI can access the internet for software update checks, user-initiated
downloads, external documentation, and initial model downloads. The bundled
runtime checks the Hugging Face cache offline. Choosing Download requests
public model weights and a vision projector from Hugging Face without a user token.
These requests exclude catalog photos and photo metadata. StyleAI cannot
control how a user-managed server handles data it receives.

## Stored data

Each Lightroom catalog owns one `styleai.db` beside its `.lrcat` file. Because
the database name is directory-local, keep each Lightroom catalog in a separate
folder.

| Data | Location | Retention |
| --- | --- | --- |
| Optional local API key | Lightroom encrypted password store | Until cleared or replaced in the API settings |
| Bundled model weights and projectors | Shared Hugging Face cache | Until removed by the user |
| Visual and training embeddings | Catalog-local ChromaDB | Until removed or the database is deleted |
| Training examples, policies, recommendations, jobs, and edit history | Catalog-local SQLite/artifact files | Until removed or the database is deleted |
| Temporary previews | Local temporary/cache storage | Bounded to the operation/cache lifecycle |
| Plug-in and service logs | Local log/catalog folders | Bounded rotation where supported |
| Local LLM benchmark reports | Catalog-local `styleai.db/evaluation_reports` | Until removed with their report folder or database |
| Diagnostic image captures | User-selected local folder | Explicitly enabled in Diagnostics, with bounded retention |

Validated StyleAI backups contain the catalog-local StyleAI database and its
manifest. They do not contain the Lightroom catalog, original photos, or
Lightroom Develop history. Backup archives are never uploaded automatically.

## Image and metadata handling

Lightroom usually exports bounded JPEG proxies for analysis. Exported proxies
omit embedded EXIF where possible. The plug-in may separately send selected
EXIF/IPTC context—such as camera/lens data needed for editing, or GPS, existing
keywords, and folder context explicitly enabled for metadata generation—to the
loopback service. This data remains local.

Training and edit inference may inspect an original RAW/DNG path to extract a
target-independent embedded preview. StyleAI does not modify the source file.
Lightroom catalog metadata and Develop settings are changed only through
visible plug-in workflows.

Running the metadata benchmark saves the model outputs and performance figures
locally. By default, `report.html` also embeds small JPEG previews stripped of
EXIF. Anyone with the HTML file can view those images offline. Clear
**Include photo thumbnails in report.html** when setting up a benchmark to
omit the previews. The manifest, CSV and JSONL files contain no image bytes.

## Debugging and user control

Diagnostic reports remain local for inspection before the user shares them.
Diagnostic image capture is off by default. **Capture LLM image inputs for
troubleshooting** can save photo pixels and metadata locally. Enable it only
while troubleshooting and clear the captures afterward.

Users can reveal, back up, restore, clean, or delete StyleAI data through the
Plug-in Manager and Styles & Training workflows. The live process cannot switch
database paths, and backup database-marker checks prevent an archive from being
silently restored into another StyleAI database.

Questions and issues: [github.com/RareLight/StyleAI/issues](https://github.com/RareLight/StyleAI/issues).
