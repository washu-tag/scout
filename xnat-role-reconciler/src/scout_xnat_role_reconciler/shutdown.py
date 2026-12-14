"""One process-wide stop signal, and the only way anything here waits.

Handling SIGTERM takes away the default disposition of dying immediately, so
every wait has to end on the same event; `sleep` is that wait.
"""

import logging
import signal
import threading
import time

log = logging.getLogger("xnat-role-reconciler")

requested = threading.Event()


def install() -> None:
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, _request)


def sleep(seconds: float) -> bool:
    """Wait out `seconds`, or less. False when a stop was asked for meanwhile."""
    return not requested.wait(max(0.0, seconds))


def _request(number: int, _frame) -> None:
    if requested.is_set():
        signal.signal(number, signal.SIG_DFL)
        signal.raise_signal(number)
        return
    log.info("%s received; shutting down", signal.Signals(number).name)
    requested.set()


class SystemClock:
    def now(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> bool:
        return sleep(seconds)
