from __future__ import annotations

import ast
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import pytest
from perch import system

SOURCE = Path(system.__file__).parent


def test_alive_knows_a_running_process_from_an_ended_one(dead_pid):
    assert system.alive(os.getpid())
    assert not system.alive(dead_pid)
    assert not system.alive(0) and not system.alive(-1) and not system.alive(2**40)


def test_when_the_computer_started():
    """Checked against what the system itself says, where it says so."""
    assert time.time() - system.started_at() > 0
    if sys.platform == "darwin":
        said = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True)
        assert abs(int(said.stdout.split("sec = ")[1].split(",")[0]) - system.started_at()) < 60
    if sys.platform == "linux":
        said = Path("/proc/stat").read_text()
        assert abs(int(said.split("btime ")[1].split()[0]) - system.started_at()) < 60


def test_a_process_of_another_account_counts_as_alive():
    if os.name == "nt":
        pytest.skip("process 1 is a Unix idea")
    assert system.alive(1)


@pytest.fixture
def link():
    """Both ends of a real connection on this computer."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(server.getsockname()) as ours:
            theirs, _ = server.accept()
            with theirs:
                yield ours, theirs


def test_a_connection_of_this_account_is_recognised(link):
    ours, theirs = link
    assert system.same_account(ours.getsockname()[1], theirs.getsockname()[1])


@pytest.mark.skipif(sys.platform != "darwin", reason="a Mac only lists this account's own")
def test_a_connection_this_account_may_not_see_is_someone_elses(link):
    ours, theirs = link
    port, perch = ours.getsockname()[1], theirs.getsockname()[1]
    assert not system.same_account(port, perch - 1)  # from the same port, but to somewhere else
    ours.close()
    theirs.close()
    assert not system.same_account(port, perch)


@pytest.mark.parametrize(
    ("kernel", "port", "ours"),
    [
        ("6.8.0-generic", 0xC350, True),
        ("6.8.0-generic", 0xC351, False),
        ("6.8.0-generic", 0xC352, True),  # root; Windows' browser reaches a Linux inside it as root
        ("6.8.0-generic", 0xC353, False),  # the same address, written the IPv6 way
        ("6.8.0-generic", 0xC357, True),
        ("6.8.0-generic", 0xC354, False),  # already gone again
        ("6.8.0-generic", 0xC355, False),  # we have one from the same port to somewhere else
        ("6.8.0-generic", 0xC356, True),  # and the other way round
        ("5.15.0-microsoft-standard-WSL2", 0xC354, True),  # or a program on the Windows side
        ("5.15.0-microsoft-standard-WSL2", 0xC351, False),
    ],
)
def test_whose_connection_it_is_on_linux(monkeypatch, tmp_path, kernel, port, ours):
    rest = "00000000:00000000 00:00000000 00000000"
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
    (tmp_path / "tcp").write_text(
        f"{head}   0: 0100007F:BA65 00000000:0000 0A {rest}  1001 0 1\n"
        f"   1: 0100007F:C350 0100007F:BA65 01 {rest}  1001 0 2\n"
        f"   2: 0100007F:C351 0100007F:BA65 01 {rest}  1002 0 3\n"
        f"   3: 0100007F:C352 0100007F:BA65 01 {rest}     0 0 4\n"
        f"   4: 0100007F:C355 0100007F:1F90 01 {rest}  1001 0 5\n"
        f"   5: 0100007F:C355 0100007F:BA65 01 {rest}  1002 0 6\n"
        f"   6: 0100007F:C356 0100007F:1F90 01 {rest}  1002 0 7\n"
        f"   7: 0100007F:C356 0100007F:BA65 01 {rest}  1001 0 8\n"
    )
    mapped = "0000000000000000FFFF0000"
    (tmp_path / "tcp6").write_text(
        f"{head}   0: {mapped}0100007F:C353 {mapped}0100007F:BA65 01 {rest}  1002 0 9\n"
        f"   1: {mapped}0100007F:C357 {mapped}0100007F:BA65 01 {rest}  1001 0 10\n"
    )
    monkeypatch.setattr(system, "CONNECTIONS", (tmp_path / "tcp", tmp_path / "tcp6"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(system.platform, "release", lambda: kernel)
    monkeypatch.setattr(os, "getuid", lambda: 1001, raising=False)
    assert system.same_account(port, 0xBA65) is ours


@pytest.mark.parametrize("trouble", [FileNotFoundError(), subprocess.TimeoutExpired("lsof", 5)])
def test_when_nobody_can_tell_whose_it_is_the_code_alone_decides(monkeypatch, trouble):
    def fails(*args, **kwargs):
        raise trouble

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(system.subprocess, "run", fails)
    assert system.same_account(50000, 47717)


@pytest.mark.parametrize("prefix", [None, "/x y/cache"])
def test_the_server_uses_the_same_compiled_files(monkeypatch, prefix):
    """Apple's Python keeps them in a folder that -E hides from it, so bin/perch names it."""
    started = []
    monkeypatch.setattr(system.sys, "pycache_prefix", prefix)
    monkeypatch.setattr(system.subprocess, "Popen", lambda command, **more: started.append(command))
    monkeypatch.setattr(system, "_started", [])
    system.start_server()
    ((python, *flags, main, serve),) = started
    assert python == sys.executable and main.endswith("main.py") and serve == "serve"
    assert flags[:5] == ["-E", "-s", "-S", "-X", "utf8"]
    assert flags[5:] == (["-X", f"pycache_prefix={prefix}"] if prefix else [])


def test_os_kill_is_used_in_one_place_only():
    """On Windows os.kill(pid, 0) ends the process instead of checking it."""
    users = {
        path.name
        for path in SOURCE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute) and node.attr in ("kill", "killpg", "terminate")
    }
    assert users == {"system.py"}


def test_the_page_opens_in_its_own_window_when_a_browser_can(monkeypatch):
    started, opened = [], []
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(system, "app_window_command", lambda url: ["browser", f"--app={url}"])
    monkeypatch.setattr(system.subprocess, "Popen", lambda args, **k: started.append((args, k)))
    monkeypatch.setattr(webbrowser, "open", opened.append)
    system.open_page("http://127.0.0.1:1/#x")
    ((args, options),) = started
    assert args == ["browser", "--app=http://127.0.0.1:1/#x"] and not options.get("shell")
    assert opened == []


@pytest.mark.parametrize("screen", [None, "DISPLAY", "WAYLAND_DISPLAY", "BROWSER"])
def test_without_a_screen_no_browser_takes_the_terminal(monkeypatch, screen):
    """Over ssh, Linux may only have one for text. `perch open` prints the address anyway."""
    opened = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(system, "app_window_command", lambda url: None)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER"):
        monkeypatch.delenv(name, raising=False)
    if screen:
        monkeypatch.setenv(screen, ":0")
    system.open_page("http://127.0.0.1:1/#x")
    assert bool(opened) == bool(screen)


def test_the_page_opens_in_a_normal_tab_otherwise(monkeypatch):
    opened = []
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(system, "app_window_command", lambda url: None)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    system.open_page("http://127.0.0.1:1/#x")
    assert opened == ["http://127.0.0.1:1/#x"]
