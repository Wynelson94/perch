from __future__ import annotations

import atexit
import os
import shutil
import socket
import subprocess
import sys
import tempfile

import pytest
from live import launched
from perch import server

# Even something that outlives its test must not fall back to the real data folder.
os.environ["PERCH_HOME"] = tempfile.mkdtemp(prefix="perch-tests-")
atexit.register(shutil.rmtree, os.environ["PERCH_HOME"], ignore_errors=True)


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t

    def tick(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture(autouse=True)
def ways_out(monkeypatch):
    """Perch may only ever talk to 127.0.0.1. In every test, each attempt at anything else is
    refused and written down, because the program could swallow the error."""
    tried: list[str] = []

    def guard(name, allowed):
        real = getattr(socket.socket, name)

        def checked(self, address, *rest):
            if self.family != getattr(socket, "AF_UNIX", None) and not allowed(address):
                tried.append(f"{name} {address}")
                raise OSError("tests stay on this computer")
            return real(self, address, *rest)

        monkeypatch.setattr(socket.socket, name, checked)

    for name in ("connect", "connect_ex", "bind"):
        guard(name, lambda address: address[0] == "127.0.0.1")

    def never(*args, **kwargs):
        tried.append(f"asked the network: {args}")
        raise OSError("tests stay on this computer")

    real_lookup = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *args, **more: (real_lookup if host == "127.0.0.1" else never)(
            host, *args, **more
        ),
    )
    for name in ("getfqdn", "gethostbyaddr", "gethostbyname", "gethostbyname_ex", "getnameinfo"):
        monkeypatch.setattr(socket, name, never)
    monkeypatch.setattr(socket.socket, "sendto", never)
    yield tried
    assert tried == []


@pytest.fixture(scope="session")
def launcher(tmp_path_factory):
    """bin/perch, except that a test can put a stand-in for what belongs to the system."""
    real = server.HERE.parent
    plugin = tmp_path_factory.mktemp("all") / "plugin"
    shutil.copytree(real, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    (plugin / "system").mkdir()
    text = (real / "bin/perch").read_bytes()
    for name in ("python3", "xcode-select"):
        assert f"/usr/bin/{name}".encode() in text
        text = text.replace(f"/usr/bin/{name}".encode(), str(plugin / "system" / name).encode())
    (plugin / "bin/perch").write_bytes(text)
    return plugin / "bin/perch"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def perch_home(tmp_path, monkeypatch):
    """No test ever touches the real data folder."""
    home = tmp_path / "perch-home"
    monkeypatch.setenv("PERCH_HOME", str(home))
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    return home


@pytest.fixture
def dead_pid() -> int:
    """The number of a process that has just ended."""
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


@pytest.fixture
def running(perch_home):
    """Perch, answering on this test's own port."""
    with launched() as perch:
        yield perch
