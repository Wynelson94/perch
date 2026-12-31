# What Perch works with

## What you need

| | |
|---|---|
| Claude Code | 2.1.335 or newer. Older versions don't tell Perch when you stop a window with Esc, and don't let it check the commands that a skill runs by itself. |
| Python | 3.9 or newer. Nothing else to install. |
| On Windows | [Git for Windows](https://git-scm.com/downloads/win), because Perch runs in its Git Bash. Without it Perch does nothing, and it blocks nothing. The safety catch starts Git Bash once before each command, so on a PC where that is slow, commands get slower too. |
| A browser | Any current one should do. So far only Chrome has been tried, by the automated tests. Chrome and Edge show the page in a window of its own, others in a tab. |

## Where it has been tried

| | Automated tests | Real windows |
|---|---|---|
| Mac | Python 3.9 and 3.14 | Claude Code 2.1.358, with Opus, Sonnet and Haiku |
| Linux | not yet | not yet |
| Windows | not yet | not yet |

## Kinds of windows

| | Shows up on the page | Gets posts |
|---|---|---|
| A terminal window | yes | right away, also when it's idle |
| VS Code, the desktop app, a session in the background | yes | when you type something there |
| A subagent | its questions show up under its window | no |
| `claude -p` and programs that run Claude | no | no |
| Cloud sessions | no | no |

Only terminal windows have been tried so far. The rest of this table comes from Claude Code's documentation.

## What you can count on

Perch is young. Commands, looks and house rules can still change, and the [changelog](CHANGELOG.md) says how. These four things hold, and each has a test that fails when they don't:

1. **Nothing leaves your computer.** `tests/test_local_only.py`
2. **An update doesn't break open windows.** They keep the version they started with, and a newer Perch still understands them. That's for installs from GitHub. If you add a folder on your disk as the marketplace, windows run Perch right from there, and a change in it reaches open windows at once. `test_requests_of_the_first_version_are_always_understood`
3. **An older Perch leaves a newer feed alone** instead of guessing what's in it. `test_a_feed_from_a_newer_perch_is_left_alone`
4. **When Perch is down, your windows go on as if it weren't there.** `test_without_a_server_no_hook_is_heard_of`. The safety catch is the exception: it doesn't need the server, and when it can't check something, it asks. `test_when_the_check_itself_fails_it_asks`
