"""The only code in Perch that opens a connection, and only to this computer."""

from __future__ import annotations

import contextlib
import http.client
import json
import secrets
import time
from hmac import compare_digest
from typing import Any

from . import __version__, home, system

ADDRESS = "127.0.0.1"  # never a setting


class Down(Exception):
    """Perch's server isn't answering."""


class Refused(Exception):
    """The server said no; the text is safe to show."""


def hello() -> dict[str, Any]:
    link, said = _meet()
    link.close()
    return said


def call(path: str, body: dict[str, Any] | None = None, timeout: float = 1.0) -> dict[str, Any]:
    link, _ = _meet()
    try:
        link.sock.settimeout(timeout)
        headers = {"Authorization": f"Bearer {home.key()}", "Content-Type": "application/json"}
        link.request("POST", path, json.dumps(body or {}).encode(), headers)
        status, reply = _read(link)
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise Down(type(e).__name__) from None
    finally:
        link.close()
    if status in (400, 409):
        raise Refused(reply.get("error", ""))
    if status != 200:
        raise Down(f"answer {status}")
    return reply


def _meet() -> tuple[http.client.HTTPConnection, dict[str, Any]]:
    """Connect, and have the other side prove it is Perch before it is ever sent the key. The
    same connection is then used for the request, so nothing can step in between."""
    try:
        port = int((home.home() / "port").read_text(encoding="utf-8"))
        link = http.client.HTTPConnection(ADDRESS, port, timeout=1.0)
        nonce = secrets.token_hex(16)
        link.request("GET", f"/api/hello?n={nonce}")
        status, said = _read(link)
        if status == 200 and compare_digest(str(said.get("proof")), home.proof(nonce)):
            return link, said
        link.close()
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise Down(type(e).__name__) from None
    raise Down("something else is using Perch's port")


def _read(link: http.client.HTTPConnection) -> tuple[int, dict[str, Any]]:
    answer = link.getresponse()
    reply = json.loads(answer.read())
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
    end, next_try = time.monotonic() + timeout, 0.0
    while time.monotonic() < end:
        if time.monotonic() >= next_try:  # an old server may need a moment to let go
            system.start_server()
            next_try = time.monotonic() + 1.0
        with contextlib.suppress(Down):
            if _version(hello()["perch"]) >= _version(__version__):
                return
        time.sleep(0.05)
    raise Down(f"the server didn't start; see {home.home() / 'server.log'}")


def _version(text: Any) -> tuple[int, ...]:
    return tuple(int(part) for part in str(text).split(".") if part.isdigit())
