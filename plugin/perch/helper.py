"""The helper of one window. Claude Code starts it together with the window and shows Claude what it
prints, which also wakes an idle window. When it ends, Claude Code starts a turn to say so: that is
why it ends only with its window, and stays silent whatever goes wrong."""

from __future__ import annotations

import os
import threading
import time

from . import catch, client, home, system
from .feed import HOLD


def listen() -> int:
    pid = int(os.environ.get("CLAUDE_PID") or os.getppid())
    threading.Thread(target=_end_with, args=(pid,), daemon=True).start()
    ask = {"pid": pid, **client.here(), "started": time.time()}
    pause = 1.0
    while True:
        try:
            client.ensure()
            while True:
                got = client.call("/api/window/listen", ask, HOLD + 10)
                pause = 1.0
                if got.get("quiet"):  # the window has a newer helper
                    threading.Event().wait()
                if got.get("lines"):
                    catch.post_entered(pid)  # before Claude can read them
                    try:
                        _say(got["lines"])
                    except OSError:  # nobody listens to this helper any more
                        return 0
                    ask["got"] = got["batch"]
        except Exception as e:
            if not isinstance(e, client.Down):
                home.log(e)
            time.sleep(pause)
            pause = min(pause * 2, 60.0)


def _say(lines: list[str]) -> None:
    """In one go, because Claude Code makes one event of what comes together."""
    data = "".join(f"{line}\n" for line in lines).encode()
    while data:
        data = data[os.write(1, data) :]


def _end_with(pid: int) -> None:
    while system.alive(pid):
        time.sleep(2)
    os._exit(0)
