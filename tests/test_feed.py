from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from perch import home
from perch.feed import Feed
from perch.store import Refused, Store

ME = os.getpid()


@pytest.fixture
def feed(tmp_path, clock):
    store = Store(tmp_path / "feed.db", now=clock)
    store.owner = "Sam"
    return Feed(store)


def start(feed, pid=ME, title=None, source="startup"):
    return feed.start(pid, f"session-{pid}", f"/work/folder{pid}", title, source)


def listen(feed, pid=ME, started=1.0, wait=0.0):
    return feed.listen(pid, f"session-{pid}", f"/work/folder{pid}", started, wait=wait)


def names(feed):
    return [w["name"] for w in feed.state()["windows"]]


def test_no_test_can_reach_the_real_data_folder(monkeypatch):
    monkeypatch.undo()  # as it is after a test has ended
    assert home.home() != Path.home() / ".perch"


def test_starting_gives_the_house_rules(feed):
    got = start(feed, title="docs")
    assert "@docs" in got["rules"] and "Sam" in got["rules"]
    assert feed.turn(ME, "session", None) == {}


def test_a_window_that_joined_late_gets_the_rules_once(feed):
    assert listen(feed) == {}
    assert "perch post" in feed.turn(ME, "session", None)["rules"]
    assert feed.turn(ME, "session", None) == {}


def test_after_clear_the_rules_are_given_again(feed):
    start(feed, title="docs")
    assert "@docs" in start(feed, source="clear")["rules"]


def test_the_person_is_told_how_to_open_the_page_only_when_it_is_closed(feed):
    assert "perch open" in start(feed)["note"]
    with feed.page():
        assert "note" not in start(feed)


def test_waiting_posts_come_with_the_prompt_only_when_no_helper_listens(feed):
    start(feed, title="docs")
    feed.page_post("@docs one")
    assert feed.turn(ME, "session", None)["lines"] == ["Sam, on the Perch page: @docs one"]
    listen(feed)
    feed.page_post("@docs two")
    assert feed.turn(ME, "session", None) == {}
    assert listen(feed) == {"lines": ["Sam, on the Perch page: @docs two"]}


def test_a_waiting_helper_gets_a_post_at_once(feed):
    start(feed, title="docs")
    got = []
    helper = threading.Thread(target=lambda: got.append((listen(feed, wait=5), time.monotonic())))
    helper.start()
    time.sleep(0.1)
    posted = time.monotonic()
    feed.page_post("@docs hello")
    helper.join(5)
    ((reply, arrived),) = got
    assert reply["lines"] and arrived - posted < 0.5


def test_the_newer_of_two_helpers_gets_the_posts(feed):
    start(feed, title="docs")
    old = []
    helper = threading.Thread(target=lambda: old.append(listen(feed, started=1.0, wait=5)))
    helper.start()
    time.sleep(0.1)
    assert listen(feed, started=2.0) == {}
    helper.join(5)
    assert old == [{"quiet": True}]
    feed.page_post("@docs hello")
    assert listen(feed, started=1.0) == {"quiet": True}
    assert "lines" in listen(feed, started=2.0)


def test_a_helper_that_is_gone_does_not_swallow_a_post(feed):
    start(feed, title="docs")
    feed.page_post("@docs hello")
    assert feed.listen(ME, "s", "/w", 1.0, wait=0, gone=lambda: True) == {}
    assert "lines" in listen(feed)


def test_a_window_that_ended_is_not_brought_back_by_its_helper(feed):
    start(feed)
    feed.end(ME)
    assert listen(feed) == {} and names(feed) == []
    start(feed, title="docs")
    assert names(feed) == ["docs"]


def test_state_follows_the_turns(feed, clock):
    start(feed, title="docs")
    feed.turn(ME, "session", None)
    assert feed.state()["windows"][0]["state"] == "working"
    clock.tick(1)
    feed.asks(ME, "box", "Which color?")
    feed.asks(ME, "ask", "Which size?")
    clock.tick(1)
    feed.rest(ME)
    (left,) = feed.state()["asks"]
    assert left["kind"] == "ask"
    feed.store.clear_ask(left["id"])
    assert feed.state()["windows"][0]["state"] == "idle"


def test_a_new_title_follows_the_window(feed):
    start(feed, title="docs")
    feed.turn(ME, "session", "release notes")
    assert names(feed) == ["release-notes"]


def test_the_sweep_closes_windows_that_are_gone_and_tidies_their_files(feed, dead_pid):
    start(feed, title="docs")
    start(feed, pid=dead_pid, title="gone")
    for pid in (ME, dead_pid):
        home.run_file(pid, "catch").touch()
    feed.sweep()
    assert names(feed) == ["docs"]
    assert home.run_file(ME, "catch").exists() and not home.run_file(dead_pid, "catch").exists()


def test_alone_only_without_windows_and_pages(feed):
    assert feed.alone_for() >= 0
    start(feed)
    feed.sweep()
    time.sleep(0.02)
    feed.sweep()
    assert feed.alone_for() < 0.02
    feed.end(ME)
    with feed.page():
        time.sleep(0.02)
        feed.sweep()
        assert feed.alone_for() < 0.02
    time.sleep(0.03)
    feed.sweep()
    assert feed.alone_for() > 0.02


def test_reading_shows_who_is_here_and_the_latest_posts(feed, clock):
    start(feed, title="docs")
    start(feed, pid=ME + 1, title="tests")
    feed.card(ME, job="Write the guide", step=2, total=5)
    feed.post(ME, "outline done 🎉")
    clock.tick(300)
    text = feed.read(ME + 1)["text"]
    assert "@docs" in text and "Write the guide" in text and "step 2 of 5" in text
    assert "#1" in text and "outline done 🎉" in text and "5 min ago" in text
    assert "outline" not in feed.read(ME + 1, query="nothing like this")["text"]


def test_private_windows_stay_private_in_reading_too(feed):
    start(feed, title="docs")
    feed.card(ME, job="Client work")
    feed.private(ME, True)
    assert "Client" not in feed.read(ME)["text"]
    with pytest.raises(Refused):
        feed.post(ME, "hi")


def test_posting_says_who_gets_it(feed):
    start(feed, title="docs")
    start(feed, pid=ME + 1, title="tests")
    assert feed.post(ME, "done")["text"] == "Posted (#1)."
    assert feed.post(ME, "@tests done")["text"] == "Posted (#2) to @tests."
    for _ in range(5):
        feed.post(ME, "@tests done")
    assert "on hold" in feed.post(ME, "@tests done")["text"]


def test_leaving_and_joining_again(feed):
    start(feed, title="docs")
    feed.leave(ME)
    assert names(feed) == [] and listen(feed) == {}
    feed.join(ME, "session", "/work")
    assert names(feed) == ["docs"]


def test_a_one_time_code(feed, monkeypatch):
    code = feed.code()["code"]
    assert feed.enter(code) and not feed.enter(code) and not feed.enter("") and not feed.enter("x")
    code = feed.code()["code"]
    real = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real() + 61)
    assert not feed.enter(code)
