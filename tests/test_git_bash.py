"""The whole way that Claude Code takes: a line from hooks.json or monitors.json, a real shell,
bin/perch and the Python that is really there. On Windows the shell is the one that comes with git,
and no other test starts Perch through it."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from perch import client, server, system
from perch.home import run_file

PLUGIN = server.HERE.parent
HOOKS = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
(HELPER,) = json.loads((PLUGIN / "monitors/monitors.json").read_text(encoding="utf-8"))
ME = os.getpid()
WORK = "C:\\work\\docs" if os.name == "nt" else "/work/docs"
RM, LS = "rm -rf src", "ls 'C:\\work\\new folder' \"é 🎉\""


def git_bash() -> str:
    """The shell that Claude Code uses on Windows. The bash.exe of Windows itself starts a Linux."""
    git = subprocess.run(["git", "--exec-path"], capture_output=True, encoding="utf-8", check=True)
    for folder in Path(git.stdout.strip()).parents:
        if (folder / "bin/bash.exe").exists():
            return str(folder / "bin/bash.exe")
    raise FileNotFoundError("These tests need Git for Windows, and so does Perch.")


SHELL = git_bash() if os.name == "nt" else "/bin/sh"


@pytest.fixture(autouse=True)
def perch_home(perch_home, monkeypatch):
    """With a space in its name, because the shell looks into it, too."""
    folder = perch_home.with_name("my perch data")
    monkeypatch.setenv("PERCH_HOME", str(folder))
    return folder


def started(line, plugin=PLUGIN, pid=ME):
    """As Claude Code does it: the plugin's folder is put in first, and on Windows with / in it."""
    path = os.pathsep.join([str(plugin / "bin"), os.environ["PATH"]])
    return subprocess.Popen(
        [SHELL, "-c", line.replace("${CLAUDE_PLUGIN_ROOT}", plugin.as_posix())],
        env={**os.environ, "PATH": path, "CLAUDE_PID": str(pid), "CLAUDE_CODE_ENTRYPOINT": "cli"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
    )


def run(line, given="", plugin=PLUGIN):
    it = started(line, plugin)
    try:
        out, err = it.communicate(given, timeout=60)  # Windows needs a second or two
    finally:
        it.kill()
    return it.returncode, out, err


def hear(name, part="hook", plugin=PLUGIN, **event):
    """Something happens in the window: what Claude Code runs then, and the answer it gets."""
    lines = [hook["command"] for group in HOOKS[name] for hook in group["hooks"]]
    line = next(line for line in lines if line.endswith(f" {part}"))
    event = {"session_id": "talk", "cwd": WORK, "hook_event_name": name, **event}
    code, out, err = run(line, json.dumps(event, ensure_ascii=False), plugin)
    assert (code, err) == (0, ""), out
    return json.loads(out)["hookSpecificOutput"] if out else None


def asks(command, **more):
    """Whether the safety catch wants a yes, and because of the command, not because it's broken."""
    tool = {"tool_name": "Bash", "tool_input": {"command": command}}
    answer = hear("PreToolUse", "catch", **tool, **more)
    assert not answer or "could not check" not in answer["permissionDecisionReason"], answer
    return bool(answer and answer["permissionDecision"] == "ask")


def marks(*kinds):
    for kind in kinds:
        run_file(ME, kind).touch()


def test_a_window_runs_a_command():
    code, out, err = run("perch help")
    assert (code, err) == (0, "") and "perch react 12 🎉" in out
    code, out, err = run("perch hepl")
    assert (code, out) == (1, "") and "There is no perch hepl." in err


def test_a_post_arrives_as_it_was_typed(running):
    """Git Bash turns a word like /x into a path of Windows, unless it is told not to."""
    running.feed.start(ME, "talk", WORK, "docs")
    assert run("perch post '/x' 'C:\\new\\table' 'é 🎉 \"$HOME\" *'") == (0, "Posted (#1).\n", "")
    (post,) = running.feed.store.posts()
    assert post["text"] == '/x C:\\new\\table é 🎉 "$HOME" *'


def test_the_catch_checks_a_window_only_when_a_post_is_in_it():
    assert not asks(RM)
    marks("posts", "catch")
    assert asks(RM)
    assert not asks(LS)


def test_a_window_joins_then_it_asks_and_goes_on(running):
    answer = hear("SessionStart", source="startup", session_title="Docs")
    assert "@docs" in answer["additionalContext"]
    assert hear("UserPromptSubmit", prompt="Which one is best?") is None
    box = {"questions": [{"question": "Blue or grün? 🎉"}]}
    assert hear("PreToolUse", tool_name="AskUserQuestion", tool_input=box) is None
    assert [ask["text"] for ask in running.feed.state()["asks"]] == ["Blue or grün? 🎉"]
    assert hear("PostToolBatch", "moved") is None
    assert running.feed.state()["asks"] == []


def test_the_first_window_starts_perch_and_it_stays():
    """On Windows a hook's programs can end together with it."""
    try:
        assert hear("SessionStart", source="startup")
        assert client.call("/api/status", timeout=5)["windows"] == 1
    finally:
        with contextlib.suppress(client.Down):
            pid = client.call("/api/status", timeout=5)["pid"]
            client.call("/api/quit", timeout=5)
            end = time.monotonic() + 10
            while system.alive(pid) and time.monotonic() < end:
                time.sleep(0.05)
            assert not system.alive(pid)


def test_posts_reach_the_helper_until_its_window_ends(running):
    window = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    running.feed.start(window.pid, "talk", WORK, "docs")
    helper, said = started(HELPER["command"], pid=window.pid), queue.Queue()
    threading.Thread(target=lambda: [*map(said.put, helper.stdout)], daemon=True).start()
    try:
        running.feed.page_post("@docs grün 🎉")
        assert said.get(timeout=30).endswith(", on the Perch page: @docs grün 🎉\n")
        assert helper.poll() is None
        window.kill()
        window.wait()
        assert helper.wait(30) == 0  # it looks for its window every two seconds
        assert said.empty()
    finally:
        for it in (window, helper):
            it.kill()
            it.wait()


def test_a_person_whose_name_has_everything_in_it(tmp_path, monkeypatch):
    """The data and the plugin are both in the person's folder, and nobody has set PERCH_HOME. On
    Windows the $HOME of Git Bash can be somewhere else."""
    person = tmp_path / "Zoë O'Neil [1] & co"
    plugin = person / ".claude/plugins/perch"
    shutil.copytree(PLUGIN, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setenv("HOME", str(tmp_path / "somewhere else" if os.name == "nt" else person))
    monkeypatch.setenv("USERPROFILE", str(person))
    monkeypatch.delenv("PERCH_HOME")
    marks("posts", "catch")
    assert (person / f".perch/run/{ME}.posts").exists()
    assert asks(RM, plugin=plugin)
    assert not asks(LS, plugin=plugin)
    assert "perch post" in run("perch help", plugin=plugin)[1]
