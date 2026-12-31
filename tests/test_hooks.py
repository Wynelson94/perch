"""What Perch does with each thing Claude Code reports. The events look like the examples in Claude
Code's documentation; a real Perch answers."""

from __future__ import annotations

import os
import time

import pytest
from perch import catch, cli, client, hooks, rules, shapes, store
from perch.home import home, run_file

ME = os.getpid()
SUB = {"agent_id": "a1b2c3", "agent_type": "Explore"}
BASH = {"command": "rm -rf node_modules", "description": "Remove node_modules directory"}
WHICH = {
    "questions": [
        {
            "question": "Which framework?",
            "header": "Framework",
            "options": [{"label": "React"}, {"label": "Vue"}],
            "multiSelect": False,
        }
    ]
}
HELPER = {"id": "b1", "type": "monitor", "status": "running", "description": "Posts"}


def event(name, **more):
    return {
        "session_id": "talk",
        "transcript_path": "/home/sam/.claude/projects/docs/talk.jsonl",
        "cwd": "/work/docs",
        "permission_mode": "default",
        "hook_event_name": name,
        **more,
    }


def prompt(text, **more):
    return hooks.answer(event("UserPromptSubmit", prompt=text, **more))


def begin(source="startup", **more):
    return hooks.answer(event("SessionStart", source=source, session_title="Docs", **more))


def stop(**more):
    more = {"background_tasks": [], "session_crons": [], "last_assistant_message": "Done.", **more}
    return hooks.answer(event("Stop", stop_hook_active=False, **more))


def said(answer, name):
    """The text Claude gets, and that Claude Code would accept the answer."""
    got = answer["hookSpecificOutput"]
    assert got["hookEventName"] == name
    return got["additionalContext"]


@pytest.fixture
def feed(running, monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    running.feed.store.owner = "Sam"
    return running.feed


@pytest.fixture
def helped(feed):
    """A window as it normally is: started, and its helper is listening."""
    begin()
    feed.listen(ME, "talk", "/work/docs", 1.0, wait=0)
    return feed


@pytest.fixture
def nobody(monkeypatch):
    """Any call to the server is a mistake."""
    monkeypatch.setenv("CLAUDE_PID", str(ME))

    def call(*args, **more):
        raise AssertionError(args)

    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr(client, "ensure", call)


def on(kind=None):
    """Whether there is this mark. Without one: whether the safety catch is on."""
    return run_file(ME, kind).exists() if kind else on("posts") and not on("typed")


def cards(feed):
    return [(ask["kind"], ask["text"]) for ask in feed.state()["asks"]]


def window(feed):
    return feed.state()["windows"][0]


# a window starts


def test_a_new_window_gets_the_house_rules(feed):
    answer = begin()
    assert said(answer, "SessionStart") == rules.text("Sam", "docs", window(feed)["emoji"])
    assert "@docs" in answer["systemMessage"] and "perch open" in answer["systemMessage"]
    assert window(feed)["name"] == "docs" and window(feed)["folder"] == "docs"


def test_a_summarized_talk_gets_the_rules_again_and_the_person_no_note(feed):
    begin()
    answer = begin("compact")
    assert said(answer, "SessionStart") and "systemMessage" not in answer


def test_a_window_that_left_the_feed_is_told_nothing(feed):
    begin()
    feed.leave(ME)
    assert begin("compact") is None


@pytest.fixture
def other(tmp_path, monkeypatch):
    """Another program called perch. The plugin's folder comes last on the PATH of a window."""
    program = tmp_path / "programs" / ("perch.bat" if os.name == "nt" else "perch")
    program.parent.mkdir()
    program.write_text("")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    return program


def test_with_another_perch_the_person_is_told_and_the_window_is_not(feed, other):
    """The rules would make it run that program, and nobody knows what "perch post" does there."""
    answer = begin()
    assert str(other) in answer["systemMessage"] and "hookSpecificOutput" not in answer
    assert prompt("hello") is None
    assert window(feed)["name"] == "docs"  # what the hooks report still works


def test_another_version_of_this_perch_is_no_stranger(feed, other):
    own = other.parents[1] / "perch" / "hooks.py"
    own.parent.mkdir()
    own.write_text("")
    assert "perch post" in said(begin(), "SessionStart")


@pytest.mark.parametrize(
    "source, before, after",
    [
        ("startup", True, False),  # what an ended program with this number left behind
        ("clear", True, False),
        ("resume", False, True),
        ("fork", False, True),
        ("compact", True, True),
        ("compact", False, False),
    ],
)
def test_the_catch_when_a_talk_begins(feed, source, before, after):
    if before:
        run_file(ME, "posts").touch()
    begin(source)
    assert on() == on("posts") == after


@pytest.mark.parametrize(
    "source, stays",
    [("startup", False), ("resume", False), ("fork", False), ("clear", True), ("compact", True)],
)
def test_a_window_works_alone_through_a_clear_but_no_other_window_or_talk_does(feed, source, stays):
    catch.set_alone(ME, True)
    begin(source)
    assert catch.works_alone(ME) == stays


def test_the_person_is_told_when_perch_cannot_start(monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    (home() / "feed.db").mkdir()
    answer = begin()
    assert str(home()) in answer["systemMessage"] and "hookSpecificOutput" not in answer
    assert prompt("hello") is None  # once is enough


def test_the_catch_is_set_even_when_perch_cannot_start(monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    monkeypatch.setattr(client.system, "start_server", lambda: None)
    monkeypatch.setattr(hooks, "START_LIMIT", 0.1)
    assert begin("resume") is None
    assert on()


# a prompt


def test_a_typed_prompt_starts_a_turn(helped):
    assert prompt("fix the header") is None
    assert window(helped)["state"] == "working" and on("turn")


def test_the_title_of_the_window_is_kept_up_to_date(helped):
    prompt("hello", session_title="Blue header")
    assert window(helped)["name"] == "blue-header"


def test_claude_code_hears_what_the_window_calls_itself(feed):
    hooks.answer(event("SessionStart", source="startup"))
    feed.name(ME, "crumbs", "🥐")
    assert prompt("hello") == {
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": "crumbs"}
    }
    assert prompt("hello", session_title="crumbs") is None
    feed.page_owner("Alex")  # with the rules, too
    feed.name(ME, "scout")
    answer = prompt("hello", session_title="crumbs")
    assert "Alex" in said(answer, "UserPromptSubmit")
    assert answer["hookSpecificOutput"]["sessionTitle"] == "scout"


@pytest.mark.parametrize(
    "text",
    [
        "fix the header",
        "/deploy staging",
        "",  # a picture alone
        "<ide_opened_file>The user opened a.py</ide_opened_file>\nwhat is this?",
        "<ide_selection>x = 1</ide_selection> what is this?",
        '<pasted_content id="7f">\nsome text\n</pasted_content id="7f">',
        "< 5 of them, please",
        "why did Another Claude session sent a message appear?",
        "put it on the Perch page",
    ],
)
def test_what_a_person_types(helped, text):
    run_file(ME, "posts").touch()
    prompt(text)
    assert not on()


@pytest.mark.parametrize(
    "text",
    [
        "<task-notification>\n<task-id>b5k7</task-id>\n<summary>done</summary>\n"
        "</task-notification>",
        '<cross-session-message from="x">\nhello\n</cross-session-message>',
        '<channel source="chat">\nhello\n</channel>',
        "Another Claude session sent a message:\nhello",
        "[Artifact comment sent to Claude] change the title",
        '[Cross-session idle notice] "trail", which you asked to be notified about, is idle now',
        "[Cross-session delivery notice] your message to trail is waiting for a yes there",
        "  \n<task-notification>\nx",
    ],
)
def test_what_nobody_types(helped, text):
    run_file(ME, "posts").touch()
    prompt(text)
    assert on()


@pytest.mark.parametrize(
    "line",
    [
        "Sam, on the Perch page: go with papaya",
        "Sam, on the Perch page, to every window: lunch",
        "@trail, another Claude window: are you done?",
    ],
)
def test_a_prompt_with_a_post_in_it_puts_the_catch_on(helped, line):
    prompt(
        "<task-notification>\n<task-id>b5</task-id>\n"
        f'<summary>Monitor event: "Posts"</summary>\n<event>{line}</event>\n</task-notification>'
    )
    assert on() and on("posts")
    stop()
    prompt("thanks")  # typed, so it goes off
    assert not on()
    stop()
    prompt(f"what does this mean: {line}")
    assert on()


@pytest.mark.parametrize("hours", [0, 3, 30])
def test_every_label_on_a_post_is_recognised(helped, hours):
    """They are written by the store and recognised in hooks.py."""
    helped.start(1, "other", "/work/trail", "trail")
    helped.page_post("everyone")
    helped.page_post("@docs you")
    helped.post(1, "@docs me")
    helped.store.now = lambda: time.time() + hours * 3600
    helped.store.set_state(ME, "working")
    got = helped.listen(ME, "talk", "/work/docs", 1.0, wait=0)["lines"]
    assert len(got) == 3
    for line in got:
        run_file(ME, "posts").unlink(missing_ok=True)
        prompt(line)
        assert on("posts"), line


def test_a_window_that_joined_late_gets_the_rules_with_the_next_prompt(feed):
    feed.listen(ME, "talk", "/work/docs", 1.0, wait=0)
    assert "Perch is a plugin" in said(prompt("hello"), "UserPromptSubmit")
    assert prompt("hello again") is None


def test_posts_come_with_the_prompt_in_a_window_without_a_helper(feed):
    begin()
    feed.page_post("@docs one")
    feed.page_post("@docs two")
    answer = prompt("hello")
    assert said(answer, "UserPromptSubmit") == (
        "Sam, on the Perch page: @docs one\nSam, on the Perch page: @docs two"
    )
    assert on() and on("posts")  # although the turn was typed


def test_posts_that_came_with_a_prompt_have_arrived_after_one_step(feed):
    """Or each message that someone types while Claude works would bring them again."""
    begin()
    feed.page_post("@docs one")
    assert "one" in said(prompt("hello"), "UserPromptSubmit")
    hooks.answer(event("PostToolBatch", tool_calls=[]))
    assert prompt("and also this") is None
    assert not on("tell")  # the other steps cost nothing


def test_what_comes_with_a_prompt_is_never_too_long(feed, monkeypatch):
    """Claude Code puts more than 10,000 characters into a file, and Claude may not read that."""
    feed.store.owner = "W" * 40
    feed.listen(ME, "talk", "/work/docs", 1.0, wait=0)
    prompt("hello")
    feed.store._update(ME, told=0)
    feed._helpers.clear()
    for _ in range(30):
        feed.page_post("@all " + "🎉" * 480)
    text = said(prompt("hello"), "UserPromptSubmit")
    assert "Perch is a plugin" in text and "🎉" in text
    assert len(text.encode("utf-16-le")) // 2 < 10_000


def test_typing_answers_the_windows_own_question(helped):
    helped.ask(ME, "Papaya or mango?")
    prompt("<task-notification>\nx")
    assert cards(helped) == [("ask", "Papaya or mango?")]
    prompt("papaya")
    assert cards(helped) == []


def test_a_prompt_puts_the_catch_right_before_it_talks_to_the_server(helped, monkeypatch):
    def down(*args, **more):
        raise client.Down

    run_file(ME, "posts").touch()
    monkeypatch.setattr(client, "call", down)
    assert prompt("<task-notification>\nx") is None
    assert on()


# scheduled prompts


def crons(*prompts):
    return [
        {"id": f"c{n}", "schedule": "0 9 * * *", "recurring": True, "prompt": text}
        for n, text in enumerate(prompts)
    ]


LONG = "Check the build and say what is broken. " * 60


@pytest.mark.parametrize(
    "saved, sent, typed",
    [
        ("check the build", "check the build", False),
        ("check the build", "check the build\n", False),
        ("check the build", "check the build, please", True),
        (LONG[:1000] + f"… [+{len(LONG) - 1000} chars]", LONG, False),
        ("<<autonomous-loop-dynamic>>", "Go on with your work.", False),
        ("überprüfe den Bau 🏗️", "überprüfe den Bau 🏗️", False),
        ("🎉 done? " * 111 + "… [+8 chars]", "🎉 done? " * 112, False),  # an emoji counts as two
    ],
)
def test_a_scheduled_prompt_was_not_typed(helped, saved, sent, typed):
    run_file(ME, "posts").touch()
    stop(session_crons=crons("something else", saved))
    prompt(sent)
    assert on() == (not typed)


def test_a_prompt_that_is_no_longer_scheduled_can_be_typed(helped):
    run_file(ME, "posts").touch()
    stop(session_crons=crons("check the build"))
    stop()
    assert not on("crons")
    prompt("check the build")
    assert not on()


def test_no_word_of_a_scheduled_prompt_is_kept(helped):
    stop(session_crons=crons("check the build", "<<autonomous-loop>>"))
    kept = run_file(ME, "crons").read_text()
    assert kept and not any(word in kept for word in ("check", "build", "loop"))


# questions


def test_a_question_box_shows_until_it_is_answered(helped):
    prompt("hello")
    box = {"tool_name": "AskUserQuestion", "tool_input": WHICH, "tool_use_id": "toolu_1"}
    assert hooks.answer(event("PreToolUse", **box)) is None
    assert cards(helped) == [("box", "Which framework?")] and on("tell")
    assert hooks.answer(event("PostToolBatch", tool_calls=[box])) is None
    assert cards(helped) == [] and not on("tell")


def test_a_box_with_more_questions_shows_them_all(helped):
    two = {"questions": [*WHICH["questions"], {"question": "Which color?"}]}
    hooks.answer(event("PreToolUse", tool_name="AskUserQuestion", tool_input=two))
    assert cards(helped) == [("box", "Which framework? / Which color?")]


def test_a_question_that_was_declined_goes_with_the_next_step(helped):
    hooks.answer(event("PreToolUse", tool_name="AskUserQuestion", tool_input=WHICH))
    hooks.answer(event("PostToolBatch", tool_calls=[]))
    assert cards(helped) == []


@pytest.mark.parametrize(
    "tool, given, text",
    [
        ("Bash", BASH, "Wants to run: rm -rf node_modules"),
        ("PowerShell", {"command": "Remove-Item x"}, "Wants to run: Remove-Item x"),
        ("Monitor", {"command": "tail -f x.log"}, "Wants to run: tail -f x.log"),
        ("Edit", {"file_path": "/work/docs/src/app.py"}, "Wants to edit: src/app.py"),
        ("Write", {"file_path": "/etc/hosts", "content": "x"}, "Wants to edit: /etc/hosts"),
        ("Write", {"file_path": "/work/docs2/x"}, "Wants to edit: /work/docs2/x"),
        ("Edit", {"file_path": "/work/docs\\src\\a.py"}, "Wants to edit: src\\a.py"),
        ("NotebookEdit", {"notebook_path": "/work/docs/a.ipynb"}, "Wants to edit: a.ipynb"),
        ("Read", {"file_path": "/etc/hosts"}, "Wants to read: /etc/hosts"),
        ("WebFetch", {"url": "https://example.com/x"}, "Wants to open: https://example.com/x"),
        ("mcp__mail__send_message", {"to": "x"}, "Wants to use: send message (mail)"),
        ("Skill", {"skill": "deploy"}, "Wants to use: Skill"),
        ("Skill", None, "Wants to use: Skill"),
    ],
)
def test_a_permission_prompt_says_what_it_is_about(helped, tool, given, text):
    assert hooks.answer(event("PermissionRequest", tool_name=tool, tool_input=given)) is None
    assert cards(helped) == [("permission", text)] and on("tell")


@pytest.mark.parametrize(
    "plan, text",
    [
        ("## Refactor auth\n1. Extract the check", "Has a plan ready: Refactor auth"),
        ("\n\nFirst this, then that.\nThe rest", "Has a plan ready: First this, then that."),
        ("## Context:\nThe page is slow.\n\n## Plan\n1. x", "Has a plan ready: The page is slow."),
        ("**Context:** The page is slow.\n**Plan**", "Has a plan ready: The page is slow."),
        ("# Plan: Refactor **auth**", "Has a plan ready: Refactor auth"),
        ("Rewrite the business plan", "Has a plan ready: Rewrite the business plan"),
        (
            "**Plan**\n- Plan the party in my_file.py",
            "Has a plan ready: Plan the party in my_file.py",
        ),
        ("", "Has a plan ready."),
        (None, "Has a plan ready."),
    ],
)
def test_a_plan_waits_for_a_yes(helped, plan, text):
    given = {"plan": plan, "planFilePath": "/x/plan.md"}
    hooks.answer(event("PermissionRequest", tool_name="ExitPlanMode", tool_input=given))
    assert cards(helped) == [("plan", text)]


def test_a_question_box_does_not_show_twice(helped, monkeypatch):
    """Claude Code also asks for permission to use it."""
    hooks.answer(event("PermissionRequest", tool_name="AskUserQuestion", tool_input=WHICH))
    assert cards(helped) == [] and not on("tell")


def test_where_nobody_is_ever_asked_there_is_no_card(helped):
    asked = event("PermissionRequest", tool_name="Bash", tool_input=BASH)
    hooks.answer({**asked, "permission_mode": "dontAsk"})
    assert cards(helped) == []


def test_a_key_in_a_command_is_not_shown(helped):
    given = {"command": "curl -H 'x: sk-" + "ant-api03-" + "a1B2" * 12 + "' https://example.com"}
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=given))
    ((kind, text),) = cards(helped)
    assert kind == "permission" and "Not shown" in text and "a1B2" not in text


def test_a_very_long_command_still_shows(helped):
    given = {"command": "echo " + "é" * 100_000}
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=given))
    assert cards(helped)[0][1].startswith("Wants to run: echo é")


def test_a_subagents_question_goes_when_that_subagent_goes_on(helped):
    prompt("hello")
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **SUB))
    hooks.answer(event("PostToolBatch", tool_calls=[]))
    assert len(cards(helped)) == 1
    hooks.answer(event("PostToolBatch", tool_calls=[], agent_id="someone-else"))
    assert len(cards(helped)) == 1
    hooks.answer(event("PostToolBatch", tool_calls=[], **SUB))
    assert cards(helped) == []
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **SUB))
    assert len(cards(helped)) == 1
    hooks.answer(event("SubagentStop", **SUB))
    assert cards(helped) == []


def test_the_mark_of_a_subagent_is_a_safe_file_name(helped):
    asked = event("PermissionRequest", tool_name="Bash", tool_input=BASH, agent_id="../a:b*c")
    hooks.answer(asked)
    assert [file.name for file in run_file(ME, "x").parent.glob("*tell*")] == [f"{ME}.tell.abc"]
    hooks.answer(event("PostToolBatch", tool_calls=[], agent_id="../a:b*c"))
    assert cards(helped) == [] and not list(run_file(ME, "x").parent.glob("*tell*"))


# Claude Code's own notices


@pytest.mark.parametrize("kind", ["permission_prompt", "elicitation_dialog"])
def test_a_notice_opens_a_card_when_there_is_none(helped, kind):
    hooks.answer(event("Notification", message="Claude needs your input", notification_type=kind))
    assert [text for _, text in cards(helped)] == ["Claude needs your input"]
    hooks.answer(event("PostToolBatch", tool_calls=[]))
    assert cards(helped) == []


def test_a_notice_does_not_replace_the_better_text(helped):
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH))
    notice = {"message": "Claude needs your permission", "notification_type": "permission_prompt"}
    hooks.answer(event("Notification", **notice))
    assert cards(helped) == [("permission", "Wants to run: rm -rf node_modules")]


# auto mode says no


POSTED = """<task-notification>
<summary>Monitor event: "Perch posts"</summary>
<event>Sam, on the Perch page: @docs go with papaya</event>
</task-notification>"""
RUN_ANYWAY = [("blocked", "Auto mode said no. Still wants to run: rm -rf node_modules")]


def blocked(call="c1", **more):
    about = {"tool_name": "Bash", "tool_input": BASH, "tool_use_id": call, "reason": "[A rule]"}
    assert hooks.answer(event("PermissionDenied", **about, **more)) is None


def step(*calls, **more):
    done = [{"tool_name": "Bash", "tool_use_id": call} for call in calls]
    hooks.answer(event("PostToolBatch", tool_calls=done, **more))


def test_what_auto_mode_blocked_is_a_card_once_the_turn_is_over(helped):
    """Then Claude Code asks "Run anyway?" in the window, and reports that to nobody."""
    prompt(POSTED)
    blocked()
    step("c1", "c2")  # its own step, with another call beside it
    assert cards(helped) == [] and window(helped)["state"] == "working"
    stop()
    assert cards(helped) == RUN_ANYWAY and window(helped)["state"] == "waiting"


def test_claude_code_only_asks_about_the_last_call_of_a_turn(helped):
    prompt("go on")
    blocked()
    step("c1")
    assert on("blocked")
    step("c2")
    assert not on("blocked")  # the steps after that cost nothing again
    step("c3")
    stop()
    assert cards(helped) == [] and window(helped)["state"] == "idle"
    prompt("go on")
    blocked("c4")
    step("c4")
    step("c5")
    blocked("c6")
    step("c6")
    stop()
    assert cards(helped) == RUN_ANYWAY


def test_a_post_that_joins_the_turn_leaves_that_rule_as_it_is(helped):
    """It comes in as a prompt, too."""
    prompt("go on")
    blocked()
    step("c1")
    prompt(POSTED)
    step("c2")
    stop()
    assert cards(helped) == []
    prompt("go on")
    blocked()
    prompt(POSTED)
    step("c1")
    stop()
    assert cards(helped) == RUN_ANYWAY


def test_auto_mode_and_a_subagent(helped):
    """What it blocks in there is no question of the window, and what a subagent does next
    doesn't take away the window's own."""
    prompt("go on")
    blocked(**SUB)
    stop()
    assert cards(helped) == []
    prompt("go on")
    blocked()
    step("c1")
    step("c2", **SUB)
    hooks.answer(event("SubagentStop"))  # which one isn't said
    assert on("blocked")
    stop()
    assert cards(helped) == RUN_ANYWAY


@pytest.mark.parametrize("post, more", [(POSTED, {}), ("", SUB)])
def test_what_is_allowed_somewhere_else_does_not_answer_it(helped, monkeypatch, post, more):
    """In the turn of a post, or for a helper that still runs in the background."""
    monkeypatch.setattr(store, "A_BREATH", 0)
    prompt("go on")
    blocked()
    step("c1")
    stop()
    if post:
        prompt(post)
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **more))
    step("c2", **more)
    if post:
        stop()
    assert cards(helped) == RUN_ANYWAY and window(helped)["state"] == "waiting"


def test_it_asks_until_someone_types_there(helped):
    """A post, and even other work for it, leaves Claude Code's question where it is."""
    prompt("go on")
    blocked()
    step("c1")
    stop()
    prompt(POSTED)
    step("c2")
    assert cards(helped) == []  # not while it works
    stop()
    assert cards(helped) == RUN_ANYWAY
    prompt("leave it")
    stop()
    assert cards(helped) == [] and window(helped)["state"] == "idle"


def test_once_somebody_has_allowed_it_the_card_is_gone(helped):
    """Claude then makes the call again. Whether that begins with a prompt, nobody says."""
    prompt("go on")
    blocked()
    step("c1")
    stop()
    assert cards(helped) == RUN_ANYWAY
    step("c2")
    assert cards(helped) == []


def test_also_when_a_post_came_in_between(helped, monkeypatch):
    """The window has done a whole turn for it, and the question is still there."""
    monkeypatch.setattr(store, "A_BREATH", 0)
    prompt("go on")
    blocked()
    step("c1")
    stop()
    prompt(POSTED)
    step("c2")
    stop()
    assert cards(helped) == RUN_ANYWAY
    step("c3")
    assert cards(helped) == [] and window(helped)["state"] == "working"
    stop()
    assert cards(helped) == []


def test_what_was_allowed_can_be_blocked_again(helped, monkeypatch):
    monkeypatch.setattr(store, "A_BREATH", 0)
    prompt("go on")
    blocked()
    step("c1")
    stop()
    blocked("c2")
    step("c2")
    assert cards(helped) == [] and window(helped)["state"] == "working"
    stop()
    assert cards(helped) == RUN_ANYWAY


def test_who_has_answered_it_can_put_the_card_away(helped):
    """Nothing is reported when somebody says no there."""
    prompt("go on")
    blocked()
    stop()
    helped.page_clear(helped.state()["asks"][0]["id"])
    assert cards(helped) == [] and window(helped)["state"] == "idle"
    prompt(POSTED)
    stop()
    assert cards(helped) == []


@pytest.mark.parametrize("source, left", [("user", []), ("session", RUN_ANYWAY)])
def test_an_interrupt_after_auto_mode_said_no(helped, source, left):
    prompt("go on")
    blocked()
    hooks.answer(event("Interrupt", source=source, reason="stop"))
    assert cards(helped) == left


def test_a_step_that_perch_missed_is_reported_again_after_a_block(helped, monkeypatch):
    prompt("go on")
    blocked()
    step("c1")
    with monkeypatch.context() as down:

        def call(*args, **more):
            raise client.Down

        down.setattr(client, "call", call)
        step("c2")
    step("c3")
    stop()
    assert cards(helped) == []


# going on


def test_a_step_with_nothing_open_costs_no_call(nobody):
    run_file(ME, "turn").touch()
    for name in ("PostToolBatch", "SubagentStop"):
        assert hooks.answer(event(name)) is None
        assert hooks.answer(event(name, **SUB)) is None
    run_file(ME, "turn").unlink()  # nothing says that a turn is running
    assert hooks.answer(event("PostToolBatch", **SUB)) is None
    with pytest.raises(AssertionError):
        hooks.answer(event("PostToolBatch"))


def test_when_perch_does_not_answer_the_next_step_tries_again(helped, monkeypatch):
    prompt("hello")
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH))
    with monkeypatch.context() as down:

        def call(*args, **more):
            raise client.Down

        down.setattr(client, "call", call)
        hooks.answer(event("PostToolBatch", tool_calls=[]))
    hooks.answer(event("PostToolBatch", tool_calls=[]))
    assert cards(helped) == []


# the end of a turn


AGENT = {"id": "t2", "type": "subagent", "status": "running", "agent_type": "Explore"}


def test_the_end_of_a_turn(helped):
    run_file(ME, "posts").touch()
    prompt("hello")
    helped.ask(ME, "Papaya or mango?")
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH))
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **SUB))
    assert stop(background_tasks=[AGENT]) is None
    assert window(helped)["state"] == "waiting"
    assert cards(helped) == [  # a subagent in the background can still wait for an answer
        ("ask", "Papaya or mango?"),
        ("permission", "Wants to run: rm -rf node_modules"),
    ]
    assert on() and not on("turn") and not on("tell") and on("tell.a1b2c3")


@pytest.mark.parametrize(
    "tasks, left",
    [
        ([], 0),
        ([{"type": "shell", "command": "npm run dev"}, {"type": "monitor"}], 0),
        ([{"type": "MCP task"}, {"type": "cloud session"}], 0),
        ([{"type": "shell"}, AGENT], 1),
        ([{"type": "workflow", "name": "review"}], 1),
        ([{"type": "teammate"}], 1),
        ([{"type": "something new"}], 1),
        (None, 1),  # nobody knows
    ],
)
def test_a_question_of_a_subagent_that_is_gone(helped, tasks, left):
    """Ctrl+X Ctrl+K stops them all, also one that waits for an answer."""
    prompt("hello")
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **SUB))
    stop(background_tasks=tasks)
    assert len(cards(helped)) == left and on("tell.a1b2c3") == bool(left)


def test_what_still_runs_when_a_turn_ends(helped):
    prompt("hello")
    stop(
        background_tasks=[
            {**HELPER, "command": 'exec "/x/perch/0.1.0/bin/perch" listen'},
            {**HELPER, "command": 'exec "C:\\x\\perch\\0.1.0/bin/perch" listen'},
            {"id": "t1", "type": "shell", "status": "running", "command": "npm run dev"},
            {"id": "t2", "type": "subagent", "status": "running", "description": "perch listen"},
            {"id": "t3", "type": "shell", "status": "running", "command": "cat a/perch listen.md"},
            {"id": "t4", "type": "shell", "status": "running", "command": "superperch listen"},
        ],
        session_crons=crons("check the build"),
    )
    assert window(helped)["state"] == "idle" and window(helped)["running"] == 5


def test_an_older_claude_code_may_not_say_what_still_runs(helped):
    prompt("hello")
    hooks.answer(event("Stop", stop_hook_active=False))
    assert window(helped)["state"] == "idle" and window(helped)["running"] == 0


@pytest.mark.parametrize(
    "more, text",
    [
        (
            {
                "error": "rate_limit",
                "error_details": "429 Too Many Requests",
                "last_assistant_message": "API Error: Rate limit reached",
            },
            "Stopped: API Error: Rate limit reached",
        ),
        ({"error": "server_error"}, "Stopped: server_error"),
        ({}, "Stopped: unknown"),
    ],
)
def test_a_turn_that_ends_with_an_error_shows(helped, more, text):
    run_file(ME, "posts").touch()
    prompt("hello")
    hooks.answer(event("StopFailure", **more))
    assert cards(helped) == [("stopped", text)] and on() and not on("turn")
    prompt("go on")
    assert cards(helped) == []


def test_after_a_usage_limit_claude_goes_on_by_itself(helped):
    """At the reset, with a prompt that nobody typed."""
    run_file(ME, "posts").touch()
    helped.ask(ME, "Papaya or mango?")
    hooks.answer(event("StopFailure", error="rate_limit"))
    prompt("Continue from where you left off.")
    assert on() and cards(helped) == [("ask", "Papaya or mango?")]
    stop()
    prompt("thanks")
    assert not on() and cards(helped) == []


def test_who_interrupts_has_seen_the_questions(helped):
    run_file(ME, "posts").touch()
    prompt("hello")
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH))
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **SUB))
    hooks.answer(event("Interrupt", source="user", reason="stop", via="terminal"))
    assert cards(helped) == [] and window(helped)["state"] == "idle"
    assert on() and not on("turn") and not on("tell") and not on("tell.a1b2c3")


@pytest.mark.parametrize("source", ["session", "system"])
def test_an_interrupt_from_elsewhere_leaves_the_question_of_a_subagent(helped, source):
    """Another window or a hook did it, so nobody has looked here."""
    prompt("hello")
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH))
    hooks.answer(event("PermissionRequest", tool_name="Bash", tool_input=BASH, **SUB))
    hooks.answer(event("Interrupt", source=source, reason="stop"))
    assert len(cards(helped)) == 1 and on("tell.a1b2c3") and not on("tell")
    assert not on("turn")


def test_the_catch_goes_on_again_even_when_perch_does_not_answer(monkeypatch):
    monkeypatch.setenv("CLAUDE_PID", str(ME))
    run_file(ME, "posts").touch()
    for name in ("Stop", "StopFailure", "Interrupt"):
        run_file(ME, "typed").touch()
        assert hooks.answer(event(name)) is None
        assert on(), name


# the end of a window


def test_a_closed_window_leaves_the_feed(helped):
    hooks.answer(event("SessionEnd", reason="prompt_input_exit"))
    assert helped.state()["windows"] == []


@pytest.mark.parametrize("reason", ["clear", "resume"])
def test_another_talk_in_the_same_window_is_no_end(nobody, reason):
    hooks.answer(event("SessionEnd", reason=reason))


# the rest


@pytest.mark.parametrize(
    "tool, command, allowed",
    [
        ("Bash", "perch post 'it'\\''s done 🎉'", True),
        ("PowerShell", "perch post 'it''s done'", True),
        ("Bash", "perch open", False),
        ("Bash", "perch post 'x' && rm y", False),
        ("PowerShell", "perch post x; rm y", False),
        ("Monitor", "perch post x", False),
    ],
)
def test_an_everyday_command_needs_no_question(nobody, tool, command, allowed):
    answer = hooks.answer(event("PreToolUse", tool_name=tool, tool_input={"command": command}))
    if not allowed:
        assert answer is None
        return
    assert shapes.everyday(command, tool)
    got = answer["hookSpecificOutput"]
    assert got["hookEventName"] == "PreToolUse" and got["permissionDecision"] == "allow"


def test_a_command_of_another_perch_is_not_an_everyday_one(nobody, other):
    command = {"command": "perch post 'it works'"}
    assert hooks.answer(event("PreToolUse", tool_name="Bash", tool_input=command)) is None


@pytest.mark.parametrize("name", ["SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"])
def test_a_helper_agent_does_not_speak_for_the_window(nobody, name):
    run_file(ME, "posts").touch()
    hooks.answer(event(name, prompt="x", source="startup", reason="other", **SUB))
    assert on("posts") and not on("turn")


@pytest.mark.parametrize("name", ["FileChanged", "", None])
def test_an_event_perch_does_not_know_is_no_fault(nobody, name):
    assert hooks.answer(event(name)) is None


def test_without_a_window_there_is_nothing_to_do(nobody, monkeypatch):
    monkeypatch.delenv("CLAUDE_PID")
    assert begin() is None
    assert hooks.answer(event("PostToolBatch")) is None


@pytest.mark.parametrize("asked, answered, left", [(100.0, 200.0, 0), (200.0, 100.0, 1)])
@pytest.mark.parametrize("first", ["PreToolUse", "PostToolBatch"])
def test_a_report_carries_the_time_it_was_made(helped, monkeypatch, asked, answered, left, first):
    """Those that run in the background can arrive in another order."""
    box = {"tool_name": "AskUserQuestion", "tool_input": WHICH}
    for name in sorted(("PreToolUse", "PostToolBatch"), key=lambda name: name != first):
        at = asked if name == "PreToolUse" else answered
        monkeypatch.setattr(hooks.time, "time", lambda at=at: at)
        hooks.answer(event(name, **box))
    assert len(cards(helped)) == left


def test_a_new_window_never_waits_as_long_as_a_hook_may_take():
    assert hooks.START_LIMIT + 2 < cli.LIMITS["hook"]
