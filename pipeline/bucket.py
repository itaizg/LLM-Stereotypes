"""Keep the project's data in one private bucket, with git holding only hashes.

Three kinds of data are too large, or not ours, to publish in this public repository:
the exam files, the crawler's search recordings and the crawler's run results. Each
keeps its local folder as the working copy, so evals stay offline and fast, and
``DATA_BUCKET`` (``s3://bucket/prefix``) names where the durable copy lives:

- ``raw/<sha256>``: exam files, the same layout as the local blob root;
- ``recordings/raw/<sha256>``: the files ``crawler/evals/dumps/MANIFEST.json`` lists.
  The manifest stays in git, so every commit names the exact recordings it was made
  with, and an older commit can still fetch its own;
- ``local/...``: run results and cached predictions, which change in place.

Content-addressed files are never overwritten. The ``local/`` files are, so turn on
bucket versioning to keep their history.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from pipeline.blobs import (
    DEFAULT_BLOB_ROOT,
    BlobExistsError,
    BlobStore,
    LocalBlobStore,
    open_blob_store,
)
from pipeline.manifests import LedgerState

BUCKET_ENV = "DATA_BUCKET"
DUMPS_DIR = Path("crawler/evals/dumps")
RESULTS_DIR = Path("results/crawler")
WORKERS = 8

_SHA256 = re.compile(r"[0-9a-f]{64}")


class BucketError(Exception):
    """The local data and its record disagree, or no bucket is configured."""


@dataclass(frozen=True)
class SyncCount:
    """What one kind of data needed: files moved, and files already in place."""

    name: str
    moved: int
    present: int

    def line(self, verb: str) -> str:
        return f"{self.name}: {verb}={self.moved} already_there={self.present}"


class MirroredBlobStore(LocalBlobStore):
    """A local store that also writes every file to the bucket.

    A write returns only when both copies exist, so a fetch recorded in the ledger is
    always in the bucket. Reads stay local.
    """

    def __init__(self, root: Path, remote: BlobStore) -> None:
        super().__init__(root)
        self._remote = remote

    def put(self, data: bytes) -> str:
        sha256 = super().put(data)
        if not self._remote.exists(sha256):
            self._remote.put(data)
        return sha256

    def put_named(self, path: str, data: bytes, *, overwrite: bool = False) -> None:
        super().put_named(path, data, overwrite=overwrite)
        self._remote.put_named(path, data, overwrite=overwrite)


def bucket_location(env: Mapping[str, str]) -> str:
    location = env.get(BUCKET_ENV, "").rstrip("/")
    if not location:
        raise BucketError(f"{BUCKET_ENV} is not set (s3://bucket/prefix)")
    return location


def working_store(env: Mapping[str, str] | None = None) -> BlobStore:
    """The store ``discover`` and ``fetch`` write to: mirrored if a bucket is set."""
    env = os.environ if env is None else env
    root = env.get("PIPELINE_BLOB_ROOT") or DEFAULT_BLOB_ROOT
    if root.startswith("s3://") or not env.get(BUCKET_ENV):
        return open_blob_store(root)
    return MirroredBlobStore(Path(root), open_blob_store(bucket_location(env)))


def local_root(env: Mapping[str, str]) -> Path:
    """The folder ``push`` reads; an S3 blob root has no local copy to push."""
    root = env.get("PIPELINE_BLOB_ROOT") or DEFAULT_BLOB_ROOT
    if root.startswith("s3://"):
        raise BucketError("PIPELINE_BLOB_ROOT is already a bucket, not a local folder")
    return Path(root)


def _count(name: str, moved: Iterable[bool]) -> SyncCount:
    results = list(moved)
    return SyncCount(name, sum(results), len(results) - sum(results))


def _in_parallel[T](work: Callable[[T], bool], items: Iterable[T]) -> list[bool]:
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(work, items))


def fetched_hashes(state: LedgerState) -> set[str]:
    """Every file the ledger says was fetched, so a push can prove it is complete."""
    return {
        record.sha256
        for source in state.sources.values()
        for record in source.fetches
        if record.outcome == "fetched" and record.sha256
    }


def push_exam_files(blob_root: Path, remote: BlobStore, fetched: set[str]) -> SyncCount:
    """Upload every exam file, then refuse to report success if any is missing.

    The bucket is meant to be the durable copy, so a file the ledger lists that is
    neither local nor in the bucket must not pass unnoticed.
    """
    local = LocalBlobStore(blob_root)
    raw = blob_root / "raw"
    if not raw.is_dir():
        raise BucketError(f"no exam files at {raw}")

    def push(sha256: str) -> bool:
        if remote.exists(sha256):
            return False
        remote.put(local.get(sha256))  # get() refuses a file that is not its hash
        return True

    names = sorted(p.name for p in raw.iterdir() if _SHA256.fullmatch(p.name))
    count = _count("exam files", _in_parallel(push, names))
    lost = sorted(s for s in fetched - set(names) if not remote.exists(s))
    if lost:
        raise BucketError(
            f"{count.line('uploaded')}, but {len(lost)} file(s) in the ledger are "
            f"neither here nor in the bucket: {', '.join(lost[:3])}"
        )
    return count


def manifest_files(dumps: Path) -> dict[str, str]:
    """Relative path → SHA-256 for every recording in ``MANIFEST.json``."""
    manifest = json.loads((dumps / "MANIFEST.json").read_text(encoding="utf-8"))
    files: dict[str, str] = manifest["files"]
    for name in files:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts:
            raise BucketError(f"unsafe path in MANIFEST.json: {name!r}")
    return files


def _matches(path: Path, sha256: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha256


def push_recordings(dumps: Path, remote: BlobStore) -> SyncCount:
    """Upload the recordings the manifest lists.

    Every file is checked against the manifest before the first upload: a manifest
    committed without its files would leave a commit nobody can replay.
    """
    files = manifest_files(dumps)
    wrong = sorted(n for n, sha256 in files.items() if not _matches(dumps / n, sha256))
    if wrong:
        raise BucketError(
            f"{len(wrong)} recording(s) missing or different from MANIFEST.json, "
            f"nothing was uploaded: {', '.join(wrong[:5])}"
        )

    def push(item: tuple[str, str]) -> bool:
        name, sha256 = item
        if remote.exists(sha256):
            return False
        if remote.put((dumps / name).read_bytes()) != sha256:
            raise BucketError(f"{name} changed during the push; run it again")
        return True

    return _count("recordings", _in_parallel(push, files.items()))


def pull_recordings(dumps: Path, remote: BlobStore) -> SyncCount:
    """Download the recordings the manifest lists and this checkout lacks.

    A local file that differs from the manifest is refused, not replaced: it may hold
    labels a person confirmed and has not pushed.
    """
    files = manifest_files(dumps)
    root = dumps.resolve()
    if any(not (root / n).resolve().is_relative_to(root) for n in files):
        raise BucketError("a link inside the recordings folder leads out of it")
    changed = sorted(
        n
        for n, sha256 in files.items()
        if (dumps / n).exists() and not _matches(dumps / n, sha256)
    )
    if changed:
        raise BucketError(
            f"local recordings differ from MANIFEST.json, nothing was downloaded: "
            f"{', '.join(changed[:5])}"
        )

    local = LocalBlobStore(dumps)

    def pull(item: tuple[str, str]) -> bool:
        name, sha256 = item
        if (dumps / name).exists():
            return False
        try:
            local.put_named(name, remote.get(sha256))  # atomic, never overwrites
        except BlobExistsError:
            return False  # another pull, or a person, wrote it meanwhile
        return True

    return _count("recordings", _in_parallel(pull, files.items()))


def push_local_files(blob_root: Path, results: Path, remote: BlobStore) -> SyncCount:
    """Upload run results and E0's cached predictions, replacing older copies."""
    found = {
        f"local/results/crawler/{p.relative_to(results).as_posix()}": p
        for p in results.rglob("*")
        if p.is_file() and p.name != ".DS_Store"
    }
    found |= {f"local/blob-root/{p.name}": p for p in blob_root.glob("*.json")}

    def push(item: tuple[str, Path]) -> bool:
        name, path = item
        remote.put_named(name, path.read_bytes(), overwrite=True)
        return True

    return _count("run results", _in_parallel(push, sorted(found.items())))
