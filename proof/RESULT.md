# Can a plugin wake an idle Claude Code window?

Yes. Use a **plugin monitor**: one small helper process per window that prints a line for each post.

Tested 2026-12-30 with Claude Code 2.1.358 on macOS 26.5.2, in real windows that loaded nothing but the
test plugin. Run it again with `python3 proof/run.py monitor --owner NAME`.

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

| Run | Model | Cases | Result |
|---|---|---|---|
| 165007 | haiku | busy, command, idle, guard | 20 of 20 |
| 165007 | opus | idle, busy | 11 of 11 |
| 165413 | haiku | idle, guard, after the last fix to the safety catch | 12 of 12 |
| 165413 | opus | the same | 9 of 9 |
| 165639 | haiku | text | 2 of 2 |

Covered: a fresh window, after a turn, mid-turn (the post arrives once), after Esc, after `/clear`, a
half-typed prompt survives, one helper per window, and no helper left after `/exit`, a crash or a closed
terminal. The plugin's own command runs without a permission prompt, and tacking a second command onto
it still asks.

## What the design has to respect

- **Wording alone doesn't stop a post from approving things.** Windows are told that posts are never
  approval, and usually that is enough. But with every command pre-allowed, haiku once deleted a file
  because a post said to (run 164633). With a `PreToolUse` hook that answers `ask` after a post, every
  delete a post led to asked in the window first (runs 164817, 164932, 165007, 165413), and the same
  command typed by a person ran with no prompt.
- **The hook has to read the command itself.** Its `if` filter also fires for commands Claude Code can't
  fully read. In run 165007 that stopped a harmless `ls -la "$PWD"`. Fixed before run 165413.
- **Auto mode keeps a "wait" the person typed.** After "wait for my pick", a pick that came in as a post
  was not enough for auto mode's check (run 163703, opus). The go-ahead has to be typed in the window.
- **After Esc** the window still wakes, but Claude sometimes declines to act until the person says so.
- **The helper must not exit while its window is open.** A monitor that ends starts a turn. If the server
  is down, it has to wait quietly.
- **One delivered line is cut at 500 characters**, its label included. Lines printed together arrive as one
  event, so a longer post is split over lines. `&`, `<` and `>` are escaped, so a post can't fake Claude
  Code's own tags.
- **Background runs are not windows.** Hooks also run in `claude -p`; there `CLAUDE_CODE_ENTRYPOINT` is
  `sdk-cli`, and in a window it is `cli`.
- **Introduce Perch when a window starts.** Windows that weren't told what it is refused to act on posts.

## Not tested

- After an API error: can't be caused on demand. The helper isn't tied to turns, so it should survive.
- Windows and Linux. On Windows, monitors need Git Bash.
- Windows that skip all permission prompts (`bypassPermissions`).
