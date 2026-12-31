"""Nothing may leave this computer."""

from __future__ import annotations

import ast
import json
import os
import re
import socket
import threading
from pathlib import Path

import pytest
from perch import client, home, server

SOURCE = server.HERE
HERE = "127.0.0.1"
NETWORK = """asyncio ftplib http imaplib nntplib poplib requests smtplib socket socketserver ssl
telnetlib urllib webbrowser xmlrpc""".split()


@pytest.fixture
def no_way_out(monkeypatch):
    """Any connection or name lookup beyond this computer fails the test."""
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(self, address):
        assert address[0] == HERE, f"tried to connect to {address}"
        return real_connect(self, address)

    def lookup(host, *args, **kwargs):
        assert host == HERE, f"looked up {host}"
        return real_lookup(host, *args, **kwargs)

    def never(*args, **kwargs):
        raise AssertionError(f"asked the network about {args}")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    for name in ("getfqdn", "gethostbyaddr", "gethostbyname", "gethostbyname_ex", "getnameinfo"):
        monkeypatch.setattr(socket, name, never)
    monkeypatch.setattr(socket.socket, "sendto", never)


def test_the_guard_itself_works(no_way_out):
    for attempt in (
        lambda: socket.create_connection(("192.0.2.1", 9), timeout=1),
        lambda: socket.create_connection(("example.com", 80), timeout=1),
        socket.getfqdn,
    ):
        with pytest.raises(AssertionError):
            attempt()


def test_a_whole_visit_stays_on_this_computer(no_way_out):
    perch = server.Perch()
    thread = threading.Thread(target=perch.run)
    thread.start()
    me = {"pid": os.getpid(), "session": "talk", "cwd": "/work/docs"}
    try:
        client.call("/api/window/start", {**me, "title": "docs", "source": "startup"})
        client.call("/api/window/turn", me)
        client.call("/api/window/post", {"pid": me["pid"], "text": "see http://example.com 🎉"})
        client.call("/api/window/asks", {"pid": me["pid"], "kind": "box", "text": "Which?"})
        perch.feed.page_post("@docs hello")
        got = client.call("/api/window/listen", {**me, "started": 1.0}, timeout=30)
        assert got["lines"]
        code = client.call("/api/code")["code"]
        link = client.http.client.HTTPConnection(HERE, perch.port, timeout=5)
        link.request("POST", "/api/page/enter", json.dumps({"code": code}))
        key = json.loads(link.getresponse().read())["key"]
        for path in server.PAGE_FILES:
            link.request("GET", path)
            assert link.getresponse().read()
        signed = home.sign(key, b"GET /api/page/state 1 ")
        link.request("GET", "/api/page/state", headers={"X-Perch": f"1 {signed}"})
        assert b"docs" in link.getresponse().read()
        link.close()
    finally:
        perch.stop()
        thread.join(5)


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    return found


def test_only_these_files_use_the_network_parts_of_python():
    users = {
        path.name: sorted(imports(path) & set(NETWORK))
        for path in SOURCE.rglob("*.py")
        if imports(path) & set(NETWORK)
    }
    assert users == {
        "client.py": ["http"],
        "server.py": ["http", "socket", "socketserver", "urllib"],
        "system.py": ["webbrowser"],
    }


def test_nothing_outside_the_standard_library_is_used():
    import sys

    if not hasattr(sys, "stdlib_module_names"):
        pytest.skip("needs Python 3.10")
    used = set().union(*(imports(path) for path in SOURCE.rglob("*.py")))
    assert used <= set(sys.stdlib_module_names)


def test_only_one_file_starts_programs():
    assert {p.name for p in SOURCE.rglob("*.py") if "subprocess" in imports(p)} == {"system.py"}


def test_the_page_names_no_other_address():
    files = [p for p in (SOURCE / "web").rglob("*") if p.is_file()]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.name == "icon.svg":  # the name of the SVG format; no browser ever fetches it
            text = text.replace('xmlns="http://www.w3.org/2000/svg"', "", 1)
        found = re.findall(r"\b\w+://\S*|[\"'(=]\s*//[\w.-]+|@import|\burl\(|\bwss?:", text)
        assert not found, f"{path.name}: {found}"
