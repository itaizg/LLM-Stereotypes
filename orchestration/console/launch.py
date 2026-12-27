"""Record this process's id in the step lock, then become the command (R1).

``python -m orchestration.console.launch LOCK_FD MODULE [ARGS...]``. The id and the
lock stay with the command, so no stage can run without the console knowing its id,
even if the console dies right after starting it.
"""

from __future__ import annotations

import os
import sys


def main(argv: list[str]) -> None:
    descriptor, module, *args = argv
    lock = int(descriptor)
    os.ftruncate(lock, 0)
    os.pwrite(lock, str(os.getpid()).encode(), 0)
    # This interpreter and a module name the console chose: never a shell or a PATH.
    os.execv(sys.executable, [sys.executable, "-m", module, *args])  # noqa: S606


if __name__ == "__main__":
    main(sys.argv[1:])
