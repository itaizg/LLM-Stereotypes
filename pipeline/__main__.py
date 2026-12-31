"""Command-line entry point: ``pipeline <command>`` or ``python -m pipeline <command>``.

This module only parses arguments and dispatches to stage functions, plus
``rebuild``, which merely calls the stages in order. Each stage lives in its own
module and is also callable directly (FR-018). Exit codes are part of the
contract (contracts/cli.md): 0 success, 1 unexpected, 2 usage, 3 integrity
refusal, 4 another writer holds the lock.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pipeline import access, acquire, bucket, decisions, web
from pipeline.blobs import open_blob_store
from pipeline.manifests import (
    Catalog,
    catalog_view,
    exam_of_edition,
    in_catalog,
    load_catalog,
    read_ledger,
    replay_ledger,
)
from pipeline.store import (
    ConnectionFailed,
    IntegrityRefusal,
    LockHeld,
    OwnerLogin,
    PostgresHostLedger,
    SchemaOutOfDate,
    Store,
    connect,
    connect_app,
    redact,
    require_schema,
    write_lock,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTEGRITY = 3
EXIT_LOCKED = 4


class UsageError(Exception):
    """The command line or environment is wrong (exit code 2)."""


Handler = Callable[[argparse.Namespace], int]


def dsn_from_env(name: str = "PIPELINE_DSN") -> str:
    """A Postgres connection string; environment only, never a flag (FR-028)."""
    dsn = os.environ.get(name)
    if not dsn:
        raise UsageError(f"{name} is not set")
    return dsn


def _common() -> argparse.ArgumentParser:
    """Flags every stage accepts, so they work after the command name."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--catalog", default="pipeline/catalog.yaml")
    parent.add_argument("--ledger", default="pipeline/ledger.jsonl")
    parent.add_argument("--exam", help="limit the stage to one exam")
    parent.add_argument("--edition", help="limit the stage to one edition")
    return parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pipeline", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    common = _common()

    commands.add_parser(
        "migrate",
        help="create or upgrade the schema (needs PIPELINE_ADMIN_DSN, the owner login)",
    )
    commands.add_parser(
        "catalog", parents=[common], help="load and validate the catalog"
    )

    commands.add_parser(
        "exams", parents=[common], help="list the exams in the catalog (read-only)"
    )
    commands.add_parser(
        "candidates", parents=[common], help="list candidates awaiting review"
    )

    discover = commands.add_parser(
        "discover", parents=[common], help="find candidate URLs"
    )
    discover.add_argument("--add-url", help="record a candidate URL found by hand")

    review = commands.add_parser(
        "review", parents=[common], help="approve or reject a candidate"
    )
    review.add_argument("candidate_id")
    decision = review.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", action="store_true")
    review.add_argument("--role", help="paper, key, key_erratum, english, audio, ...")
    review.add_argument(
        "--published", help="publication date (ISO), required for key_erratum"
    )
    review.add_argument("--reason", help="why a candidate is rejected")

    fetch = commands.add_parser(
        "fetch", parents=[common], help="fetch approved sources"
    )
    fetch.add_argument("source_ids", nargs="*", help="fetch only these candidates")
    fetch.add_argument(
        "--refresh",
        action="store_true",
        help="request already-fetched files again to notice changed content",
    )

    imports = commands.add_parser(
        "import-decisions",
        parents=[common],
        help="import the crawler review page's decisions into the ledger",
    )
    imports.add_argument("file", nargs="?", help="decisions-<run_id>.json")
    imports.add_argument(
        "--reopen-only",
        action="store_true",
        help="only send changed approved crawler sources back to review",
    )
    commands.add_parser(
        "origins",
        parents=[common],
        help="official and third-party question and key counts per exam",
    )

    data = commands.add_parser("data", help="store the project's data in DATA_BUCKET")
    data_commands = data.add_subparsers(dest="data_command", required=True)
    push = data_commands.add_parser("push", help="upload what the bucket lacks")
    pull = data_commands.add_parser("pull", help="download the crawler recordings")
    data_commands.add_parser("check", help="can the bucket be written and read?")
    for command in (push, pull):
        command.add_argument("--dumps", type=Path, default=bucket.DUMPS_DIR)
    push.add_argument("--ledger", default="pipeline/ledger.jsonl")
    push.add_argument("--results", type=Path, default=bucket.RESULTS_DIR)
    part = push.add_mutually_exclusive_group()
    part.add_argument(
        "--only",
        choices=["exams", "recordings", "results"],
        help="upload one kind of data instead of all three",
    )
    part.add_argument(
        "--run",
        type=Path,
        metavar="DIR",
        help="upload one run folder inside --results and confirm every file",
    )

    extract = commands.add_parser("extract", parents=[common], help="extract questions")
    extract.add_argument("--workers", type=int, default=os.cpu_count() or 1)

    commands.add_parser("key", parents=[common], help="read official answer keys")

    translate = commands.add_parser(
        "translate", parents=[common], help="add English text"
    )
    translate.add_argument("--offline", action="store_true")

    verify = commands.add_parser("verify", help="hand-check and translation review")
    verify_commands = verify.add_subparsers(dest="verify_command", required=True)
    draw = verify_commands.add_parser("draw", parents=[common])
    draw.add_argument("--seed", type=int, required=True)
    draw.add_argument(
        "--kind", choices=["handcheck", "translation"], default="handcheck"
    )
    draw.add_argument("--language")
    record = verify_commands.add_parser("record", parents=[common])
    record.add_argument("csv")
    verify_commands.add_parser("status", parents=[common])

    commands.add_parser(
        "snapshot", parents=[common], help="publish a versioned snapshot"
    )

    export = commands.add_parser("export", parents=[common], help="export a suite bank")
    export.add_argument("--eligible", action="store_true")
    export.add_argument("--snapshot", required=True)
    export.add_argument("--out")

    rebuild = commands.add_parser(
        "rebuild", parents=[common], help="rebuild from raw files"
    )
    rebuild.add_argument("--schema", required=True)
    rebuild.add_argument("--compare-schema")
    return parser


def _not_implemented(args: argparse.Namespace) -> int:
    raise UsageError(f"{args.command}: not implemented yet")


def _now() -> str:
    """UTC timestamp for ledger audit fields; never part of a hash or an ID."""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@contextmanager
def writing() -> Generator[Store]:
    """A connection holding the pipeline write lock for a whole command (R16)."""
    db = connect_app(dsn_from_env())
    try:
        with write_lock(db):
            yield db
    finally:
        db.close()


def _catalog_view(args: argparse.Namespace) -> Catalog:
    """``catalog.yaml`` plus exams and domains added by approved crawler decisions."""
    state = replay_ledger(read_ledger(Path(args.ledger)))
    return catalog_view(load_catalog(Path(args.catalog)), state)


def _host_ledger(db: Store) -> PostgresHostLedger:
    """The request-spacing ledger, once the store is known to have its table."""
    require_schema(db)
    return PostgresHostLedger(db)


def _catalog(args: argparse.Namespace) -> int:
    with writing() as db:
        print(acquire.run_catalog(db, Path(args.catalog), Path(args.ledger)).line())
    return EXIT_OK


def _migrate(args: argparse.Namespace) -> int:
    """Create or upgrade the schema and set what each login may do."""
    with connect(dsn_from_env("PIPELINE_ADMIN_DSN")) as db, write_lock(db):
        result = access.migrate(db)
    print(
        f"migrate: schema {'applied' if result.applied else 'unchanged'}; "
        + (
            f"no grants: create {' and '.join(result.missing)} first"
            if result.missing
            else "grants set"
        )
    )
    # Without grants the other commands would fail, so nothing may start after this.
    return EXIT_ERROR if result.missing else EXIT_OK


def _exams(args: argparse.Namespace) -> int:
    """Print the exam ids; read-only, so it takes no lock and needs no database."""
    if args.exam or args.edition:
        raise UsageError("exams lists every exam; --exam and --edition do not apply")
    exams = sorted(_catalog_view(args).exams)
    print(*exams, f"exams: count={len(exams)}", sep="\n")
    return EXIT_OK


def _candidates(args: argparse.Namespace) -> int:
    """Print the pending candidates; ids and domains only, never a URL path."""
    if args.edition:
        raise UsageError("candidates filters by --exam; --edition does not apply")
    catalog = _catalog_view(args)
    try:
        pending = acquire.pending_candidates(catalog, Path(args.ledger), args.exam)
    except ValueError as error:
        raise UsageError(str(error)) from None
    for exam_id, source_id, domain in pending:
        print(f"candidate {source_id} exam={exam_id} domain={domain}")
    print(f"candidates: pending={len(pending)}")
    return EXIT_OK


def _discover(args: argparse.Namespace) -> int:
    catalog = _catalog_view(args)
    with writing() as db:
        if args.add_url:
            if not args.edition:
                raise UsageError("--add-url needs --edition (it selects the allowlist)")
            try:
                added = acquire.add_manual_url(
                    catalog, Path(args.ledger), args.add_url, args.edition, at=_now()
                )
            except ValueError as error:
                raise UsageError(str(error)) from None
            print(f"discover: {'recorded' if added else 'already known'}")
            return EXIT_OK

        async def crawl() -> acquire.DiscoverSummary:
            async with web.new_client() as client:
                return await acquire.discover(
                    catalog,
                    Path(args.ledger),
                    bucket.working_store(),
                    client,
                    web.SystemClock(),
                    at=_now(),
                    exam=args.exam,
                    hosts=_host_ledger(db),
                )

        summary = asyncio.run(crawl())
    print(
        f"discover: seeds={summary.seeds_fetched} "
        f"candidates=+{summary.candidates_added} "
        f"rejected_off_allowlist={summary.rejected_off_allowlist} "
        f"refused={summary.refused}"
    )
    return EXIT_OK


def _review(args: argparse.Namespace) -> int:
    ledger = Path(args.ledger)
    source = replay_ledger(read_ledger(ledger)).sources.get(args.candidate_id)
    if source is None:
        raise UsageError(f"unknown candidate: {args.candidate_id}")
    # Show what is being decided before it is written (contracts/cli.md).
    print(f"candidate {source.source_id}\n  url:      {source.url}")
    print(f"  domain:   {source.domain}\n  found on: {source.found_on or '(by hand)'}")
    note = None
    if args.approve and args.edition:  # a rejection must not need a readable catalog
        catalog = _catalog_view(args)
        if not in_catalog(catalog, args.edition):
            note = decisions.new_edition_note(args.edition)
        if exam_of_edition(catalog, args.edition) not in catalog.exams:
            # Recorded, it would never be fetched and nothing would say so.
            raise UsageError(
                f"edition {args.edition} names no exam in the catalog; "
                "a new edition is written EXAM-YEAR-SITTING"
            )
    with writing():
        try:
            recorded = acquire.review(
                ledger,
                args.candidate_id,
                approve=args.approve,
                edition_id=args.edition,
                role=args.role,
                published=args.published,
                reason=args.reason,
                at=_now(),
            )
        except ValueError as error:
            raise UsageError(str(error)) from None
    print("review: recorded" if recorded else "review: unchanged")
    if note:
        print(note)
    return EXIT_OK


def _fetch(args: argparse.Namespace) -> int:
    catalog = _catalog_view(args)
    with writing() as db:

        async def run() -> acquire.FetchSummary:
            async with web.new_client() as client:
                return await acquire.fetch(
                    catalog,
                    Path(args.ledger),
                    bucket.working_store(),
                    client,
                    web.SystemClock(),
                    at=_now(),
                    exam=args.exam,
                    refresh=args.refresh,
                    source_ids=args.source_ids,
                    hosts=_host_ledger(db),
                    suspended=decisions.suspended_sources(
                        db, replay_ledger(read_ledger(Path(args.ledger)))
                    ),
                )

        try:
            summary = asyncio.run(run())
        except ValueError as error:
            raise UsageError(str(error)) from None
        # Spec 003 FR-023b: an approved crawler group whose full files differ is split.
        split = decisions.full_file_sweep(db, Path(args.ledger), _now())
    if split:
        print(f"fetch: {split} source(s) back to review: full files differ in a group")
    print(
        f"fetch: fetched={summary.fetched} unchanged={summary.unchanged} "
        f"refused={summary.refused} errors={summary.errors} skipped={summary.skipped} "
        f"skipped_reopened={summary.skipped_reopened}"
    )
    return EXIT_OK


def _import_decisions(args: argparse.Namespace) -> int:
    """Turn the review page's decisions into ledger events (spec 003 FR-026)."""
    if args.reopen_only == bool(args.file):
        raise UsageError("give a decisions FILE, or --reopen-only")
    try:
        file = decisions.load_decisions(Path(args.file)) if args.file else None
    except decisions.DecisionsError as error:
        raise UsageError(str(error)) from None
    with writing() as db:
        require_schema(db)
        try:
            summary = decisions.import_decisions(
                db, Path(args.ledger), load_catalog(Path(args.catalog)), file, _now()
            )
        except decisions.DecisionsError as error:
            raise UsageError(str(error)) from None
    for line in summary.lines:
        print(line)
    print(summary.line())
    return EXIT_OK


def _origins(args: argparse.Namespace) -> int:
    """Per exam, official and third-party question and key counts (FR-029)."""
    state = replay_ledger(read_ledger(Path(args.ledger)))
    catalog = catalog_view(load_catalog(Path(args.catalog)), state)
    with connect_app(dsn_from_env()) as db:
        require_schema(db)
        counts = decisions.origin_counts(db, state, catalog)
    for exam_id in sorted(catalog.exams):
        for origin in ("official", "third_party"):
            entry = counts.get(exam_id, {}).get(origin, {"questions": 0, "keys": 0})
            print(
                f"origin exam={exam_id} {origin} questions={entry['questions']} "
                f"keys={entry['keys']}"
            )
    return EXIT_OK


def _data(args: argparse.Namespace) -> int:
    """Move data between this checkout and the bucket; no lock and no database."""
    with bucket.log_to_stderr():
        return _move_data(args)


def _move_data(args: argparse.Namespace) -> int:
    location = bucket.bucket_location(os.environ)
    if args.data_command == "check":
        bucket.check_bucket(open_blob_store(location))
        print("data check: written=1 read=1")
        return EXIT_OK
    if args.data_command == "push" and args.run is not None:
        bucket.log.info("data push: %s to %s", args.run, location)
        done = bucket.push_run(args.run, args.results, open_blob_store(location))
        print(f"run results: uploaded={done.moved} confirmed={done.moved}")
        return EXIT_OK
    recordings = open_blob_store(f"{location}/recordings")
    if args.data_command == "pull":
        bucket.log.info("data pull: recordings from %s to %s", location, args.dumps)
        print(bucket.pull_recordings(args.dumps, recordings).line("downloaded"))
        return EXIT_OK
    kinds = [args.only] if args.only else ["recordings", "results", "exams"]
    bucket.log.info("data push: %s to %s", ", ".join(kinds), location)
    remote = open_blob_store(location)
    root = bucket.local_root(os.environ)
    fetched = bucket.fetched_hashes(replay_ledger(read_ledger(Path(args.ledger))))
    pushes: dict[str, Callable[[], bucket.SyncCount]] = {
        "recordings": lambda: bucket.push_recordings(args.dumps, recordings),
        "results": lambda: bucket.push_local_files(root, args.results, remote),
        "exams": lambda: bucket.push_exam_files(root, remote, fetched),
    }
    for kind in kinds:
        print(pushes[kind]().line("uploaded"), flush=True)
    return EXIT_OK


# Stages register here as they are implemented; the table is the dispatch.
HANDLERS: dict[str, Handler] = {
    "migrate": _migrate,
    "catalog": _catalog,
    "exams": _exams,
    "candidates": _candidates,
    "discover": _discover,
    "review": _review,
    "fetch": _fetch,
    "import-decisions": _import_decisions,
    "origins": _origins,
    "data": _data,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code."""
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exit_request:
        return EXIT_OK if exit_request.code in (0, None) else EXIT_USAGE
    handler = HANDLERS.get(args.command, _not_implemented)
    try:
        return handler(args)
    except (UsageError, OwnerLogin) as error:
        print(f"usage: {error}", file=sys.stderr)
        return EXIT_USAGE
    except (IntegrityRefusal, bucket.BucketError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return EXIT_INTEGRITY
    except LockHeld as error:
        print(f"locked: {error}", file=sys.stderr)
        return EXIT_LOCKED
    except (ConnectionFailed, SchemaOutOfDate) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as error:
        message = f"{type(error).__name__}: {error}"
        for name in ("PIPELINE_DSN", "PIPELINE_ADMIN_DSN"):
            if dsn := os.environ.get(name):
                message = redact(message, dsn)
        print(f"error: {message}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
