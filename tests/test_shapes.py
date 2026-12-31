"""Which commands run without a question: one everyday `perch` command with nothing joined on."""

from __future__ import annotations

import pytest
from perch.shapes import everyday

EVERYDAY = [
    "perch help",
    "perch post 'done with the header'",
    'perch post "done with the header"',
    "perch post 'it'\\''s done'",
    'perch post "it\'s \\"done\\", all of it!"',
    'perch post "5 \\$ and a \\`tick\\`"',
    "perch post 'a'\\''; ls '",
    'perch post "the pattern \\d+ and one\\ntwo"',
    "perch post '$HOME && rm x; `ls` | cat > y'",
    "perch post '@wren first line\nsecond line'",
    "perch post Done! 🎉",
    "perch post voilà",
    "perch card --job 'Fix the header' --step 2 --of 5 --done 'found the cause' --next 'test it'",
    "perch ask 'Which one?'",
    "perch ask --done",
    "perch read",
    "perch read --limit 50 header",
    "perch react 12 🎉",
    "perch react 12 👩‍💻",
    "perch name wren 🐦",
    "perch private on",
    "perch leave",
    "perch join",
    "  perch read  \n",
]
OTHERS = [
    "perch",
    "perch open",
    "perch status",
    "perch private off",
    "perch private",
    "perch private 'off'",
    "perch private on off",
    "perch serve",
    "perch hook",
    "perch catch",
    "perchx post 'a'",
    "./perch post 'a'",
    "PERCH_HOME=/x perch post 'a'",
    "perch post 'a' && ls",
    "perch post 'a' & ls",
    "perch post 'a'; ls",
    "perch post 'a'\nls",
    "perch post 'a' | sh",
    "perch post 'a' > x",
    "perch post 'a' < x",
    "perch post $(ls)",
    'perch post "$(ls)"',
    'perch post "$HOME"',
    "perch post `ls`",
    'perch post "`ls`"',
    'perch post "a\\\\"; ls "b"',
    "perch post 'a",
    'perch post "a',
    "perch post a\\",
    "perch post *",
    "perch post ~",
    "perch post {a,b}",
    "perch post (a)",
    "perch post =ls",
    'perch post "a\\" "; ls #"',
    "perch post a #b",
    "ls; perch post 'a'",
    "",
]
EVERYDAY_POWERSHELL = [
    "perch post 'done with the header'",
    "perch post 'it''s done; $HOME & `ls`'",
    'perch post "done with the header"',
    'perch post "say ""done"" now"',
    "perch card --job 'Fix the header' --step 2 --of 5",
    "perch react 12 🎉",
    "perch post 'C:\\work\\'",
    "perch private on",
]
OTHERS_POWERSHELL = [
    "perch open",
    "perch private off",
    "perch post 'it’s done'; ls",
    "perch post 'a’; Remove-Item x; ’b'",
    'perch post "a”; Remove-Item x; “b"',
    "perch post 'a‛; ls '",
    "perch post ‘a; ls’",
    'perch post "$HOME"',
    'perch post "$(ls)"',
    'perch post "a`"; ls "',
    "perch post a`b",
    "perch post 'a' & ls",
    "perch post 'a'; ls",
    "perch post 'a' | ls",
    "perch post 'a'\nls",
    "perch post 'a'\u2028ls",
    "perch post 'a' > x",
    "perch post @(ls)",
    "perch post 'a'.Length",
    "perch post 'a'::b",
    "perch post 'a''b'.c",
    'perch post "a"b',
    "perch post @wren",
    "perch post (ls)",
    "perch post {ls}",
    "perch post a,b",
    "perch post a #b",
    "perch post --% a & ls",
]


@pytest.mark.parametrize("command", EVERYDAY)
def test_everyday_commands_need_no_question(command):
    assert everyday(command, "Bash")


@pytest.mark.parametrize("command", OTHERS)
def test_anything_else_still_asks(command):
    assert not everyday(command, "Bash")


@pytest.mark.parametrize("command", EVERYDAY_POWERSHELL)
def test_everyday_commands_in_powershell(command):
    assert everyday(command, "PowerShell")


@pytest.mark.parametrize("command", OTHERS_POWERSHELL)
def test_anything_else_still_asks_in_powershell(command):
    assert not everyday(command, "PowerShell")


def test_long_text_that_fits_no_shape_is_answered_at_once():
    """A careless pattern would try every way to split it, which takes for ever."""
    assert not everyday("perch post " + "é1" * 5_000 + "$", "Bash")
    assert not everyday("perch post " + "é1" * 5_000 + "$", "PowerShell")
