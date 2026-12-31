"""What Perch does with each thing Claude Code reports about a window. The safety catch comes first,
because it doesn't need the server. The rest is for the feed; when that doesn't answer, nothing
happens, and the window never hears of it. Only at its start the person is told why Perch can't."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import catch, client, shapes
from .home import remove, run_file, write_private

START_LIMIT = 3.0  # seconds that a new window waits for the server at most
TEXT_MAX = 2_000  # of what is sent; the page shows less

Event = dict[str, Any]

# Nobody typed a prompt that starts like this: Claude Code sends its own ones with a mark in front.
_AUTOMATIC = re.compile(
    r"\s*(<(?!ide_|pasted_content)[a-z][\w-]*[\s>]|\[Cross-session "
    r"|Another Claude session sent a message|\[Artifact comment sent to Claude\])"
)
_POST = re.compile(
    r", (on the Perch page(, to every window)?|another Claude window)(, \d+ \w+ ago)?:"
)
_HELPER = re.compile(r'[\\/]perch"? listen$')  # as in monitors.json
_NO_AGENTS = ("shell", "monitor", "MCP task", "cloud session")  # they ask nothing in the window


def answer(event: Event) -> Event | None:
    """What Claude Code gets to hear, if anything."""
    at, pid = time.time(), int(os.environ.get("CLAUDE_PID") or 0)
    agent = re.sub(r"[^\w-]", "", str(event.get("agent_id") or ""), flags=re.ASCII)[:64]
    name = event.get("hook_event_name")
    try:
        if pid and name in _STEPS:
            return _STEPS[name](event, pid, at, agent)
        if pid and name in _TURNS and not agent:  # an agent doesn't speak for its window
            return _TURNS[name](event, pid, at)
    except client.Down:
        pass
    return None


def _tell(name: str, pid: int, **fields: Any) -> dict[str, Any]:
    return client.call(f"/api/window/{name}", {"pid": pid, **fields})


def _where(event: Event) -> dict[str, Any]:
    return {
        "session": event.get("session_id") or "",
        "cwd": event.get("cwd") or "",
        "title": event.get("session_title"),
    }


def _context(name: str, *texts: str | None, title: str | None = None) -> Event | None:
    """`title`: what the talk is called from now on, on the terminal's tab as well."""
    text = "\n\n".join(text for text in texts if text)
    said = {"additionalContext": text, "sessionTitle": title}
    said = {key: value for key, value in said.items() if value}
    return {"hookSpecificOutput": {"hookEventName": name, **said}} if said else None


def _other_perch() -> str:
    """Where another program called perch is, if there is one. The plugin's folder comes last on
    the PATH of a window's commands, so the window would run that program."""
    found = shutil.which("perch")
    ours = found and (Path(found).resolve().parent.parent / "perch" / "hooks.py").exists()
    return found if found and not ours else ""


# the window and its turns


def _begins(event: Event, pid: int, at: float) -> Event | None:
    source = event.get("source") or "startup"
    if source != "compact":  # that is the same talk
        catch.reset(pid, on=source in ("resume", "fork"), same_window=source == "clear")
    try:
        client.ensure(START_LIMIT)
    except client.Stuck as e:
        return {"systemMessage": str(e)}
    got = _tell("start", pid, **_where(event), source=source)
    other = _other_perch()
    if other:  # so the window isn't told to run it
        return {
            "systemMessage": "Perch can't work in this window. Another program called perch comes "
            f"first: {other}. Rename that one or take it off your PATH, and open a new window."
        }
    answer = _context("SessionStart", got.get("rules"))
    if answer and got.get("note"):
        answer["systemMessage"] = got["note"]
    return answer


def _prompt(event: Event, pid: int, at: float) -> Event | None:
    text = str(event.get("prompt") or "")
    post = bool(_POST.search(text))
    typed = not (post or _AUTOMATIC.match(text) or _scheduled(pid, text))
    if not run_file(pid, "turn").exists():  # or this prompt only joins the running one
        remove(run_file(pid, "blocked"))  # what a new turn does doesn't answer "Run anyway?"
    catch.turn_starts(pid, typed)
    if post:
        catch.post_entered(pid)
    got = _tell("turn", pid, **_where(event), at=at, typed=typed)
    lines = got.get("lines") or []
    if lines:
        catch.post_entered(pid)
        _mark(pid, "").touch()  # the next step shows that they arrived
    rules = None if _other_perch() else got.get("rules")
    return _context("UserPromptSubmit", rules, "\n".join(lines), title=got.get("title"))


def _stops(event: Event, pid: int, at: float) -> None:
    catch.turn_ends(pid)
    crons, tasks = event.get("session_crons") or [], event.get("background_tasks")
    _remember(pid, [str(cron.get("prompt") or "") for cron in crons])
    others = [task for task in tasks or [] if not _HELPER.search(str(task.get("command")))]
    alone = tasks is not None and all(task.get("type") in _NO_AGENTS for task in tasks)
    _rests(pid, at, alone, running=len(crons) + len(others), alone=alone)


def _fails(event: Event, pid: int, at: float) -> None:
    catch.turn_ends(pid)
    if event.get("error") == "rate_limit":  # Claude Code goes on by itself when that is over
        _remember(pid, ["<<"])
    error = event.get("last_assistant_message") or event.get("error") or "unknown"
    _rests(pid, at, error=str(error)[:TEXT_MAX])


def _interrupted(event: Event, pid: int, at: float) -> None:
    catch.turn_ends(pid)
    by_hand = event.get("source") == "user"  # or another window or a hook did it
    _rests(pid, at, by_hand, interrupted=by_hand)


def _rests(pid: int, at: float, everyone: bool = False, **more: Any) -> None:
    """`everyone`: its subagents don't wait for an answer any more either."""
    own = _mark(pid, "")
    for mark in own.parent.glob(f"{own.name}*") if everyone else [own]:
        remove(mark)
    _tell("rest", pid, at=at, **more)


def _ends(event: Event, pid: int, at: float) -> None:
    if event.get("reason") not in ("clear", "resume"):  # another talk begins in the same window
        _tell("end", pid)


# scheduled prompts look like typed ones, so the end of each turn says which there are


def _remember(pid: int, prompts: Iterable[str]) -> None:
    """Only their fingerprints: nothing of what is said in a window is kept on disk."""
    file = run_file(pid, "crons")
    prints = {_fingerprint(prompt) for prompt in prompts}
    if prints:
        write_private(file, "\n".join(sorted(prints)))
    else:
        remove(file)


def _fingerprint(prompt: str) -> str:
    """Claude Code cuts them after 1,000 characters, and an emoji is two of them. A name in << >>
    stands for a text that isn't known here; then every prompt could be that one."""
    if prompt.startswith("<<"):
        return "any"
    return hashlib.sha256(prompt.strip().encode("utf-16-le", "replace")[: 2 * 900]).hexdigest()


def _scheduled(pid: int, prompt: str) -> bool:
    try:
        saved = run_file(pid, "crons").read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return False
    return "any" in saved or _fingerprint(prompt) in saved


# questions, and the steps that answer them


def _mark(pid: int, agent: str) -> Path:
    """It says that the feed has to hear of the next step. After the others bin/perch starts
    nothing."""
    return run_file(pid, f"tell.{agent}" if agent else "tell")


def _asks(pid: int, at: float, agent: str, kind: str, text: str, late: bool = False) -> None:
    _mark(pid, agent).touch()
    _tell("asks", pid, kind=kind, text=text[:TEXT_MAX], at=at, agent=agent, late=late)


def _before(event: Event, pid: int, at: float, agent: str) -> Event | None:
    tool, given = event.get("tool_name"), event.get("tool_input") or {}
    if tool == "AskUserQuestion":
        questions = [str(one.get("question")) for one in given.get("questions") or []]
        _asks(pid, at, agent, "box", " / ".join(questions))
    elif tool in ("Bash", "PowerShell") and shapes.everyday(str(given.get("command")), tool):
        if _other_perch():
            return None
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "an everyday Perch command",
            }
        }
    return None


# what a plan often starts with, and what says nothing about it
_HEADING = re.compile(r"^(context|plan|overview|summary|goal|background)\s*(:\s*|$)", re.I)


def _permission(event: Event, pid: int, at: float, agent: str) -> None:
    tool, given = str(event.get("tool_name")), event.get("tool_input") or {}
    if tool == "AskUserQuestion" or event.get("permission_mode") == "dontAsk":
        return  # that box has its card already; and here nobody is asked
    if tool == "ExitPlanMode":
        lines = str(given.get("plan") or "").replace("**", "").split("\n")
        told = (_HEADING.sub("", line.strip("#- "), count=1) for line in lines)
        title = next((f": {line}" for line in told if line), ".")
        _asks(pid, at, agent, "plan", f"Has a plan ready{title}")
    else:
        wish = _wish(tool, given, str(event.get("cwd") or ""))
        _asks(pid, at, agent, "permission", f"Wants to {wish}")


def _wish(tool: str, given: dict[str, Any], cwd: str) -> str:
    file, base = str(given.get("file_path") or given.get("notebook_path") or ""), cwd.rstrip("\\/")
    if given.get("command"):
        return f"run: {given['command']}"
    if file:
        inside = base and file.startswith((f"{base}/", f"{base}\\"))
        verb = "read" if tool == "Read" else "edit"
        return f"{verb}: {file[len(base) + 1 :] if inside else file}"
    if given.get("url"):
        return f"open: {given['url']}"
    if tool.startswith("mcp__"):
        server, _, name = tool[5:].partition("__")
        return f"use: {name.replace('_', ' ')} ({server})"
    return f"use: {tool}"


def _notice(event: Event, pid: int, at: float, agent: str) -> None:
    _asks(pid, at, agent, "permission", str(event.get("message") or "Needs you"), late=True)


def _denied(event: Event, pid: int, at: float, agent: str) -> None:
    """Auto mode blocked a call. When a turn ends with that, Claude Code asks "Run anyway?" and
    reports it to nobody, so the feed has to know before."""
    if agent:
        return
    write_private(run_file(pid, "blocked"), str(event.get("tool_use_id")))
    tool, given = str(event.get("tool_name")), event.get("tool_input") or {}
    wish = _wish(tool, given, str(event.get("cwd") or ""))
    _asks(pid, at, agent, "blocked", f"Auto mode said no. Still wants to {wish}")


def _moves(event: Event, pid: int, at: float, agent: str) -> None:
    mark, blocked = _mark(pid, agent), run_file(pid, "blocked")
    asked, freed = mark.exists(), not agent and _went_past(event, blocked)
    if not (asked or freed) and (agent or run_file(pid, "turn").exists()):
        return
    remove(mark)  # first, or it could take away the mark of the next question
    try:
        _tell("moved", pid, at=at, agent=agent, freed=freed)
    except client.Down:
        if asked:
            mark.touch()
        raise
    if freed:
        remove(blocked)


def _went_past(event: Event, blocked: Path) -> bool:
    """Whether this is a later step than the one with the blocked call."""
    try:
        call = blocked.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    calls = [one.get("tool_use_id") for one in event.get("tool_calls") or []]
    return bool(calls) and call not in calls


_TURNS = {
    "SessionStart": _begins,
    "UserPromptSubmit": _prompt,
    "Stop": _stops,
    "StopFailure": _fails,
    "Interrupt": _interrupted,
    "SessionEnd": _ends,
}
_STEPS = {
    "PreToolUse": _before,
    "PermissionRequest": _permission,
    "PermissionDenied": _denied,
    "Notification": _notice,
    "PostToolBatch": _moves,
    "SubagentStop": _moves,
}
