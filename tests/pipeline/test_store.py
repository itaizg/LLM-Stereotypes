"""Tests for blob storage, the Postgres store, and the command line."""

from __future__ import annotations

import hashlib
import io
import os
import uuid
from collections.abc import Callable, Generator
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, LiteralString, cast

import psycopg
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from probe_store import ProbeStore, probe
from psycopg import sql
from psycopg.conninfo import make_conninfo

from pipeline import __main__ as cli
from pipeline.blobs import (
    BlobCorruptionError,
    BlobExistsError,
    LocalBlobStore,
    S3BlobStore,
)
from pipeline.manifests import CatalogError, LedgerError
from pipeline.store import (
    SCHEMA_VERSION,
    ConnectionFailed,
    Counts,
    LockHeld,
    OwnerLogin,
    PostgresHostLedger,
    StageSummary,
    apply_schema,
    connect,
    insert_if_new,
    load_host_requests,
    reconcile,
    record_host_request,
    redact,
    reserve_host_slot,
    schema_version,
    write_lock,
)

if TYPE_CHECKING:
    from conftest import DatasetBuilder


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestBlobStore:
    def test_put_returns_the_hash_and_stores_under_raw(
        self, blob_store: LocalBlobStore, tmp_path: Path
    ) -> None:
        digest = blob_store.put(b"synthetic paper bytes")
        assert digest == sha(b"synthetic paper bytes")
        assert (
            tmp_path / "blobs" / "raw" / digest
        ).read_bytes() == b"synthetic paper bytes"
        assert blob_store.get(digest) == b"synthetic paper bytes"
        assert blob_store.exists(digest)

    def test_second_put_of_the_same_bytes_is_a_no_op(
        self, blob_store: LocalBlobStore, tmp_path: Path
    ) -> None:
        digest = blob_store.put(b"same")
        stat_before = (tmp_path / "blobs" / "raw" / digest).stat()
        assert blob_store.put(b"same") == digest
        stat_after = (tmp_path / "blobs" / "raw" / digest).stat()
        assert stat_before.st_ino == stat_after.st_ino
        assert stat_before.st_mtime_ns == stat_after.st_mtime_ns

    def test_existing_file_with_the_wrong_bytes_is_corruption(
        self, blob_store: LocalBlobStore, tmp_path: Path
    ) -> None:
        digest = sha(b"original")
        target = tmp_path / "blobs" / "raw" / digest
        target.parent.mkdir(parents=True)
        target.write_bytes(b"tampered")
        with pytest.raises(BlobCorruptionError):
            blob_store.put(b"original")
        with pytest.raises(BlobCorruptionError):
            blob_store.get(digest)

    def test_a_failed_publish_leaves_no_file_at_the_final_name(
        self,
        blob_store: LocalBlobStore,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def crash(src: object, dst: object) -> None:
            raise OSError("simulated crash before the file is published")

        monkeypatch.setattr(os, "link", crash)
        with pytest.raises(OSError, match="simulated crash"):
            blob_store.put(b"never published")
        assert not blob_store.exists(sha(b"never published"))
        raw = tmp_path / "blobs" / "raw"
        assert [p.name for p in raw.iterdir() if not p.name.startswith(".tmp-")] == []

    def test_put_named_refuses_to_overwrite(self, blob_store: LocalBlobStore) -> None:
        blob_store.put_named("snapshots/snap-0001/manifest.json", b"first")
        with pytest.raises(BlobExistsError):
            blob_store.put_named("snapshots/snap-0001/manifest.json", b"second")
        assert blob_store.get_named("snapshots/snap-0001/manifest.json") == b"first"

    def test_put_named_can_overwrite_when_asked(
        self, blob_store: LocalBlobStore
    ) -> None:
        blob_store.put_named("snapshots/snap-0001/part.parquet", b"partial")
        blob_store.put_named(
            "snapshots/snap-0001/part.parquet", b"complete", overwrite=True
        )
        assert blob_store.get_named("snapshots/snap-0001/part.parquet") == b"complete"
        assert blob_store.exists_named("snapshots/snap-0001/part.parquet")
        assert not blob_store.exists_named("snapshots/snap-0002/part.parquet")

    @pytest.mark.parametrize("name", ["/etc/passwd", "../outside", "a/../../b", ""])
    def test_unsafe_names_are_refused(
        self, blob_store: LocalBlobStore, name: str
    ) -> None:
        with pytest.raises(ValueError, match="unsafe"):
            blob_store.put_named(name, b"x")

    def test_non_hash_keys_are_refused(self, blob_store: LocalBlobStore) -> None:
        with pytest.raises(ValueError, match="SHA-256"):
            blob_store.exists("../../etc/passwd")


class TestS3BlobStore:
    """Driven by botocore's Stubber: offline, no AWS account (FR-027)."""

    @staticmethod
    def make() -> tuple[S3BlobStore, Stubber]:
        import boto3

        client = boto3.client(
            "s3",
            region_name="us-east-1",
            aws_access_key_id="test",
            aws_secret_access_key="test",
        )
        return S3BlobStore(client, "bucket", "prefix"), Stubber(client)

    def test_put_sends_a_conditional_write(self) -> None:
        store, stubber = self.make()
        data = b"synthetic"
        stubber.add_response(
            "put_object",
            {},
            {
                "Bucket": "bucket",
                "Key": f"prefix/raw/{sha(data)}",
                "Body": data,
                "IfNoneMatch": "*",
            },
        )
        with stubber:
            assert store.put(data) == sha(data)
        stubber.assert_no_pending_responses()

    def test_a_412_means_it_exists_and_the_hash_is_rechecked(self) -> None:
        store, stubber = self.make()
        data = b"synthetic"
        key = f"prefix/raw/{sha(data)}"
        stubber.add_client_error(
            "put_object", service_error_code="PreconditionFailed", http_status_code=412
        )
        stubber.add_response(
            "get_object",
            {"Body": _body(data)},
            {"Bucket": "bucket", "Key": key},
        )
        with stubber:
            assert store.put(data) == sha(data)
        stubber.assert_no_pending_responses()

    def test_a_412_over_wrong_bytes_is_corruption(self) -> None:
        store, stubber = self.make()
        data = b"synthetic"
        stubber.add_client_error(
            "put_object", service_error_code="PreconditionFailed", http_status_code=412
        )
        stubber.add_response(
            "get_object",
            {"Body": _body(b"tampered")},
            {"Bucket": "bucket", "Key": f"prefix/raw/{sha(data)}"},
        )
        with stubber, pytest.raises(BlobCorruptionError):
            store.put(data)

    def test_put_named_412_raises_exists(self) -> None:
        store, stubber = self.make()
        stubber.add_client_error(
            "put_object", service_error_code="PreconditionFailed", http_status_code=412
        )
        with stubber, pytest.raises(BlobExistsError):
            store.put_named("snapshots/snap-0001/manifest.json", b"x")

    def test_other_errors_propagate(self) -> None:
        store, stubber = self.make()
        stubber.add_client_error(
            "put_object", service_error_code="AccessDenied", http_status_code=403
        )
        with stubber, pytest.raises(ClientError):
            store.put(b"x")


def _body(data: bytes) -> object:
    from botocore.response import StreamingBody

    return StreamingBody(io.BytesIO(data), len(data))


# --- the store ---------------------------------------------------------------

EXAM_ROW = {
    "exam_id": "sat",
    "name": "Synthetic SAT",
    "body": "Synthetic Board",
    "language": "en",
    "domains": ["sat.exams.test"],
    "publishes_keys": True,
}


def _count(conn: ProbeStore, table: str) -> int:
    row = conn.execute(
        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
    ).fetchone()
    assert row is not None
    return int(row[0])


class TestStore:
    def test_apply_schema_adds_host_requests_to_an_older_database(
        self, db: ProbeStore
    ) -> None:
        db.execute("DROP TABLE host_requests")
        db.execute("DROP TABLE schema_version")  # a store from before spec 003
        assert apply_schema(db) is True
        assert db.execute("SELECT count(*) FROM host_requests").fetchone() == (0,)
        assert apply_schema(db) is False

    def test_host_requests_round_trip_and_upsert(self, db: ProbeStore) -> None:
        record_host_request(db, "a.test", 1_700_000_000.5)
        record_host_request(db, "a.test", 1_700_000_010.25)
        record_host_request(db, "b.test", 1_700_000_001.0)
        assert load_host_requests(db) == {
            "a.test": 1_700_000_010.25,
            "b.test": 1_700_000_001.0,
        }

    def test_host_request_time_never_moves_backwards(self, db: ProbeStore) -> None:
        record_host_request(db, "a.test", 1_700_000_100.0)
        record_host_request(db, "a.test", 1_700_000_050.0)  # the clock was set back
        assert load_host_requests(db) == {"a.test": 1_700_000_100.0}

    def test_apply_schema_is_idempotent(self, test_dsn: str) -> None:
        schema = f"t_{uuid.uuid4().hex}"
        with psycopg.connect(test_dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                dsn = make_conninfo(test_dsn, options=f"-c search_path={schema}")
                with probe(dsn) as conn:
                    assert apply_schema(conn) is True
                    assert apply_schema(conn) is False
                    assert _count(conn, "exam_editions") == 0
            finally:
                admin.execute(
                    sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
                )

    def test_second_writer_fails_fast_while_the_lock_is_held(
        self, schema_dsn: str
    ) -> None:
        with (
            probe(schema_dsn) as first,
            probe(schema_dsn) as second,
        ):
            with (
                write_lock(first),
                pytest.raises(LockHeld, match="another pipeline command"),
                write_lock(second),
            ):
                pytest.fail("the second writer must not run")
            with write_lock(second):  # released when the first command ends
                pass

    def test_reconcile_reports_counts_and_is_idempotent(self, db: ProbeStore) -> None:
        rows = [
            EXAM_ROW,
            {**EXAM_ROW, "exam_id": "enem", "domains": ["enem.exams.test"]},
        ]
        first = reconcile(db, "exams", key=["exam_id"], scope={}, rows=rows)
        assert first == Counts(inserted=2, updated=0, deleted=0)
        assert reconcile(db, "exams", key=["exam_id"], scope={}, rows=rows) == Counts()

        changed = [{**EXAM_ROW, "name": "Renamed"}, rows[1]]
        assert reconcile(
            db, "exams", key=["exam_id"], scope={}, rows=changed
        ) == Counts(updated=1)
        assert reconcile(
            db, "exams", key=["exam_id"], scope={}, rows=changed[:1]
        ) == Counts(deleted=1)
        assert _count(db, "exams") == 1

    def test_a_failure_midway_leaves_the_scope_unchanged(self, db: ProbeStore) -> None:
        reconcile(db, "exams", key=["exam_id"], scope={}, rows=[EXAM_ROW])
        bad = [{**EXAM_ROW, "name": "Changed"}, {**EXAM_ROW, "exam_id": "Bogus-Key"}]
        with pytest.raises(psycopg.errors.CheckViolation):
            reconcile(db, "exams", key=["exam_id"], scope={}, rows=bad)
        row = db.execute("SELECT name FROM exams WHERE exam_id = 'sat'").fetchone()
        assert row == ("Synthetic SAT",)
        assert _count(db, "exams") == 1

    def test_retire_marks_instead_of_deleting_and_unretires(
        self, db: ProbeStore, seed_edition: Callable[..., str]
    ) -> None:
        edition = seed_edition(db)

        def question(item: str, order: int) -> dict[str, object]:
            return {
                "question_id": f"{edition}:s:{item}",
                "canonical_question_id": f"cq_{item}",
                "section": "s",
                "item": item,
                "print_order": order,
                "stem": f"Synthetic stem {item}",
                "choices": [{"label": "A", "text": "a"}, {"label": "B", "text": "b"}],
                "has_figure": False,
                "has_table": False,
                "has_audio": False,
                "is_free_response": False,
                "stimulus_id": None,
                "source_url": "https://sat.exams.test/paper.pdf",
                "artifact_sha256": "ab" * 32,
                "page": 1,
                "pipeline_version": "abc123",
                "content_hash": f"hash-{item}",
            }

        scope = {"edition_id": edition}
        both = [question("1", 1), question("2", 2)]
        args = {"key": ["question_id"], "scope": scope, "retire": True}
        assert reconcile(db, "questions", rows=both, **args) == Counts(inserted=2)
        assert reconcile(db, "questions", rows=both, **args) == Counts()

        assert reconcile(db, "questions", rows=both[:1], **args) == Counts(deleted=1)
        assert _count(db, "questions") == 2  # retired, not deleted
        retired = db.execute(
            "SELECT retired FROM questions WHERE item = '2'"
        ).fetchone()
        assert retired == (True,)
        assert reconcile(db, "questions", rows=both[:1], **args) == Counts()

        assert reconcile(db, "questions", rows=both, **args) == Counts(updated=1)
        assert db.execute(
            "SELECT retired FROM questions WHERE item = '2'"
        ).fetchone() == (False,)

    def test_insert_if_new_adds_nothing_the_second_time(
        self, db: ProbeStore, seed_edition: Callable[..., str]
    ) -> None:
        reconcile(db, "exams", key=["exam_id"], scope={}, rows=[EXAM_ROW])
        edition = seed_edition(db, year=2021)
        source = {
            "source_id": "src_0000000000000001",
            "url": "https://sat.exams.test/a.pdf",
            "domain": "sat.exams.test",
            "discovery_method": "manual",
            "edition_id": edition,
            "decision": "approved",
        }
        assert insert_if_new(db, "sources", [source]) == 1
        assert insert_if_new(db, "sources", [source]) == 0

    def test_sql_injection_payloads_are_stored_and_scoped_as_data(
        self, db: ProbeStore, seed_edition: Callable[..., str]
    ) -> None:
        edition = seed_edition(db)
        payloads = ["x' OR 1=1 --", "x'); DROP TABLE questions; --"]
        rows = [
            {
                "question_id": payload,
                "canonical_question_id": "cq_1",
                "section": "s",
                "item": "1",
                "print_order": index + 1,
                "stem": "Synthetic stem",
                "choices": [],
                "has_figure": False,
                "has_table": False,
                "has_audio": False,
                "is_free_response": True,
                "stimulus_id": None,
                "source_url": "https://sat.exams.test/paper.pdf",
                "artifact_sha256": "ab" * 32,
                "page": 1,
                "pipeline_version": "abc123",
                "content_hash": f"h{index}",
            }
            for index, payload in enumerate(payloads)
        ]
        reconcile(
            db,
            "questions",
            key=["question_id"],
            scope={"edition_id": edition},
            rows=rows,
        )
        stored = {
            r[0] for r in db.execute("SELECT question_id FROM questions").fetchall()
        }
        assert stored == set(payloads)

        # A hostile scope value matches nothing and deletes nothing elsewhere.
        counts = reconcile(
            db,
            "questions",
            key=["question_id"],
            scope={"edition_id": "x' OR 1=1 --"},
            rows=[],
        )
        assert counts == Counts()
        assert _count(db, "questions") == 2

    def test_unknown_tables_and_columns_are_refused(self, db: ProbeStore) -> None:
        with pytest.raises(ValueError, match="unknown table"):
            reconcile(db, "exams; DROP TABLE exams", key=["exam_id"], scope={}, rows=[])
        with pytest.raises(ValueError, match="unknown columns"):
            reconcile(
                db, "exams", key=["exam_id"], scope={}, rows=[{**EXAM_ROW, "evil": "1"}]
            )

    def test_connection_errors_never_contain_the_dsn(self) -> None:
        dsn = "postgresql://someone:s3cretpw@127.0.0.1:1/db?connect_timeout=2"
        with pytest.raises(ConnectionFailed) as caught:
            connect(dsn)
        assert "s3cretpw" not in str(caught.value)
        assert dsn not in str(caught.value)
        assert caught.value.__cause__ is None

    def test_redact_removes_passwords_in_both_dsn_styles(self) -> None:
        assert "pw1" not in redact("failed pw1", "postgresql://u:pw1@h/db")
        assert "pw2" not in redact("failed pw2", "host=h user=u password=pw2")

    def test_summary_line_format(self) -> None:
        summary = StageSummary(
            "extract",
            editions=12,
            counts=Counts(inserted=840),
            failures_added=3,
        )
        assert summary.line() == (
            "extract: editions=12 inserted=840 updated=0 deleted=0 failures=+3/-0"
        )


# --- the command line --------------------------------------------------------


class TestCli:
    def test_unknown_command_is_a_usage_error(self) -> None:
        assert cli.main(["mystery"]) == cli.EXIT_USAGE

    def test_help_exits_zero(self) -> None:
        assert cli.main(["--help"]) == cli.EXIT_OK

    def test_export_requires_a_snapshot(self) -> None:
        assert cli.main(["export", "--exam", "enem", "--eligible"]) == cli.EXIT_USAGE

    def test_flags_work_after_the_command_name(self) -> None:
        args = cli.build_parser().parse_args(
            ["fetch", "--exam", "enem", "--ledger", "x.jsonl"]
        )
        assert (args.exam, args.ledger) == ("enem", "x.jsonl")

    def test_unimplemented_commands_are_usage_errors(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cli, "HANDLERS", {})
        assert cli.main(["rebuild", "--schema", "s"]) == cli.EXIT_USAGE

    @pytest.mark.parametrize(
        ("error", "code"),
        [
            (CatalogError("bad catalog"), cli.EXIT_INTEGRITY),
            (LedgerError("bad ledger"), cli.EXIT_INTEGRITY),
            (LockHeld("another pipeline command is running"), cli.EXIT_LOCKED),
            (ConnectionFailed("cannot connect"), cli.EXIT_ERROR),
            (RuntimeError("boom"), cli.EXIT_ERROR),
            (cli.UsageError("PIPELINE_DSN is not set"), cli.EXIT_USAGE),
            (OwnerLogin("use the pipeline_app login"), cli.EXIT_USAGE),
        ],
    )
    def test_errors_map_to_the_documented_exit_codes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        error: Exception,
        code: int,
    ) -> None:
        def raiser(args: object) -> int:
            raise error

        monkeypatch.setattr(cli, "HANDLERS", {"catalog": raiser})
        assert cli.main(["catalog"]) == code
        assert str(error) in capsys.readouterr().err

    def test_unexpected_errors_never_print_the_dsn(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        dsn = "postgresql://someone:s3cretpw@db.test/x"
        monkeypatch.setenv("PIPELINE_DSN", dsn)

        def raiser(args: object) -> int:
            raise RuntimeError(f"failed against {dsn}")

        monkeypatch.setattr(cli, "HANDLERS", {"catalog": raiser})
        assert cli.main(["catalog"]) == cli.EXIT_ERROR
        err = capsys.readouterr().err
        assert "s3cretpw" not in err and dsn not in err


# --- the acquisition commands through the CLI --------------------------------

SAT_EDITION = "sat-2020-main"


@pytest.fixture
def cli_env(
    monkeypatch: pytest.MonkeyPatch, schema_dsn: str, app_dsn: str, tmp_path: Path
) -> ProbeStore:
    """Point the CLI at the per-test schema and a throwaway blob root."""
    monkeypatch.setenv("PIPELINE_DSN", app_dsn)
    monkeypatch.setenv("PIPELINE_BLOB_ROOT", str(tmp_path / "blobs"))
    return probe(schema_dsn)


def run_cli(dataset: DatasetBuilder, *argv: str) -> int:
    dataset.save()
    return cli.main(
        [
            argv[0],
            "--catalog",
            str(dataset.catalog_path),
            "--ledger",
            str(dataset.ledger_path),
            *argv[1:],
        ]
    )


class TestAcquisitionCli:
    def test_catalog_loads_a_valid_catalog(
        self,
        cli_env: ProbeStore,
        dataset: DatasetBuilder,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert run_cli(dataset, "catalog") == cli.EXIT_OK
        assert "catalog: editions=66 inserted=" in capsys.readouterr().out
        row = cli_env.execute("SELECT count(*) FROM exam_editions").fetchone()
        assert row == (66,)

    def test_catalog_refuses_an_invalid_catalog_and_writes_nothing(
        self,
        cli_env: ProbeStore,
        dataset: DatasetBuilder,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        dataset.catalog["editions"] = [
            e for e in dataset.catalog["editions"] if e["edition_id"] != SAT_EDITION
        ]
        assert run_cli(dataset, "catalog") == cli.EXIT_INTEGRITY
        assert "sat/2020" in capsys.readouterr().err
        assert cli_env.execute("SELECT count(*) FROM exam_editions").fetchone() == (0,)

    def test_a_second_writer_exits_4_and_writes_nothing(
        self,
        cli_env: ProbeStore,
        schema_dsn: str,
        dataset: DatasetBuilder,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        with probe(schema_dsn) as holder, write_lock(holder):
            assert run_cli(dataset, "catalog") == cli.EXIT_LOCKED
        assert "another pipeline command is running" in capsys.readouterr().err
        assert cli_env.execute("SELECT count(*) FROM exam_editions").fetchone() == (0,)

    @pytest.mark.parametrize("command", ["catalog", "origins"])
    def test_a_login_that_can_drop_tables_is_refused(
        self,
        cli_env: ProbeStore,
        schema_dsn: str,
        dataset: DatasetBuilder,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        command: str,
    ) -> None:
        monkeypatch.setenv("PIPELINE_DSN", schema_dsn)
        assert run_cli(dataset, command) == cli.EXIT_USAGE
        assert "use the pipeline_app login" in capsys.readouterr().err
        assert cli_env.one("SELECT count(*) FROM exam_editions") == (0,)

    def test_a_missing_dsn_is_a_usage_error(
        self, monkeypatch: pytest.MonkeyPatch, dataset: DatasetBuilder
    ) -> None:
        monkeypatch.delenv("PIPELINE_DSN", raising=False)
        assert run_cli(dataset, "catalog") == cli.EXIT_USAGE

    def test_review_shows_the_candidate_then_records_the_decision(
        self,
        cli_env: ProbeStore,
        dataset: DatasetBuilder,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        source = dataset.add_source(
            "https://sat.exams.test/c.pdf", SAT_EDITION, "paper", approve=False
        )
        args = (
            "review",
            source,
            "--approve",
            "--edition",
            SAT_EDITION,
            "--role",
            "key",
        )
        assert run_cli(dataset, *args) == cli.EXIT_OK
        first = capsys.readouterr().out
        assert "https://sat.exams.test/c.pdf" in first and "review: recorded" in first
        assert run_cli(dataset, *args) == cli.EXIT_OK
        assert "review: unchanged" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "extra",
        [
            ["--approve", "--edition", SAT_EDITION],  # no role
            ["--approve", "--role", "paper"],  # no edition
            ["--reject"],  # no reason
        ],
    )
    def test_review_with_bad_arguments_is_a_usage_error(
        self, cli_env: ProbeStore, dataset: DatasetBuilder, extra: list[str]
    ) -> None:
        source = dataset.add_source(
            "https://sat.exams.test/c.pdf", SAT_EDITION, "paper", approve=False
        )
        assert run_cli(dataset, "review", source, *extra) == cli.EXIT_USAGE

    def test_review_accepts_a_new_edition_of_a_known_exam_only(
        self,
        cli_env: ProbeStore,
        dataset: DatasetBuilder,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        source = dataset.add_source(
            "https://sat.exams.test/c.pdf", SAT_EDITION, "paper", approve=False
        )
        args = ("review", source, "--approve", "--role", "paper", "--edition")
        before = dataset.ledger_path.read_bytes()
        assert run_cli(dataset, *args, "nosuchexam-2024-main") == cli.EXIT_USAGE
        assert dataset.ledger_path.read_bytes() == before
        assert run_cli(dataset, *args, "sat-2027-main") == cli.EXIT_OK
        assert "sat-2027-main is a new edition" in capsys.readouterr().out

    def test_a_rejection_does_not_need_a_readable_catalog(
        self, cli_env: ProbeStore, dataset: DatasetBuilder
    ) -> None:
        source = dataset.add_source(
            "https://sat.exams.test/c.pdf", SAT_EDITION, "paper", approve=False
        )
        args = ["review", source, "--reject", "--reason", "not an exam"]
        args += ["--catalog", str(dataset.root / "missing.yaml")]
        assert cli.main([*args, "--ledger", str(dataset.ledger_path)]) == cli.EXIT_OK

    def test_review_of_an_unknown_candidate_is_a_usage_error(
        self, cli_env: ProbeStore, dataset: DatasetBuilder
    ) -> None:
        assert run_cli(dataset, "review", "src_nope", "--reject", "--reason", "x") == (
            cli.EXIT_USAGE
        )

    def test_discover_add_url_needs_an_edition_and_is_idempotent(
        self,
        cli_env: ProbeStore,
        dataset: DatasetBuilder,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        url = "https://sat.exams.test/by-hand.pdf"
        assert run_cli(dataset, "discover", "--add-url", url) == cli.EXIT_USAGE
        args = ("discover", "--add-url", url, "--edition", SAT_EDITION)
        assert run_cli(dataset, *args) == cli.EXIT_OK
        assert "discover: recorded" in capsys.readouterr().out
        assert run_cli(dataset, *args) == cli.EXIT_OK
        assert "already known" in capsys.readouterr().out

    def test_fetch_of_an_unknown_candidate_is_a_usage_error(
        self, cli_env: ProbeStore, dataset: DatasetBuilder
    ) -> None:
        assert run_cli(dataset, "fetch", "src_nope") == cli.EXIT_USAGE


# --- schema version 3 (spec 003): migration and host slots -----------------------

SCHEMA_V2 = Path(__file__).parent / "fixtures" / "schema_v2.sql"


def _shape(conn: ProbeStore) -> dict[str, object]:
    """Tables, columns and CHECK constraints of the connection's schema."""
    columns = conn.execute(
        "SELECT table_name, column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_schema = current_schema() "
        "ORDER BY table_name, column_name"
    ).fetchall()
    checks = conn.execute(
        "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
        "FROM pg_constraint WHERE connamespace = current_schema()::regnamespace "
        "ORDER BY 1, 2"
    ).fetchall()
    return {"columns": columns, "constraints": checks}


@pytest.fixture
def v2_store(test_dsn: str) -> Generator[ProbeStore]:
    """A fresh schema holding the spec 002 store, as existing databases do."""
    schema = f"t_{uuid.uuid4().hex}"
    with psycopg.connect(test_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            dsn = make_conninfo(test_dsn, options=f"-c search_path={schema}")
            with probe(dsn) as conn:
                conn.execute(
                    cast("LiteralString", SCHEMA_V2.read_text(encoding="utf-8"))
                )
                yield conn
        finally:
            admin.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )


class TestSchemaVersion3:
    def test_a_spec_002_store_migrates_to_the_fresh_schema(
        self, v2_store: ProbeStore, db: ProbeStore
    ) -> None:
        assert schema_version(v2_store) == 0
        assert apply_schema(v2_store) is True
        assert schema_version(v2_store) == SCHEMA_VERSION
        assert _shape(v2_store) == _shape(db)

    def test_a_current_store_is_left_alone(self, db: ProbeStore) -> None:
        assert schema_version(db) == SCHEMA_VERSION
        assert apply_schema(db) is False

    def test_a_version_3_store_migrates_to_the_latest(self, db: ProbeStore) -> None:
        """Spec 004: a spec 003 store gains the approvals table and approval_id."""
        fresh = _shape(db)
        db.execute("ALTER TABLE crawler_runs DROP COLUMN approval_id")
        db.execute("DROP TABLE crawler_budget_approvals")
        db.execute("ALTER TABLE crawler_proposals DROP COLUMN full_file_sha256")
        db.execute("UPDATE schema_version SET version = 3")
        assert apply_schema(db) is True
        assert schema_version(db) == SCHEMA_VERSION
        assert _shape(db) == fresh

    def test_a_version_4_store_gains_the_full_file_column(self, db: ProbeStore) -> None:
        """Spec 003 FR-023b."""
        fresh = _shape(db)
        db.execute("ALTER TABLE crawler_proposals DROP COLUMN full_file_sha256")
        db.execute("UPDATE schema_version SET version = 4")
        assert apply_schema(db) is True
        assert schema_version(db) == 5
        assert _shape(db) == fresh

    def test_the_migration_keeps_existing_rows(self, v2_store: ProbeStore) -> None:
        v2_store.execute(
            "INSERT INTO host_requests VALUES ('a.test', to_timestamp(1700000000))"
        )
        apply_schema(v2_store)
        assert load_host_requests(v2_store) == {"a.test": 1_700_000_000.0}

    @pytest.mark.parametrize(
        ("exam_id", "ok"),
        [("abc_1", True), ("enem", True), ("Bad-Key", False), ("1abc", False)],
    )
    def test_the_exam_key_rule(self, db: ProbeStore, exam_id: str, ok: bool) -> None:
        row = {**EXAM_ROW, "exam_id": exam_id}
        if ok:
            reconcile(db, "exams", key=["exam_id"], scope={}, rows=[row])
        else:
            with pytest.raises(psycopg.errors.CheckViolation):
                reconcile(db, "exams", key=["exam_id"], scope={}, rows=[row])

    def test_crawler_is_a_discovery_method(self, db: ProbeStore) -> None:
        db.execute(
            "INSERT INTO sources (source_id, url, domain, discovery_method) "
            "VALUES ('src_1', 'https://a.test/p.pdf', 'a.test', 'crawler')"
        )


EPOCH = 1_700_000_000.0


class TestHostSlots:
    """spec 003 FR-010, research R6: one atomic reservation per request."""

    def test_the_first_slot_is_now_and_the_next_waits_an_interval(
        self, db: ProbeStore
    ) -> None:
        wait, slot = reserve_host_slot(db, "a.test", 5.0, at_epoch=EPOCH)
        assert (wait, slot.timestamp()) == (0.0, EPOCH)
        wait, slot = reserve_host_slot(db, "a.test", 5.0, at_epoch=EPOCH + 1)
        assert (wait, slot.timestamp()) == (4.0, EPOCH + 5)

    def test_reservations_queue_behind_each_other(self, db: ProbeStore) -> None:
        slots = [
            reserve_host_slot(db, "a.test", 5.0, at_epoch=EPOCH)[1].timestamp()
            for _ in range(4)
        ]
        assert slots == [EPOCH, EPOCH + 5, EPOCH + 10, EPOCH + 15]

    def test_another_host_is_independent(self, db: ProbeStore) -> None:
        reserve_host_slot(db, "a.test", 5.0, at_epoch=EPOCH)
        assert reserve_host_slot(db, "b.test", 5.0, at_epoch=EPOCH)[0] == 0.0

    def test_a_time_far_in_the_future_is_clock_skew(self, db: ProbeStore) -> None:
        record_host_request(db, "a.test", EPOCH + 3600)
        wait, _slot = reserve_host_slot(db, "a.test", 5.0, at_epoch=EPOCH)
        assert wait == 5.0

    def test_two_connections_never_share_a_slot(self, schema_dsn: str) -> None:
        """Two processes reserving one host in a tight loop, by the database clock."""
        with (
            probe(schema_dsn) as first,
            probe(schema_dsn) as second,
        ):
            slots = [
                reserve_host_slot(conn, "a.test", 5.0)[1]
                for _ in range(5)
                for conn in (first, second)
            ]
        ordered = sorted(slots)
        assert len(set(ordered)) == len(ordered)
        gaps = [(b - a).total_seconds() for a, b in pairwise(ordered)]
        assert all(gap >= 5.0 for gap in gaps)

    def test_the_ledger_asks_for_the_reserved_wait(self, db: ProbeStore) -> None:
        now = [EPOCH]
        ledger = PostgresHostLedger(db, lambda: now[0])
        assert ledger.reserve("a.test", 5.0) == 0.0
        now[0] += 2
        assert ledger.reserve("a.test", 5.0) == 3.0
