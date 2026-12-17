# Background Service Guide

The Python 3.12+ Flask/Waitress service performs image analysis, durable job
admission, local metadata inference, learned-policy training/editing,
recommendations, evaluation, and catalog-local persistence. It binds only to
`127.0.0.1:19819`.

## Startup and shutdown

The Lightroom plug-in starts one packaged backend or the current source backend
and initializes it with `<catalog folder>/styleai.db`. The process cannot switch
database paths, and backup marker checks prevent an archive from being restored
into another StyleAI database. Keep each Lightroom catalog in its own folder.

Lightroom exit does not send a shutdown request or wait on the service. The
plug-in launches the backend as a managed, one-shot background job that never
restarts automatically. Before touching catalog state, a managed backend checks
that a Lightroom Classic owner process exists; afterwards an independent watcher
rechecks that owner every second. Confirmed loss triggers bounded shutdown:
cancellation is set immediately, a cleanup worker makes a best-effort pass at
session state and owned lifecycle markers within a five-second window, and the
process then force-exits even if cleanup stalls — a marker that outlives the
deadline is retained for conservative recovery. Managed launches load SigLIP2
lazily on first use.

A backend started by hand from the command line instead keeps the idle fallback:
it unloads idle SigLIP2 weights after 10 minutes and exits after 10 idle minutes
only when no job, resource lease, or index queue work is live. An explicit
source redeploy uses `scripts/server.sh stop` to cancel work and verify port
release before replacing the plug-in. **Repair Background Service** joins
an ongoing startup or starts the service if needed. After a quick Lightroom
restart, the plug-in waits for a previous startup lock to expire before
launching a replacement. The replacement then gets its full startup time.

## Work and resource coordination

Indexing, metadata, training/discovery, recommendations, and editing use durable
operation jobs with per-photo state and scoped cancellation. Accelerator and
local-LLM lanes are process-wide. Multiple Lightroom tasks therefore share the
detected hardware budget instead of creating independent GPU or LLM pools.

Apple Silicon startup maxima scale with unified memory, and a runtime pressure
governor may reduce in-flight CPU/GPU/image-byte work. Local metadata inference
remains serialized by default because parallel model contexts normally reduce
throughput and increase swap risk.

## Database protection

The service automatically creates one validated snapshot per day and keeps the
newest 14 by default. It also requires a durable snapshot before pruning,
deleting all training data, schema migration, or restore.

In Plug-in Manager → **Data & Recovery**:

- **Export Backup...** writes a validated ZIP containing the complete StyleAI
  database, versioned manifest, database marker, sizes, and SHA-256 checksums.
- **Restore Backup...** validates a same-catalog archive, creates a pre-restore
  snapshot, drains live work, performs an atomic replacement, checks SQLite,
  and rolls back on failure.
- **Clean Up Removed Photos...** removes orphaned StyleAI records only after a
  pre-cleanup backup.

StyleAI backups do not contain the Lightroom catalog, source photos, or Develop
history. Use Lightroom's catalog backup separately.

## Diagnostics

**Help → Plug-in Extras → StyleAI: Generate Support Report...** creates a
local report from service health and available logs, and **StyleAI: Open Logs
Folder** reveals the source logs. Diagnostic image capture is configured under
Plug-in Manager → **Diagnostics**. It is off by default, requires an explicit
capture opt-in, may contain photo pixels and metadata, and has bounded local
retention.

See [Architecture](Architecture) and the [Developer Guide](Developer-Guide) for
the API, storage, and ML contracts.
