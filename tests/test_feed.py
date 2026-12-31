from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from perch import catch, home, rules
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


def listen(feed, pid=ME, started=1.0, wait=0.0, got=None):
    return feed.listen(pid, f"session-{pid}", f"/work/folder{pid}", started, got, wait=wait)


def names(feed):
    return [w["name"] for w in feed.state()["windows"]]


def test_no_test_can_reach_the_real_data_folder(monkeypatch):
    monkeypatch.undo()  # as it is after a test has ended
    assert home.home() != Path.home() / ".perch"


def test_starting_gives_the_house_rules(feed):
    got = start(feed, title="docs")
    assert "@docs" in got["rules"] and "Sam" in got["rules"]
    assert feed.turn(ME, "session", None) == {}


@pytest.mark.parametrize("name", ["Sam", None])
def test_a_window_knows_that_the_owner_is_its_own_user(name):
    """Otherwise a small model takes "Sam" for a stranger: 2 of 8 acted on a first post, not 7."""
    told = " ".join(rules.text(name, "docs", "🐦").split())
    assert "that your user installed on this computer" in told
    assert f'"{name or "The owner"}, on the Perch page:" means your user typed it there' in told
    assert ("On it they go by Sam." in told) == bool(name) and "None" not in told


def test_a_window_that_joined_late_gets_the_rules_once(feed):
    assert listen(feed) == {}
    assert "perch post" in feed.turn(ME, "session", None)["rules"]
    assert feed.turn(ME, "session", None) == {}


def test_after_clear_the_rules_are_given_again(feed):
    start(feed, title="docs")
    assert "@docs" in start(feed, source="clear")["rules"]


def test_the_owner_lets_a_window_work_alone(feed):
    start(feed, title="docs")
    (window,) = feed.state()["windows"]
    assert window["alone"] is False and feed.turn(ME, "session", None) == {}
    feed.page_alone(window["id"], True)
    assert catch.works_alone(ME) and feed.state()["windows"][0]["alone"] is True
    told = feed.turn(ME, "session", None)["rules"]  # it hears of it with its next prompt
    assert told == rules.text("Sam", "docs", window["emoji"], alone=True)
    assert feed.turn(ME, "session", None) == {}
    assert start(feed, source="clear")["rules"] == told
    feed.page_alone(window["id"], False)
    assert not catch.works_alone(ME) and feed.state()["windows"][0]["alone"] is False
    assert feed.turn(ME, "session", None)["rules"] == rules.text("Sam", "docs", window["emoji"])


def test_a_private_window_shows_that_it_works_alone(feed):
    start(feed, title="docs")
    feed.private(ME, True)
    feed.page_alone(feed.state()["windows"][0]["id"], True)
    assert feed.state()["windows"][0]["alone"] is True


@pytest.mark.parametrize("gone", ["closed", "left", "never there"])
def test_only_a_window_on_the_page_can_work_alone(feed, gone):
    start(feed, title="docs")
    number = feed.state()["windows"][0]["id"] + (gone == "never there")
    if gone == "closed":
        feed.end(ME)
    elif gone == "left":
        feed.leave(ME)
    with pytest.raises(Refused, match="no longer on the page"):
        feed.page_alone(number, True)
    assert not catch.works_alone(ME)


def test_a_window_that_leaves_the_page_does_not_go_on_working_alone(feed):
    """Nobody would see it there, and nobody could switch it off."""
    start(feed, title="docs")
    feed.page_alone(feed.state()["windows"][0]["id"], True)
    feed.leave(ME)
    assert not catch.works_alone(ME)
    told = feed.join(ME, "a", "/work/app")["text"]
    (window,) = feed.state()["windows"]
    assert window["alone"] is False and told == rules.text("Sam", "docs", window["emoji"])


def test_what_the_rules_say_about_working_alone():
    """Only that part differs. The rest was measured in real windows, word for word."""
    usual, alone = (rules.text("Sam", "docs", "🐦", alone=on).split("\n") for on in (False, True))
    differ = [(a, b) for a, b in zip(usual, alone) if a != b]
    assert len(usual) == len(alone) and len(differ) == 1
    before, now = differ[0]
    assert "deleting still needs Sam to type it" in before and "Works alone" not in before
    assert 'Sam has turned on "Works alone" for this window' in now
    assert "sending, publishing or deploying" in now and "deleting" not in now


def test_windows_hear_that_the_person_has_another_name(feed):
    """Posts are signed with it. A window that knows only the old one can't tell who that is."""
    start(feed, title="docs")
    feed.page_owner("Sam")  # as before
    assert feed.turn(ME, "session", None) == {}
    feed.page_owner("Alex")
    assert '"Alex, on the Perch page:"' in feed.turn(ME, "session", None)["rules"]
    assert feed.turn(ME, "session", None) == {}


def test_a_window_names_itself_unless_someone_did(feed):
    own = "until it has named itself"
    got = start(feed)
    assert own in got["rules"] and "until it picks a name" in got["note"]
    feed.name(ME, "crumbs", "🥐")
    got = start(feed, source="clear")
    assert "as @crumbs 🥐." in got["rules"] and "this window is @crumbs 🥐." in got["note"]
    assert own not in got["rules"] and own not in start(feed, 2, "docs")["rules"]


def test_a_window_is_asked_for_its_name_once_it_knows_its_job(feed):
    """The rules alone made one of six real windows pick one. Asked like this, all six did, and
    each of them right away."""
    start(feed)
    said = feed.card(ME, job="Fix the header", step=1, total=3)["text"]
    assert "What would this window like to be called? `perch name WORD EMOJI`" in said
    assert feed.card(ME, step=2)["text"] == "Card updated."  # not each time
    assert "called?" not in feed.card(ME, step=3)["text"]  # there it's asked something else
    said = feed.card(ME, job="Bake bread", step=1, total=1)["text"]
    assert "called?" in said and "how did it go?" not in said  # one question at a time
    feed.name(ME, "crumbs", "🥐")
    assert feed.card(ME, job="Bake more bread")["text"] == "Card updated."


def test_at_the_last_step_a_window_is_asked_how_it_went(feed, clock):
    """Some say so when that step begins, others when it's over."""
    start(feed, title="docs")
    feed.card(ME, job="Fix the header", step=1, total=3)
    said = feed.card(ME, step=3, done="it was the font")["text"]
    assert said == (
        "Card updated. That's the last step. Once it's done: how did it go? "
        "`perch post 'text'` tells the others."
    )
    assert feed.card(ME, step=3, done="it was the font, really")["text"] == "Card updated."
    feed.post(ME, "The font was the culprit 🕵️")
    assert feed.card(ME, job="Next one", step=1, total=1)["text"] == "Card updated."  # just told
    clock.tick(11 * 60)
    assert "how did it go?" in feed.card(ME, job="Another", step=1, total=1)["text"]
    feed.private(ME, True)
    assert feed.card(ME, job="Private", step=1, total=1)["text"] == "Card updated."


def test_the_person_reads_which_window_this_is(feed):
    """And how to open the page, when it isn't open."""
    assert "perch open" in start(feed)["note"]
    with feed.page():
        note = start(feed, title="docs")["note"]
        assert note == f"Perch: this window is @docs {feed.state()['windows'][0]['emoji']}."
    assert "note" not in start(feed, source="compact")  # in the middle of work


def test_waiting_posts_come_with_the_prompt_only_when_no_helper_listens(feed):
    start(feed, title="docs")
    feed.page_post("@docs one")
    assert feed.turn(ME, "session", None)["lines"] == ["Sam, on the Perch page: @docs one"]
    feed.rest(ME)
    listen(feed)
    feed.page_post("@docs two")
    assert feed.turn(ME, "session", None) == {}
    assert listen(feed)["lines"] == ["Sam, on the Perch page: @docs two"]


@pytest.mark.parametrize("sign", ["asks", "moved", "rest"])
def test_posts_that_came_with_a_prompt_count_once_the_turn_goes_on(feed, clock, sign):
    """Esc while the hook runs puts the prompt back into the box, and what the hook said is gone."""
    start(feed, title="docs")
    feed.page_post("@docs one")
    before = clock()
    clock.tick(1)
    assert feed.turn(ME, "session", None)["lines"]
    feed.moved(ME, at=before)  # a report from the turn before, late
    feed.moved(ME, agent="a1")  # a subagent goes on by itself
    feed.asks(ME, "permission", "May I?", agent="a1")
    clock.tick(1)
    assert feed.turn(ME, "session", None)["lines"]  # typed again after Esc
    clock.tick(1)
    if sign == "asks":
        feed.asks(ME, "box", "Which?")
    elif sign == "moved":
        feed.moved(ME)
    else:
        feed.rest(ME)
    assert feed.turn(ME, "session", None) == {}


def test_posts_that_came_with_an_interrupted_prompt_come_again(feed, clock):
    """Nobody can tell whether Claude saw them. Twice is better than never."""
    start(feed, title="docs")
    feed.page_post("@docs one")
    lines = feed.turn(ME, "session", None)["lines"]
    clock.tick(1)
    feed.rest(ME, interrupted=True)
    assert feed.turn(ME, "session", None)["lines"] == lines


def test_a_notice_does_not_say_that_the_prompt_arrived(feed, clock):
    """It can be about a subagent, while Esc has put the prompt back into the box."""
    start(feed, title="docs")
    feed.page_post("@docs one")
    lines = feed.turn(ME, "session", None)["lines"]
    clock.tick(1)
    feed.asks(ME, "permission", "Claude needs your permission", late=True)
    assert feed.turn(ME, "session", None)["lines"] == lines


@pytest.mark.parametrize("report", ["asks", "moved", "rest", "alone"])
def test_posts_that_came_with_a_prompt_do_not_come_again_once_claude_went_on(feed, clock, report):
    start(feed, title="docs")
    feed.page_post("@docs one")
    assert feed.turn(ME, "session", None)["lines"]
    clock.tick(1)
    if report == "asks":
        feed.asks(ME, "box", "Which?")
    elif report == "moved":
        feed.moved(ME)
    else:
        feed.rest(ME, alone=report == "alone")
    assert "lines" not in feed.turn(ME, "session", None)


@pytest.mark.parametrize("seconds, state, left", [(1, "waiting", 1), (5, "working", 0)])
def test_a_step_right_after_the_end_of_a_turn_still_belongs_to_it(
    feed, clock, seconds, state, left
):
    start(feed)
    feed.turn(ME, "session", None)
    feed.asks(ME, "blocked", "Auto mode said no.")
    clock.tick(1)
    feed.rest(ME)
    clock.tick(seconds)
    feed.moved(ME)
    now = feed.state()
    assert now["windows"][0]["state"] == state and len(now["asks"]) == left


def test_what_somebody_has_allowed_counts_even_if_it_is_reported_last(feed, clock):
    """Reports can arrive out of order: here the end of the turn comes before its only step."""
    start(feed)
    feed.turn(ME, "session", None)
    feed.asks(ME, "blocked", "Auto mode said no.")
    clock.tick(1)
    feed.rest(ME)
    assert feed.state()["asks"]
    clock.tick(60)
    allowed = clock()
    clock.tick(10)
    feed.rest(ME)
    feed.moved(ME, at=allowed)
    window = feed.state()["windows"][0]
    assert feed.state()["asks"] == [] and window["state"] == "idle"


def test_a_post_counts_only_once_the_helper_has_printed_it(feed):
    start(feed, title="docs")
    feed.page_post("@docs one")
    lost = listen(feed, started=1.0)  # stopped before it could print this
    assert lost["lines"]
    again = listen(feed, started=2.0)
    assert again["lines"] == lost["lines"] and again["batch"] != lost["batch"]
    assert listen(feed, started=1.0, got=lost["batch"]) == {"quiet": True}  # not that batch
    again = listen(feed, started=2.0)
    assert again["lines"] == lost["lines"]
    assert listen(feed, started=2.0, got=again["batch"]) == {}
    assert listen(feed, started=3.0) == {}


def test_a_printed_post_is_not_repeated_after_a_restart(tmp_path, feed, clock):
    start(feed, title="docs")
    feed.page_post("@docs one")
    batch = listen(feed)["batch"]
    feed.store.close()
    after = Feed(Store(tmp_path / "feed.db", now=clock))
    assert listen(after, got=batch) == {}


@pytest.mark.parametrize("way", ["helper", "prompt"])
def test_a_post_on_its_way_when_the_server_stopped_is_offered_again(tmp_path, feed, clock, way):
    start(feed, title="docs")
    feed.page_post("@docs one")
    hand = {"helper": listen, "prompt": lambda feed: feed.turn(ME, "session", None)}[way]
    lines = hand(feed)["lines"]
    feed.store.close()
    after = Feed(Store(tmp_path / "feed.db", now=clock))
    assert hand(after)["lines"] == lines


def test_a_first_prompt_and_a_helper_that_is_just_starting_bring_a_post_once(feed, clock):
    start(feed, title="docs")
    feed.page_post("@docs one")
    assert feed.turn(ME, "session", None)["lines"]
    assert listen(feed) == {}
    clock.tick(1)
    feed.turn(ME, "session", None)  # but when that prompt went back into the box
    assert listen(feed)["lines"]


def test_a_heap_of_posts_comes_in_portions(feed):
    """Claude Code puts long hook output into a file and shows only the beginning."""
    start(feed, title="docs")
    for n in range(30):
        feed.page_post(f"@docs {n} " + "x" * 480)
    seen = []
    while lines := feed.turn(ME, "session", None).get("lines"):
        assert sum(len(line) + 1 for line in lines) <= 7_000
        seen += [line for line in lines if not line.startswith("…")]
        feed.rest(ME)
    assert [int(line.split("@docs ")[1].split()[0]) for line in seen] == list(range(30))


def test_no_posts_for_a_window_whose_hooks_do_not_answer(feed):
    """The safety catch is one of the hooks. Without them a post must not arrive."""
    listen(feed)  # its helper runs, but no hook has said anything yet
    name = names(feed)[0]
    feed.page_post(f"@{name} hello")
    assert "lines" not in listen(feed)
    feed.turn(ME, "session", None)
    got = listen(feed)
    assert got["lines"]
    feed.rest(ME)
    feed.page_post(f"@{name} wake up")
    got = listen(feed, got=got["batch"])
    assert got["lines"]
    feed.page_post(f"@{name} and this")  # nothing was heard since the wake-up
    assert "lines" not in listen(feed, got=got["batch"])
    feed.turn(ME, "session", None)
    assert listen(feed)["lines"] == [f"Sam, on the Perch page: @{name} and this"]


def test_a_post_in_a_turn_is_the_last_one_until_the_window_is_heard_from(feed, clock):
    """Hooks can be turned off in the middle of a turn. Then nobody reports its end, and every post
    would come in without the safety catch. With hooks, each post that comes in is reported."""
    start(feed, title="docs")
    feed.turn(ME, "session", None)
    clock.tick(1200)  # it runs something long
    feed.page_post("@docs one")
    got = listen(feed)
    assert got["lines"]
    clock.tick(5)
    feed.page_post("@docs two")
    assert "lines" not in listen(feed, got=got["batch"])
    clock.tick(600)  # and maybe still does
    assert feed.state()["windows"][0]["posts"] == "always"
    clock.tick(600)
    assert feed.state()["windows"][0]["posts"] == "never"
    assert "lines" not in listen(feed)
    feed.turn(ME, "session", None)
    assert listen(feed)["lines"] == ["Sam, on the Perch page, 20 min ago: @docs two"]


def test_a_clock_that_is_set_back_holds_up_no_posts(feed, clock):
    start(feed, title="docs")
    feed.turn(ME, "session", None)
    clock.tick(60)
    feed.page_post("@docs one")
    got = listen(feed)
    clock.tick(-3600)
    feed.turn(ME, "session", None)
    feed.page_post("@docs two")
    assert listen(feed, got=got["batch"])["lines"]


def test_a_post_that_never_arrived_does_not_hold_up_the_next(feed, clock):
    start(feed, title="docs")
    feed.turn(ME, "session", None)
    clock.tick(60)
    feed.page_post("@docs one")
    assert listen(feed)["lines"]
    clock.tick(5)
    assert listen(feed, started=2.0)["lines"]  # its helper ended before it could print them


def test_the_end_of_perch_is_no_change(feed):
    """Otherwise every open page asks for the state at the very moment its port becomes free."""
    start(feed, title="docs")
    ended = []
    waits = [lambda: listen(feed, wait=9), lambda: feed.next_change(feed._rev, 9)]
    threads = [threading.Thread(target=lambda w=w: ended.append(w())) for w in waits]
    for thread in threads:
        thread.start()
    time.sleep(0.1)
    seen = feed._rev
    feed.close()
    for thread in threads:
        thread.join(1)
    assert len(ended) == 2 and seen in ended  # both at once, and with nothing new
    assert feed.next_change(seen, 5) == seen


def test_the_wish_for_alerts_is_remembered(tmp_path, feed):
    """The browser forgets it with every new address, and Perch has one each time it starts."""
    assert not feed.state()["alerts"]
    feed.page_alerts(True)
    feed.store.close()
    after = Feed(Store(tmp_path / "feed.db"))
    assert after.state()["alerts"]
    after.page_alerts(False)
    assert not after.state()["alerts"]


def test_a_call_that_brings_nothing_new_is_no_change(feed):
    start(feed, title="docs")
    listen(feed)
    seen = feed.next_change(-1, 0)
    listen(feed)
    assert feed.next_change(seen, 0) == seen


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
    helper.join(1)
    assert old == [{"quiet": True}]
    feed.page_post("@docs hello")
    assert listen(feed, started=1.0) == {"quiet": True}
    assert "lines" in listen(feed, started=2.0)


def test_a_helper_with_a_clock_ahead_does_not_silence_the_next_one(feed):
    start(feed, title="docs")
    listen(feed, started=time.time() + 9_000)
    time.sleep(0.01)
    assert listen(feed, started=time.time()) == {}


def test_a_window_that_goes_while_its_helper_waits(feed):
    start(feed, title="docs")
    got = []
    helper = threading.Thread(target=lambda: got.append(listen(feed, wait=5)))
    helper.start()
    time.sleep(0.1)
    feed._helpers.clear()  # as the sweep does
    feed._touch()
    helper.join(5)
    assert got == [{"quiet": True}]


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


def test_a_number_that_is_used_again_is_a_new_window(feed, dead_pid, monkeypatch):
    """Also when Perch was started anew and has only heard of the old one that it ended."""
    feed.end(dead_pid)
    feed.sweep()
    monkeypatch.setattr("perch.system.alive", lambda pid: True)
    listen(feed, pid=dead_pid)
    assert len(names(feed)) == 1


@pytest.mark.parametrize("first", ["the hook", "the helper", "a prompt"])
def test_a_crashed_window_gets_its_card_back_when_its_talk_goes_on(feed, dead_pid, first):
    start(feed, pid=dead_pid, title="docs")  # nobody noticed yet that it is gone
    talk = f"session-{dead_pid}", "/work/folder"
    if first == "the hook":
        feed.start(ME, *talk, None, "resume")
    elif first == "the helper":
        feed.listen(ME, *talk, 1.0, wait=0)
    else:
        feed.turn(ME, talk[0], cwd=talk[1])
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


def test_the_name_a_window_picked_goes_on_its_tab(feed):
    start(feed)
    feed.name(ME, "crumbs", "🥐")
    assert feed.turn(ME, "session", None) == {"title": "crumbs"}
    assert feed.turn(ME, "session", "crumbs") == {}
    feed.leave(ME)
    assert feed.turn(ME, "session", None) == {}


def test_a_title_counts_once_the_turn_goes_on(feed, clock):
    """After Esc while the hook runs, the prompt is back in the box and its title is lost."""
    start(feed)
    feed.name(ME, "crumbs")
    feed.turn(ME, "session", None)
    feed.rest(ME)
    before = clock()
    clock.tick(1)
    feed.name(ME, "trail")
    assert feed.turn(ME, "session", "crumbs") == {"title": "trail"}
    feed.rest(ME, at=before)  # that is news of the turn before
    feed.rest(ME, interrupted=True)
    assert feed.turn(ME, "session", "crumbs") == {"title": "trail"}
    feed.rest(ME)
    assert feed.turn(ME, "session", "crumbs") == {}  # so now it is /rename
    assert names(feed) == ["crumbs"]


def test_a_title_that_is_reported_has_arrived(feed):
    """The server can start again before the turn goes on, and then nothing else says so."""
    start(feed)
    feed.name(ME, "crumbs")
    feed.turn(ME, "session", None)
    feed.name(ME, "trail")
    feed.turn(ME, "session", "crumbs")
    feed = Feed(feed.store)
    assert feed.turn(ME, "session", "trail") == {}
    assert feed.turn(ME, "session", "crumbs") == {}  # so this is /rename
    assert names(feed) == ["crumbs"]


def test_the_sweep_closes_windows_that_are_gone_and_tidies_their_files(feed, dead_pid):
    start(feed, title="docs")
    start(feed, pid=dead_pid, title="gone")
    feed.page_post("hello")
    for pid in (ME, dead_pid):
        assert feed.turn(pid, "session", None)["lines"]
        home.run_file(pid, "posts").touch()
    fresh, old = (home.run_file(ME, f"posts.{n}.new") for n in (1, 2))  # half-written
    fresh.touch()
    old.touch()
    os.utime(old, (1, 1))
    feed.sweep()
    assert names(feed) == ["docs"] and set(feed._joined) == set(feed._handed) == {ME}
    assert home.run_file(ME, "posts").exists() and not home.run_file(dead_pid, "posts").exists()
    assert fresh.exists() and not old.exists()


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


def test_an_owner_without_a_name_is_named_properly_in_a_sentence(tmp_path):
    feed = Feed(Store(tmp_path / "feed.db"))
    start(feed, title="docs")
    feed.ask(ME, "Which color?")
    assert "waiting on the owner" in feed.read(ME)["text"]
    with pytest.raises(Refused, match="Only the owner posts"):
        feed.post(ME, "@all hello")
    with pytest.raises(Refused, match="Only the owner can"):
        feed.private(ME, False)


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
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 61)
    assert not feed.enter(code)
