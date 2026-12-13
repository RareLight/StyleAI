"""Profile rebuild RSS by phase using a disposable synthetic training catalog."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager, redirect_stdout
from functools import wraps
import gc
import json
import logging
from pathlib import Path
import platform
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import perf_counter
from unittest.mock import patch

import numpy as np
import psutil
from threadpoolctl import threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

MIB = 1024**2
EMBEDDING_DIMENSIONS = 1152
SAMPLE_SECONDS = 0.01


def _seed_training(training, source_embeddings, example_count: int) -> None:
    rng = np.random.default_rng(17)
    training._ensure_initialized()
    collection = training._training_collection
    for start in range(0, example_count, 256):
        stop = min(start + 256, example_count)
        embeddings = rng.standard_normal(
            (stop - start, EMBEDDING_DIMENSIONS), dtype=np.float32
        )
        embeddings /= np.linalg.norm(embeddings, axis=1, keepdims=True)
        ids, metadatas = [], []
        for index, embedding in zip(range(start, stop), embeddings, strict=True):
            photo_id = f"synthetic-{index:06d}"
            source = source_embeddings.NeutralSource(
                b"", source_embeddings.RAW_PREVIEW_PROVENANCE, photo_id
            )
            metadatas.append(
                source_embeddings.stamp_metadata(
                    {
                        "photo_id": photo_id,
                        "source_provenance": source.provenance,
                        "verified_raw_training_source": True,
                        "has_embedding": True,
                        "camera_profile": "Adobe Color",
                        "camera_make": "Synthetic",
                        "camera_model": "Fixture",
                        "capture_time": float(index * 60),
                        "canonical_settings": json.dumps(
                            {
                                "exposure": 8 * float(embedding[0]),
                                "contrast": 70 * float(embedding[1]),
                                "shadows": 60 * float(embedding[2]),
                                "highlights": 75 * float(embedding[3]),
                            }
                        ),
                    },
                    source,
                )
            )
            ids.append(photo_id)
        collection.add(ids=ids, embeddings=embeddings, metadatas=metadatas)


def _profile_rebuild(runtime, native_threads: int) -> dict:
    process = psutil.Process()
    phase = "staging_and_overhead"
    lock = Lock()
    stopped = Event()
    peaks: dict[str, int] = {}
    elapsed: dict[str, float] = {}
    phase_start = 0.0

    def sample() -> None:
        peaks[phase] = max(peaks.get(phase, 0), process.memory_info().rss)

    def change_phase(next_phase: str) -> None:
        nonlocal phase, phase_start
        with lock:
            sample()
            now = perf_counter()
            elapsed[phase] = elapsed.get(phase, 0.0) + now - phase_start
            phase, phase_start = next_phase, now
            sample()

    def poll() -> None:
        while not stopped.wait(SAMPLE_SECONDS):
            with lock:
                sample()

    @contextmanager
    def track(name):
        previous = phase
        change_phase(name)
        try:
            yield
        finally:
            change_phase(previous)

    def instrument(module, attribute, name):
        original = getattr(module, attribute)

        @wraps(original)
        def measured(*args, **kwargs):
            with track(name):
                return original(*args, **kwargs)

        return patch.object(module, attribute, measured)

    with ExitStack() as stack:
        stack.enter_context(threadpool_limits(limits=native_threads))
        for module, attribute, name in (
            # Page reads and row preparation are interleaved in production.
            (runtime, "_prepare_rows", "load_and_prepare"),
            (runtime, "_curate_bursts", "curate"),
            (runtime, "_fit_partition", "fit"),
            (runtime, "fit_rendering_selector", "selector"),
            (runtime.policy_store, "publish_generation", "publish"),
        ):
            stack.enter_context(instrument(module, attribute, name))
        gc.collect()
        baseline = process.memory_info().rss
        sampler = Thread(target=poll, daemon=True)
        phase_start = started = perf_counter()
        sampler.start()
        try:
            result = runtime.rebuild_active_generation(seed=17)
        finally:
            stopped.set()
            sampler.join()
            change_phase("finished")

    return {
        "baseline_rss_mib": round(baseline / MIB, 1),
        "max_sampled_rss_mib": round(max(peaks.values()) / MIB, 1),
        "rebuild_seconds": round(phase_start - started, 3),
        "result": {
            key: result[key]
            for key in ("example_count", "partition_count", "policy_count")
        },
        "phases": {
            key: {
                "max_sampled_rss_mib": round(peaks[key] / MIB, 1),
                "seconds": round(seconds, 3),
            }
            for key, seconds in elapsed.items()
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=int, required=True)
    parser.add_argument("--native-threads", type=int, default=2)
    args = parser.parse_args()
    if args.examples < 12 or args.native_threads < 1:
        parser.error("need at least 12 examples and one native thread")

    with (
        TemporaryDirectory(prefix="styleai-rebuild-profile-") as root,
        redirect_stdout(sys.stderr),
    ):
        db_path = Path(root) / "styleai.db"
        db_path.mkdir()
        # The backend config parses argv when imported. Never open a user catalog.
        sys.argv = [sys.argv[0], "--db-path", str(db_path), "--disable-backup"]
        from services import chroma, policy_runtime, source_embeddings, training

        with ExitStack() as cleanup:
            cleanup.callback(logging.shutdown)
            cleanup.callback(chroma.unload_collections)
            cleanup.callback(training.unload_collections)
            _seed_training(training, source_embeddings, args.examples)
            report = _profile_rebuild(policy_runtime, args.native_threads)

    report["fixture"] = {
        "examples": args.examples,
        "embedding_dimensions": EMBEDDING_DIMENSIONS,
        "native_threads": args.native_threads,
        "rss_sample_seconds": SAMPLE_SECONDS,
        "platform": platform.platform(),
        "python": platform.python_version(),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
