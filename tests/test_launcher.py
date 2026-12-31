"""bin/perch: which Python it takes, what it decides without one, and what it does when there is
none. Small scripts stand in for good, old and broken Pythons."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from perch import client, home, server, system
from perch.home import run_file

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs the shell of a Mac or of Linux")

LAUNCHER = server.HERE.parent / "bin" / "perch"
ME = os.getpid()
SHELLS = [
    [path, *more]
    for name, *more in (("sh",), ("dash",), ("bash",), ("ksh",), ("zsh", "--emulate", "sh"))
    if (path := shutil.which(name))
]
RM = {"tool_name": "Bash", "tool_input": {"command": "rm -rf src"}, "cwd": "/work"}
LS = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": "/work"}


@pytest.fixture(scope="session")
def scripts(tmp_path_factory):
    """Each stand-in is written once: a Mac takes its time with the first start of a new program."""
    folder, made = tmp_path_factory.mktemp("scripts"), {}

    def script(text):
        if text not in made:
            made[text] = folder / str(len(made))
            made[text].write_text(f"#!/bin/sh\n{text}\n")
            made[text].chmod(0o755)
        return made[text]

    return script


@pytest.fixture
def programs(tmp_path, scripts, launcher):
    """The only programs there are."""
    folder, systems = tmp_path / "bin", launcher.parents[1] / "system"
    folder.mkdir()

    def add(name, script, folder=folder):
        (folder / name).unlink(missing_ok=True)
        (folder / name).symlink_to(scripts(script))

    (folder / "cat").symlink_to("/bin/cat")
    add("sleep", "exec /bin/sleep 0.1")
    add.folder, add.systems = folder, systems
    yield add
    for file in systems.iterdir():
        file.unlink()


REAL = f'exec "{sys.executable}" "$@"'


@pytest.fixture
def python(programs):
    programs("python3", REAL)


@pytest.fixture
def perch(programs, launcher):
    def run(*words, given="", shell=("/bin/sh",), path=None, file=launcher, **more):
        env = {
            "PATH": str(path or programs.folder),
            "HOME": os.environ["HOME"],
            "PERCH_HOME": os.environ["PERCH_HOME"],
            "CLAUDE_PID": str(ME),
            **more,
        }
        text = given if isinstance(given, str) else json.dumps(given, separators=(",", ":"))
        done = subprocess.run(
            [*shell, str(file), *words],
            input=text,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return done.returncode, done.stdout, done.stderr

    return run


def marks(*kinds):
    for kind in kinds:
        run_file(ME, kind).touch()


def decision(said):
    code, out, err = said
    assert (code, err) == (0, "")
    got = json.loads(out)["hookSpecificOutput"]
    assert got["hookEventName"] == "PreToolUse" and "Perch" in got["permissionDecisionReason"]
    return got["permissionDecision"]


NOTHING = (0, "", "")


# without starting any program


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
def test_a_command_in_a_window_without_posts_costs_nothing(perch, tmp_path, shell):
    assert perch("catch", given=RM, shell=shell, path=tmp_path) == NOTHING
    marks("turn")
    assert perch("moved", shell=shell, path=tmp_path) == NOTHING


def test_a_claude_that_a_program_runs_is_left_alone(perch, tmp_path):
    marks("posts", "tell")
    for mode in ("catch", "moved", "hook", "listen"):
        for kind in ("sdk-cli", "sdk-py"):
            said = perch(mode, given=RM, path=tmp_path, CLAUDE_CODE_ENTRYPOINT=kind)
            assert said == NOTHING, (mode, kind)


def test_without_the_number_of_a_window_there_is_nothing_to_report(perch, python):
    for mode in ("catch", "moved", "hook"):
        assert perch(mode, given=RM, CLAUDE_PID="") == NOTHING


@pytest.mark.parametrize(
    "kinds, starts",
    [
        *[(["turn"], False), (["turn", "tell"], True), (["turn", "tell.a1"], True), ([], True)],
        (["turn", "blocked"], True),
    ],
)
def test_a_step_starts_perch_only_when_it_has_to_know(perch, programs, tmp_path, kinds, starts):
    """When a card is open, after auto mode has blocked a call, or when Claude goes on after its
    turn was reported as over."""
    programs("python3", 'echo $# > "$WORDS"')
    marks(*kinds)
    assert perch("moved", WORDS=str(tmp_path / "words")) == NOTHING
    assert (tmp_path / "words").exists() == starts


# the safety catch


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
def test_the_catch_when_it_is_on(perch, python, shell):
    marks("posts")
    assert decision(perch("catch", given=RM, shell=shell)) == "ask"
    assert perch("catch", given=LS, shell=shell) == NOTHING


def test_a_typed_turn_goes_without_it_and_a_subagent_does_not(perch, python):
    """That one can still be busy with what a post asked for."""
    marks("posts", "typed")
    assert perch("catch", given=RM) == NOTHING
    assert decision(perch("catch", given={**RM, "agent_id": "a1"})) == "ask"
    said = {**RM, "tool_input": {"command": "echo '\"agent_id\"'; rm -rf src"}}
    assert perch("catch", given=said) == NOTHING


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
@pytest.mark.parametrize(
    "script",
    [None, "exit 1", "exit 0", "echo rubbish", "exit 9", "exit 49", "kill -9 $$"],
)
def test_when_the_catch_cannot_check_it_asks(perch, programs, shell, script):
    marks("posts")
    if script:
        programs("python3", script)
    assert decision(perch("catch", given=LS, shell=shell)) == "ask"


@pytest.mark.parametrize("mode", ["bypassPermissions", "dontAsk"])
def test_where_nobody_is_asked_it_says_no(perch, mode):
    marks("posts")
    assert decision(perch("catch", given={**LS, "permission_mode": mode})) == "deny"
    said = {**LS, "permission_mode": "default", "tool_input": {"command": f'echo "{mode}"'}}
    assert decision(perch("catch", given=said)) == "ask"


@pytest.mark.skipif(not shutil.which("bash"), reason="only bash takes them from outside")
@pytest.mark.parametrize("option", ["errexit", "noglob", "nounset"])
def test_options_that_every_bash_gets_change_nothing(perch, programs, option):
    """A person can export them. A launcher that ends early would get every command blocked."""
    bash = {"shell": [shutil.which("bash")], "SHELLOPTS": option}
    assert perch("catch", given=RM, **bash) == NOTHING
    marks("posts", "turn", "tell.a1")
    programs("python3", "exit 9")
    assert decision(perch("catch", given=LS, **bash)) == "ask"
    programs("python3", "echo heard")
    assert perch("moved", **bash) == (0, "heard\n", "")


# which Python


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
def test_the_words_arrive_as_they_are(perch, programs, tmp_path, shell):
    programs("python3", 'printf \'%s\\0\' "$@" > "$WORDS"')
    words = ["post", "", "it's", 'a "b"', "$HOME `x` \\ \\n", "*", "a\nb", " -e ", "é 🎉", "--"]
    assert perch(*words, shell=shell, WORDS=str(tmp_path / "words")) == NOTHING
    got = (tmp_path / "words").read_text().split("\0")[:-1]
    assert got[got.index("post") :] == words
    assert got[: got.index("post")][-1].endswith("main.py")


@pytest.mark.parametrize("code", [0, 1, 130, 143])
def test_the_answer_of_a_good_python_counts(perch, programs, code):
    programs("python3", f"echo hello; exit {code}")
    programs("python", "echo another one")
    assert perch("post", "x") == (code, "hello\n", "")


@pytest.mark.parametrize(
    "script",
    [
        "exit 9",  # main.py says that this one is too old
        "echo Unknown option: -X >&2; exit 2",  # so does Python 2, in its own way
        "echo Python was not found; exit 49",  # Windows offers its shop
        "exec /nowhere/python3",
        "exit 69",  # a Mac on which nobody has agreed to the licence of Xcode
    ],
)
def test_an_unusable_python_is_passed_over(perch, programs, script):
    programs("python3", script)
    programs("python", REAL)
    marks("posts")
    assert decision(perch("catch", given=RM)) == "ask"
    assert perch("catch", given=LS) == NOTHING  # it got the whole input
    code, out, err = perch("help")
    assert code == 0 and "perch post" in out


@pytest.mark.parametrize(
    "script",
    [
        "exit 9",  # a folder of its own with an old one
        "echo 'version 3.11.4 is not installed' >&2; exit 1",  # a stand-in that looks for it
        "exec /bin/sleep 60",  # one that waits for a lock
    ],
)
def test_a_project_does_not_decide_which_python_perch_gets(perch, programs, script):
    programs("python3", REAL, programs.systems)
    programs("python3", script)
    programs("python", script)
    marks("posts")
    assert perch("catch", given=LS) == NOTHING
    assert decision(perch("catch", given=RM)) == "ask"
    assert perch("help")[0] == 0


def test_a_mac_without_developer_tools_is_not_told_to_install_them(perch, programs):
    """There Apple's Python is only a stand-in that opens a window with this offer."""
    programs("python3", "echo from Apple", programs.systems)
    programs("python3", "echo another")
    programs("xcode-select", "exit 2", programs.systems)
    assert perch("help") == (0, "another\n", "")
    programs("xcode-select", "exit 0", programs.systems)
    assert perch("help") == (0, "from Apple\n", "")


def test_what_an_unusable_python_says_is_not_an_answer(perch, programs):
    programs("python3", "echo Python was not found; exit 49")
    assert perch("hook", given={"hook_event_name": "UserPromptSubmit"}) == NOTHING
    programs("python3", "echo a warning >&2; exit 0")
    assert perch("hook", given={"hook_event_name": "UserPromptSubmit"}) == NOTHING


def test_what_a_project_sets_for_its_own_python_does_not_reach_perch(perch, python, tmp_path):
    (tmp_path / "json.py").write_text("raise SystemExit('the wrong one')")
    code, out, err = perch("help", PYTHONPATH=str(tmp_path), PYTHONSAFEPATH="1")
    assert (code, err) == (0, "") and "perch post" in out


def test_as_git_bash_on_windows(perch, programs, tmp_path):
    """Only the way through the script. The new `py` and `python` of Windows install a Python by
    themselves when there is none, unless they are told not to."""
    programs("cygpath", 'echo "C:$2"')
    note = "$*|$PYTHON_MANAGER_AUTOMATIC_INSTALL|$MSYS_NO_PATHCONV"
    programs("py", f'echo "{note}"')
    code, out, err = perch("post", "/x", OS="Windows_NT", USERPROFILE=str(tmp_path))
    assert (code, err) == (0, "") and out.endswith("main.py post /x|false|1\n")
    assert out.startswith("-3 -E -s -S -X utf8 C:")
    programs("py", 'echo "$PERCH_HOME"')  # which Git Bash doesn't translate then, either
    for given, wanted in (("/c/data", "C:/c/data"), ("D:\\data", "D:\\data")):
        said = perch("read", OS="Windows_NT", USERPROFILE=str(tmp_path), PERCH_HOME=given)
        assert said == (0, f"{wanted}\n", "")


def test_an_old_python_says_so_itself():
    """main.py has to be readable for it."""
    text = (LAUNCHER.parent.parent / "main.py").read_text()
    assert "sys.exit(9)" in text
    for old in ("python2.7", "python2", "python3.8", "python3.7", "python3.6"):
        if shutil.which(old):
            assert subprocess.run([old, str(LAUNCHER.parent.parent / "main.py")]).returncode == 9


@pytest.mark.skipif(sys.platform != "darwin", reason="about the Python that comes from Apple")
def test_apples_python_finds_its_compiled_files(perch):
    """-E also hides from it where they are, and without them it starts four times slower."""
    done = perch("help", shell=("/bin/sh", "-x"), path="/usr/bin:/bin", file=LAUNCHER)
    assert done[0] == 0
    assert f"pycache_prefix={os.environ['HOME']}/Library/Caches/com.apple.python" in done[2]


# without Python


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
def test_without_python_a_command_says_what_is_missing(perch, shell):
    assert perch("post", "x", shell=shell) == (1, "", "Perch needs Python 3.9 or newer.\n")


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
def test_without_python_a_new_window_says_so_once(perch, shell):
    began = {"hook_event_name": "SessionStart", "source": "startup"}
    for event in (began, dict(reversed(began.items()))):
        code, out, err = perch("hook", given=event, shell=shell)
        assert (code, err) == (0, "") and "Python 3.9" in json.loads(out)["systemMessage"]
    for source in ("resume", "clear", "compact", "fork"):
        assert perch("hook", given={**began, "source": source}, shell=shell) == NOTHING
    for name in ("UserPromptSubmit", "Stop"):
        said = {"hook_event_name": name, "prompt": 'is "SessionStart" a "startup"?'}
        assert perch("hook", given=said, shell=shell) == NOTHING


WINDOW = """
import os, subprocess, sys
env = {"PATH": sys.argv[1], **({"CLAUDE_PID": str(os.getpid())} if sys.argv[2:] else {})}
helper = subprocess.Popen(["/bin/sh", LAUNCHER, "listen"], env=env)
print(helper.pid, flush=True)
helper.wait()
print("the helper ended first", flush=True)
"""


@pytest.mark.parametrize("told", [["yes"], []])
def test_without_python_a_helper_stays_quietly_until_its_window_ends(programs, launcher, told):
    """Claude Code starts a turn when a helper ends. An older one may not say which window it is."""
    code = WINDOW.replace("LAUNCHER", repr(str(launcher)))
    window = subprocess.Popen(
        [sys.executable, "-c", code, str(programs.folder), *told], stdout=subprocess.PIPE, text=True
    )
    helper = int(window.stdout.readline())
    try:
        time.sleep(0.5)
        assert system.alive(helper)
        window.kill()
        window.wait()
        end = time.monotonic() + 5
        while system.alive(helper) and time.monotonic() < end:
            time.sleep(0.05)
        assert not system.alive(helper) and window.stdout.read() == ""
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            os.kill(helper, 9)
        raise
    finally:
        window.kill()
        window.wait()


# with everything in its place


def test_the_helper_takes_the_place_of_the_shell(running, programs, launcher):
    """So one program for each window, and ending it ends everything."""
    programs("python3", "exit 9")
    programs("python", REAL)
    running.feed.start(ME, "talk", "/work/docs", "docs")
    env = {**os.environ, "PATH": f"{programs.folder}:/bin:/usr/bin", "CLAUDE_PID": str(ME)}
    it = subprocess.Popen([str(launcher), "listen"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        running.feed.page_post("@docs hello")
        assert it.stdout.readline() == "Sam, on the Perch page: @docs hello\n".replace(
            "Sam", "The owner"
        )
        if sys.platform == "linux":  # a small one has no ps
            shown = Path(f"/proc/{it.pid}/cmdline").read_text().replace("\0", " ")
        else:
            ps = ["/bin/ps", "-o", "command=", "-p", str(it.pid)]
            shown = subprocess.run(ps, capture_output=True, text=True).stdout
        assert "main.py listen" in shown and "/bin/sh" not in shown
    finally:
        it.kill()
        it.wait()
        it.stdout.close()


EVENTS = """UserPromptSubmit PreToolUse PermissionRequest PostToolUse PostToolBatch Notification
SubagentStop Stop StopFailure Interrupt SessionEnd Other""".split()


def test_without_a_server_no_hook_is_heard_of(perch, python):
    for name in EVENTS:
        event = {"hook_event_name": name, "tool_name": "AskUserQuestion", "prompt": "hello"}
        began = time.monotonic()
        assert perch("hook", given=event) == NOTHING, name
        assert time.monotonic() - began < 2
    marks("tell")
    assert perch("moved", given={"hook_event_name": "PostToolBatch"}) == NOTHING
    assert (home.home() / "hooks.log").read_text() == ""


def test_the_first_window_starts_perch(perch, python):
    event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": "talk"}
    try:
        code, out, err = perch("hook", given={**event, "cwd": "/work", "session_title": "Docs"})
        assert (code, err) == (0, "")
        assert "@docs" in json.loads(out)["hookSpecificOutput"]["additionalContext"]
        code, out, _ = perch("post", "it's here 🎉")
        assert (code, out) == (0, "Posted (#1).\n")
    finally:
        with contextlib.suppress(client.Down):
            pid = client.call("/api/status", timeout=5)["pid"]
            client.call("/api/quit", timeout=5)
            end = time.monotonic() + 10
            while system.alive(pid) and time.monotonic() < end:
                time.sleep(0.05)
            assert not system.alive(pid)


def test_it_can_be_run_as_it_is(perch):
    assert os.access(LAUNCHER, os.X_OK)
    assert LAUNCHER.read_bytes().startswith(b"#!/bin/sh\n") and b"\r" not in LAUNCHER.read_bytes()
