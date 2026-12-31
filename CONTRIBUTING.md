# Working on Perch

Perch is a small, fun tool that sits next to windows doing real work. Two things follow from that, and they decide most questions: it never gets in a window's way, and nothing leaves the computer.

## Try it without installing it

```
python3 tests/made_up.py
```

This opens the page with made-up windows on a feed of its own. Ctrl+C ends it and throws the feed away.

To try your copy in a real window, start one like this. It uses its own data folder, so your real feed stays out of it:

```
PERCH_HOME=/tmp/perch-try claude --plugin-dir ./plugin
```

## Before you open a pull request

Perch uses nothing but Python's standard library. For working on it you need `pytest`, `ruff` and `mypy`. All of these have to pass:

```
ruff check .
ruff format --check .
mypy
pytest
pytest tests/page_check.py
```

The last one tests the page in an invisible Chrome or Chromium, on a Mac or on Linux. Without Chrome it's skipped, and so are the PowerShell tests without PowerShell. On a Mac with Xcode's command line tools, `PERCH_BROWSER=webkit pytest tests/page_check.py` runs it in Safari's engine instead, and Safari itself never opens. On Windows the tests need Git for Windows. If you have Python 3.9, run them there too. It's the oldest one Perch supports.

When you change what windows are told, or what Perch does with what they report, try it in real windows too. `python3 tests/real_windows.py FOLDER` opens several at once, plays the person at the keyboard and on the page, and says what passed. It runs on a Mac and on Linux, needs `pip install pyte` and a folder that Claude Code trusts, and uses your Claude plan.

Work on a branch and open a pull request. GitHub then runs the tests on Linux, on a Mac and on Windows, where some still fail. `main` takes no direct pushes.

## Rules of the house

- **Nothing leaves the computer.** No new connection, no outside address on the page, no package to install. `tests/test_local_only.py` watches over that.
- **Never slow a window down, never stop it.** Hooks that report something give up quietly when Perch doesn't answer. Only the safety catch asks when it's unsure.
- **Write the test first and watch it fail.** A test that has never failed hasn't shown anything.
- **Tests stay away from real things:** no real `~/.claude` or `~/.perch`, no real windows, no browser popping up on someone's screen.
- **Only made-up names, projects and keys,** in the code, in the tests and in pictures.
- **Keep it small and say it plainly.** That goes for the code, the page and these files.

## Easy to break

- **The safety catch.** Start with the tables in `tests/test_catch.py`, or in `tests/test_alone.py` for a window that works alone: put your command where it belongs and watch the test fail. If something gets past the catch and that's meant to be so, it goes into the list in [SECURITY.md](SECURITY.md) too.
- **The lines in `plugin/hooks/hooks.json`.** They begin with `set "\"; exit #`. For a sh that means nothing. PowerShell, which runs them on Windows without Git Bash, stops right there without an error. Without that beginning, the safety catch would fail there and block every command. The lines that a window waits for have 120 seconds, because on some PCs Git Bash alone needs up to a minute to start. Perch's own part stops after 8.
- **The tables of the feed** in `plugin/perch/store.py`. People keep their feed when they update. So from the first release on, a change to the tables needs a new `VERSION`, and a step that brings an older file along. Only a new table that older versions can ignore needs neither: Perch makes it when it's missing.
- **What windows send.** Open windows keep their old version after an update. So a new field is always optional, and an old one keeps its meaning.
- **The house rules** in `plugin/perch/rules.py` are added to every window's chat. Every word costs something, in every window.
- **The version number.** A fix reaches people only with a new one, in `plugin/.claude-plugin/plugin.json` and in `plugin/perch/__init__.py`. With the old number, `claude plugin update` says that Perch is already at the latest version.
- **The picture in the README** comes from `python3 docs/picture.py`. Run it again when the page looks different.

## Report a bug

[Open an issue](https://github.com/Wynelson94/perch/issues) and tell me what you did, what you expected and what happened. This helps:

- what `! perch status` and `claude --version` say
- your system, and whether the window was in a terminal, in VS Code or in the desktop app
- the last lines of `~/.perch/hooks.log` and `~/.perch/server.log`. They say what kind of error it was and where, never what was said in a window. File paths in them can contain your user name.

For a security hole, please use the way described in [SECURITY.md](SECURITY.md) instead.
