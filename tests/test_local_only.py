"""Nothing may leave this computer."""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import socket
import sys
import threading
import urllib.request
from pathlib import Path

import pytest
from perch import client, home, server, system

SOURCE = server.HERE
HERE = "127.0.0.1"
NETWORK = """asyncio ftplib http imaplib nntplib poplib requests smtplib socket socketserver ssl
telnetlib urllib webbrowser xmlrpc""".split()


def test_the_guard_notices_what_a_program_hides(ways_out):
    """The guard is in conftest.py and watches every test."""
    attempts = [
        lambda: socket.create_connection(("192.0.2.1", 9), timeout=1),
        lambda: socket.create_connection(("example.com", 80), timeout=1),
        lambda: socket.socket().connect_ex(("192.0.2.1", 9)),
        lambda: urllib.request.urlopen("http://192.0.2.1:9/", timeout=1),
        lambda: socket.create_server(("0.0.0.0", 0)),
        lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 9)),
        socket.getfqdn,
    ]
    for attempt in attempts:
        with contextlib.suppress(OSError):
            attempt()
        assert ways_out, attempt
        ways_out.clear()


def test_a_whole_visit_stays_on_this_computer(monkeypatch, capsys):
    """Through most requests, the tidying-up in the background and a fault."""
    swept = threading.Event()
    perch = server.Perch(sweep_every=0.05)
    sweep = perch.feed.sweep
    monkeypatch.setattr(perch.feed, "sweep", lambda: (sweep(), swept.set()))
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
        monkeypatch.setattr(perch.feed, "status", lambda: 1 / 0)
        with pytest.raises(client.Down):
            client.call("/api/status")
        assert "ZeroDivisionError" in capsys.readouterr().err
        assert swept.wait(5)
    finally:
        perch.stop()
        thread.join(5)


def imports(path: Path) -> set[str]:
    """Full names, so that urllib.request isn't taken for the harmless urllib.parse."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
    return found


def test_only_these_files_use_the_network_parts_of_python():
    users = {
        path.name: sorted(name for name in imports(path) if name.split(".")[0] in NETWORK)
        for path in SOURCE.rglob("*.py")
    }
    assert {name: used for name, used in users.items() if used} == {
        "client.py": ["http.client", "socket"],
        "server.py": ["http.server", "socket", "socketserver", "urllib.parse"],
        "system.py": ["webbrowser"],
    }


def test_nothing_outside_the_standard_library_is_used():
    if not hasattr(sys, "stdlib_module_names"):
        pytest.skip("needs Python 3.10")
    used = set().union(*(imports(path) for path in SOURCE.rglob("*.py")))
    assert {name.split(".")[0] for name in used} <= set(sys.stdlib_module_names)


def test_only_these_programs_are_ever_started(monkeypatch):
    """Another program could reach the internet for Perch."""
    ways = re.compile(r"\bos\.(system|popen|exec|spawn|posix_spawn|startfile)|\bpty\.")
    texts = {path.name: path.read_text(encoding="utf-8") for path in SOURCE.rglob("*.py")}
    assert [name for name, text in texts.items() if "subprocess" in text] == ["system.py"]
    assert not [name for name, text in texts.items() if ways.search(text)]
    calls = re.findall(r"subprocess\.(?:Popen|run|call|check_\w+)\((\w+)", texts["system.py"])
    assert calls == ["look", "command", "command", "command", "command"]  # a new one? look at it

    started = []

    class Child:
        stdout = ""

        def __init__(self, command, **options):
            started.append(command)

        def poll(self):
            return 0

    monkeypatch.setattr(system.subprocess, "Popen", Child)
    monkeypatch.setattr(system.subprocess, "run", Child)
    monkeypatch.setattr(system.webbrowser, "open", lambda url: started.append(["browser", url]))
    monkeypatch.setenv("DISPLAY", ":0")
    system.start_server()
    system.same_account(50000, 47717)
    system.open_page("http://127.0.0.1:47717/#code")
    programs = {Path(command[0]).name for command in started}
    allowed = {Path(sys.executable).name, "lsof", "open", "browser", "chrome.exe", "msedge.exe"}
    linux = {"google-chrome", "chromium", "chromium-browser", "microsoft-edge"}
    assert len(started) >= 2 and programs <= allowed | linux


def test_the_page_names_no_other_address():
    files = [p for p in (SOURCE / "web").rglob("*") if p.is_file()]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.name == "icon.svg":  # the name of the SVG format; no browser ever fetches it
            text = text.replace('xmlns="http://www.w3.org/2000/svg"', "", 1)
        found = re.findall(r"\b\w+://\S*|[\"'(=]\s*//[\w.-]+|@import|\burl\(|\bwss?:", text)
        assert not found, f"{path.name}: {found}"
