"""The files through which Claude Code finds Perch: what they start, when, and for how long."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from perch import __version__, catch, cli, hooks, server, words
from test_git_bash import git_bash

PLUGIN = server.HERE.parent
REPO = PLUGIN.parent
HOOKS = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
ALL = [
    (event, group.get("matcher"), hook)
    for event, groups in HOOKS.items()
    for group in groups
    for hook in group["hooks"]
]
LINE = (
    'set "\\"; exit # PowerShell stops here"; '
    'p="${CLAUDE_PLUGIN_ROOT}/bin/perch"; [ ! -x "$p" ] || exec "$p" '
)
# On Windows only those that come with git: the bash.exe of Windows itself starts a Linux.
WHERE = os.path.dirname(git_bash()) if os.name == "nt" else None
SHELLS = [
    [path, *more]
    for name, *more in (("sh",), ("dash",), ("bash",), ("ksh",), ("zsh", "--emulate", "sh"))
    if (path := shutil.which(name, path=WHERE))
]
POWERSHELLS = [path for name in ("pwsh", "powershell") if (path := shutil.which(name))]


def runs(hook):
    """Which part of Perch a hook starts."""
    assert hook["type"] == "command" and hook["command"].startswith(LINE)
    return hook["command"][len(LINE) :]


def hooks_of(event, tool=None):
    """What Claude Code runs then. It reads a matcher as a list of names, or as a pattern when there
    is anything in it but letters, digits, _, -, spaces, commas and |."""
    for name, matcher, hook in ALL:
        if name != event:
            continue
        if matcher is None or tool is None:
            yield hook
        elif re.fullmatch(r"[\w\-, |]*", matcher):
            if tool in re.split(r"\s*[|,]\s*", matcher):
                yield hook
        elif re.search(matcher, tool):
            yield hook


# the hooks


def test_perch_hears_of_everything_it_knows():
    assert set(HOOKS) == {*hooks._TURNS, *hooks._STEPS, "PreSkillShellCommand"}
    for event, _, hook in ALL:
        assert runs(hook) in cli.LIMITS, event


def test_a_window_waits_only_where_an_answer_or_the_order_matters():
    waits = {(event, runs(hook)) for event, _, hook in ALL if not hook.get("async")}
    assert waits == {
        *((event, "hook") for event in (*hooks._TURNS, "PreToolUse", "PermissionDenied")),
        *((event, "catch") for event in ("PreToolUse", "PreSkillShellCommand")),
    }


def test_claude_code_waits_longer_than_a_slow_shell_and_perch_take():
    """Perch ends by itself first, so it can still say that it couldn't check a command. But on
    some computers Git Bash alone needs up to a minute to start, says Claude Code's changelog."""
    for event, _, hook in ALL:
        if not hook.get("async"):
            assert 60 + cli.LIMITS[runs(hook)] < hook["timeout"] <= 120, event


CHECKED = """Bash PowerShell Monitor Artifact CodeHost RemoteTrigger ShareOnboardingGuide
ExitWorktree mcp__mail__send_message mcp__plugin_a_b__delete""".split()


@pytest.mark.parametrize("tool", CHECKED)
def test_the_catch_sees_every_tool_it_knows(tool):
    (hook,) = [hook for hook in hooks_of("PreToolUse", tool) if runs(hook) == "catch"]
    assert hook["onFailure"] == "block"


def test_the_catch_knows_no_other_tool():
    named = re.findall(r'"(\w+)"', re.search(r"def reason\(.*?\n\n\n", SOURCE, re.S)[0])
    tools = {name for name in named if name[0].isupper() and name != "SQL"}
    assert tools == {tool for tool in CHECKED if "__" not in tool} | {"Write", "Edit"}


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_the_catch_sees_what_is_written_into_perchs_own_folder(tool):
    """And no other file: that would hold up a window at every edit."""
    (hook,) = hooks_of("PreToolUse", tool)
    assert runs(hook) == "catch" and hook["onFailure"] == "block"
    assert hook["if"] == f"{tool}(~/.perch/**)"


SOURCE = Path(catch.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize("tool", ["Read", "WebFetch", "BashOutput", "MyBash", "Agent"])
def test_other_tools_are_not_held_up(tool):
    assert list(hooks_of("PreToolUse", tool)) == []


def test_commands_that_a_skill_runs_by_itself_are_checked():
    for tool in ("Bash", "PowerShell"):
        (hook,) = hooks_of("PreSkillShellCommand", tool)
        assert runs(hook) == "catch" and hook["onFailure"] == "block"


def test_only_perch_commands_can_get_a_yes_from_perch():
    for tool in ("Bash", "PowerShell"):
        (hook,) = [hook for hook in hooks_of("PreToolUse", tool) if runs(hook) == "hook"]
        assert hook["if"] == f"{tool}(perch *)"
    (hook,) = hooks_of("PreToolUse", "AskUserQuestion")
    assert runs(hook) == "hook" and "if" not in hook


def test_a_failure_of_the_rest_stops_nothing():
    for event, _, hook in ALL:
        if runs(hook) != "catch" and event in ("PreToolUse", "PermissionRequest"):
            assert hook.get("onFailure", "continue") == "continue"


@pytest.mark.parametrize(
    "kind, seen",
    [
        *[("permission_prompt", True), ("elicitation_dialog", True)],
        *[("elicitation_url_dialog", True), ("quota_auto_resume_stale", True)],
        *[("idle_prompt", False), ("auth_success", False)],
    ],
)
def test_only_notices_that_wait_for_the_person_open_a_card(kind, seen):
    assert bool(list(hooks_of("Notification", kind))) == seen


# the line that starts them


@pytest.fixture
def place(tmp_path):
    """A plugin folder with a name that has everything in it that trips up shells."""
    folder = tmp_path / "it's a [very] & odd; place"
    (folder / "bin").mkdir(parents=True)
    file = folder / "bin/perch"
    file.write_bytes(b'#!/bin/sh\nprintf "%s|" "$#" "$@"; cat\n')
    file.chmod(0o755)
    return folder


def start(shell, folder):
    """As Claude Code does it: the folder is put in first, and on Windows with / in it."""
    line = f"{LINE}catch".replace("${CLAUDE_PLUGIN_ROOT}", str(folder).replace("\\", "/"))
    done = subprocess.run([*shell, line], input=b"given", capture_output=True)
    return done.returncode, done.stdout, done.stderr


@pytest.mark.skipif(not SHELLS, reason="needs a shell")
@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: Path(s[0]).name)
def test_the_line_starts_perch_in_every_shell(place, shell):
    assert start([*shell, "-c"], place) == (0, b"1|catch|given", b"")


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: Path(s[0]).name)
def test_when_the_plugin_is_gone_nothing_is_blocked(tmp_path, shell):
    assert start([*shell, "-c"], tmp_path / "gone") == (0, b"", b"")


@pytest.mark.skipif(not POWERSHELLS, reason="needs PowerShell")
@pytest.mark.parametrize("shell", POWERSHELLS, ids=lambda s: Path(str(s)).stem)
def test_in_powershell_the_line_ends_quietly(place, shell):
    """Windows without Git Bash runs it there. Perch doesn't work then, but nothing is blocked."""
    assert start([shell, "-NoProfile", "-NonInteractive", "-Command"], place) == (0, b"", b"")


# the helper


def test_the_helper_is_known_by_its_command():
    """So it isn't counted as something that still runs in a window."""
    (one,) = json.loads((PLUGIN / "monitors/monitors.json").read_text(encoding="utf-8"))
    assert set(one) == {"name", "command", "description"}  # anything else stops the whole plugin
    assert one["command"] == 'exec "${CLAUDE_PLUGIN_ROOT}/bin/perch" listen'
    assert hooks._HELPER.search(one["command"])


# /perch:team


def test_only_a_person_can_set_up_a_team():
    skill = (PLUGIN / "skills/team/SKILL.md").read_text(encoding="utf-8")
    assert "\ndisable-model-invocation: true\n" in skill.split("---")[1]
    assert "`${CLAUDE_SKILL_DIR}/COMPANION-WINDOWS.md`" in skill


def test_the_guide_for_teams_knows_the_limits():
    guide = (PLUGIN / "skills/team/COMPANION-WINDOWS.md").read_text(encoding="utf-8")
    assert f"Perch cuts that after {words.NAME_MAX} characters" in guide
    assert f"A post holds {words.POST_MAX} characters" in guide


# the plugin itself


def test_the_names_and_versions_agree():
    plugin = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    market = json.loads((REPO / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    (entry,) = market["plugins"]
    assert plugin["name"] == entry["name"] == market["name"] == "perch"
    assert (REPO / entry["source"]).resolve() == PLUGIN and "version" not in entry
    assert plugin["version"] == __version__
    assert plugin["description"] == entry["description"] == market["description"]
    assert plugin["network"] == {"hosts": ["127.0.0.1"]}


def test_claude_code_has_to_be_new_enough_for_every_event():
    """An older one complains about an event it doesn't know, or loads none of the hooks."""
    newest = {"PreSkillShellCommand": 332, "Interrupt": 335}  # 2.1.…, from its changelog
    plugin = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    assert newest.keys() <= HOOKS.keys()
    assert plugin["engines"] == {"claude-code": f">=2.1.{max(newest.values())}"}


@pytest.mark.skipif(not (REPO / ".git").exists(), reason="needs the repository")
def test_what_has_to_be_a_program_is_one_for_git_too():
    listed = ["git", "-C", str(REPO), "ls-files", "-s", "plugin/bin/perch"]
    assert subprocess.run(listed, capture_output=True, check=True).stdout.startswith(b"100755 ")


def test_every_color_of_the_page_has_a_dark_one():
    """The checks in a browser see only what they open. This sees every color there is."""
    css = (PLUGIN / "perch/web/style.css").read_text(encoding="utf-8")
    color = r"#[0-9a-f]{3,8}\b|\brgb\("
    light, dark = (
        set(re.findall(rf"(--[\w-]+): (?:{color})", block))
        for block in re.findall(r":root \{(.*?)\}", css, re.DOTALL)
    )
    assert light == dark and len(light) > 10
    rest = re.sub(r":root \{.*?\}", "", css, flags=re.DOTALL)
    rest = re.sub(r"^\.\w+ \{ --c: .*\}$", "", rest, flags=re.MULTILINE)  # the circles, mixed anew
    assert set(re.findall(color, rest)) == {"#fff"}  # on --fill, on --notice, in a circle


def test_no_file_has_windows_line_ends():
    """Git Bash can't read a script that has them, so .gitattributes keeps them out."""
    for file in PLUGIN.rglob("*"):
        if file.is_file() and "__pycache__" not in file.parts:
            assert b"\r" not in file.read_bytes(), file
