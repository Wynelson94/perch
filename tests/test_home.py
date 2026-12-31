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
