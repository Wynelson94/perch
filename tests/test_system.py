from __future__ import annotations

import ast
import os
import webbrowser
from pathlib import Path

import pytest
from perch import system

SOURCE = Path(system.__file__).parent


def test_alive_knows_a_running_process_from_an_ended_one(dead_pid):
    assert system.alive(os.getpid())
    assert not system.alive(dead_pid)
    assert not system.alive(0) and not system.alive(-1)


def test_a_process_of_another_account_counts_as_alive():
    if os.name == "nt":
        pytest.skip("process 1 is a Unix idea")
    assert system.alive(1)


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
    monkeypatch.setattr(system, "app_window_command", lambda url: ["browser", f"--app={url}"])
    monkeypatch.setattr(system.subprocess, "Popen", lambda args, **k: started.append((args, k)))
    monkeypatch.setattr(webbrowser, "open", opened.append)
    system.open_page("http://127.0.0.1:1/#x")
    ((args, options),) = started
    assert args == ["browser", "--app=http://127.0.0.1:1/#x"] and not options.get("shell")
    assert opened == []


def test_the_page_opens_in_a_normal_tab_otherwise(monkeypatch):
    opened = []
    monkeypatch.setattr(system, "app_window_command", lambda url: None)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    system.open_page("http://127.0.0.1:1/#x")
    assert opened == ["http://127.0.0.1:1/#x"]
