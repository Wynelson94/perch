"""What stands under "Needs you", when it goes away again, and what a resting window shows."""

from __future__ import annotations

import os

import pytest
from perch import rules
from perch.feed import Feed
from perch.store import Refused, Store

ME = os.getpid()
SUB = "a1b2c3"  # a subagent


@pytest.fixture
def feed(tmp_path, clock):
    store = Store(tmp_path / "feed.db", now=clock)
    store.owner = "Sam"
    feed = Feed(store)
    feed.start(ME, "session", "/work/docs", "docs")
    return feed


def turn(feed, typed=False, at=None):
    return feed.turn(ME, "session", None, at=at, typed=typed)


def cards(feed):
    return [(ask["kind"], ask["text"]) for ask in feed.state()["asks"]]


def window(feed):
    return feed.state()["windows"][0]


@pytest.mark.parametrize("kind", ["box", "plan", "permission"])
def test_a_card_goes_when_its_window_goes_on(feed, clock, kind):
    feed.asks(ME, kind, "Which?")
    assert cards(feed) == [(kind, "Which?")] and window(feed)["state"] == "waiting"
    clock.tick(1)
    feed.moved(ME)
    assert cards(feed) == []


def test_a_subagent_and_its_window_clear_only_their_own_cards(feed, clock):
    feed.asks(ME, "permission", "one")
    feed.asks(ME, "permission", "two", agent=SUB)
    assert cards(feed) == [("permission", "one"), ("permission", "two")]
    clock.tick(1)
    feed.moved(ME, agent=SUB)
    assert cards(feed) == [("permission", "one")]
    clock.tick(1)
    feed.asks(ME, "permission", "three", agent=SUB)
    clock.tick(1)
    feed.moved(ME)
    assert cards(feed) == [("permission", "three")]


def test_a_window_that_goes_on_after_its_turn_ended_is_working_again(feed, clock):
    """Another plugin can send Claude back to work just when it wants to stop."""
    turn(feed)
    clock.tick(5)
    feed.rest(ME)
    clock.tick(1)
    feed.moved(ME)  # Esc in the middle of a command: this one belongs to the turn that ended
    assert window(feed)["state"] == "idle"
    clock.tick(5)
    feed.moved(ME, agent=SUB)  # a subagent in the background
    assert window(feed)["state"] == "idle"
    feed.moved(ME, at=clock() - 6)  # a report from before the end that took its time
    assert window(feed)["state"] == "idle"
    feed.moved(ME)
    assert window(feed)["state"] == "working"


def test_a_subagent_in_the_background_still_waits_when_its_window_rests(feed, clock):
    turn(feed)
    feed.asks(ME, "permission", "two", agent=SUB)
    clock.tick(1)
    feed.rest(ME, running=1)
    clock.tick(1)
    turn(feed, typed=True)
    assert cards(feed) == [("permission", "two")]


def test_who_presses_esc_has_seen_every_question(feed, clock):
    feed.asks(ME, "box", "one")
    feed.asks(ME, "permission", "two", agent=SUB)
    before = clock()
    clock.tick(1)
    feed.rest(ME, interrupted=True)
    assert cards(feed) == []
    feed.asks(ME, "permission", "two", at=before, agent=SUB)  # this report was slower
    assert cards(feed) == []
    clock.tick(1)
    feed.asks(ME, "permission", "three", agent=SUB)
    assert cards(feed) == [("permission", "three")]


def test_a_subagent_that_was_stopped_asks_nothing_any_more(feed, clock):
    """Claude Code can stop them all without a report about each. The end of a turn says whether
    any is left."""
    feed.asks(ME, "permission", "two", agent=SUB)
    clock.tick(1)
    feed.rest(ME)  # nobody knows
    assert cards(feed) == [("permission", "two")]
    clock.tick(1)
    feed.rest(ME, alone=True)
    assert cards(feed) == []


def test_a_slow_report_of_an_older_question_does_not_replace_the_newer_one(feed, clock):
    times = [clock(), clock() + 1, clock() + 2]
    clock.tick(3)
    feed.asks(ME, "permission", "two", at=times[2])
    card = feed.state()["asks"][0]["id"]
    feed.asks(ME, "permission", "one", at=times[0])
    feed.moved(ME, at=times[1])  # its answer
    assert cards(feed) == [("permission", "two")]
    feed.asks(ME, "permission", "two", at=times[2])  # the same report again
    assert feed.state()["asks"][0]["id"] == card  # so there is no second alert
    feed.asks(ME, "permission", "sub", at=times[0], agent=SUB)
    feed.asks(ME, "box", "Which?", at=times[2])
    assert len(cards(feed)) == 3


def test_a_window_can_ask_again_at_the_same_moment(feed):
    feed.ask(ME, "Merge it?")
    feed.ask(ME, "Or wait?")
    assert cards(feed) == [("ask", "Or wait?")]


def test_an_answer_that_is_reported_late_does_not_undo_a_later_one(feed, clock):
    times = [clock(), clock() + 1, clock() + 2]
    clock.tick(3)
    feed.moved(ME, at=times[2])
    feed.moved(ME, at=times[0])
    feed.asks(ME, "box", "Which?", at=times[1])
    assert cards(feed) == []


def test_what_the_owner_cleared_on_the_page_stays_away(feed, clock):
    feed.asks(ME, "permission", "two", agent=SUB)
    before = clock()
    clock.tick(1)
    feed.page_clear(feed.state()["asks"][0]["id"])
    feed.asks(ME, "permission", "two", at=before, agent=SUB)
    assert cards(feed) == []


def test_what_is_typed_there_answers_a_question_without_a_box(feed, clock):
    feed.ask(ME, "Merge it?")
    clock.tick(1)
    turn(feed)  # another window's post may have started this one
    assert cards(feed) == [("ask", "Merge it?")]
    clock.tick(1)
    turn(feed, typed=True)
    assert cards(feed) == []


@pytest.mark.parametrize(("source", "left"), [("clear", 0), ("compact", 2)])
def test_a_new_chat_in_a_window_has_no_open_questions(feed, clock, source, left):
    feed.ask(ME, "Merge it?")
    feed.rest(ME, error="Overloaded")
    clock.tick(1)
    feed.start(ME, "session-2", "/work/docs", "docs", source)
    assert len(cards(feed)) == left


def test_a_window_that_hit_a_wall_says_so_until_it_goes_on(feed, clock):
    turn(feed)
    clock.tick(1)
    feed.asks(ME, "box", "Which?")
    clock.tick(1)
    feed.rest(ME, error="You've hit your usage limit")
    assert cards(feed) == [("stopped", "Stopped: You've hit your usage limit")]
    assert window(feed)["state"] == "waiting"
    clock.tick(1)
    turn(feed)
    assert cards(feed) == [] and window(feed)["state"] == "working"


def test_a_window_that_went_on_by_itself_is_not_stopped(feed, clock):
    feed.rest(ME, error="You've hit your usage limit")
    clock.tick(1)
    feed.rest(ME, at=clock() - 2)  # from before
    assert cards(feed) == [("stopped", "Stopped: You've hit your usage limit")]
    feed.rest(ME)
    assert cards(feed) == []


def test_an_error_from_the_turn_before_is_no_news(feed, clock):
    before = clock()
    clock.tick(1)
    turn(feed)
    clock.tick(1)
    feed.rest(ME, at=before, error="Overloaded")
    assert cards(feed) == [] and window(feed)["state"] == "working"


def test_what_still_runs_shows_while_the_window_rests(feed, clock):
    turn(feed)
    assert window(feed)["running"] == 0
    clock.tick(1)
    feed.rest(ME, running=2)
    assert window(feed)["running"] == 2
    clock.tick(1)
    turn(feed)
    assert window(feed)["running"] == 0
    clock.tick(1)
    feed.rest(ME)
    assert window(feed)["running"] == 0


def test_nothing_runs_any_more_in_a_window_that_was_closed(feed, clock):
    feed.rest(ME, running=2)
    feed.end(ME)
    clock.tick(60)
    feed.start(ME, "session", "/work/docs", "docs", "resume")
    assert window(feed)["running"] == 0


def test_a_window_that_waits_for_an_answer_is_not_overdue(feed, clock):
    turn(feed)
    clock.tick(20 * 60)
    assert window(feed)["stale_minutes"] == 20
    feed.asks(ME, "box", "Which?")
    assert window(feed)["state"] == "waiting" and window(feed)["stale_minutes"] is None


# Claude Code's own notice comes about six seconds after a prompt, and says less


def test_a_notice_opens_a_card_only_when_nothing_else_did(feed, clock):
    feed.asks(ME, "box", "Which color?")
    clock.tick(6)
    feed.asks(ME, "permission", "Claude needs your permission", late=True)
    assert cards(feed) == [("box", "Which color?")]
    feed.moved(ME)
    clock.tick(6)
    feed.asks(ME, "permission", "Claude needs your permission", late=True)
    assert cards(feed) == [("permission", "Claude needs your permission")]


def test_an_open_question_from_before_does_not_hide_a_prompt(feed):
    feed.ask(ME, "Merge it?")
    feed.asks(ME, "permission", "Claude needs your permission", late=True)
    assert [kind for kind, _ in cards(feed)] == ["ask", "permission"]


@pytest.mark.parametrize("agent", ["", SUB])
@pytest.mark.parametrize("apart", [-0.3, 0.3])
def test_a_notice_does_not_bring_back_a_prompt_that_was_just_answered(feed, clock, agent, apart):
    feed.asks(ME, "permission", "Wants to run: make", agent=agent)
    clock.tick(6)
    answered = clock()
    clock.tick(1)
    feed.moved(ME, at=answered, agent=agent)
    late = {"at": answered + apart, "late": True}
    feed.asks(ME, "permission", "Claude needs your permission", **late)
    assert cards(feed) == []


# whether posts reach a window by themselves


def test_the_page_knows_a_window_that_gets_posts_only_when_someone_types(feed):
    feed._born -= 60
    assert window(feed)["posts"] == "always"  # its helper may still be starting
    feed._joined[ME] -= 60
    assert window(feed)["posts"] == "typing"
    feed.listen(ME, "session", "/work", 1.0, wait=0)
    assert window(feed)["posts"] == "always"


@pytest.mark.parametrize("helper", [True, False])
def test_a_window_whose_hooks_say_nothing_gets_no_posts(feed, clock, helper):
    feed.listen(ME, "session", "/work", 1.0, wait=0)
    feed.page_post("@docs wake up")
    assert feed.listen(ME, "session", "/work", 1.0, wait=0)["lines"]
    assert window(feed)["posts"] == "always"  # the hook has a moment
    clock.tick(60)
    if not helper:
        feed._helpers.clear()
        feed._born -= 60
        feed._joined[ME] -= 60
    assert window(feed)["posts"] == "never"
    turn(feed)
    assert window(feed)["posts"] == ("always" if helper else "typing")


def test_any_report_shows_that_the_hooks_work(feed, clock):
    """A post can wake a window just when someone types there. Then the report of what they typed
    is older than the wake-up."""
    typed = clock()
    clock.tick(0.1)
    feed.page_post("@docs hello")
    assert feed.listen(ME, "session", "/work", 1.0, wait=0)["lines"]
    turn(feed, typed=True, at=typed)
    clock.tick(60)
    assert window(feed)["posts"] == "always" and window(feed)["state"] == "working"
    feed.page_post("@docs more")
    assert feed.listen(ME, "session", "/work", 1.0, wait=0)["lines"]


def test_only_a_window_with_its_hooks_can_read_the_feed(feed):
    """The safety catch is one of them, and reading brings post text into the chat."""
    assert "docs" in feed.read(ME)["text"]
    feed.listen(ME + 1, "other", "/work", 1.0, wait=0)  # a helper, and no hook so far
    with pytest.raises(Refused, match="hooks"):
        feed.read(ME + 1)
    with pytest.raises(Refused, match="isn't on the feed"):
        feed.read(ME + 2)
    feed.turn(ME + 1, "other", None)
    assert "docs" in feed.read(ME + 1)["text"]
    assert "docs" in feed.read()["text"]  # a person, in a terminal of their own


def test_the_rules_and_a_heap_of_posts_fit_into_what_a_hook_may_say(feed):
    other = ME + 1
    feed.listen(other, "other", "/work", 1.0, wait=0)
    feed._helpers.clear()  # as the sweep does
    name = feed.state()["windows"][1]["name"]
    for _ in range(30):
        feed.page_post(f"@{name} " + "x" * 480)
    got = feed.turn(other, "other", None)
    assert got["rules"] == rules.text("Sam", name, feed.state()["windows"][1]["emoji"], named=False)
    assert 5_000 < len("\n".join([got["rules"], *got["lines"]])) < 9_500
