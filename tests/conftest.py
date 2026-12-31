from __future__ import annotations

import pytest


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
    return home
