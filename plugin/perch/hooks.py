"""What Perch does with each thing Claude Code reports about a window. The safety catch comes first,
because it doesn't need the server. The rest is for the feed; when that doesn't answer, nothing
happens, and the window never hears of it."""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import catch, client, shapes
from .home import run_file, write_private

START_LIMIT = 3.0  # seconds that a new window waits for the server at most
TEXT_MAX = 2_000  # of what is sent; the page shows less

Event = dict[str, Any]

# Nobody typed a prompt that starts like this: Claude Code sends its own ones with a tag in front.
_AUTOMATIC = re.compile(
    r"\s*(<(?!ide_|pasted_content)[a-z][\w-]*[\s>]"
    r"|Another Claude session sent a message|\[Artifact comment sent to Claude\])"
)
_POST = re.compile(r", (on the Perch page(, to every window)?|another Claude window):")
_HELPER = re.compile(r'[\\/]perch"? listen$')  # as in monitors.json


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


def _context(name: str, *texts: str | None) -> Event | None:
    text = "\n\n".join(text for text in texts if text)
    if not text:
        return None
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}


# the window and its turns


def _begins(event: Event, pid: int, at: float) -> Event | None:
    source = event.get("source") or "startup"
    if source != "compact":  # that is the same talk
        catch.reset(pid, on=source in ("resume", "fork"))
    client.ensure(START_LIMIT)
    got = _tell("start", pid, **_where(event), source=source)
    answer = _context("SessionStart", got.get("rules"))
    if answer and got.get("note"):
        answer["systemMessage"] = got["note"]
    return answer


def _prompt(event: Event, pid: int, at: float) -> Event | None:
    text = str(event.get("prompt") or "")
    post = bool(_POST.search(text))
    typed = not (post or _AUTOMATIC.match(text) or _scheduled(pid, text))
    catch.turn_starts(pid, typed)
    if post:
        catch.post_entered(pid)
    got = _tell("turn", pid, **_where(event), at=at, typed=typed)
    lines = got.get("lines") or []
    if lines:
        catch.post_entered(pid)
    return _context("UserPromptSubmit", got.get("rules"), "\n".join(lines))


def _stops(event: Event, pid: int, at: float) -> None:
    catch.turn_ends(pid)
    crons = event.get("session_crons") or []
    _remember(pid, [str(cron.get("prompt") or "") for cron in crons])
    _mark(pid, "").unlink(missing_ok=True)
    tasks = [str(task.get("command")) for task in event.get("background_tasks") or []]
    running = len(crons) + sum(not _HELPER.search(command) for command in tasks)
    _tell("rest", pid, at=at, running=running)


def _fails(event: Event, pid: int, at: float) -> None:
    catch.turn_ends(pid)
    _mark(pid, "").unlink(missing_ok=True)
    error = event.get("last_assistant_message") or event.get("error") or "unknown"
    _tell("rest", pid, at=at, error=str(error)[:TEXT_MAX])


def _interrupted(event: Event, pid: int, at: float) -> None:
    catch.turn_ends(pid)
    for mark in run_file(pid, "asking").parent.glob(f"{pid}.asking*"):
        mark.unlink(missing_ok=True)
    _tell("rest", pid, at=at, interrupted=True)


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
        file.unlink(missing_ok=True)


def _fingerprint(prompt: str) -> str:
    """Claude Code cuts them after 1,000 characters. A name in << >> stands for a text that isn't
    known here; then every prompt could be that one."""
    if prompt.startswith("<<"):
        return "any"
    return hashlib.sha256(prompt.strip()[:900].encode("utf-8", "replace")).hexdigest()


def _scheduled(pid: int, prompt: str) -> bool:
    try:
        saved = run_file(pid, "crons").read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return False
    return "any" in saved or _fingerprint(prompt) in saved


# questions, and the steps that answer them


def _mark(pid: int, agent: str) -> Path:
    """It says that a card is open, so that bin/perch starts nothing after each step without one."""
    return run_file(pid, f"asking.{agent}" if agent else "asking")


def _asks(pid: int, at: float, agent: str, kind: str, text: str, late: bool = False) -> None:
    _mark(pid, agent).touch()
    _tell("asks", pid, kind=kind, text=text[:TEXT_MAX], at=at, agent=agent, late=late)


def _before(event: Event, pid: int, at: float, agent: str) -> Event | None:
    tool, given = event.get("tool_name"), event.get("tool_input") or {}
    if tool == "AskUserQuestion":
        questions = [str(one.get("question")) for one in given.get("questions") or []]
        _asks(pid, at, agent, "box", " / ".join(questions))
    elif tool in ("Bash", "PowerShell") and shapes.everyday(str(given.get("command")), tool):
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "an everyday Perch command",
            }
        }
    return None


def _permission(event: Event, pid: int, at: float, agent: str) -> None:
    tool, given = str(event.get("tool_name")), event.get("tool_input") or {}
    if tool == "AskUserQuestion" or event.get("permission_mode") == "dontAsk":
        return  # that box has its card already; and here nobody is asked
    if tool == "ExitPlanMode":
        lines = [line.strip("# ") for line in str(given.get("plan") or "").split("\n")]
        title = next((f": {line}" for line in lines if line), ".")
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


def _moves(event: Event, pid: int, at: float, agent: str) -> None:
    mark = _mark(pid, agent)
    open_card = mark.exists()
    if not open_card and (agent or run_file(pid, "turn").exists()):
        return
    mark.unlink(missing_ok=True)  # first, or it could take away the mark of the next question
    try:
        _tell("moved", pid, at=at, agent=agent)
    except client.Down:
        if open_card:
            mark.touch()
        raise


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
    "Notification": _notice,
    "PostToolUse": _moves,
    "PostToolBatch": _moves,
    "SubagentStop": _moves,
}
