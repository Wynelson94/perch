"""A running Perch inside the test's own process, on the test's own data folder."""

from __future__ import annotations

import contextlib
import threading

from perch import server


def launch(**options):
    perch = server.Perch(**options)
    thread = threading.Thread(target=perch.run, daemon=True)  # a failed test must not hang the rest
    thread.start()
    return perch, thread


@contextlib.contextmanager
def launched(**options):
    perch, thread = launch(**options)
    try:
        yield perch
    finally:
        perch.stop()
        thread.join(5)
    assert not thread.is_alive()
