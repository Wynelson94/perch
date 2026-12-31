"""The only code in Perch that opens a connection, and only to this computer."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from hmac import compare_digest
from typing import Any

from . import __version__, home, system

ADDRESS = "127.0.0.1"  # never a setting
BODY_MAX = 64 * 1024  # the server takes no more at once
LONGEST = 1_000_000  # no answer from Perch is longer


class Down(Exception):
    """Perch's server isn't answering."""


class Stuck(Down):
    """It can't start, or something is wrong with it. The text is for the person."""


class Refused(Exception):
    """The server said no; the text is safe to show."""


def here() -> dict[str, Any]:
    """What a program that a window started knows about that window."""
    try:
        cwd = os.getcwd()
    except OSError:  # that folder is gone
        cwd = ""
    return {"session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""), "cwd": cwd}


def hello() -> dict[str, Any]:
    with _met(1.0) as (_, said):
        return said


def call(path: str, body: dict[str, Any] | None = None, timeout: float = 1.0) -> dict[str, Any]:
    """`timeout` is for all of it together, from the first word to the last."""
    data = json.dumps(body or {}).encode()
    if len(data) > BODY_MAX:  # it would hang up in the middle, and look like a server that is gone
        raise Refused("That is too much at once.")
    with _met(timeout) as (link, _):
        headers = {"Authorization": f"Bearer {home.key()}", "Content-Type": "application/json"}
        link.request("POST", path, data, headers)
        status, reply = _read(link)
    if status in (400, 409):
        raise Refused(reply.get("error", ""))
    if status == 500:
        raise Stuck(f"Something went wrong in Perch. {home.place() / 'server.log'} says what.")
    if status != 200:
        raise Down(f"answer {status}")
    return reply


@contextlib.contextmanager
def _met(limit: float) -> Iterator[tuple[http.client.HTTPConnection, dict[str, Any]]]:
    """Connect, and have the other side prove it is Perch before it is ever sent the key. The
    same connection is then used for the request, so nothing can step in between."""
    link, end = http.client.HTTPConnection(ADDRESS, timeout=min(limit, 1.0)), None
    try:
        link.port = int((home.home() / "port").read_text(encoding="utf-8"))
        link.connect()
        link.auto_open = 0  # or it would quietly make a new connection that nobody has proven
        link.sock.settimeout(limit)
        # that alone would start anew with every byte
        end = threading.Timer(limit, _hang_up, [link.sock])
        end.daemon = True
        end.start()
        nonce = secrets.token_hex(16)
        link.request("GET", f"/api/hello?n={nonce}")
        mine = link.sock.getsockname()[1]
        status, said = _read(link)
        proof = home.proof(home.key(), nonce, mine, link.port)
        if status != 200 or not compare_digest(str(said.get("proof")).encode(), proof.encode()):
            raise Down("something else is using Perch's port")
        yield link, said
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise Down(type(e).__name__) from None
    finally:
        if end:
            end.cancel()
        link.close()


def _hang_up(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _read(link: http.client.HTTPConnection) -> tuple[int, dict[str, Any]]:
    answer = link.getresponse()
    reply = json.loads(answer.read(LONGEST))
    if not isinstance(reply, dict):
        raise ValueError("not an object")
    return answer.status, reply


def ensure(timeout: float = 5.0) -> None:
    """Make sure a server of this version or newer is running."""
    try:
        if _version(hello()["perch"]) >= _version(__version__):
            return
        with contextlib.suppress(Down):
            call("/api/quit")
    except Down:
        pass
    end, next_try, pause, child = time.monotonic() + timeout, 0.0, 0.05, None
    while time.monotonic() < end:
        if time.monotonic() >= next_try:  # an old server may need a moment to let go
            try:
                child = system.start_server()
            except OSError as e:
                raise Stuck(f"Perch can't start. {home.unusable(e)}") from e
            next_try = time.monotonic() + 1.0
        time.sleep(pause)
        pause = min(pause * 1.5, 0.5)
        with contextlib.suppress(Down):
            if _version(hello()["perch"]) >= _version(__version__):
                return
        if child and child.poll() == 1:  # it said why
            raise Stuck(f"Perch can't start. {home.last_line('server.log')}")
    raise Down(f"the server didn't start; see {home.home() / 'server.log'}")


def _version(text: Any) -> tuple[int, ...]:
    return tuple(int(part) for part in str(text).split(".") if part.isdigit())
