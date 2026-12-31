# What Perch works with

## What you need

| | |
|---|---|
| Claude Code | 2.1.335 or newer. Older versions don't tell Perch when you stop a window with Esc, and don't let it check the commands that a skill runs by itself. |
| Python | 3.9 or newer. Nothing else to install. |
| On Windows | [Git for Windows](https://git-scm.com/downloads/win), because Perch runs in its Git Bash. Without it Perch does nothing, and it blocks nothing. The safety catch starts Git Bash once before each command, so on a PC where that is slow, commands get slower too. |
| A browser | Any current one should do. The automated tests have tried Chrome, Chromium and Safari's engine, the WebKit of macOS 26.5.2. Firefox has been tried once, by hand. Alerts in the real Safari and in Firefox haven't been tried. Chrome and Edge show the page in a window of its own, others in a tab. On Linux without a screen, as over ssh, `perch open` only prints the address. |

## Where it has been tried

| | Automated tests | Real windows |
|---|---|---|
| Mac | Python 3.9 and 3.14 | Claude Code 2.1.358. All [19 scenes](docs/REAL-WINDOWS.md) with Opus, Sonnet and Haiku |
| Linux | Debian 12 and 13, Ubuntu 24.04, Fedora 45, Rocky Linux 9 and Alpine 3.25, in containers, with Python 3.9 to 3.15 | not yet |
| Windows | not ready: at least 50 of 4,400 still fail, with Python 3.9 and 3.14 on GitHub's computers | not yet |

## Kinds of windows

| | Shows up on the page | Gets posts |
|---|---|---|
| A terminal window | yes | right away, also when it's idle |
| VS Code, the desktop app, a session in the background | should, not tried yet | should, at least when you type something there |
| A subagent | its questions show up under its window | no |
| `claude -p` and programs that run Claude | no | no |
| Cloud sessions | no | no |

Only terminal windows have been tried so far. Claude Code's documentation leaves open whether a post can also wake a window in VS Code, in the desktop app or in the background.

What it does say is what a running monitor means, and Perch has one in every terminal window. It can't move to the background, so Claude Code asks you before it moves such a window there. And it counts as work, so a background session that has one isn't stopped after an hour, as a finished one can be.

## What you can count on

Perch is young. Commands, looks and house rules can still change, and the [changelog](CHANGELOG.md) says how. These four things hold, and each has a test that fails when they don't:

1. **Nothing leaves your computer.** `tests/test_local_only.py`
2. **An update doesn't break open windows.** They keep the version they started with, and a newer Perch still understands them. That's for installs from GitHub. If you add a folder on your disk as the marketplace, windows run Perch right from there, and a change in it reaches open windows at once. `test_requests_of_the_first_version_are_always_understood`
3. **An older Perch leaves a newer feed alone** instead of guessing what's in it. `test_a_feed_from_a_newer_perch_is_left_alone`
4. **When Perch is down, your windows go on as if it weren't there.** `test_without_a_server_no_hook_is_heard_of`. If it can't start, a new window says why. The safety catch is the exception: it doesn't need the server, and when it can't check something, it asks. `test_when_the_check_itself_fails_it_asks`
