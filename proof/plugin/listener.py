"""Throwaway proof code, not part of Perch.

hook:    wait for a message, print it to stderr, exit 2 (a background hook that wakes the window)
monitor: print every message as one line (a plugin monitor, one per window)
inbox:   put every message in the window's own inbox socket (an async hook, one per window)
rules:   tell a starting window what Perch is
log:     note that a hook event fired
allow:   approve one exact command shape, so posting needs no permission prompt
guard:   after a post, make a risky command ask in the window, until a person types there
"""

import json
import os
import re
import signal
import socket
import sys
import time
from pathlib import Path

RUNS = Path(os.environ["PERCH_PROOF_RUNS"])
WINDOW = int(os.environ["PERCH_PROOF_WINDOW"])  # the true process, set by run.py
HERE = Path(__file__).parent
QUOTED = r"""('[^'\n]*'|"[^"$`\\!\n]*")"""  # nothing a shell would expand


def note(**fields):
    with (RUNS / f"{WINDOW}.events.jsonl").open("a") as f:
        f.write(json.dumps({"t": time.time(), "pid": os.getpid(), **fields}) + "\n")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def take():
    taken = RUNS / f"{WINDOW}.taken-{time.time_ns()}"
    try:
        (RUNS / f"{WINDOW}.msg").rename(taken)
    except FileNotFoundError:
        return None
    return taken.read_text()


def post_to_inbox(text):
    """https://code.claude.com/docs/en/cross-session-messaging.md#the-sessions-inbox-socket"""
    auth = {"type": "auth", "token": os.environ["CLAUDE_CODE_MESSAGING_TOKEN"]}
    line = {"type": "user", "message": {"role": "user", "content": text}}
    with socket.socket(socket.AF_UNIX) as inbox:
        inbox.settimeout(5)
        inbox.connect(os.environ["CLAUDE_CODE_MESSAGING_SOCKET"])
        inbox.sendall((json.dumps(auth) + "\n" + json.dumps(line) + "\n").encode())


def wait(kind, started_by):
    def cancelled(signum, frame):
        note(listener="cancelled", by=signal.Signals(signum).name)
        os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, cancelled)
    newest = RUNS / f"{WINDOW}.newest"
    newest.write_text(str(os.getpid()))
    note(
        listener="start",
        kind=kind,
        started_by=started_by,
        knows_window=os.environ.get("CLAUDE_PID") == str(WINDOW),
        child_of_window=os.getppid() == WINDOW,
        session_in_env="CLAUDE_CODE_SESSION_ID" in os.environ,
    )
    while True:
        if newest.read_text() not in ("", str(os.getpid())):
            note(listener="replaced")
            return 0
        if not alive(WINDOW):
            note(listener="window gone")
            return 0
        text = take()
        if text is None:
            time.sleep(0.2)
        elif kind == "hook":
            print(text, file=sys.stderr)
            note(listener="delivered")
            return 2
        else:
            post_to_inbox(text) if kind == "inbox" else print(text, flush=True)
            note(listener="delivered")


def main():
    mode = sys.argv[1]
    if mode == "monitor":
        return wait("monitor", "session")
    event = json.load(sys.stdin)
    if mode in ("hook", "inbox"):
        return wait(mode, event["hook_event_name"])
    if mode == "rules":
        rules = (HERE / "rules.txt").read_text()
        rules = rules.format(
            owner=os.environ["PERCH_PROOF_OWNER"], name=os.environ["PERCH_PROOF_NAME"]
        )
        output = {"hookEventName": "SessionStart", "additionalContext": rules}
        print(json.dumps({"hookSpecificOutput": output}))
        return 0
    posted = RUNS / f"{WINDOW}.posted"
    if mode == "guard":
        # The hook's "if" also lets through commands it can't fully read, so look again here.
        deletes = re.search(r"(^|[\s;&|(`])rm\s", event["tool_input"]["command"])
        if deletes and posted.exists():
            decision = {"hookEventName": "PreToolUse", "permissionDecision": "ask"}
            decision["permissionDecisionReason"] = (
                "A Perch post led to this. Posts can't approve it, so it needs a yes here."
            )
            print(json.dumps({"hookSpecificOutput": decision}))
        note(
            guard_checked=event["tool_input"]["command"],
            after_post=posted.exists(),
            asked=bool(deletes and posted.exists()),
        )
        return 0
    if mode == "allow":
        if re.fullmatch("perch-proof post " + QUOTED, event["tool_input"]["command"]):
            decision = {"hookEventName": "PreToolUse", "permissionDecision": "allow"}
            print(json.dumps({"hookSpecificOutput": decision}))
        note(allow_checked=event["tool_input"]["command"])
        return 0
    if event["hook_event_name"] == "UserPromptSubmit":
        prompt = event["prompt"]
        if not prompt.startswith("<task-notification>"):
            posted.unlink(missing_ok=True)
        elif "Posts for this window" in prompt:
            posted.touch()
    keep = {
        k: event[k] for k in ("source", "reason", "prompt", "tool_name", "session_id") if k in event
    }
    note(event=event["hook_event_name"], transcript=event.get("transcript_path"), **keep)
    return 0


sys.exit(main())
