"""The `perch` command, as a window runs it."""

from __future__ import annotations

import base64
import contextlib
import errno
import io
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest
from live import launched
from perch import __version__, cli, client, commands, home, rules, server, shapes, system
from perch.home import run_file

ME = os.getpid()
MAIN = server.HERE.parent / "main.py"


@pytest.fixture
def feed(running, monkeypatch):
    """Two windows are on the feed; the test speaks for the first."""
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "talk")
    running.feed.store.owner = "Sam"
    running.feed.start(ME, "talk", "/work/docs", "docs")
    running.feed.start(1, "other", "/work/trail", "trail")
    running.feed.name(ME, "docs", "🥐")  # what they get by themselves is chance
    running.feed.name(1, "trail", "🥾")
    return running.feed


@pytest.fixture
def perch(capsys, monkeypatch):
    monkeypatch.setattr(system, "open_page", lambda url: None)  # never a real browser

    def run(*words):
        code = cli.main(list(words))
        out, err = capsys.readouterr()
        return code, out, err

    return run


def card(feed):
    return next(w for w in feed.state()["windows"] if w["name"] == "docs")


def texts(feed):
    return [post["text"] for post in feed.state()["posts"]]


def test_lines_end_the_same_way_on_every_system(monkeypatch):
    """Python on Windows would end them with \\r\\n, and bin/perch doesn't know an "ok\\r"."""
    raw = io.BytesIO()
    windows = io.TextIOWrapper(raw, encoding="utf-8", newline="\r\n")
    monkeypatch.setattr(sys, "stdout", windows)
    assert cli.main(["help"]) == 0
    assert b"perch post" in raw.getvalue() and b"\r" not in raw.getvalue()


# what windows run


GUIDE = (server.HERE.parent / "skills/team/COMPANION-WINDOWS.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "text",
    [rules.text("Sam", "docs", "🐦", True), rules.text("Sam", "docs", "🐦", False), GUIDE],
    ids=["rules", "rules-without-a-name", "guide-for-teams"],
)
def test_every_example_that_windows_get_works(feed, perch, text):
    examples = re.findall(r"`(perch [^`]+)`", text.replace("<your name>", "shop-lead"))
    examples = [example for example in examples if example != "perch ask"]  # only its name
    assert len(examples) >= 6
    for _ in range(12):  # there is a post 12 to react to
        feed.page_post("hello")
    for example in examples:
        assert shapes.everyday(example, "Bash") and shapes.everyday(example, "PowerShell"), example
        code, out, err = perch(*shlex.split(example)[1:])
        assert (code, err) == (0, "") and out, example


def test_posting(feed, perch):
    assert perch("post", "@trail it works 🎉") == (0, "Posted (#1) to @trail.\n", "")
    assert perch("post", "without", "quotes", "--done", "is fine")[0] == 0
    assert texts(feed) == ["without quotes --done is fine", "@trail it works 🎉"]


def test_a_post_with_a_key_is_refused_without_repeating_it(feed, perch):
    secret = "ghp_" + "a1B2" * 9
    code, out, err = perch("post", f"the token is {secret}")
    assert (code, out) == (1, "") and "GitHub" in err and secret not in err
    assert texts(feed) == []


@pytest.mark.parametrize("words", [14_000, 400_000])
def test_far_too_much_text_is_not_blamed_on_a_sandbox(feed, perch, words):
    code, out, err = perch("post", "word " * words)
    assert (code, out, err) == (1, "", "That is too much at once.\n")


def test_a_post_whose_answer_got_lost_is_not_posted_twice(feed, perch, monkeypatch):
    real, lost = client.call, []

    def call(path, *rest):
        answer = real(path, *rest)
        if path.endswith("/post") and not lost:
            lost.append(answer)
            raise client.Down
        return answer

    monkeypatch.setattr(client, "call", call)
    assert perch("post", "hello") == (0, "Posted (#1).\n", "")
    assert lost and texts(feed) == ["hello"]


def test_a_reaction_is_sent_once(feed, perch, monkeypatch):
    """A second one would take it back."""
    feed.page_post("hello")
    tries = []

    def call(*args):
        tries.append(args)
        raise client.Down

    monkeypatch.setattr(client, "call", call)
    assert perch("react", "1", "🎉")[0] == 1
    assert len(tries) == 1


@pytest.mark.parametrize(
    "words",
    [
        ["--job", "Fix it", "--step", "2", "--of", "5", "--done", "found it", "--next", "test it"],
        ["--job=Fix it", "--step=2", "--of=5", "--done=found it", "--next=test it"],
        "--next test it --of 5 --step 2 --done found it --job Fix it".split(),
    ],
)
def test_a_card(feed, perch, words):
    assert perch("card", *words) == (0, "Card updated.\n", "")
    got = card(feed)
    assert (got["job"], got["step"], got["total"]) == ("Fix it", 2, 5)
    assert (got["done"], got["next"]) == ("found it", "test it")


def test_only_the_given_parts_of_a_card_change(feed, perch):
    perch("card", "--job", "Fix it", "--step", "2", "--of", "5")
    perch("card", "--step", "3")
    assert (card(feed)["job"], card(feed)["step"], card(feed)["total"]) == ("Fix it", 3, 5)
    perch("card", "--next", "--verbose = 1 helps")
    assert card(feed)["next"] == "--verbose = 1 helps"
    perch("card", "--next", "")
    assert (card(feed)["job"], card(feed)["next"]) == ("Fix it", "")


@pytest.mark.parametrize(
    "words, says",
    [
        ([], "perch card --job"),
        (["Fix it"], "perch card --job"),
        (["--job"], "--job needs something"),
        (["--job", "--step", "2"], "--job needs something"),
        (["--step", "two"], "--step needs a number"),
        (["--step", "2/5"], "--step needs a number"),
        (["--title", "Fix it"], "--title"),
        (["--job", "Fix it", "--total", "5"], "--total"),
    ],
)
def test_a_card_that_makes_no_sense(feed, perch, words, says):
    code, out, err = perch("card", *words)
    assert (code, out) == (1, "") and says in err
    assert card(feed)["job"] is None


def test_waiting_for_an_answer(feed, perch):
    assert perch("ask", "Papaya", "or mango?")[:2] == (
        0,
        "Sam can see that this window is waiting.\n",
    )
    assert [ask["text"] for ask in feed.state()["asks"]] == ["Papaya or mango?"]
    assert perch("ask", "--done") == (0, "Cleared.\n", "")
    assert feed.state()["asks"] == []
    for words in (["--done", "thanks"], ["And now?", "--done"]):
        perch("ask", "And now?")
        assert perch("ask", *words)[1] == "Cleared.\n" and feed.state()["asks"] == []
    for words in ([""], [" ", ""]):
        assert "perch ask" in perch("ask", *words)[2] and feed.state()["asks"] == []


def test_reading_turns_the_safety_catch_on_first(feed, perch, monkeypatch):
    feed.page_post("go with papaya")
    feed.page_post("lunch")
    marked = []
    monkeypatch.setattr(commands.catch, "post_entered", marked.append)
    code, out, _ = perch("read")
    assert code == 0 and marked == [ME]
    assert "@trail" in out and "go with papaya" in out and "lunch" in out
    out = perch("read", "papaya")[1]
    assert "go with papaya" in out and "lunch" not in out
    assert perch("read", "mango")[1].endswith("\nNone with these words.\n")


def test_a_feed_without_posts_says_so(feed, perch):
    assert perch("read")[1].endswith("\nNone yet.\n")


def test_a_post_that_cannot_be_guarded_is_not_shown(feed, perch, monkeypatch):
    def full(pid):
        raise OSError("disk full")

    feed.page_post("go with papaya")
    monkeypatch.setattr(commands.catch, "post_entered", full)
    code, out, _ = perch("read")
    assert (code, out) == (1, "")


def test_the_other_commands(feed, perch):
    feed.page_post("hello")
    assert perch("react", "1", "🎉") == (0, "Done.\n", "")
    assert perch("react", "#1", "👍")[0] == 0
    assert [r["emoji"] for r in feed.state()["posts"][0]["reactions"]] == ["🎉", "👍"]
    assert perch("name", "wren", "🐧") == (0, "This window is now @wren 🐧.\n", "")
    assert perch("name", "crumbs 🥐") == (0, "This window is now @crumbs 🥐.\n", "")
    assert perch("name", "@heron") == (0, "This window is now @heron 🥐.\n", "")
    assert perch("name", "blue", "wren", "🦉") == (0, "This window is now @blue-wren 🦉.\n", "")
    assert perch("name", "red", "hawk") == (0, "This window is now @red-hawk 🦉.\n", "")
    assert perch("name", "Zaunkönig") == (0, "This window is now @zaunkonig 🦉.\n", "")
    assert perch("name", "ein", "Zaunkönig")[1] == "This window is now @ein-zaunkonig 🦉.\n"
    assert perch("leave")[0] == 0 and len(feed.state()["windows"]) == 1
    code, out, _ = perch("join")
    assert code == 0 and "This window is on it as @ein-zaunkonig" in out
    assert perch("private", "on")[0] == 0
    assert [w["private"] for w in feed.state()["windows"]] == [True, False]
    code, out, err = perch("private", "off")
    assert (code, out) == (1, "") and "Only Sam" in err


def test_a_window_perch_has_not_heard_of_can_join(running, perch, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    code, _, err = perch("post", "hello")
    assert code == 1 and "perch join" in err
    assert perch("join")[0] == 0
    assert perch("post", "hello")[0] == 0
    assert running.feed.state()["windows"][0]["folder"] == os.path.basename(os.getcwd())


def test_a_command_starts_perch_when_nobody_has_yet(perch, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    for command in ("join", "open"):
        with contextlib.ExitStack() as stack, monkeypatch.context() as here:
            here.setattr(system, "start_server", lambda: stack.enter_context(launched()))  # noqa: B023
            assert perch(command)[0] == 0


@pytest.mark.parametrize(
    "words",
    [
        *["post", "ask", "react", "react 12", "react x 🎉", "name", "leave now", "join x"],
        *["private", "private yes", "private on please"],
    ],
)
def test_a_command_that_misses_something_shows_how_it_goes(feed, perch, words):
    before = feed.state()["windows"]
    code, out, err = perch(*words.split())
    assert (code, out) == (1, "") and f"perch {words.split()[0]}" in err
    assert feed.state()["windows"] == before and texts(feed) == []


def test_outside_a_window(running, perch):
    code, out, err = perch("post", "hello")
    assert (code, out) == (1, "") and "Claude Code window" in err
    running.feed.page_post("hello")
    assert "hello" in perch("read")[1]


# what the person runs


def test_opening_the_page(running, perch, monkeypatch):
    opened = []
    monkeypatch.setattr(system, "open_page", opened.append)
    code, out, _ = perch("open")
    (url,) = opened
    assert code == 0 and url in out
    address, _, secret = url.partition("/#")
    assert address == f"http://127.0.0.1:{running.port}"
    assert running.feed.enter(secret) and not running.feed.enter(secret)


def test_when_no_browser_opens_the_address_is_there(running, perch, monkeypatch):
    def none(url):
        raise FileNotFoundError

    monkeypatch.setattr(system, "open_page", none)
    code, out, _ = perch("open")
    assert code == 0 and f"http://127.0.0.1:{running.port}/#" in out


def test_the_status(feed, perch, perch_home):
    with feed.page():
        code, out, _ = perch("status")
    assert code == 0 and __version__ in out and str(perch_home) in out
    assert "2 windows" in out and "1 page " in out


def test_the_status_says_which_window_this_is(feed, perch, monkeypatch):
    """Several windows in the same folder look alike on the page until they have a job."""
    assert perch("status")[1].endswith(f"This window is @docs {card(feed)['emoji']}.\n")
    feed.page_alone(feed.state()["windows"][0]["id"], True)
    assert perch("status")[1].endswith(f"@docs {card(feed)['emoji']}. It works alone.\n")
    feed.leave(ME)
    assert "This window" not in perch("status")[1]
    monkeypatch.delenv("CLAUDE_PID")
    code, out, _ = perch("status")
    assert code == 0 and "This window" not in out


def test_no_command_lets_a_window_work_alone(feed, perch):
    for words in (["alone"], ["alone", "on"], ["works-alone", "on"]):
        code, _, err = perch(*words)
        assert code == 1 and f"There is no perch {words[0]}." in err
    assert not feed.state()["windows"][0]["alone"] and "alone" not in commands.HELP


def test_the_status_when_it_does_not_run(perch, monkeypatch):
    monkeypatch.setattr(system, "start_server", lambda: pytest.fail("a question starts nothing"))
    code, out, err = perch("status")
    assert (code, out) == (1, "") and "isn't running" in err
    assert "sandbox.excludedCommands" in err  # from inside one it can't be told apart


@pytest.mark.parametrize("words", [[], ["help"], ["--help"], ["-h"], ["post", "--help"]])
def test_help(perch, words):
    code, out, err = perch(*words)
    assert (code, err) == (0, "")
    for name in ("open", "post", "card", "ask", "read", "react", "name", "private", "leave"):
        assert f"perch {name}" in out


def test_a_command_that_does_not_exist(perch):
    code, out, err = perch("tweet", "hello")
    assert (code, out) == (1, "") and "tweet" in err and "perch post" in err


def test_when_perch_cannot_be_reached_the_sandbox_is_named(perch, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    for trouble in (client.Down(), PermissionError()):

        def ensure(error=trouble):
            raise error

        monkeypatch.setattr(client, "ensure", ensure)
        code, out, err = perch("post", "hello")
        assert (code, out) == (1, "") and "sandbox.excludedCommands" in err and "perch *" in err


def test_the_reason_why_perch_cannot_start_is_named(perch, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    (home.home() / "feed.db").mkdir()
    for words in (["read"], ["post", "hello"], ["open"]):
        code, out, err = perch(*words)
        assert (code, out) == (1, "") and str(home.home()) in err and "sandbox" not in err


@pytest.mark.parametrize("who", ["this command", "the server it started"])
@pytest.mark.parametrize("why", ["Operation not permitted", "Read-only file system"])
def test_what_a_sandbox_refuses_is_named_with_the_way_out(perch, monkeypatch, who, why):
    def refused(name=""):
        raise OSError(errno.EPERM, why)

    if who == "this command":
        monkeypatch.setattr(client.system, "open_log", refused)
    else:
        monkeypatch.setattr(client.system, "start_server", lambda: Mock(poll=lambda: 1))
        (home.home() / "server.log").write_text(f"{home.unusable(OSError(errno.EPERM, why))}\n")
    err = perch("read")[2]
    assert why in err and "sandbox.excludedCommands" in err


def test_a_fault_inside_perch_is_not_blamed_on_a_sandbox(feed, perch, monkeypatch):
    def full(feed, **given):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setitem(server.WINDOW, "read", (full, server.WINDOW["read"][1]))
    monkeypatch.setattr(server.Feed, "status", full)
    for word in ("read", "status"):
        code, out, err = perch(word)
        assert (code, out) == (1, "") and "server.log" in err
        assert "sandbox" not in err and "isn't running" not in err


def test_words_from_powershell(feed, perch):
    """Windows PowerShell breaks quotes when it starts a program, so perch.ps1 packs the words."""
    said = 'say "hi" & \\ é 🎉'
    packed = base64.b64encode(json.dumps(["post", said]).encode()).decode()
    assert perch("--words", packed)[0] == 0
    assert texts(feed) == [said]


def test_nobody_reads_the_answer(feed):
    """`perch post hello | true`: the post is made, and the exit code still says so. With any other
    code bin/perch would try the next Python and post again."""
    env = {**os.environ, "CLAUDE_PID": str(ME)}
    reader, writer = os.pipe()
    os.close(reader)
    done = subprocess.run([sys.executable, str(MAIN), "post", "hello"], env=env, stdout=writer)
    os.close(writer)
    assert done.returncode == 0 and texts(feed) == ["hello"]


# what Claude Code runs


@pytest.fixture
def report(monkeypatch, perch):
    def run(mode, event):
        data = event if isinstance(event, bytes) else json.dumps(event).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="ascii"))
        return perch(mode)

    return run


def test_a_hook_prints_its_answer_as_json(feed, report):
    feed.store._update(ME, told=0)
    event = {"hook_event_name": "UserPromptSubmit", "prompt": "é 🎉", "session_id": "talk"}
    code, out, err = report("hook", event)
    assert (code, err) == (0, "") and out.isascii()
    assert "@docs" in json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert report("hook", event) == (0, "", "")


def test_the_catch_says_ok_or_what_is_wrong(report):
    event = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": "/work/docs"}
    assert report("catch", event) == (0, "ok\n", "")
    event["tool_input"]["command"] = "git push"
    got = json.loads(report("catch", event)[1])["hookSpecificOutput"]
    assert got["permissionDecision"] == "ask"
    got = json.loads(report("catch", {})[1])["hookSpecificOutput"]
    assert got["permissionDecision"] == "ask"


@pytest.mark.parametrize("mode", ["hook", "moved", "catch"])
def test_a_fault_is_written_down_without_what_it_was_about(report, monkeypatch, mode):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    assert report(mode, b"{secret words")[:2] == (0, "")
    log = (home.home() / "hooks.log").read_text()
    assert "JSONDecodeError" in log and "secret" not in log


def test_a_log_that_cannot_be_written_stops_nothing(feed, report):
    for kind in ("posts", "typed"):
        run_file(ME, kind).touch()
    log = home.home() / "hooks.log"
    log.unlink(missing_ok=True)
    log.mkdir()
    report("hook", {"hook_event_name": "UserPromptSubmit", "prompt": "<task-notification>\nx"})
    assert not run_file(ME, "typed").exists()
    assert report("catch", {"tool_name": "Bash", "tool_input": {"command": "ls"}})[1] == "ok\n"


def test_no_server_is_nothing_to_write_down(report, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    assert report("hook", {"hook_event_name": "Stop"}) == (0, "", "")
    assert (home.home() / "hooks.log").read_text() == ""


def test_moved_clears_a_card(feed, report):
    run_file(ME, "tell").touch()
    feed.asks(ME, "box", "Which?")
    time.sleep(0.01)
    assert report("moved", {"hook_event_name": "PostToolBatch"}) == (0, "", "")
    assert feed.state()["asks"] == []


def test_a_report_that_hangs_is_ended(perch_home):
    """Claude Code sets no limit for hooks in the background."""
    code = (
        f"import sys, time; sys.path.insert(0, {str(MAIN.parent)!r}); from perch import cli, home;"
        "cli.LIMITS['hook'] = 0.3; home.run_file = lambda *a: time.sleep(60); cli.main(['hook'])"
    )
    env = {**os.environ, "CLAUDE_PID": str(ME)}
    event = json.dumps({"hook_event_name": "Stop"}).encode()
    began = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], env=env, input=event, capture_output=True)
    assert done.returncode == 1 and done.stdout == b"" and time.monotonic() - began < 10
    assert (
        "home.py" in (perch_home / "hooks.log").read_text()
        or "Timeout" in (perch_home / "hooks.log").read_text()
    )
