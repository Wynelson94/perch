from __future__ import annotations

import os

from perch import home


def test_a_damaged_key_is_replaced(monkeypatch):
    monkeypatch.setattr(home.time, "sleep", lambda seconds: None)
    good = home.key()
    path = home.home() / "key"
    for damage in ("", good[:20]):
        path.write_text(damage)
        new = home.key()
        assert len(new) == 64 and new != good and home.key() == new
        assert os.name == "nt" or path.stat().st_mode & 0o777 == 0o600


def test_a_file_someone_is_reading_is_replaced_a_moment_later(monkeypatch):
    """On Windows a file can't be replaced while another program has it open."""
    real, refused = os.replace, []

    def busy(old, new):
        if len(refused) < 3:
            refused.append(True)
            raise PermissionError
        real(old, new)

    monkeypatch.setattr(os, "replace", busy)
    home.write_private(home.home() / "port", "47717")
    assert (home.home() / "port").read_text() == "47717" and len(refused) == 3


def test_a_file_someone_is_reading_is_removed_a_moment_later(monkeypatch):
    """Nor removed, and a virus scanner looks into every new one."""
    path, refused = home.run_file(7, "catch"), []
    path.touch()
    real = type(path).unlink

    def busy(self, *args, **more):
        if len(refused) < 3:
            refused.append(True)
            raise PermissionError
        real(self, *args, **more)

    monkeypatch.setattr(type(path), "unlink", busy)
    home.remove(path)
    assert not path.exists() and len(refused) == 3
    home.remove(path)  # it's gone already


def test_every_window_of_a_person_can_use_the_same_folder(monkeypatch):
    """Python 3.12.4 and newer would keep all others out on Windows, and for what is made in an
    administrator's window that means the same person in a normal one."""
    asked = []
    real = type(home.home()).mkdir

    def noted(self, mode=0o777, **more):
        asked.append((self.name, mode))
        real(self, mode, **more)

    monkeypatch.setattr(type(home.home()), "mkdir", noted)
    home.run_file(7, "catch")
    private = 0o777 if os.name == "nt" else 0o700
    assert asked == [("perch-home", private), ("run", private)]


def test_a_log_is_added_to_until_it_is_long():
    for text in (b"one\n", b"two\n"):
        with home.open_log("x.log") as log:
            log.write(text)
    path = home.home() / "x.log"
    assert path.read_bytes() == b"one\ntwo\n"
    path.write_bytes(b"x" * 1_000_000)
    with home.open_log("x.log") as log:
        log.write(b"new\n")
    assert path.read_bytes() == b"new\n"
    assert os.name == "nt" or path.stat().st_mode & 0o777 == 0o600


def test_a_fault_is_described_by_its_kind_and_place_only():
    def inner():
        raise KeyError("secret words")

    try:
        inner()
    except KeyError as e:
        line = inner.__code__.co_firstlineno + 1
        assert home.fault(e).endswith(f" KeyError test_home.py:{line}")
    assert "secret" not in home.fault(ValueError("secret words"))


def test_a_log_that_cannot_be_written_is_no_further_fault(monkeypatch):
    def full(name):
        raise OSError("disk full")

    monkeypatch.setattr(home, "open_log", full)
    home.log(ValueError())
