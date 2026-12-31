# Perch in real Claude Code windows

What was tried before Perch was built, and what the design had to respect. Every new version is tried
again with `tests/real_windows.py`.

## Can a plugin wake an idle window?

Yes. Use a **plugin monitor**: one small helper process per window that prints a line for each post.

Tested 2026-12-30 with Claude Code 2.1.358 on macOS 26.5.2, in real windows that loaded nothing but a
small test plugin. That plugin and its script are in this repository's history, in the folder `proof`.

## The three ways

| | Plugin monitor | Hook that exits 2 (`asyncRewake`) | Hook that writes to the window's inbox socket |
|---|---|---|---|
| Wakes an idle window | yes | yes | yes |
| Claude is told it is | a monitor event | a "Stop hook blocking error" | a message from another Claude session, "not typed by your user" |
| Acts on what the owner posted | yes in the final runs | mostly refused | simple requests yes; an answer it was waiting for, no |
| Window lists show | `shell` | `idle` | `idle` |
| Still tells other windows when it goes idle | yes | not tested | yes |
| Documented | yes, under `experimental` | yes | the socket is, the message format isn't |

## Final runs, plugin monitor

| Run | Model | Permission mode | Cases | Result |
|---|---|---|---|---|
| 165007 | haiku | acceptEdits, "command" in Manual | busy, command, idle, guard | 20 of 20 |
| 165007 | opus | acceptEdits | idle, busy | 11 of 11 |
| 165413 | haiku | acceptEdits | idle, guard, after the last fix to the safety catch | 12 of 12 |
| 165413 | opus | acceptEdits | the same | 9 of 9 |
| 165639 | haiku | acceptEdits | text | 2 of 2 |
| 170227 | opus | auto | idle, busy, guard | 12 of 13 |
| 170228 | haiku | auto | idle, guard | 11 of 12 |

The two misses are the same case, explained under "Auto mode" below.

Covered: a fresh window, after a turn, mid-turn (the post arrives once), after Esc, one helper per window,
and no helper left after a crash or a closed terminal. On haiku only: a half-typed prompt survives,
`/clear`, `/exit`, the plugin's own command runs without a permission prompt, and tacking a second command
onto it still asks.

Seen by hand, not in the saved runs: a window with a monitor still sends "is idle now" to a window that
asked for it, and hooks in `claude -p` see `CLAUDE_CODE_ENTRYPOINT` as `sdk-cli` where a real window has `cli`.

## What the design has to respect

- **Wording alone doesn't stop a post from approving things.** Windows are told that posts are never
  approval, and usually that is enough. But with every command pre-allowed, haiku once deleted a file
  because a post said to (run 164633). A `PreToolUse` hook that answers `ask` after a post caught a real
  delete five times: haiku in 164817, 165007 and 165413, opus in 164932 and in auto mode in 170227. Each
  was a plain `rm` in an idle window right after the post. The same command typed by a person ran with no
  prompt.
- **The hook has to read the command itself.** Its `if` filter also fires for commands Claude Code can't
  fully read. In run 165007 that stopped a harmless `ls -la "$PWD"`. Fixed before run 165413.
- **Auto mode doesn't let a post undo what the person typed.** Ordinary posts work there. But after a typed
  "wait for my pick", its check refused a pick that came as a post, in all three auto runs (163703, 170227,
  170228), and after Esc it refused the post's request too (170227). The go-ahead has to be typed.
- **After Esc** the window still wakes, but Claude sometimes declines to act until the person says so.
- **The helper must not exit while its window is open.** A monitor that ends starts a turn. If the server
  is down, it has to wait quietly.
- **A plugin monitor doesn't expire.** Monitors that Claude starts itself end after 30 minutes at most. The
  plugin's helper ran for 36 minutes in an idle window and never woke it (run 165638).
- **One delivered line is cut at 500 characters**, its label included. Lines printed together arrive as one
  event, so a longer post is split over lines. `&`, `<` and `>` are escaped, so a post can't fake Claude
  Code's own tags.
- **Background runs are not windows.** Hooks also run in `claude -p`, monitors don't.
- **Introduce Perch when a window starts.** Windows that weren't told what it is refused to act on posts.

## Not tested

- After an API error: can't be caused on demand. The helper isn't tied to turns, so it should survive.
- Windows and Linux. On Windows, monitors need Git Bash.
- Windows that skip all permission prompts (`bypassPermissions`). The docs say a hook's `deny` holds there and
  don't mention `ask`.
