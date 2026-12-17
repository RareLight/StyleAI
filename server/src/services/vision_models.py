"""Pinned public GGUF pairs. Discovery and inference are strictly offline."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import chain
import hashlib
from pathlib import Path
import threading

from huggingface_hub import constants, hf_hub_download
from tqdm import tqdm

from config import logger


@dataclass(frozen=True)
class Artifact:
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True)
class VisionModel:
    params: str
    revision: str
    weights: Artifact
    projector: Artifact

    @property
    def cache_dir(self):
        return Path(constants.HF_HUB_CACHE) / (
            "models--" + self.repo.replace("/", "--")
        )

    @property
    def repo(self):
        return f"unsloth/Qwen2.5-VL-{self.params}-Instruct-GGUF"


MODELS = {
    "qwen2.5-vl-3b": VisionModel(
        "3B",
        "20ce64893974f3faa729fe3dbdd70f8cabc2523c",
        Artifact(
            "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf",
            1929901408,
            "c47e8c1f6fb3e8cff6ec58909baff16dbeffb64a5bb3b746b96e05e6334c129f",
        ),
        Artifact(
            "mmproj-F16.gguf",
            1338428256,
            "4c1240f514de94c81b70709b0f9a80c7e3297598ea7c83f39dc00b18ee5be60c",
        ),
    ),
    "qwen2.5-vl-7b": VisionModel(
        "7B",
        "68bb8bc4b7df5289c143aaec0ab477a7d4051aab",
        Artifact(
            "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
            4683072384,
            "d16776dcd9a28d42758c2958ed3a752aabf20a305252cd64ff2be72b4a78c503",
        ),
        Artifact(
            "mmproj-F16.gguf",
            1354163040,
            "987dd0733033fb5dd9b124d1ca926ae865572e432384eee7618b2eec3e735e17",
        ),
    ),
}


@lru_cache(maxsize=16)
def _digest(path, inode, modified, changed, size):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _cached(model, artifact):
    # Hub snapshots normally link to content-addressed blobs shared by revisions.
    # Windows may store regular files in snapshots instead.
    root = model.cache_dir
    blob = root / "blobs" / artifact.sha256
    snapshots = root / "snapshots"
    pinned = snapshots / model.revision / artifact.filename
    for path in chain((blob, pinned), snapshots.glob(f"*/{artifact.filename}")):
        try:
            if not path.is_file():
                continue
            path = path.resolve(strict=True)
            stat = path.stat()
            if stat.st_size != artifact.size:
                continue
            if (
                _digest(
                    path, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
                )
                == artifact.sha256
            ):
                return path
        except OSError:
            continue
    return None


def verified_pair(key):
    model = MODELS.get(key)
    if model is None:
        raise ValueError("Unknown bundled model")
    paths = tuple(_cached(model, part) for part in (model.weights, model.projector))
    if None in paths:
        raise ValueError(
            "Missing or invalid model or vision projector in Hugging Face cache"
        )
    return paths


def catalog():
    items = []
    for key, model in MODELS.items():
        parts = (model.weights, model.projector)
        missing = sum(part.size for part in parts if not _cached(model, part))
        items.append(
            dict(
                key=key,
                label=f"Qwen2.5-VL {model.params} Instruct · Q4_K_M",
                params_string=model.params,
                size_bytes=sum(p.size for p in parts),
                download_bytes=missing,
                installed=missing == 0,
            )
        )
    return items


_lock = threading.Lock()
_status = {"state": "idle"}


def download_status():
    with _lock:
        return dict(_status)


class _Progress(tqdm):
    def __init__(self, *args, **kwargs):
        kwargs.pop("name", None)
        kwargs["disable"] = True
        super().__init__(*args, **kwargs)

    def update(self, n=1):
        super().update(n)
        with _lock:
            _status["progress"] = min(_status["total"], _status["progress"] + n)


def _install(key):
    model = MODELS[key]
    try:
        completed = 0
        for part in (model.weights, model.projector):
            if not _cached(model, part):
                hf_hub_download(
                    repo_id=model.repo,
                    filename=part.filename,
                    revision=model.revision,
                    # A previously completed but damaged snapshot would otherwise
                    # be returned unchanged by the Hub client on every retry.
                    force_download=(
                        (model.cache_dir / "blobs" / part.sha256).is_file()
                        or (
                            model.cache_dir
                            / "snapshots"
                            / model.revision
                            / part.filename
                        ).is_file()
                    ),
                    token=False,
                    tqdm_class=_Progress,
                )
                if not _cached(model, part):
                    raise ValueError("Invalid GGUF checksum")
            completed += part.size
            with _lock:
                _status["progress"] = completed
        with _lock:
            _status["state"] = "completed"
    except Exception:
        logger.error("Failed to install bundled model %s", key, exc_info=True)
        with _lock:
            _status["state"] = "failed"


def start_download(key):
    if not isinstance(key, str) or key not in MODELS:
        raise ValueError("Unknown bundled model")
    model = MODELS[key]
    with _lock:
        if _status["state"] == "downloading":
            if _status["key"] != key:
                raise RuntimeError("Another model is downloading")
            return
        _status.update(
            state="downloading",
            key=key,
            progress=0,
            total=model.weights.size + model.projector.size,
        )
        try:
            threading.Thread(
                target=_install, args=(key,), daemon=True, name="vision-download"
            ).start()
        except RuntimeError:
            _status["state"] = "failed"
            raise
