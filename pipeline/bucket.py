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
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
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
HEARTBEAT_S = 30.0
MAX_FAILURES = 10  # one bad file should not stop a push; a wrong key should

log = logging.getLogger(__name__)

_SHA256 = re.compile(r"[0-9a-f]{64}")


class BucketError(Exception):
    """The local data and its record disagree, or no bucket is configured."""


class TransferError(Exception):
    """Some files did not move; running the command again retries only those."""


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


@contextmanager
def log_to_stderr() -> Generator[None]:
    """Show this module's log on stderr, so stdout holds only the result lines.

    There is no log file: a file beside the recordings would break their manifest.
    """
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    old_level = log.level
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        yield
    finally:
        log.setLevel(old_level)
        log.removeHandler(handler)


def _transfer(
    name: str, verb: str, work: Callable[[str], bool], items: list[str]
) -> SyncCount:
    """Move ``items`` in parallel and log each one, so silence always means a hang.

    ``work`` returns whether it moved the item or found it in place. A failure is
    logged and the rest go on, until ``MAX_FAILURES`` say the cause is not one file.
    """
    began = time.monotonic()
    total, moved, present, failed = len(items), 0, 0, 0
    log.info("%s: starting, %d file(s), %d at a time", name, total, WORKERS)

    def timed(item: str) -> tuple[bool, float]:
        started = time.monotonic()
        return work(item), time.monotonic() - started

    pool = ThreadPoolExecutor(WORKERS)
    try:
        labels: dict[Future[tuple[bool, float]], str] = {
            pool.submit(timed, item): item for item in items
        }
        pending = set(labels)
        while pending and failed < MAX_FAILURES:
            done, pending = wait(pending, HEARTBEAT_S, FIRST_COMPLETED)
            if not done:
                count = moved + present + failed
                log.info("%s: still working, %d of %d done", name, count, total)
            for future in done:
                n = moved + present + failed + 1
                if error := future.exception():
                    failed += 1
                    reason = f"{type(error).__name__}: {error}"
                    log.error(
                        "%s %d of %d  %s  FAILED %s",
                        name, n, total, labels[future], reason,
                    )  # fmt: skip
                    continue
                was_moved, seconds = future.result()
                moved += was_moved
                present += not was_moved
                outcome = verb if was_moved else "already there"
                log.info(
                    "%s %d of %d  %s  %s  %.1fs",
                    name, n, total, labels[future], outcome, seconds,
                )  # fmt: skip
    finally:
        pool.shutdown(cancel_futures=True)  # also makes Ctrl-C stop the queue
    count = SyncCount(name, moved, present)
    not_tried = total - moved - present - failed
    summary = f"{count.line(verb)} failed={failed} not_tried={not_tried}"
    log.info("%s in %.1fs", summary, time.monotonic() - began)
    if failed:
        raise TransferError(f"{summary}; the log above says why. Run it again to retry")
    return count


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
    count = _transfer("exam files", "uploaded", push, names)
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

    def push(name: str) -> bool:
        sha256 = files[name]
        if remote.exists(sha256):
            return False
        if remote.put((dumps / name).read_bytes()) != sha256:
            raise BucketError(f"{name} changed during the push; run it again")
        return True

    return _transfer("recordings", "uploaded", push, sorted(files))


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

    def pull(name: str) -> bool:
        if (dumps / name).exists():
            return False
        try:
            local.put_named(name, remote.get(files[name]))  # atomic, never overwrites
        except BlobExistsError:
            return False  # another pull, or a person, wrote it meanwhile
        return True

    return _transfer("recordings", "downloaded", pull, sorted(files))


CHECK_NAME = "local/.console-check"
_CHECK_BYTES = b"written by `pipeline data check`; safe to delete\n"


def check_bucket(remote: BlobStore) -> None:
    """Write a small file, read it back and compare, before paid work relies on it."""

    def write_and_read(name: str) -> bool:
        remote.put_named(name, _CHECK_BYTES, overwrite=True)
        if remote.get_named(name) != _CHECK_BYTES:
            raise TransferError("the bucket returned something else than was written")
        return True

    _transfer("data check", "written and read back", write_and_read, [CHECK_NAME])


def push_run(folder: Path, results: Path, remote: BlobStore) -> SyncCount:
    """Upload one run's folder and read every file back: a run result is paid for.

    Links are refused, not followed: only what the run wrote may leave the machine.
    """
    root, run = results.resolve(), folder.resolve()
    if folder.is_symlink():
        raise BucketError(f"{folder} is a link, not the run's own folder")
    if run == root or not run.is_relative_to(root):
        raise BucketError(f"{folder} is not a folder inside {results}")
    if not run.is_dir():
        raise BucketError(f"{folder} does not exist")
    found = {
        f"local/results/crawler/{path.relative_to(root).as_posix()}": path
        for path in run.rglob("*")
        if path.name != ".DS_Store" and (path.is_file() or path.is_symlink())
    }
    if links := sorted(name for name, path in found.items() if path.is_symlink()):
        raise BucketError(f"a run folder may not hold links: {', '.join(links[:3])}")

    def push(name: str) -> bool:
        data = found[name].read_bytes()
        remote.put_named(name, data, overwrite=True)
        back = hashlib.sha256(remote.get_named(name)).hexdigest()
        if back != hashlib.sha256(data).hexdigest():
            raise TransferError("the bucket holds something else than was sent")
        return True

    return _transfer("run results", "uploaded", push, sorted(found))


def push_local_files(blob_root: Path, results: Path, remote: BlobStore) -> SyncCount:
    """Upload run results and E0's cached predictions, replacing older copies."""
    found = {
        f"local/results/crawler/{p.relative_to(results).as_posix()}": p
        for p in results.rglob("*")
        if p.is_file() and p.name != ".DS_Store"
    }
    found |= {f"local/blob-root/{p.name}": p for p in blob_root.glob("*.json")}

    def push(name: str) -> bool:
        remote.put_named(name, found[name].read_bytes(), overwrite=True)
        return True

    return _transfer("run results", "uploaded", push, sorted(found))
