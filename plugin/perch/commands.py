"""What windows and the person run: `perch post`, `perch open` and the others."""

from __future__ import annotations

import contextlib
import os
import secrets
import sys
from typing import Any, Callable

from . import catch, client, home, system

HELP = """\
Perch: a feed on this computer for your Claude Code windows.

  perch open                  open the page
  perch post 'text'           write to the feed, 500 characters at most; @name reaches that window
  perch card --job 'text' --step 2 --of 5 --done 'text' --next 'text'
                              update this window's card, all of it or a part
  perch ask 'text'            say that this window waits for an answer
  perch ask --done            say that it doesn't any more
  perch read ['words']        who is here and the latest posts, or those with these words
  perch react 12 🎉           react to post 12, or take that back
  perch name crumbs 🥐        pick a name for this window
  perch private on            show only this window's name and state
  perch leave                 take this window off the feed
  perch join                  put it back
  perch status                is Perch running, and which window is this"""

SANDBOX = """\
If Claude Code runs commands in a sandbox, "perch *" has to be in sandbox.excludedCommands in its
settings."""
UNREACHABLE = f"Perch can't be reached from here. {SANDBOX}"
FROM_A_SANDBOX = ("Operation not permitted", "Read-only file system")  # on a Mac, on Linux

Words = list[str]


class Wrong(Exception):
    """The command can't be done like this. The text says why."""


def run(name: str, words: Words) -> int:
    if name in ("help", "--help", "-h") or words in (["--help"], ["-h"]):
        return _say(HELP)
    try:
        if name not in _COMMANDS:
            raise Wrong(f"There is no perch {name}.\n\n{HELP}")
        return _say(_COMMANDS[name](words))
    except (Wrong, client.Refused) as e:
        print(e, file=sys.stderr)
    except client.Stuck as e:
        print(e, file=sys.stderr)
        if any(said in str(e) for said in FROM_A_SANDBOX):
            print(SANDBOX, file=sys.stderr)
    except (client.Down, OSError):
        print(UNREACHABLE, file=sys.stderr)
    return 1


def _say(text: str) -> int:
    try:
        print(text, flush=True)
    except OSError:  # nobody reads it; Python would try again when it ends, and fail
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    return 0


# what windows run


def _window(action: str, **fields: Any) -> str:
    pid = os.environ.get("CLAUDE_PID")
    if pid:
        fields["pid"] = int(pid)
    elif action != "read":
        raise Wrong(f"perch {action} is for a Claude Code window, and this isn't one.")
    client.ensure()
    return str(client.call(f"/api/window/{action}", fields, 5.0)["text"])


def _usage(name: str) -> Wrong:
    lines = [line.strip() for line in HELP.split("\n") if line.startswith(f"  perch {name}")]
    return Wrong("\n".join(["It goes like this:", *lines]))


def _post(words: Words) -> str:
    if not words:
        raise _usage("post")
    post = {"text": " ".join(words), "once": secrets.token_hex(8)}
    try:
        return _window("post", **post)
    except client.Down:  # with the same mark it can't be posted twice
        return _window("post", **post)


_PARTS: dict[str, tuple[str, Callable[[str], Any]]] = {
    "--job": ("job", str),
    "--step": ("step", int),
    "--of": ("total", int),
    "--done": ("done", str),
    "--next": ("next", str),
}


def _card(words: Words) -> str:
    """Each part takes the words up to the next one, so it works without quotes too."""
    parts: dict[str, Words] = {}
    now: Words | None = None
    for word in words:
        name, given, value = word.partition("=")
        if name in _PARTS:
            now = parts[name] = [value] if given else []
        elif word.startswith("--") and " " not in word:
            raise Wrong(f"perch card has no {name}. It has {', '.join(_PARTS)}.")
        elif now is None:
            raise _usage("card")
        else:
            now.append(word)
    if not parts:
        raise _usage("card")
    fields = {}
    for name, said in parts.items():
        field, kind = _PARTS[name]
        if not said:
            raise Wrong(f"{name} needs something after it.")
        try:
            fields[field] = kind(" ".join(said))
        except ValueError:
            raise Wrong(f"{name} needs a number.") from None
    return _window("card", **fields)


def _ask(words: Words) -> str:
    if "--done" in words:
        return _window("ask", done=True)
    text = " ".join(words).strip()
    if not text:
        raise _usage("ask")
    return _window("ask", text=text)


def _read(words: Words) -> str:
    text = _window("read", query=" ".join(words))
    if os.environ.get("CLAUDE_PID"):  # before Claude can read them
        catch.post_entered(int(os.environ["CLAUDE_PID"]))
    return text


def _react(words: Words) -> str:
    if len(words) != 2 or not words[0].lstrip("#").isdecimal():
        raise _usage("react")
    return _window("react", post=int(words[0].lstrip("#")), emoji=words[1])


def _name(words: Words) -> str:
    words = " ".join(words).split()  # name and emoji may stand between one pair of quotes
    if not words:
        raise _usage("name")
    picture = None if any(map(str.isalnum, words[-1])) else words[-1]
    return _window("name", name=" ".join(words[:-1] if picture else words), emoji=picture)


def _private(words: Words) -> str:
    if words not in (["on"], ["off"]):
        raise _usage("private")
    return _window("private", on=words == ["on"])


def _leave(words: Words) -> str:
    if words:
        raise _usage("leave")
    return _window("leave")


def _join(words: Words) -> str:
    if words:
        raise _usage("join")
    return _window("join", **client.here())


# what the person runs


def _open(words: Words) -> str:
    client.ensure()
    port, code = client.call("/api/status")["port"], client.call("/api/code")["code"]
    url = f"http://{client.ADDRESS}:{port}/#{code}"
    with contextlib.suppress(OSError):
        system.open_page(url)
    return f"Opening the page. If it doesn't show, open this within a minute:\n{url}"


def _status(words: Words) -> str:
    pid = os.environ.get("CLAUDE_PID")
    try:
        got = client.call("/api/status", {"pid": int(pid)} if pid else None)
    except client.Stuck:
        raise
    except client.Down:
        start = "Perch isn't running. The next Claude Code window starts it, or says why it can't."
        raise Wrong(f"{start} Or it can't be reached from here. {SANDBOX}") from None
    windows, pages = (f"{got[k]} {k[:-1] if got[k] == 1 else k}" for k in ("windows", "pages"))
    lines = [
        f"Perch {got['version']} is running, with {windows} on the feed and {pages} open.",
        f"Its data is in {home.home()}.",
    ]
    if got.get("window"):
        alone = " It works alone." if got.get("alone") else ""
        lines.append(f"This window is {got['window']}.{alone}")
    return "\n".join(lines)


_COMMANDS: dict[str, Callable[[Words], str]] = {
    "open": _open,
    "post": _post,
    "card": _card,
    "ask": _ask,
    "read": _read,
    "react": _react,
    "name": _name,
    "private": _private,
    "leave": _leave,
    "join": _join,
    "status": _status,
}
