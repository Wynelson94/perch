from __future__ import annotations

import http.client
import inspect
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time

import pytest
from perch import client, home, server
from perch.store import Store

ME = os.getpid()
START = {"pid": ME, "session": "talk", "cwd": "/work/docs", "title": "docs", "source": "startup"}


def launch(**options):
    perch = server.Perch(**options)
    thread = threading.Thread(target=perch.run)
    thread.start()
    return perch, thread


@pytest.fixture
def running():
    perch, thread = launch()
    yield perch
    perch.stop()
    thread.join(5)
    assert not thread.is_alive()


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


def as_page(port, method, path, body=None, **headers):
    status, _, text = ask(port, method, path, body, **{"X_Perch": home.page_key(), **headers})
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
    for host in (f"127.0.0.1:{port}", f"localhost:{port}"):
        good = {"Host": host, "Origin": f"http://{host}", "Sec_Fetch_Site": "same-origin"}
        assert as_page(port, "GET", "/api/page/state", **good)[0] == 200


def test_each_key_opens_only_its_own_door(running):
    port, window, page = running.port, home.key(), home.page_key()
    for wrong in ("", "Bearer ", "Bearer nope", f"Bearer {page}", window):
        assert ask(port, "POST", "/api/window/start", START, Authorization=wrong)[0] == 403
    for path in ("/api/code", "/api/quit", "/api/status"):
        assert ask(port, "POST", path, {}, X_Perch=page)[0] == 403
        assert ask(port, "POST", path, {})[0] == 403
    for wrong in ("", "nope", window):
        assert ask(port, "GET", "/api/page/state", X_Perch=wrong)[0] == 403
        assert ask(port, "POST", "/api/page/post", {"text": "x"}, X_Perch=wrong)[0] == 403
    bearer = {"Authorization": f"Bearer {window}"}
    assert ask(port, "GET", "/api/page/state", **bearer)[0] == 403


def test_the_server_proves_it_knows_the_key(running):
    status, _, text = ask(running.port, "GET", "/api/hello?n=abc")
    got = json.loads(text)
    assert status == 200 and got["proof"] == home.proof("abc") and home.key() not in str(got)


def test_a_code_is_swapped_for_the_page_key_once(running):
    port = running.port
    code = as_window(port, "/api/code", {})[1]["code"]
    enter = lambda c: ask(port, "POST", "/api/page/enter", {"code": c})  # noqa: E731
    assert enter("wrong")[0] == 403
    status, _, text = enter(code)
    assert status == 200 and json.loads(text) == {"key": home.page_key()}
    assert enter(code)[0] == 403


def test_every_reply_carries_the_safety_headers(running):
    port = running.port
    replies = [
        ask(port, "GET", "/"),
        ask(port, "GET", "/app.js"),
        ask(port, "GET", "/api/hello?n=1"),
        ask(port, "GET", "/nothing"),
        ask(port, "GET", "/api/page/state"),
        ask(port, "GET", "/api/page/state", X_Perch=home.page_key()),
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
    ],
)
def test_broken_requests_are_refused_without_a_crash(running, body):
    status, reply = as_window(running.port, "/api/window/post", body)
    assert status == 400 and reply["error"]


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
    assert got == [(200, {"lines": ["The owner, on the Perch page: @docs hello"]})]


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
    link.request("GET", "/api/page/live", headers={"X-Perch": home.page_key()})
    reply = link.getresponse()
    assert reply.getheader("Content-Type") == "text/event-stream"
    first = reply.readline()
    assert first.startswith(b"data: ")
    reply.readline()
    as_window(port, "/api/window/start", START)
    second = reply.readline()
    assert second.startswith(b"data: ") and second != first
    link.close()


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


def test_it_takes_the_next_port_when_one_is_in_use(monkeypatch):
    base = int(os.environ["PERCH_PORT"])
    with socket.create_server(("127.0.0.1", base)):
        perch, thread = launch()
        try:
            assert perch.port == base + 1
            assert client.call("/api/status")["windows"] == 0
        finally:
            perch.stop()
            thread.join(5)


def test_it_ends_by_itself_when_nobody_is_left(dead_pid):
    perch, thread = launch(idle_exit=0.3, sweep_every=0.05)
    as_window(perch.port, "/api/window/start", START)
    time.sleep(0.6)
    assert thread.is_alive()
    as_window(perch.port, "/api/window/end", {"pid": ME})
    thread.join(3)
    assert not thread.is_alive()
    assert not (home.home() / "port").exists()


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


def test_the_client_is_quick_when_there_is_no_server():
    begin = time.monotonic()
    with pytest.raises(client.Down):
        client.call("/api/status")
    home.write_private(home.home() / "port", os.environ["PERCH_PORT"])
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


def test_the_database_opens_after_the_lock(running):
    """A second server must not touch the file the first one is using."""
    before = os.stat(home.home() / "feed.db").st_mtime_ns
    assert server.serve() == 0
    assert os.stat(home.home() / "feed.db").st_mtime_ns == before
    assert isinstance(running.feed.store, Store)
