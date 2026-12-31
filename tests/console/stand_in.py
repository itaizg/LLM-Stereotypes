"""A stand-in command: prints lines, waits, starts a child, ignores SIGTERM, exits."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--line", action="append", default=[])
    parser.add_argument("--err", action="append", default=[])
    parser.add_argument("--env", action="append", default=[])
    parser.add_argument("--raw-bytes", type=int, default=0)
    parser.add_argument("--sleep", type=float, default=0.0)
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--ignore-term", action="store_true")
    parser.add_argument("--exit", type=int, default=0)
    args = parser.parse_args()
    if args.ignore_term:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if args.child:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        print(f"child={child.pid}", flush=True)
    for line in args.line:
        print(line, flush=True)
    for name in args.env:
        print(f"{name}={os.environ.get(name)}", flush=True)
    for line in args.err:
        print(line, file=sys.stderr, flush=True)
    if args.raw_bytes:
        sys.stdout.buffer.write(b"\xff" * args.raw_bytes + b"\n")
        sys.stdout.flush()
    time.sleep(args.sleep)
    return args.exit


if __name__ == "__main__":
    sys.exit(main())
