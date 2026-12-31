from __future__ import annotations

import contextlib
import errno
import hmac
import http.client
import inspect
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from unittest.mock import Mock

import pytest
from live import launch, launched
from perch import client, home, server
from perch.store import Store

ME = os.getpid()
START = {"pid": ME, "session": "talk", "cwd": "/work/docs", "title": "docs", "source": "startup"}


def ask(port, method, path, body=None, **headers):
    """A plain request, exactly as given."""
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {name.replace("_", "-"): value for name, value in headers.items()}
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    link.request(method, path, data, sent)
    reply = link.getresponse()
    text = reply.read()
    link.close()
    return reply.status, dict(reply.getheaders()), text


def as_window(port, path, body, **headers):
    status, _, text = ask(
        port, "POST", path, body, **{"Authorization": f"Bearer {home.key()}", **headers}
    )
    return status, json.loads(text)


def page_key(port):
    """The way a page gets it: with the code from its address."""
    code = as_window(port, "/api/code", {})[1]["code"]
    return json.loads(ask(port, "POST", "/api/page/enter", {"code": code})[2])["key"]


def signed(key, text):
    return hmac.new(key.encode(), text.encode(), "sha256").hexdigest()


def by_page(key, path, body=None, nonce="n1"):
    """What a page sends to show that it knows the key, without sending the key."""
    method, said = ("GET", "") if body is None else ("POST", json.dumps(body))
    return f"{nonce} {signed(key, f'{method} {path} {nonce} {said}')}"


def as_page(port, method, path, body=None, **headers):
    sent = {"X_Perch": by_page(page_key(port), path, body), **headers}
    status, _, text = ask(port, method, path, body, **sent)
    return status, json.loads(text)


# who may talk to it


def test_it_listens_on_this_computer_only(running):
    assert running.server_address[0] == "127.0.0.1"
    assert server.ADDRESS == client.ADDRESS == "127.0.0.1"


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": "127.0.0.1"},
        {"Host": "localhost"},
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Sec_Fetch_Site": "cross-site"},
        {"Sec_Fetch_Site": "same-site"},
    ],
)
def test_requests_from_other_websites_are_refused(running, headers):
    port = running.port
    assert as_window(port, "/api/window/start", START, **headers)[0] == 403
    assert as_page(port, "GET", "/api/page/state", **headers)[0] == 403
    assert ask(port, "GET", "/", **headers)[0] == 403
    assert ask(port, "GET", "/api/hello?n=1", **headers)[0] == 403
    assert running.feed.store.open_pids() == []


def test_the_same_requests_work_from_the_page_itself(running):
    port = running.port
    host = f"127.0.0.1:{port}"
    good = {"Host": host, "Origin": f"http://{host}", "Sec_Fetch_Site": "same-origin"}
    assert as_page(port, "GET", "/api/page/state", **good)[0] == 200


def test_each_key_opens_only_its_own_door(running):
    port, window, page = running.port, home.key(), page_key(running.port)
    path, post = "/api/page/state", "/api/page/post"
    for wrong in ("", "Bearer ", "Bearer nope", f"Bearer {page}", window):
        assert ask(port, "POST", "/api/window/start", START, Authorization=wrong)[0] == 403
    for other in ("/api/code", "/api/quit", "/api/status"):
        assert ask(port, "POST", other, {}, X_Perch=by_page(page, other, {}))[0] == 403
        assert ask(port, "POST", other, {})[0] == 403
    assert ask(port, "GET", path, X_Perch=by_page(page, path))[0] == 200
    good = by_page(page, post, {"text": "hi"})
    for wrong in (
        "",
        "n1",
        page,
        f"n1 {page}",
        by_page(window, path),
        by_page(page, path + "?q=1"),  # signed for another question
        f"n1 {signed(page, f'PUT {path} n1 ')}",
        by_page(page, path).replace("n1", "n2"),
        f"n1 {signed(page, 'answer n1')}",
        good,
    ):
        assert ask(port, "GET", path, X_Perch=wrong)[0] == 403
        if wrong != good:
            assert ask(port, "POST", post, {"text": "hi"}, X_Perch=wrong)[0] == 403
    assert ask(port, "POST", post, {"text": "changed on the way"}, X_Perch=good)[0] == 403
    assert ask(port, "GET", path, Authorization=f"Bearer {window}")[0] == 403
    assert running.feed.store.posts() == []


def test_the_server_proves_it_knows_the_key(running):
    """The proof is for one connection, so nobody can hand on a proof made for their own."""
    link = http.client.HTTPConnection("127.0.0.1", running.port, timeout=5)
    link.connect()
    mine = link.sock.getsockname()[1]
    link.request("GET", "/api/hello?n=abc")
    got = json.loads(link.getresponse().read())
    link.close()
    assert got["proof"] == home.proof(
        home.key(), "abc", mine, running.port
    ) and home.key() not in str(got)


def test_an_answer_shows_the_page_that_it_comes_from_the_same_perch(running):
    """An open page must not take whatever is on the port next for Perch."""
    port, key = running.port, page_key(running.port)
    wanted = signed(key, "answer n7")
    for method, name, body, status in (
        ("GET", "state", None, 200),
        ("GET", "posts?q=don%27t", None, 200),
        ("POST", "post", {"text": "@nobody hi"}, 409),
        ("POST", "post", {"text": 5}, 400),
        ("GET", "nothing", None, 404),
    ):
        path = f"/api/page/{name}"
        got, headers, text = ask(port, method, path, body, X_Perch=by_page(key, path, body, "n7"))
        assert (got, headers.get("X-Perch")) == (status, wanted), (name, text)
        assert key not in str(headers) + text.decode()
        for refused in (
            ask(port, method, path, body),
            ask(port, method, path, body, X_Perch="n7 x"),
        ):
            assert refused[0] == 403 and "X-Perch" not in refused[1]
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    link.request("GET", "/api/page/state", None, {"X-Perch": by_page(key, "/api/page/state")})
    link.getresponse().read()
    link.request("GET", "/api/hello?n=1")  # the next one on the same connection
    assert link.getresponse().getheader("X-Perch") is None
    link.close()


def test_a_pages_key_lives_only_as_long_as_this_perch():
    """Another program can take the port when Perch stops, and read what the page left there."""
    path = "/api/page/state"
    with launched() as perch:
        port, key = perch.port, page_key(perch.port)
        assert ask(port, "GET", path, X_Perch=by_page(key, path))[0] == 200
        assert page_key(port) == key  # all open pages have the same one
        kept = [f.read_bytes() for f in home.home().rglob("*") if f.is_file()]
        assert kept and not [data for data in kept if key.encode() in data]
    with launched() as perch:
        assert page_key(perch.port) != key
        assert ask(perch.port, "GET", path, X_Perch=by_page(key, path))[0] == 403


def test_a_code_works_once(running):
    port = running.port
    code = as_window(port, "/api/code", {})[1]["code"]
    enter = lambda c: ask(port, "POST", "/api/page/enter", {"code": c})  # noqa: E731
    assert enter("wrong")[0] == 403
    status, _, text = enter(code)
    assert status == 200 and len(json.loads(text)["key"]) == 64
    assert enter(code)[0] == 403


def test_a_code_is_no_use_to_another_account(running, monkeypatch):
    """The command that opens the page can be seen by everyone on the computer, code included."""
    port, asked = running.port, []
    code = as_window(port, "/api/code", {})[1]["code"]
    theirs = lambda *ends: asked.append(ends)  # noqa: E731
    with monkeypatch.context() as patch:
        patch.setattr(server.system, "same_account", theirs)
        assert ask(port, "POST", "/api/page/enter", {"code": code})[0] == 403
    assert asked and asked[0][0] != port and asked[0][1] == port
    assert ask(port, "POST", "/api/page/enter", {"code": code})[0] == 200  # still the owner's


def test_what_another_program_left_in_the_browser_is_removed(running):
    """A service worker answers in place of the server, for good. A browser that has one for this
    address asks for it again at every visit, and then gets one that removes itself."""
    for path in ("/sw.js", "/app.js", "/", "/api/hello?n=1", "/api/page/state"):
        status, headers, text = ask(running.port, "GET", path, Service_Worker="script")
        assert status == 200 and headers["Content-Type"].startswith("text/javascript"), path
        assert b"unregister" in text, path
    assert ask(running.port, "GET", "/sw.js")[0] == 404


def test_every_reply_carries_the_safety_headers(running):
    port = running.port
    replies = [
        ask(port, "GET", "/"),
        ask(port, "GET", "/app.js"),
        ask(port, "GET", "/api/hello?n=1"),
        ask(port, "GET", "/nothing"),
        ask(port, "GET", "/api/page/state"),
        ask(port, "GET", "/api/page/state", X_Perch=by_page(page_key(port), "/api/page/state")),
        ask(port, "PUT", "/"),
    ]
    for status, headers, _ in replies:
        assert headers["Content-Security-Policy"] == (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ), status
        assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store"
        names = {name.lower() for name in headers}
        assert not names & {"set-cookie", "access-control-allow-origin", "server"}


@pytest.mark.parametrize("path", ["/key", "/../key", "/%2e%2e/key", "/web/../store.py", "/api/x"])
def test_only_the_page_files_are_served(running, path):
    assert ask(running.port, "GET", path)[0] == 404


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        {},
        {"pid": "1", "text": "x"},
        {"pid": True, "text": "x"},
        {"pid": ME, "text": 5},
        {"pid": ME},
        {"pid": 2**40, "text": "x"},
        {"pid": -(2**70), "text": "x"},
    ],
)
def test_broken_requests_are_refused_without_a_crash(running, body):
    status, reply = as_window(running.port, "/api/window/post", body)
    assert status == 400 and reply["error"]


@pytest.mark.parametrize("at", [b"NaN", b"Infinity", b"-Infinity", b"1" + b"0" * 400])
def test_a_time_that_is_no_time_is_refused(running, at):
    assert as_window(running.port, "/api/window/rest", b'{"pid": 1, "at": %s}' % at)[0] == 400


def test_a_search_for_a_whole_book_is_no_fault(running):
    as_page(running.port, "POST", "/api/page/post", {"text": "hello"})
    assert as_page(running.port, "GET", "/api/page/posts?q=" + "x" * 54_000)[0] == 200


@pytest.mark.parametrize(
    "headers",
    [
        "Transfer-Encoding: chunked",
        "Content-Length: +2",
        "Content-Length: 1_0",
        "Content-Length: two",
        "Content-Length: -5",
        "Content-Length: 99999999",
        "Content-Length: " + "9" * 5_000,
    ],
    ids=lambda text: text[:22],
)
def test_after_a_body_it_cannot_measure_the_connection_ends(running, headers):
    """Otherwise the rest of the body would be read as the next request."""
    hidden = f"GET /api/hello?n=hidden HTTP/1.1\r\nHost: 127.0.0.1:{running.port}\r\n\r\n"
    with socket.create_connection(("127.0.0.1", running.port), timeout=5) as link:
        link.sendall(
            f"POST /api/page/enter HTTP/1.1\r\nHost: 127.0.0.1:{running.port}\r\n"
            f"{headers}\r\n\r\n{hidden}".encode()
        )
        answer = b""
        with contextlib.suppress(ConnectionError):
            while data := link.recv(65536):
                answer += data
    assert answer.count(b"HTTP/1.1") == 1 and b"proof" not in answer


def test_a_connection_can_be_used_again_after_waiting_for_posts(running):
    as_window(running.port, "/api/window/start", START)
    as_page(running.port, "POST", "/api/page/post", {"text": "@docs hello"})
    link = http.client.HTTPConnection("127.0.0.1", running.port, timeout=5)
    who = {"pid": ME, "session": "talk", "cwd": "/work", "started": 1.0}
    headers = {"Authorization": f"Bearer {home.key()}"}
    link.request("POST", "/api/window/listen", json.dumps(who), headers)
    assert json.loads(link.getresponse().read())["lines"]
    same = link.sock
    time.sleep(0.1)
    link.request("POST", "/api/status", "{}", headers)
    assert link.getresponse().status == 200 and link.sock is same
    link.close()


def test_a_silent_connection_is_not_kept_for_long(running, monkeypatch):
    assert server.Handler.timeout <= 10
    monkeypatch.setattr(server.Handler, "timeout", 0.3)
    port, key, path = running.port, page_key(running.port), "/api/page/state"
    with socket.create_connection(("127.0.0.1", port), timeout=5) as silent:
        begin = time.monotonic()
        assert silent.recv(1) == b"" and time.monotonic() - begin < 2
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    for _ in range(2):  # one that has shown a key may rest in between
        link.request("GET", path, None, {"X-Perch": by_page(key, path)})
        assert link.getresponse().read()
        same = link.sock
        time.sleep(0.6)
    assert same is link.sock
    link.close()


@pytest.mark.skipif(os.name == "nt", reason="files have no numbers there")
def test_a_waiting_helper_is_noticed_when_many_files_are_open():
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 2_000), hard))
    ours, theirs = socket.socketpair()
    os.dup2(theirs.fileno(), 1_500)
    handler = object.__new__(server.Handler)
    handler.connection = socket.socket(fileno=1_500)
    try:
        assert not handler._gone()
        ours.sendall(b"x")
        assert not handler._gone()
        ours.close()
        handler.connection.recv(1)
        theirs.close()
        assert handler._gone()
    finally:
        handler.connection.close()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_requests_of_the_first_version_are_always_understood(running):
    """A window keeps the Perch it started with, and after an update it meets a newer server. So
    a field that is added later may be missing, and nothing below may ever change."""
    who = {"pid": ME, "session": "talk", "cwd": "/work"}
    first = [
        ("start", {**who, "title": "docs", "source": "startup"}),
        ("turn", {**who, "title": "docs", "at": 1.0, "typed": True}),
        ("asks", {"pid": ME, "kind": "box", "text": "Which?", "at": 2.0, "agent": "a1"}),
        ("asks", {"pid": ME, "kind": "permission", "text": "A prompt", "late": True}),
        ("asks", {"pid": ME, "kind": "blocked", "text": "Auto mode said no", "at": 2.5}),
        ("moved", {"pid": ME, "at": 3.0, "agent": "a1"}),
        ("moved", {"pid": ME, "at": 3.0, "freed": True}),
        ("rest", {"pid": ME, "at": 4.0, "running": 1, "error": "Overloaded"}),
        ("rest", {"pid": ME, "interrupted": True}),
        ("rest", {"pid": ME, "alone": True}),
        ("listen", {**who, "started": 1.0}),
        ("listen", {**who, "started": 1.0, "got": 1}),
        ("post", {"pid": ME, "text": "done"}),
        ("post", {"pid": ME, "text": "done", "once": "a"}),
        ("card", {"pid": ME, "job": "a", "step": 1, "total": 2, "done": "b", "next": "c"}),
        ("card", {"pid": ME}),
        ("ask", {"pid": ME, "text": "Which?"}),
        ("ask", {"pid": ME, "done": True}),
        ("read", {"pid": ME, "query": "done", "limit": 5}),
        ("read", {}),
        ("react", {"pid": ME, "post": 1, "emoji": "👍"}),
        ("name", {"pid": ME, "name": "guide", "emoji": "🦊"}),
        ("private", {"pid": ME, "on": True}),
        ("private", {"pid": ME, "on": False}),
        ("leave", {"pid": ME}),
        ("join", who),
        ("end", {"pid": ME}),
    ]
    assert {name for name, _ in first} == set(server.WINDOW)
    for name, fields in first:
        if name in ("listen", "read"):  # after a wake-up a hook has to be heard first
            as_window(running.port, "/api/window/turn", who)
            as_window(running.port, "/api/window/rest", {"pid": ME})
        if name == "listen":  # it would wait for a post otherwise
            as_page(running.port, "POST", "/api/page/post", {"text": "@docs hello"})
        status, reply = as_window(running.port, f"/api/window/{name}", fields)
        only_on_the_page = fields.get("on") is False
        assert status == (409 if only_on_the_page else 200), (name, fields, reply)


def test_only_the_page_lets_a_window_work_alone(running):
    who = {"pid": ME, "session": "a", "cwd": "/work/app"}
    as_window(running.port, "/api/window/start", {**who, "source": "startup"})
    number = running.feed.state()["windows"][0]["id"]
    on = {"id": number, "pid": ME, "on": True}
    assert as_window(running.port, "/api/window/alone", on)[0] == 404
    assert as_window(running.port, "/api/page/alone", on)[0] == 403
    for reported in ("start", "turn", "card", "join"):
        more = {"source": "clear"} if reported == "start" else {}
        as_window(running.port, f"/api/window/{reported}", {**who, **more, "alone": True})
    assert not running.feed.state()["windows"][0]["alone"]
    assert as_page(running.port, "POST", "/api/page/alone", {"id": number, "on": True})[0] == 200
    assert running.feed.state()["windows"][0]["alone"]


@pytest.mark.parametrize("table", ["WINDOW", "PAGE"])
def test_fields_that_may_be_missing_really_may_be_missing(table):
    for name, (action, wanted) in getattr(server, table).items():
        takes = inspect.signature(action).parameters
        for field in wanted:
            optional = field.endswith("?")
            given = takes.get(field.rstrip("?"))
            if given is None:  # collected by **fields
                assert optional and any(p.kind is p.VAR_KEYWORD for p in takes.values()), name
            else:
                assert (given.default is not given.empty) >= optional, (name, field)


def test_a_fault_in_perch_is_answered_and_logged_without_the_content(running, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise RuntimeError("private words")

    monkeypatch.setattr(running.feed.store, "snapshot", broken)
    status, reply = as_page(running.port, "GET", "/api/page/state")
    assert status == 500 and "private" not in str(reply)
    logged = capsys.readouterr().err
    assert "RuntimeError" in logged and "private" not in logged


def test_a_huge_request_is_refused(running):
    assert as_window(running.port, "/api/window/post", b"x" * 70_000)[0] == 413


def test_a_refusal_says_why_and_never_repeats_a_secret(running):
    as_window(running.port, "/api/window/start", START)
    secret = "ghp_" + "a1B2c3D4" * 5
    for text in ("x" * 501, f"use {secret}"):
        status, reply = as_window(running.port, "/api/window/post", {"pid": ME, "text": text})
        assert status == 409 and reply["error"] and secret not in reply["error"]
    status, reply = as_window(
        running.port, "/api/window/asks", {"pid": ME, "kind": secret, "text": "x"}
    )
    assert status == 400 and secret not in str(reply)


@pytest.mark.skipif(os.name == "nt", reason="file modes mean nothing on Windows")
def test_only_this_account_can_read_the_files(running, perch_home):
    as_window(running.port, "/api/window/start", START)
    assert stat.S_IMODE(perch_home.stat().st_mode) == 0o700
    files = [p for p in perch_home.rglob("*") if p.is_file()]
    assert {p.name for p in files} >= {"key", "port", "feed.db"}
    assert {stat.S_IMODE(p.stat().st_mode) for p in files} == {0o600}


# the feed through it


def test_a_post_from_the_page_reaches_a_waiting_helper_at_once(running):
    port = running.port
    as_window(port, "/api/window/start", START)
    got = []
    listen = {"pid": ME, "session": "talk", "cwd": "/work", "started": 1.0}
    helper = threading.Thread(
        target=lambda: got.append(as_window(port, "/api/window/listen", listen))
    )
    helper.start()
    time.sleep(0.2)
    begin = time.monotonic()
    assert as_page(port, "POST", "/api/page/post", {"text": "@docs hello"})[0] == 200
    helper.join(5)
    assert time.monotonic() - begin < 0.5
    ((status, reply),) = got
    assert status == 200 and reply["lines"] == ["The owner, on the Perch page: @docs hello"]


def test_a_helper_that_died_while_waiting_loses_nothing(running):
    port = running.port
    as_window(port, "/api/window/start", START)
    listen = json.dumps({"pid": ME, "session": "talk", "cwd": "/w", "started": 1.0}).encode()
    dead = socket.create_connection(("127.0.0.1", port))
    head = (
        f"POST /api/window/listen HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {home.key()}\r\nContent-Length: {len(listen)}\r\n\r\n"
    )
    dead.sendall(head.encode() + listen)
    time.sleep(0.2)
    dead.close()
    as_page(port, "POST", "/api/page/post", {"text": "@docs hello"})
    time.sleep(0.2)
    again = {"pid": ME, "session": "talk", "cwd": "/w", "started": 2.0}
    assert as_window(port, "/api/window/listen", again)[1]["lines"]


def test_an_answer_that_cannot_be_written_is_offered_again(running, monkeypatch):
    port, real, failed = running.port, server.Handler._reply, []

    def broken_once(self, status, body, kind=""):
        if isinstance(body, dict) and "lines" in body and not failed:
            failed.append(True)
            raise BrokenPipeError
        real(self, status, body, kind)

    monkeypatch.setattr(server.Handler, "_reply", broken_once)
    as_window(port, "/api/window/start", START)
    as_page(port, "POST", "/api/page/post", {"text": "@docs hello"})
    listen = {"pid": ME, "session": "talk", "cwd": "/w", "started": 1.0}
    with pytest.raises((http.client.HTTPException, ConnectionError)):
        as_window(port, "/api/window/listen", listen)
    assert failed
    assert as_window(port, "/api/window/listen", listen)[1]["lines"]


def test_the_page_hears_about_changes(running):
    port = running.port
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    key, path = page_key(port), "/api/page/live"
    link.request("GET", path, headers={"X-Perch": by_page(key, path)})
    reply = link.getresponse()
    assert reply.getheader("X-Perch") == signed(key, "answer n1")
    assert reply.getheader("Content-Type") == "text/event-stream"
    first = reply.readline()
    assert first.startswith(b"data: ")
    reply.readline()
    as_window(port, "/api/window/start", START)
    second = reply.readline()
    assert second.startswith(b"data: ") and second != first
    link.close()


def test_the_line_ends_without_a_word():
    """Anything else would make each open page send one more request, at the very moment another
    program can have the port."""
    with launched() as perch:
        link = http.client.HTTPConnection("127.0.0.1", perch.port, timeout=5)
        key, path = page_key(perch.port), "/api/page/live"
        link.request("GET", path, headers={"X-Perch": by_page(key, path)})
        reply = link.getresponse()
        assert reply.readline().startswith(b"data: ") and reply.readline() == b"\n"
    assert reply.read() == b""


def test_a_whole_visit(running):
    port = running.port
    rules = as_window(port, "/api/window/start", START)[1]["rules"]
    assert "@docs" in rules
    as_window(port, "/api/window/card", {"pid": ME, "job": "Guide", "step": 1, "total": 3})
    as_window(port, "/api/window/post", {"pid": ME, "text": "started 🎉"})
    as_page(port, "POST", "/api/page/owner", {"name": "Sam"})
    as_page(port, "POST", "/api/page/react", {"post": 1, "emoji": "🎉"})
    state = as_page(port, "GET", "/api/page/state")[1]
    assert state["owner"] == "Sam" and state["windows"][0]["job"] == "Guide"
    assert state["posts"][0]["reactions"] == [{"emoji": "🎉", "count": 1, "mine": True}]
    found = as_page(port, "GET", "/api/page/posts?q=started&limit=5")[1]
    assert [p["text"] for p in found["posts"]] == ["started 🎉"]
    assert "Guide" in as_window(port, "/api/window/read", {"pid": ME})[1]["text"]


# starting and stopping


def test_a_second_server_for_the_same_folder_gives_way(running):
    assert server.serve() == 0
    assert client.call("/api/status")["version"]


def test_every_start_takes_another_port():
    """What a stranger on an old port left in the browser stays behind with that port: a service
    worker, cached files, an open connection."""
    ports = set()
    for _ in range(3):
        with launched() as perch:
            assert client.call("/api/status")["port"] == perch.port
            ports.add(perch.port)
    assert len(ports) > 1 and all(49152 <= port < 65536 for port in ports)


def test_it_never_slips_in_front_of_another_program(running):
    """On a Mac this option takes over a port that another program has for every address."""
    for name in ("SO_REUSEADDR", "SO_REUSEPORT"):
        if hasattr(socket, name):
            assert not running.socket.getsockopt(socket.SOL_SOCKET, getattr(socket, name)), name


def test_a_port_in_use_is_left_alone(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as taken, socket.socket() as spare:
        spare.bind(("127.0.0.1", 0))
        free = spare.getsockname()[1]
        spare.close()
        tries = [taken.getsockname()[1]] * 3 + [free]
        monkeypatch.setattr(server, "_any_port", lambda: tries.pop(0))
        with launched() as perch:
            assert perch.port == free and client.call("/api/status")["windows"] == 0


def test_it_ends_by_itself_when_nobody_is_left(dead_pid):
    perch, thread = launch(idle_exit=0.3, sweep_every=0.05)
    as_window(perch.port, "/api/window/start", START)
    time.sleep(0.6)
    assert thread.is_alive()
    as_window(perch.port, "/api/window/end", {"pid": ME})
    thread.join(3)
    assert not thread.is_alive()
    assert not (home.home() / "port").exists()


def test_a_computer_that_slept_long_still_has_its_windows():
    """On Windows the clock that counts the ten minutes goes on meanwhile."""
    with launched(sweep_every=0.1) as perch:
        as_window(perch.port, "/api/window/start", START)
        perch.feed._last_life -= 3600
        time.sleep(0.4)
        assert client.call("/api/status")["windows"] == 1


def test_many_windows_can_knock_at_the_same_moment():
    """As they do when the computer wakes up. They get in line until they are served."""
    perch, links = server.Perch(), []
    try:
        for _ in range(60):
            links.append(socket.create_connection((client.ADDRESS, perch.port), timeout=1))
    finally:
        for link in links:
            link.close()
        perch.server_close()
        perch._let_go()


def test_a_fault_while_tidying_up_is_not_the_end_of_it(dead_pid, monkeypatch, capsys):
    perch, thread = launch(sweep_every=0.05, idle_exit=0.3)
    real, faults = perch.feed.sweep, []

    def fails_twice():
        if len(faults) < 2:
            faults.append(True)
            raise OSError("private words")
        real()

    monkeypatch.setattr(perch.feed, "sweep", fails_twice)
    thread.join(5)
    assert len(faults) == 2 and not thread.is_alive()  # it still ended by itself
    logged = capsys.readouterr().err
    assert logged.count("OSError") == 2 and "private" not in logged


def test_a_window_from_before_a_crash_of_the_computer_is_closed(monkeypatch):
    """Its number can belong to another program by now, so checking the number isn't enough."""
    with launched() as perch:
        as_window(perch.port, "/api/window/start", START)  # a number that is in use
    monkeypatch.setattr(server.system, "started_at", lambda: time.time() + 5)
    with launched() as perch:
        assert perch.feed.state()["windows"] == []


def test_it_gives_up_when_its_key_is_gone():
    perch, thread = launch(sweep_every=0.05)
    (home.home() / "key").unlink()
    thread.join(5)
    assert not thread.is_alive() and not (home.home() / "port").exists()
    assert not (home.home() / "key").exists()


def test_a_deleted_folder_belongs_to_the_next_server(tmp_path):
    first, thread = launch(sweep_every=0.2)
    folder = home.home()
    shutil.rmtree(folder)
    with launched() as second:
        thread.join(5)
        assert not thread.is_alive()
        assert (folder / "port").read_text() == str(second.port)
        assert client.call("/api/status")["port"] == second.port


def test_a_lost_port_file_is_written_again():
    with launched(sweep_every=0.05) as perch:
        (home.home() / "port").unlink()
        time.sleep(0.3)
        assert client.call("/api/status")["port"] == perch.port


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such signal")
def test_a_stop_signal_leaves_nothing_behind():
    client.ensure()
    pid = client.call("/api/status")["pid"]
    os.kill(pid, signal.SIGTERM)
    for _ in range(100):
        if not server.system.alive(pid):
            break
        client.system.forget_ended()
        time.sleep(0.05)
    assert not server.system.alive(pid) and not (home.home() / "port").exists()


def test_a_feed_from_a_newer_perch_is_reported_in_words(capsys):
    folder = home.home()
    Store(folder / "feed.db").close()
    db = sqlite3.connect(folder / "feed.db")
    db.execute("PRAGMA user_version = 99")
    db.close()
    assert server.serve() == 1
    logged = capsys.readouterr().err
    assert "newer Perch" in logged and "Traceback" not in logged


@pytest.mark.parametrize("how", ["garbage", "cut short", "with a hole"])
def test_a_damaged_feed_is_put_aside_and_a_new_one_starts(how):
    """Or Perch would never start again, and nobody would know that one file is the reason."""
    with launched() as perch:
        perch.feed.page_post("hello")
    file = home.home() / "feed.db"
    raw = file.read_bytes()
    hole = raw[:16_384] + b"\xff" * 16_384 + raw[32_768:]
    bad = {"garbage": b"\0garbage" * 999, "cut short": raw[:12_288], "with a hole": hole}[how]
    file.write_bytes(bad)
    with launched() as perch:
        (card,) = perch.feed.state()["asks"]
        (old,) = home.home().glob("feed-damaged-*.db")
        assert str(old) in card["text"] and old.read_bytes() == bad
        perch.feed.page_clear(card["id"])
        perch.feed.page_post("hello again")
    with launched() as perch:
        state = perch.feed.state()
        assert state["asks"] == [] and len(state["posts"]) == 1


def test_a_new_feed_never_meets_the_journal_of_the_damaged_one(monkeypatch, capsys):
    """SQLite would take what is in it for the new feed's own."""
    file, journal = home.home() / "feed.db", home.home() / "feed.db-wal"
    file.write_bytes(b"\0garbage" * 999)
    journal.write_bytes(b"of the damaged one")
    real = os.replace

    def held_by_a_scanner(old, new):
        if str(old).endswith("-wal"):
            raise PermissionError(errno.EACCES, "Permission denied")
        real(old, new)

    monkeypatch.setattr(server.os, "replace", held_by_a_scanner)
    assert server.serve() == 1
    assert "Permission denied" in capsys.readouterr().err
    assert file.read_bytes() == b"\0garbage" * 999


def test_a_feed_that_perch_cannot_open_is_reported_in_words_and_left_alone(capsys):
    (home.home() / "feed.db").mkdir()  # as good as a file of someone else
    assert server.serve() == 1
    logged = capsys.readouterr().err
    assert str(home.home()) in logged and "Traceback" not in logged and logged.count("\n") == 1
    assert (home.home() / "feed.db").is_dir()


def test_a_crashed_window_is_closed(dead_pid):
    perch, thread = launch(sweep_every=0.05)
    as_window(perch.port, "/api/window/start", {**START, "pid": dead_pid})
    time.sleep(0.3)
    assert as_page(perch.port, "GET", "/api/page/state")[1]["windows"] == []
    perch.stop()
    thread.join(5)


# the client


def test_the_client_never_shows_the_key_to_a_stranger():
    seen = []
    with socket.create_server(("127.0.0.1", 0)) as stranger:

        def answer():
            while True:
                try:
                    link, _ = stranger.accept()
                except OSError:
                    return
                with link:  # answers everything, as long as the client keeps asking
                    while data := link.recv(65536):
                        seen.append(data)
                        body = b'{"perch": "0.1.0", "proof": "guess"}'
                        head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n"
                        link.sendall(head.encode() + body)

        threading.Thread(target=answer, daemon=True).start()
        home.write_private(home.home() / "port", str(stranger.getsockname()[1]))
        with pytest.raises(client.Down):
            client.call("/api/status")
    assert seen and not any(home.key().encode() in data for data in seen)


def test_a_stranger_cannot_pass_the_question_on(monkeypatch):
    """It holds the port that a stale port file names, asks the real server for the proof, and
    would then be sent the key. Here even the real server's port is the one the client dialed."""
    listening, seen, failed = socket.create_server(("127.0.0.1", 0)), [], []
    base = listening.getsockname()[1]
    home.write_private(home.home() / "port", str(base))
    monkeypatch.setattr(server, "_any_port", lambda: base)
    monkeypatch.setattr(server.Perch, "allow_reuse_address", True)  # the best case for a stranger

    def use():
        with pytest.raises(client.Down):
            client.call("/api/status")
        failed.append(True)

    user = threading.Thread(target=use)
    user.start()
    link, _ = listening.accept()
    listening.close()
    with link, launched() as perch:
        assert perch.port == base
        question = link.recv(65536)
        with socket.create_connection(("127.0.0.1", base)) as real:
            real.sendall(question)
            answer = b""
            while not answer.endswith(b"}"):
                answer += real.recv(65536)
        assert b"proof" in answer
        link.sendall(answer)
        with contextlib.suppress(ConnectionError):
            seen.append(link.recv(65536))
        user.join(5)
    assert failed and not any(home.key().encode() in data for data in seen)


def test_the_key_is_only_sent_on_the_connection_that_was_proven():
    """The library would quietly make a new one when the other side has ended the first."""
    with socket.create_server(("127.0.0.1", 0)) as listening:
        listening.settimeout(5)
        port = listening.getsockname()[1]
        home.write_private(home.home() / "port", str(port))

        def answer():
            link, (_, theirs) = listening.accept()
            with link:
                nonce = link.recv(65536).split(b"n=")[1].split()[0].decode()
                proof = home.proof(home.key(), nonce, theirs, port)
                body = json.dumps({"perch": "9", "proof": proof}).encode()
                head = f"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: {len(body)}"
                link.sendall(head.encode() + b"\r\n\r\n" + body)

        first = threading.Thread(target=answer)
        first.start()
        with pytest.raises(client.Down):
            client.call("/api/status")
        first.join(5)
        listening.settimeout(0.2)
        with pytest.raises(TimeoutError if sys.version_info >= (3, 10) else socket.timeout):
            listening.accept()


@pytest.mark.parametrize("manner", ["one byte at a time", "never ends"])
def test_a_call_has_one_time_limit_for_everything(manner):
    with socket.create_server(("127.0.0.1", 0)) as stranger:

        def answer():
            with contextlib.suppress(OSError):
                link, _ = stranger.accept()
                with link:
                    link.recv(65536)
                    if manner == "never ends":
                        link.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                        while True:
                            link.sendall(b"x" * 65536)
                    for _ in range(100):
                        link.sendall(b"H")
                        time.sleep(0.05)

        threading.Thread(target=answer, daemon=True).start()
        home.write_private(home.home() / "port", str(stranger.getsockname()[1]))
        begin = time.monotonic()
        with pytest.raises(client.Down):
            client.call("/api/status", timeout=0.4)
        assert time.monotonic() - begin < 1.5


def test_the_client_is_quick_when_there_is_no_server():
    begin = time.monotonic()
    with pytest.raises(client.Down):
        client.call("/api/status")
    with socket.create_server(("127.0.0.1", 0)) as ended:
        home.write_private(home.home() / "port", str(ended.getsockname()[1]))
    with pytest.raises(client.Down):
        client.call("/api/status")
    assert time.monotonic() - begin < 0.3


def test_the_client_passes_on_a_refusal(running):
    with pytest.raises(client.Refused, match="perch join"):
        client.call("/api/window/post", {"pid": 999_999, "text": "hi"})


def test_ensure_starts_a_server_that_outlives_the_caller():
    code = (
        f"import sys; sys.path.insert(0, {str(server.HERE.parent)!r})\n"
        "from perch import client; client.ensure()"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20)
    try:
        first = client.call("/api/status")
        client.ensure()
        assert client.call("/api/status")["pid"] == first["pid"] != ME
    finally:
        client.call("/api/quit")
    for _ in range(50):
        try:
            client.call("/api/status")
        except client.Down:
            return
        time.sleep(0.05)
    raise AssertionError("it did not stop")


def test_a_server_that_cannot_start_is_not_waited_for():
    """Or every new window would hang for seconds, and nobody would know why."""
    (home.home() / "feed.db").mkdir()
    began = time.monotonic()
    with pytest.raises(client.Stuck, match=re.escape(str(home.home()))):
        client.ensure(timeout=20)
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("said", ["ModuleNotFoundError: No module named '_sqlite3'", ""])
def test_whatever_stopped_it_the_message_says_that_it_is_perch(monkeypatch, said):
    monkeypatch.setattr(client.system, "start_server", lambda: Mock(poll=lambda: 1))
    (home.home() / "server.log").write_text(f"Traceback (most recent call last):\n{said}\n\n")
    with pytest.raises(client.Stuck) as found:
        client.ensure()
    assert str(found.value).startswith("Perch can't start. ") and said in str(found.value)


def test_a_folder_that_cannot_be_written_is_named(monkeypatch):
    def refused(name):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(client.system, "open_log", refused)
    with pytest.raises(client.Stuck) as found:
        client.ensure()
    why = f"{home.home()} can't be used: Operation not permitted."
    assert str(found.value) == f"Perch can't start. {why}"


def test_a_server_that_cannot_start_leaves_no_trail(monkeypatch):
    """A helper tries for as long as its window is open."""
    (home.home() / "feed.db").mkdir()
    tries, real = [], client.hello

    def counted():
        tries.append(True)
        return real()

    monkeypatch.setattr(client, "hello", counted)
    for _ in range(2):
        with pytest.raises(client.Down):
            client.ensure(timeout=1.2)
    assert len(tries) < 20
    end = time.monotonic() + 10
    while client.system._started and time.monotonic() < end:
        time.sleep(0.05)
        client.system.forget_ended()
    assert client.system._started == []


def test_code_from_the_folder_it_was_started_in_stays_out(tmp_path, monkeypatch):
    """A project can have files called secrets.py or json.py, and PYTHONPATH set."""
    for name in ("secrets.py", "json.py", "sitecustomize.py"):
        (tmp_path / name).write_text(f"open({str(tmp_path / 'loaded')!r}, 'w').close()\n1 / 0\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    client.ensure()
    client.call("/api/quit")
    assert not (tmp_path / "loaded").exists()


@pytest.mark.parametrize(("theirs", "replaced"), [("0.0.1", True), ("99.0.0", False)])
def test_only_an_older_server_is_replaced(monkeypatch, theirs, replaced):
    monkeypatch.setattr(server, "__version__", theirs)
    perch, thread = launch()
    try:
        client.ensure()
        assert client.hello()["perch"] == (client.__version__ if replaced else theirs)
        assert thread.is_alive() != replaced
    finally:
        client.call("/api/quit")
        perch.stop()
        thread.join(5)


def test_the_database_opens_after_the_lock(running, monkeypatch):
    """A second server must not touch the file the first one is using."""
    opened = []
    monkeypatch.setattr(server, "Store", opened.append)
    assert server.serve() == 0
    assert opened == []
