"""The helper of a window: a real one, started the way Claude Code starts it, with another program
in the place of the window."""

from __future__ import annotations

import contextlib
import os
import queue
import subprocess
import sys
import threading
import time

import pytest
from live import launched
from perch import client, helper, home, server, system

MAIN = server.HERE.parent / "main.py"


def until(true, seconds=5.0):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


class Window:
    def __init__(self):
        stay = "import sys; sys.stdin.read()"  # it also ends when the test does
        self.program = subprocess.Popen([sys.executable, "-c", stay], stdin=subprocess.PIPE)
        self.pid = self.program.pid
        self.helpers = []

    def helper(self, heard=True, **more):
        env = {**os.environ, "CLAUDE_PID": str(self.pid), "CLAUDE_CODE_SESSION_ID": "talk", **more}
        started = Helper([sys.executable, "-E", "-s", "-S", str(MAIN), "listen"], env, heard)
        self.helpers.append(started)
        return started

    def close(self):
        self.program.kill()
        self.program.wait()  # or it would still count as a process

    def clean(self):
        self.close()
        for one in self.helpers:
            one.program.kill()
            one.program.wait()
            if one.reader.is_alive():
                one.reader.join(5)
            one.program.stdout.close()


class Helper:
    def __init__(self, command, env, heard=True):
        self.program = subprocess.Popen(
            command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE
        )
        self.said = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        if heard:
            self.reader.start()

    def _read(self):
        with contextlib.suppress(OSError, ValueError):
            while True:
                part = os.read(self.program.stdout.fileno(), 65536)
                if not part:
                    return
                self.said.put(part.decode())

    def says(self, seconds=10.0):
        return self.said.get(timeout=seconds)

    def silent(self):
        return self.said.empty()

    def runs(self):
        return self.program.poll() is None


@pytest.fixture
def window():
    window = Window()
    yield window
    window.clean()


def begin(perch, window, title="docs"):
    """The window's hook reports it, as it does before the first post can come."""
    perch.feed.store.owner = "Sam"
    perch.feed.start(window.pid, "talk", "/work/docs", title)


def listening(perch, *windows):
    until(lambda: all(perch.feed._listening(w.pid) for w in windows), 10)


def test_it_prints_the_posts_for_its_window(running, window):
    begin(running, window)
    it = window.helper()
    listening(running, window)
    home.run_file(window.pid, "typed").touch()
    running.feed.page_post("@docs go with papaya 🎉")
    assert it.says() == "Sam, on the Perch page: @docs go with papaya 🎉\n"
    assert home.run_file(window.pid, "posts").exists()  # before Claude can have read it
    assert not home.run_file(window.pid, "typed").exists()
    assert it.runs()


def test_a_long_post_comes_in_one_piece(running, window):
    begin(running, window)
    it = window.helper()
    listening(running, window)
    text = "@docs " + "word " * 98
    running.feed.page_post(text)
    lines = it.says().split("\n")
    assert len(lines) == 3 and lines[1].startswith("… ") and lines[2] == ""
    said = " ".join([lines[0], lines[1][2:]])
    assert said == f"Sam, on the Perch page: {text.strip()}"


def test_it_writes_once_for_all_lines(monkeypatch):
    """Claude Code makes one event of what comes at once, and every event starts a turn."""
    wrote = []
    monkeypatch.setattr(helper.os, "write", lambda to, data: wrote.append((to, data)) or len(data))
    helper._say(["one", "two 🎉"])
    assert wrote == [(1, "one\ntwo 🎉\n".encode())]


def test_what_did_not_fit_at_once_follows(monkeypatch):
    wrote = []
    monkeypatch.setattr(helper.os, "write", lambda to, data: wrote.append(data[:4]) or 4)
    helper._say(["one two"])
    assert b"".join(wrote) == b"one two\n"


def test_it_finds_the_next_perch_by_itself_and_repeats_nothing(window):
    with launched() as perch:
        begin(perch, window)
        it = window.helper()
        listening(perch, window)
        perch.feed.page_post("@docs one")
        assert "one" in it.says()
        perch.feed.turn(window.pid, "talk")  # the hooks report the turn that this starts
        perch.feed.rest(window.pid)
    with launched() as perch:
        listening(perch, window)
        perch.feed.page_post("@docs two")
        assert it.says() == "Sam, on the Perch page: @docs two\n"
    assert it.runs() and it.silent()


def test_it_stays_and_says_nothing_when_perch_cannot_run(window, tmp_path):
    """When a helper ends, Claude Code starts a turn to tell Claude about it."""
    (tmp_path / "file").touch()
    it = window.helper(PERCH_HOME=str(tmp_path / "file" / "home"))
    time.sleep(1.5)
    assert it.runs() and it.silent()


def test_it_ends_with_its_window(running, window):
    begin(running, window)
    it = window.helper()
    listening(running, window)
    window.close()
    assert it.program.wait(5) == 0
    assert it.silent()


def test_it_goes_quiet_for_a_newer_one(running, window, monkeypatch):
    calls, listen = [], running.feed.listen

    def noted(**fields):
        calls.append(fields["started"])
        return listen(**fields)

    monkeypatch.setattr(running.feed, "listen", noted)
    begin(running, window)
    old = window.helper()
    listening(running, window)
    new = window.helper()
    until(lambda: len(set(calls)) == 2)
    running.feed.page_post("@docs hello")
    assert "hello" in new.says()
    time.sleep(0.5)
    assert old.runs() and old.silent()
    assert calls.count(calls[0]) == 1  # it doesn't go on asking either


def test_a_helper_nobody_listens_to_ends_and_loses_nothing(running, window):
    """/reload-plugins can close its output before it ends the program."""
    begin(running, window)
    it = window.helper(heard=False)  # on Linux it stays open for as long as someone reads it
    listening(running, window)
    it.program.stdout.close()
    running.feed.page_post("@docs hello")
    assert it.program.wait(10) == 0
    assert "hello" in window.helper().says()


def test_without_the_number_of_its_window_it_takes_the_program_that_started_it(running):
    env = {**os.environ, "CLAUDE_CODE_SESSION_ID": "talk"}
    env.pop("CLAUDE_PID", None)
    it = Helper([sys.executable, "-E", "-s", "-S", str(MAIN), "listen"], env)
    try:
        until(lambda: running.feed.store.open_pids() == [os.getpid()], 10)
    finally:
        it.program.kill()
        it.program.wait()


def test_six_windows_at_once_share_one_perch():
    windows = [Window() for _ in range(6)]
    try:
        for one in windows:
            one.helper()

        def together():
            with contextlib.suppress(client.Down):
                return client.call("/api/status", timeout=5)["windows"] == 6

        until(together, 20)
        first = client.call("/api/status", timeout=5)["pid"]
        time.sleep(1.5)  # a second one would have shown by now
        assert client.call("/api/status", timeout=5) == {
            **client.call("/api/status", timeout=5),
            "pid": first,
            "windows": 6,
        }
    finally:
        for one in windows:
            one.clean()
        pid = client.call("/api/status", timeout=5)["pid"]
        client.call("/api/quit", timeout=5)
        until(lambda: not system.alive(pid), 10)


def test_no_fault_of_its_own_ends_it(monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    pauses, faults = [], iter([ZeroDivisionError("secret words"), *[client.Down()] * 8])

    def call(*args):
        raise next(faults, KeyboardInterrupt())

    monkeypatch.setattr(helper.client, "ensure", lambda: None)
    monkeypatch.setattr(helper.client, "call", call)
    monkeypatch.setattr(helper, "_end_with", lambda pid: None)
    monkeypatch.setattr(helper.time, "sleep", pauses.append)
    with pytest.raises(KeyboardInterrupt):
        helper.listen()
    assert pauses == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    log = (home.home() / "hooks.log").read_text()
    assert "ZeroDivisionError" in log and log.count("\n") == 1  # no server is nothing to write down
    assert "secret words" not in log


def test_after_an_answer_the_next_pause_is_short_again(monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    pauses, answers = [], iter([client.Down(), client.Down(), {}, client.Down()])

    def call(*args):
        answer = next(answers, KeyboardInterrupt())
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(helper.client, "ensure", lambda: None)
    monkeypatch.setattr(helper.client, "call", call)
    monkeypatch.setattr(helper, "_end_with", lambda pid: None)
    monkeypatch.setattr(helper.time, "sleep", pauses.append)
    with pytest.raises(KeyboardInterrupt):
        helper.listen()
    assert pauses == [1, 2, 1]


def test_what_it_cannot_guard_it_does_not_print(monkeypatch):
    """Without the file that turns the safety catch on, the post stays with Perch."""
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    sent, said = [], []

    def call(path, body, timeout):
        sent.append(dict(body))
        if len(sent) == 3:
            raise KeyboardInterrupt
        return {"lines": ["hello"], "batch": 7}

    def full(pid):
        if len(sent) == 1:
            raise OSError("disk full")

    monkeypatch.setattr(helper.client, "ensure", lambda: None)
    monkeypatch.setattr(helper.client, "call", call)
    monkeypatch.setattr(helper.catch, "post_entered", full)
    monkeypatch.setattr(helper, "_say", said.append)
    monkeypatch.setattr(helper, "_end_with", lambda pid: None)
    monkeypatch.setattr(helper.time, "sleep", lambda seconds: None)
    with pytest.raises(KeyboardInterrupt):
        helper.listen()
    assert said == [["hello"]]
    assert ["got" in body for body in sent] == [False, False, True] and sent[2]["got"] == 7
