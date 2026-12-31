"""``python -m orchestration.console``: the run console on 127.0.0.1:8780.

Ctrl-C, ``SIGTERM`` or closing the terminal stops the running stage first, since a
stage has its own process group and would otherwise go on alone (FR-036).
"""

from __future__ import annotations

import fcntl
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping
from contextlib import suppress
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue

from orchestration.console import judge, kinds, output
from orchestration.console.agent_runs import AgentRuns, results_folder
from orchestration.console.engine import Engine
from orchestration.console.judge_runs import JudgeRuns
from orchestration.console.process import SubprocessLauncher, SystemClock
from orchestration.console.server import ConsoleServer
from orchestration.console.store import Store, home_folder

log = logging.getLogger("orchestration.console")

PORT = 8780


def _log_to(home: Path, masker: output.Masker) -> None:
    class Masked(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            return masker.mask(super().format(record))

    formatter = Masked("%(asctime)s %(levelname)s %(message)s")
    handlers = [logging.StreamHandler(), logging.FileHandler(home / "console.log")]
    logger = logging.getLogger("orchestration")
    logger.handlers = []
    logger.setLevel(logging.INFO)
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)


def _serve(server: ConsoleServer, engine: Engine) -> None:
    # A queue, because an Event is not safe to set in a signal handler of the thread
    # that waits for it.
    stop: SimpleQueue[None] = SimpleQueue()
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: stop.put(None))
    worker = threading.Thread(target=engine.serve, name="engine")
    web = threading.Thread(target=server.serve_forever, name="web", daemon=True)
    worker.start()
    web.start()
    log.info("open http://127.0.0.1:%d/ (stop with Ctrl-C)", server.port)
    # Asked again and again: a signal that comes just before a wait does not end it.
    while True:
        with suppress(Empty):
            stop.get(timeout=0.5)
            break
    log.info("stopping; a running stage is stopped first")
    engine.shutdown()
    worker.join()
    server.shutdown()
    server.server_close()
    log.info("stopped")


def run(env: Mapping[str, str], port: int) -> int:
    home = home_folder(env)
    masker = output.Masker.from_env(env)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (home / "console.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another console is already running", file=sys.stderr)
            return 1
        # Only now: a second console must not touch a history that is in use.
        store = Store(home)
        _log_to(home, masker)
        launcher = SubprocessLauncher(home / "step.lock", masker)
        exams = partial(kinds.read_exams, masker)
        clock = SystemClock()
        ask_agent = partial(judge.ask, masker, command=kinds.CRAWLER)
        found = results_folder(env)
        paid = {
            kinds.JUDGES: JudgeRuns(store, clock, partial(judge.ask, masker)),
            kinds.AGENT: AgentRuns(store, clock, ask_agent, results=found),
        }
        engine = Engine(store, launcher, clock, home, exams, paid)
        try:
            server = ConsoleServer(
                port, store, engine, home, partial(judge.review, masker), paid
            )
        except OSError as error:
            log.error("port %d is not free: %s", port, error)
            return 1
        log.info("history: %s; %d runs waiting", home, len(store.queued()))
        if pid := engine.orphan_pid():
            log.warning("a stage from an earlier console still runs (process %d)", pid)
        if "PIPELINE_DSN" not in env:
            log.warning("PIPELINE_DSN is not set; most pipeline stages will fail")
        _serve(server, engine)
    return 0


if __name__ == "__main__":
    sys.exit(run(os.environ, PORT))
