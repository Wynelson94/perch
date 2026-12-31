from __future__ import annotations

import os
import random
import subprocess
import sys
import tempfile

import pytest

# Even something that outlives its test must not fall back to the real data folder.
os.environ["PERCH_HOME"] = tempfile.mkdtemp(prefix="perch-tests-")


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t

    def tick(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def perch_home(tmp_path, monkeypatch):
    """No test ever touches the real data folder."""
    home = tmp_path / "perch-home"
    monkeypatch.setenv("PERCH_HOME", str(home))
    monkeypatch.setenv("PERCH_PORT", str(random.randrange(20000, 60000, 10)))
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    return home


@pytest.fixture
def dead_pid() -> int:
    """The number of a process that has just ended."""
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid
