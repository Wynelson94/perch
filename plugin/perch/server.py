"""The local server: who may ask, and which question goes where. The rules are in store.py."""

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import signal
import socket
import socketserver
import sqlite3
import sys
import threading
import time
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from . import __version__, home, system
from .client import BODY_MAX
from .feed import Feed
from .store import Damaged, Newer, Refused, Store

ADDRESS = "127.0.0.1"  # this computer only; never a setting
HERE = Path(__file__).resolve().parent

SAFETY = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}
PAGE_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
# Perch has no service worker. A browser asks for one when another program on this port once left
# one behind, which would go on answering in Perch's place, whatever it is called. This one removes
# itself.
NO_WORKER = b"""addEventListener('install', () => skipWaiting());
addEventListener('activate', () => registration.unregister());
"""

Fields = dict[str, type]
_WHO: Fields = {"pid": int, "session": str, "cwd": str}
_WHEN: Fields = {"pid": int, "at?": float}

# What each request must hold. "?" marks a field that may be missing.
WINDOW: dict[str, tuple[Callable[..., dict[str, Any]], Fields]] = {
    "start": (Feed.start, {**_WHO, "title?": str, "source": str}),
    "turn": (Feed.turn, {**_WHO, "title?": str, "at?": float, "typed?": bool}),
    "asks": (
        Feed.asks,
        {**_WHEN, "kind": str, "text": str, "agent?": str, "late?": bool},
    ),
    "moved": (Feed.moved, {**_WHEN, "agent?": str, "freed?": bool}),
    "rest": (
        Feed.rest,
        {**_WHEN, "running?": int, "alone?": bool, "error?": str, "interrupted?": bool},
    ),
    "end": (Feed.end, {"pid": int}),
    "listen": (Feed.listen, {**_WHO, "started": float, "got?": int}),
    "post": (Feed.post, {"pid": int, "text": str, "once?": str}),
    "card": (
        Feed.card,
        {"pid": int, "job?": str, "step?": int, "total?": int, "done?": str, "next?": str},
    ),
    "ask": (Feed.ask, {"pid": int, "text?": str, "done?": bool}),
    "read": (Feed.read, {"pid?": int, "query?": str, "limit?": int}),
    "react": (Feed.react, {"pid": int, "post": int, "emoji": str}),
    "name": (Feed.name, {"pid": int, "name": str, "emoji?": str}),
    "private": (Feed.private, {"pid": int, "on": bool}),
    "leave": (Feed.leave, {"pid": int}),
    "join": (Feed.join, _WHO),
}
PAGE: dict[str, tuple[Callable[..., dict[str, Any]], Fields]] = {
    "post": (Feed.page_post, {"text": str, "once?": str}),
    "react": (Feed.page_react, {"post": int, "emoji": str}),
    "clear": (Feed.page_clear, {"id": int}),
    "allow": (Feed.page_allow, {"id": int}),
    "private": (Feed.page_private, {"id": int, "on": bool}),
    "alone": (Feed.page_alone, {"id": int, "on": bool}),
    "owner": (Feed.page_owner, {"name": str}),
    "alerts": (Feed.page_alerts, {"on": bool}),
}


class Busy(Exception):
    """Another server already has this data folder."""


class _Stop(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status


class Perch(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = allow_reuse_port = False  # it never shares a port with another program
    request_queue_size = 128  # Python's 5 are too few when all windows wake up at once

    def __init__(self, idle_exit: float = 600.0, sweep_every: float = 5.0) -> None:
        self.idle_exit, self.sweep_every = idle_exit, sweep_every
        self.folder = home.home()
        held = system.lock(self.folder / "server.lock")
        if held is None:
            raise Busy
        self._held = held  # before the database is touched
        store = _feed_in(self.folder)
        store.close_older(system.started_at())
        self.feed = Feed(store)
        self.key = home.key()
        self.files = {
            path: ((HERE / "web" / name).read_bytes(), kind)
            for path, (name, kind) in PAGE_FILES.items()
        }
        self._working = threading.Condition()
        self._requests = 0
        for tries in range(20):
            try:
                super().__init__((ADDRESS, _any_port()), Handler)
                break
            except OSError:
                if tries == 19:
                    self._let_go()
                    raise
        self.port = int(self.server_address[1])
        self.page_key = secrets.token_hex(32)  # kept nowhere else, so it ends with this server
        home.write_private(self.folder / "port", str(self.port))

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # not HTTPServer's own version: that one looks this computer's name up on the network
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = ADDRESS, self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        error = sys.exc_info()[1]
        if error and not isinstance(error, (ConnectionError, TimeoutError, socket.timeout)):
            print(home.fault(error), file=sys.stderr)

    def run(self) -> None:
        threading.Thread(target=self._look_after, daemon=True).start()
        try:
            self.serve_forever(poll_interval=0.1)
        finally:
            self.feed.close()
            with self._working:
                self._working.wait_for(lambda: self._requests == 0, 2)
            self.server_close()
            with contextlib.suppress(OSError):  # after a deleted folder it can be another server's
                if (self.folder / "port").read_text(encoding="utf-8") == str(self.port):
                    (self.folder / "port").unlink()
            self._let_go()

    def _let_go(self) -> None:
        self.feed.store.close()
        self._held.close()

    def stop(self) -> None:
        self.feed.close()
        self.shutdown()

    def _look_after(self) -> None:
        while not self.feed.closing:
            time.sleep(self.sweep_every)
            if self.feed.closing:
                return
            try:
                if not self._still_ours() or self._deserted():
                    self.stop()
            except Exception:
                self.handle_error(None, None)

    def _deserted(self) -> bool:
        """Look for windows first: on Windows this clock goes on while the computer sleeps."""
        self.feed.sweep()
        return self.feed.alone_for() > self.idle_exit

    def _still_ours(self) -> bool:
        """Windows find the server through these files. When the key was deleted or replaced they
        can't use this one any more, and the next one needs its place."""
        try:
            if (self.folder / "key").read_text(encoding="utf-8").strip() != self.key:
                return False
        except FileNotFoundError:
            return False
        if not (self.folder / "port").exists():
            home.write_private(self.folder / "port", str(self.port))
        return True

    def count(self, change: int) -> None:
        with self._working:
            self._requests += change
            self._working.notify_all()


def _feed_in(folder: Path) -> Store:
    """A damaged one is put aside for a new one. Or Perch would never start again."""
    file = folder / "feed.db"
    try:
        return Store(file)
    except Damaged:
        old = folder / time.strftime("feed-damaged-%Y-%m-%d-%H%M%S.db")
        for tail in ("-wal", "-shm", ""):  # a new feed must not find the old one's journal
            with contextlib.suppress(FileNotFoundError):
                os.replace(f"{file}{tail}", f"{old}{tail}")
        store = Store(file)
        store.notice(f"The feed was damaged, so Perch started a new one. The old one is {old}.")
        return store


def _any_port() -> int:
    """Another one each time. What a stranger who had Perch's last port left in a browser stays
    with that port: an open connection, a service worker, files to keep."""
    return 49152 + secrets.randbelow(2**14)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 5  # until a key was shown; then it is 60
    server: Perch
    signature = ""

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.close_connection = True
        self._reply(int(code), {"error": "Perch doesn't do that."})

    def _reply(self, status: int, body: dict[str, Any] | bytes, kind: str = "") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self._head(status, kind or "application/json")
        self.send_header("Content-Length", str(len(data)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _head(self, status: int, kind: str) -> None:
        self.send_response_only(status)
        self.send_header("Content-Type", kind)
        for name, value in SAFETY.items():
            self.send_header(name, value)
        if self.signature:
            self.send_header("X-Perch", self.signature)

    def _answer(self) -> None:
        self.signature = ""
        self.server.count(1)
        try:
            self._route()
        except Refused as e:
            self._reply(409, {"error": str(e)})
        except _Stop as e:
            self._reply(e.status, {"error": str(e)})
        except (ValueError, OverflowError):
            self._reply(400, {"error": "Perch doesn't understand that request."})
        except OSError:  # the other side hung up
            raise
        except Exception:
            self.server.handle_error(None, None)
            self.close_connection = True
            self._reply(500, {"error": "Something went wrong in Perch."})
        finally:
            self.server.count(-1)

    def _route(self) -> None:
        body = self._body()
        self._same_site()
        url = urlsplit(self.path)
        method, path = self.command, url.path
        if self.headers.get("Service-Worker"):
            self._reply(200, NO_WORKER, "text/javascript; charset=utf-8")
        elif method == "GET" and path in self.server.files:
            self._reply(200, *self.server.files[path])
        elif method == "GET" and path == "/api/hello":
            nonce = parse_qs(url.query).get("n", [""])[0][:100]
            proof = home.proof(self.server.key, nonce, self.client_address[1], self.server.port)
            self._reply(200, {"perch": __version__, "proof": proof})
        elif method == "POST" and path == "/api/page/enter":
            code = _fields(body, {"code": str})["code"]
            # everyone on this computer can see the command that opens the page, with the code in it
            if not system.same_account(self.client_address[1], self.server.port):
                raise _Stop(403, "That link only works for the account that runs Perch.")
            if not self.server.feed.enter(code):
                raise _Stop(403, "That link has been used or is too old.")
            self._reply(200, {"key": self.server.page_key})
        elif path.startswith("/api/page/"):
            self._from_page(body)
            self._page(method, path[len("/api/page/") :], parse_qs(url.query), body)
        elif path.startswith("/api/") and method == "POST":
            self._allow(self.headers.get("Authorization", ""), f"Bearer {self.server.key}")
            self._window(path[len("/api/") :], body)
        else:
            raise _Stop(404, "There is nothing here.")

    def _body(self) -> bytes:
        given = self.headers.get("Content-Length") or "0"
        clear = given.isascii() and given.isdigit() and not self.headers.get("Transfer-Encoding")
        if clear and len(given) < 10 and int(given) <= BODY_MAX:
            return self.rfile.read(int(given))
        self.close_connection = True  # or the rest would be read as the next request
        if clear:
            raise _Stop(413, "That is too much at once.")
        raise _Stop(400, "Perch doesn't understand that request.")

    def _same_site(self) -> None:
        """Another website open in the browser must not reach Perch, even by a trick with names."""
        host = f"{ADDRESS}:{self.server.port}"
        if (
            self.headers.get("Host") != host
            or self.headers.get("Origin") not in (None, f"http://{host}")
            or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")
        ):
            raise _Stop(403, "Not from here.")

    def _allow(self, given: str, wanted: str) -> None:
        if not _same(given, wanted):
            raise _Stop(403, "Not without the key.")
        self.connection.settimeout(60)

    def _from_page(self, body: bytes) -> None:
        """The page never sends its key: it signs each request with it. The answer is signed too,
        because after this server another program could be on the port."""
        nonce, _, given = self.headers.get("X-Perch", "").partition(" ")
        key = self.server.page_key
        self._allow(given, home.sign(key, f"{self.command} {self.path} {nonce} ".encode() + body))
        self.signature = home.sign(key, f"answer {nonce}".encode())

    def _window(self, name: str, body: bytes) -> None:
        feed = self.server.feed
        if name == "code":
            self._reply(200, feed.code())
        elif name == "status":
            status = feed.status(**_fields(body, {"pid?": int}))
            self._reply(200, {**status, "pid": os.getpid(), "port": self.server.port})
        elif name == "quit":
            self._reply(200, {})
            threading.Thread(target=self.server.stop, daemon=True).start()
        elif name.startswith("window/") and name[7:] in WINDOW:
            action, wanted = WINDOW[name[7:]]
            fields = _fields(body, wanted)
            if action is Feed.listen:
                self._listen(fields)
            else:
                self._reply(200, action(feed, **fields))
        else:
            raise _Stop(404, "There is nothing here.")

    def _listen(self, fields: dict[str, Any]) -> None:
        reply = self.server.feed.listen(**fields, gone=self._gone)
        try:
            self._reply(200, reply)
        except OSError:
            if "lines" in reply:
                self.server.feed.give_back(fields["pid"])
            raise

    def _gone(self) -> bool:
        """Whether the other side has hung up. Not with select(), which fails once many files
        are open."""
        before = self.connection.gettimeout()
        try:
            self.connection.settimeout(0)
            return bool(self.connection.recv(1, socket.MSG_PEEK) == b"")
        except BlockingIOError:
            return False
        except OSError:
            return True
        finally:
            self.connection.settimeout(before)

    def _page(self, method: str, name: str, query: dict[str, list[str]], body: bytes) -> None:
        feed = self.server.feed
        if method == "POST" and name in PAGE:
            action, wanted = PAGE[name]
            self._reply(200, action(feed, **_fields(body, wanted)))
        elif method == "GET" and name == "state":
            self._reply(200, feed.state())
        elif method == "GET" and name == "posts":
            before = _number(query["before"][0]) if "before" in query else None
            limit = _number(query.get("limit", ["50"])[0])
            found = feed.store.posts(query.get("q", [""])[0][:200], before, limit)
            self._reply(200, {"posts": found})
        elif method == "GET" and name == "live":
            self._live()
        else:
            raise _Stop(404, "There is nothing here.")

    def _live(self) -> None:
        """Tell the page that something changed; it then asks for the state."""
        self.close_connection = True
        self._head(200, "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        feed, seen = self.server.feed, -1
        with feed.page():
            while not feed.closing and not self._gone():
                now = feed.next_change(seen, 0 if seen < 0 else 15)
                if feed.closing:
                    break
                self.wfile.write(
                    b": still here\n\n" if now == seen else f"data: {now}\n\n".encode()
                )
                seen = now


def _same(given: str, wanted: str) -> bool:
    return compare_digest(given.encode(), wanted.encode())


def _number(given: Any) -> int:
    """Nothing in Perch counts further than this, and the database can't either."""
    number = int(given)
    if abs(number) >= 2**31:
        raise ValueError
    return number


def _fields(body: bytes, wanted: Fields) -> dict[str, Any]:
    """Only the known fields, each of the right type. Newer clients may send more."""
    given = json.loads(body)
    if not isinstance(given, dict):
        raise ValueError
    fields = {}
    for name, kind in wanted.items():
        value = given.get(name.rstrip("?"))
        if value is None and name.endswith("?"):
            continue
        if kind is float and type(value) is int:
            value = float(value)
        if type(value) is not kind or (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError
        if kind is int:
            value = _number(value)
        fields[name.rstrip("?")] = value
    return fields


def serve() -> int:
    try:
        perch = Perch()
    except Busy:
        return 0
    except Newer as e:
        print(e, file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as e:
        print(home.unusable(e), file=sys.stderr)
        return 1

    def stop(*_: Any) -> None:  # in its own thread, because it waits for this one
        threading.Thread(target=perch.stop, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    perch.run()
    return 0
