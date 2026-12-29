"""Moving data between a checkout and the bucket (docs/data-storage.md).

A second local store stands in for the bucket: both sides are the same ``BlobStore``
protocol, and ``test_store.py`` covers the S3 adapter itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

import pytest

from pipeline import __main__ as cli
from pipeline import bucket
from pipeline.blobs import LocalBlobStore
from pipeline.bucket import (
    BucketError,
    MirroredBlobStore,
    SyncCount,
    TransferError,
)

FILES = {"labels.yaml": b"- synthetic\n", "hubs/sat/a.example-1.json": b"{}\n"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def remote(tmp_path: Path) -> LocalBlobStore:
    return LocalBlobStore(tmp_path / "bucket")


@pytest.fixture
def dumps(tmp_path: Path) -> Path:
    root = tmp_path / "dumps"
    for name, data in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    write_manifest(root, {name: sha(data) for name, data in FILES.items()})
    return root


def write_manifest(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "MANIFEST.json").write_text(json.dumps({"files": files}), encoding="utf-8")


def fresh_checkout(dumps: Path, tmp_path: Path) -> Path:
    """What git gives a new clone: the manifest and none of the recordings."""
    clone = tmp_path / "clone"
    clone.mkdir()
    (clone / "MANIFEST.json").write_bytes((dumps / "MANIFEST.json").read_bytes())
    return clone


class TestRecordings:
    def test_a_fresh_checkout_gets_every_file_back(
        self, dumps: Path, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        assert bucket.push_recordings(dumps, remote).moved == 2
        clone = fresh_checkout(dumps, tmp_path)

        assert bucket.pull_recordings(clone, remote).moved == 2
        assert {n: (clone / n).read_bytes() for n in FILES} == FILES

    def test_a_second_push_or_pull_moves_nothing(
        self, dumps: Path, remote: LocalBlobStore
    ) -> None:
        bucket.push_recordings(dumps, remote)
        assert bucket.push_recordings(dumps, remote) == SyncCount("recordings", 0, 2)
        assert bucket.pull_recordings(dumps, remote) == SyncCount("recordings", 0, 2)

    @pytest.mark.parametrize("damage", ["changed", "missing"])
    def test_push_uploads_nothing_when_a_file_does_not_match(
        self, dumps: Path, remote: LocalBlobStore, tmp_path: Path, damage: str
    ) -> None:
        if damage == "changed":
            (dumps / "labels.yaml").write_bytes(b"- edited\n")
        else:
            (dumps / "labels.yaml").unlink()
        with pytest.raises(BucketError, match=r"labels\.yaml"):
            bucket.push_recordings(dumps, remote)
        assert not (tmp_path / "bucket").exists()

    def test_pull_never_replaces_a_local_edit(
        self, dumps: Path, remote: LocalBlobStore
    ) -> None:
        bucket.push_recordings(dumps, remote)
        (dumps / "labels.yaml").write_bytes(b"- a label nobody pushed\n")
        (dumps / "hubs/sat/a.example-1.json").unlink()
        with pytest.raises(BucketError, match=r"labels\.yaml"):
            bucket.pull_recordings(dumps, remote)
        assert (dumps / "labels.yaml").read_bytes() == b"- a label nobody pushed\n"
        assert not (dumps / "hubs/sat/a.example-1.json").exists()

    def test_an_altered_file_in_the_bucket_is_not_downloaded(
        self, dumps: Path, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        bucket.push_recordings(dumps, remote)
        stored = tmp_path / "bucket" / "raw" / sha(FILES["labels.yaml"])
        stored.write_bytes(b"- altered\n")
        clone = fresh_checkout(dumps, tmp_path)
        with pytest.raises(
            TransferError, match="downloaded=1 already_there=0 failed=1"
        ):
            bucket.pull_recordings(clone, remote)
        assert not (clone / "labels.yaml").exists()

    def test_pull_does_not_follow_a_link_out_of_the_tree(
        self, dumps: Path, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        bucket.push_recordings(dumps, remote)
        clone = fresh_checkout(dumps, tmp_path)
        (tmp_path / "elsewhere").mkdir()
        (clone / "hubs").symlink_to(tmp_path / "elsewhere")
        with pytest.raises(BucketError, match="link"):
            bucket.pull_recordings(clone, remote)
        assert list((tmp_path / "elsewhere").iterdir()) == []

    @pytest.mark.parametrize("name", ["../outside", "/etc/passwd"])
    def test_a_manifest_path_cannot_leave_the_tree(
        self, remote: LocalBlobStore, tmp_path: Path, name: str
    ) -> None:
        write_manifest(tmp_path / "bad", {name: sha(b"x")})
        with pytest.raises(BucketError, match="unsafe"):
            bucket.pull_recordings(tmp_path / "bad", remote)


class TestExamFiles:
    def test_only_missing_files_are_uploaded(
        self, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        local = LocalBlobStore(tmp_path / "blobs")
        old, new = local.put(b"already stored"), local.put(b"new paper")
        remote.put(b"already stored")
        (tmp_path / "blobs" / "raw" / ".tmp-left-over").write_bytes(b"partial")

        count = bucket.push_exam_files(tmp_path / "blobs", remote, set())

        assert (count.moved, count.present) == (1, 1)
        assert remote.exists(old) and remote.get(new) == b"new paper"

    def test_a_damaged_file_is_refused(
        self, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        digest = LocalBlobStore(tmp_path / "blobs").put(b"paper")
        (tmp_path / "blobs" / "raw" / digest).write_bytes(b"damaged")
        good = LocalBlobStore(tmp_path / "blobs").put(b"another paper")
        with pytest.raises(TransferError, match="uploaded=1 already_there=0 failed=1"):
            bucket.push_exam_files(tmp_path / "blobs", remote, set())
        assert not remote.exists(digest)
        assert remote.exists(good)  # one bad file does not stop the others

    def test_a_file_the_ledger_lists_but_nobody_has_is_reported(
        self, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        here = LocalBlobStore(tmp_path / "blobs").put(b"local paper")
        there = remote.put(b"only in the bucket")
        lost = sha(b"lost paper")
        bucket.push_exam_files(tmp_path / "blobs", remote, {here, there})
        with pytest.raises(BucketError, match=lost):
            bucket.push_exam_files(tmp_path / "blobs", remote, {here, there, lost})

    def test_a_missing_folder_is_an_error_not_an_empty_success(
        self, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        with pytest.raises(BucketError, match="no exam files"):
            bucket.push_exam_files(tmp_path / "nowhere", remote, set())


def test_run_results_are_replaced_by_the_newest_copy(
    remote: LocalBlobStore, tmp_path: Path
) -> None:
    blobs, results = tmp_path / "blobs", tmp_path / "results"
    (results / "cr_1").mkdir(parents=True)
    blobs.mkdir()
    (blobs / "e0-classifier.json").write_bytes(b"{}")
    for text in (b"first", b"second"):
        (results / "cr_1" / "trace.jsonl").write_bytes(text)
        assert bucket.push_local_files(blobs, results, remote).moved == 2
    assert remote.get_named("local/results/crawler/cr_1/trace.jsonl") == b"second"
    assert remote.get_named("local/blob-root/e0-classifier.json") == b"{}"


class TestLog:
    """The constitution's logging rule: a watcher can tell progress from a hang."""

    def test_plan_each_file_with_its_count_and_a_summary(
        self,
        dumps: Path,
        remote: LocalBlobStore,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        remote.put(FILES["labels.yaml"])
        with caplog.at_level(logging.INFO, logger=bucket.log.name):
            bucket.push_recordings(dumps, remote)
        first, *files, last = caplog.messages
        assert first.startswith("recordings: starting, 2 file(s)")
        assert [f.split("  ")[0] for f in files] == [
            "recordings 1 of 2",
            "recordings 2 of 2",
        ]
        assert {tuple(f.split("  ")[1:3]) for f in files} == {
            ("labels.yaml", "already there"),
            ("hubs/sat/a.example-1.json", "uploaded"),
        }
        assert all(f.endswith("s") for f in files)  # the elapsed time
        assert last.startswith("recordings: uploaded=1 already_there=1 failed=0")

    def test_a_failure_is_logged_with_its_reason(
        self,
        remote: LocalBlobStore,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        digest = LocalBlobStore(tmp_path / "blobs").put(b"paper")
        (tmp_path / "blobs" / "raw" / digest).write_bytes(b"damaged")
        with pytest.raises(TransferError):
            bucket.push_exam_files(tmp_path / "blobs", remote, set())
        (line,) = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert f"{digest}  FAILED BlobCorruptionError" in line

    def test_a_slow_file_still_gets_a_line(
        self,
        dumps: Path,
        remote: LocalBlobStore,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        assert bucket.HEARTBEAT_S <= 30
        monkeypatch.setattr(bucket, "HEARTBEAT_S", 0.01)

        def slow(sha256: str) -> bool:
            time.sleep(0.2)
            return True

        monkeypatch.setattr(remote, "exists", slow)
        with caplog.at_level(logging.INFO, logger=bucket.log.name):
            bucket.push_recordings(dumps, remote)
        assert "recordings: still working, 0 of 2 done" in caplog.messages

    def test_many_failures_stop_the_push(
        self,
        remote: LocalBlobStore,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A wrong key fails every file; trying a thousand of them helps nobody."""
        monkeypatch.setattr(bucket, "WORKERS", 1)
        local = LocalBlobStore(tmp_path / "blobs")
        for n in range(200):
            local.put(f"paper {n}".encode())
        tried: list[str] = []

        def refuse(sha256: str) -> bool:
            tried.append(sha256)
            time.sleep(0.005)
            raise PermissionError("AccessDenied")

        monkeypatch.setattr(remote, "exists", refuse)
        with pytest.raises(TransferError, match="not_tried="):
            bucket.push_exam_files(tmp_path / "blobs", remote, set())
        assert bucket.MAX_FAILURES <= len(tried) < 200


class TestWorkingStore:
    def test_a_write_reaches_both_copies(
        self, remote: LocalBlobStore, tmp_path: Path
    ) -> None:
        store = MirroredBlobStore(tmp_path / "blobs", remote)
        digest = store.put(b"paper")
        assert store.put(b"paper") == digest
        store.put_named("snapshots/s1/manifest.json", b"m")
        assert store.get(digest) == remote.get(digest) == b"paper"
        assert remote.get_named("snapshots/s1/manifest.json") == b"m"

    def test_a_bucket_turns_the_mirror_on(self, tmp_path: Path) -> None:
        env = {"PIPELINE_BLOB_ROOT": str(tmp_path / "blobs")}
        assert not isinstance(bucket.working_store(env), MirroredBlobStore)
        env["DATA_BUCKET"] = str(tmp_path / "bucket")
        assert isinstance(bucket.working_store(env), MirroredBlobStore)


class TestCommand:
    def test_push_then_pull(
        self,
        dumps: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        LocalBlobStore(tmp_path / "blobs").put(b"paper")
        monkeypatch.setenv("PIPELINE_BLOB_ROOT", str(tmp_path / "blobs"))
        monkeypatch.setenv("DATA_BUCKET", str(tmp_path / "bucket"))
        results = str(tmp_path / "results")
        ledger = tmp_path / "ledger.jsonl"
        ledger.write_text("", encoding="utf-8")
        push = ["data", "push", "--dumps", str(dumps), "--results", results]
        push += ["--ledger", str(ledger)]
        assert cli.main(push) == cli.EXIT_OK
        clone = fresh_checkout(dumps, tmp_path)
        assert cli.main(["data", "pull", "--dumps", str(clone)]) == cli.EXIT_OK
        captured = capsys.readouterr()
        assert "data push: recordings, results, exams to" in captured.err
        assert "recordings 2 of 2" in captured.err
        assert captured.out.splitlines() == [
            "recordings: uploaded=2 already_there=0",
            "run results: uploaded=0 already_there=0",
            "exam files: uploaded=1 already_there=0",
            "recordings: downloaded=2 already_there=0",
        ]

    def test_without_a_bucket_it_refuses(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("DATA_BUCKET", raising=False)
        assert cli.main(["data", "push"]) == cli.EXIT_INTEGRITY
        assert "DATA_BUCKET is not set" in capsys.readouterr().err

    def test_a_blob_root_that_is_a_bucket_has_nothing_to_push(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("DATA_BUCKET", "unused")
        monkeypatch.setenv("PIPELINE_BLOB_ROOT", "s3://bucket/prefix")
        assert cli.main(["data", "push"]) == cli.EXIT_INTEGRITY
        assert "already a bucket" in capsys.readouterr().err


class TestRunFolder:
    """What the run console does before and after a paid run (spec 008, FR-044)."""

    @pytest.fixture
    def run(self, tmp_path: Path) -> Path:
        folder = tmp_path / "results" / "evals" / "judge" / "judge_1"
        (folder / "deep").mkdir(parents=True)
        (folder / "report.md").write_bytes(b"report")
        (folder / "deep" / "run.log").write_bytes(b"log")
        (folder.parent / "other.txt").write_bytes(b"another run")
        return folder

    @pytest.fixture(autouse=True)
    def location(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DATA_BUCKET", str(tmp_path / "bucket"))

    def push(self, run: Path, tmp_path: Path) -> int:
        results = str(tmp_path / "results")
        return cli.main(["data", "push", "--run", str(run), "--results", results])

    def test_every_file_of_that_run_only_is_uploaded_and_confirmed_each_time(
        self,
        run: Path,
        tmp_path: Path,
        remote: LocalBlobStore,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert [self.push(run, tmp_path) for _ in range(2)] == [cli.EXIT_OK] * 2
        said = capsys.readouterr()
        assert said.out.splitlines() == ["run results: uploaded=2 confirmed=2"] * 2
        assert "run results 2 of 2" in said.err
        base = "local/results/crawler/evals/judge"
        assert remote.get_named(f"{base}/judge_1/report.md") == b"report"
        assert not remote.exists_named(f"{base}/other.txt")

    def test_a_file_that_comes_back_different_is_a_failure(
        self,
        run: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(LocalBlobStore, "get_named", lambda *_: b"other")
        assert self.push(run, tmp_path) == 1
        assert cli.main(["data", "check"]) == 1
        assert "something else than was sent" in caplog.text

    @pytest.mark.parametrize(
        "place", ["outside", "root", "missing", "link", "inside", "sibling"]
    )
    def test_a_folder_that_is_not_one_run_is_refused(
        self, run: Path, tmp_path: Path, place: str
    ) -> None:
        secret = tmp_path / "outside" / "secret.txt"
        secret.parent.mkdir()
        secret.write_bytes(b"private")
        folders = {
            "outside": secret.parent,
            "root": tmp_path / "results",
            "missing": run.parent / "judge_9",
            "link": run.parent / "judge_2",
            "inside": run,
            "sibling": run.parent / "judge_3",
        }
        folders["sibling"].symlink_to(run.parent / "judge_4")
        (run.parent / "judge_4").mkdir()
        folders["link"].symlink_to(secret.parent)
        (run / "note.txt").symlink_to(secret)
        assert self.push(folders[place], tmp_path) == cli.EXIT_INTEGRITY
        assert not (tmp_path / "bucket").exists()

    def test_the_check_writes_and_reads_one_small_file(
        self, remote: LocalBlobStore, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli.main(["data", "check"]) == cli.EXIT_OK
        said = capsys.readouterr()
        assert said.out == "data check: written=1 read=1\n"
        assert "data check 1 of 1" in said.err
        assert remote.exists_named(bucket.CHECK_NAME)

    def test_the_check_refuses_without_a_bucket(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("DATA_BUCKET")
        assert cli.main(["data", "check"]) == cli.EXIT_INTEGRITY
        assert "DATA_BUCKET is not set" in capsys.readouterr().err
