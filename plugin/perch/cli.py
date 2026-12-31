"""Which part of Perch is asked for. What the windows and the person type is in commands.py; the
names here are for Claude Code and for Perch itself, so they are in no help text.

It always ends with 0 or 1: at any other number bin/perch takes this Python for unusable and tries
the next one."""

from __future__ import annotations

import base64
import faulthandler
import io
import json
import os
import sys

from . import home

LIMITS = {"hook": 8, "moved": 8, "catch": 5}  # seconds; hooks.json gives them more


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):  # Windows has two characters at the end of a line
        sys.stdout.reconfigure(newline="\n")
    words = sys.argv[1:] if argv is None else argv
    if words[:1] == ["--words"]:  # from perch.ps1
        words = json.loads(base64.b64decode(words[1]))
    name, rest = (words[0], words[1:]) if words else ("help", [])
    if name in LIMITS:
        return _report(name)
    if name == "serve":
        from .server import serve

        return serve()
    if name == "listen":
        from .helper import listen

        return listen()
    from .commands import run

    return run(name, rest)


def _report(name: str) -> int:
    """A hook: read what happened, and print an answer if there is one. "ok" is for bin/perch.
    Without a word from here it takes the safety catch for broken, and asks."""
    try:
        log = home.open_log("hooks.log")
    except OSError:  # a full disk, or it belongs to someone else; the safety catch must work
        log = open(os.devnull, "ab")
    with log:
        # Claude Code sets no limit for those in the background, and one that hangs would stay
        faulthandler.dump_traceback_later(LIMITS[name], exit=True, file=log)
        try:
            event = json.loads(sys.stdin.buffer.read())
            if name == "catch":  # this one runs before every command, so it loads nothing else
                from .catch import answer
            else:
                from .hooks import answer
            said = answer(event)
            if said:
                print(json.dumps(said))
            elif name == "catch":
                print("ok")
        except Exception as e:
            home.log(e)
        finally:
            faulthandler.cancel_dump_traceback_later()
    return 0
