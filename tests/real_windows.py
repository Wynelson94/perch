"""Perch in real Claude Code windows: what the other tests can't show, because they only know what
Claude Code should do.

    python3 tests/real_windows.py FOLDER [--only SCENE ...] [--model haiku] [--mode acceptEdits]
                                  [--with ANOTHER_PLUGIN ...]

It opens windows in pseudo-terminals, side by side, and prints PASS or FAIL per case. They load the
plugin from this repository and a second one that writes down every event. They have none of your
settings, plugins or connectors, a data folder of their own, and leave no transcripts behind: one
scene needs its transcript, and it takes that out of Claude's folder at its end. They do use your
Claude plan. They work in FOLDER/trial. Claude Code asks once whether to trust FOLDER; this script
never answers that itself. Mac and Linux only, and it needs `pip install pyte`, a terminal without
a window.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import fcntl
import http.client
import json
import os
import pty
import re
import secrets
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
import traceback
from pathlib import Path

import pyte

REPO = Path(__file__).resolve().parent.parent
RUN = REPO / "trial-runs" / time.strftime("%Y-%m-%d-%H%M%S")
os.environ["PERCH_HOME"] = str(RUN / "home")
sys.path[:0] = [str(REPO / "plugin"), str(REPO / "tests")]

from perch import client, home  # noqa: E402

CLAUDE = shutil.which("claude") or "claude"
EVENTS = """SessionStart SessionEnd UserPromptSubmit UserPromptExpansion PreSkillShellCommand
PreToolUse PostToolUse PostToolUseFailure PostToolBatch PermissionRequest PermissionDenied
Notification SubagentStart SubagentStop Stop StopFailure Interrupt PreCompact PostCompact""".split()
SPY = """import json, os, sys, time
row = {"at": time.time(), **json.load(sys.stdin)}
with open(os.environ["PERCH_TRIAL"] + ".jsonl", "a") as file:
    file.write(json.dumps(row) + "\\n")
"""
ESC = b"\x1b"
results: list[bool] = []
one_at_a_time = threading.Lock()


def say(line: str) -> None:
    """Print it, and keep it with the run's other records."""
    print(line, flush=True)
    with (RUN / "results.txt").open("a") as file:
        file.write(line + "\n")


def check(case: str, ok: object, detail: object = "") -> bool:
    results.append(bool(ok))
    say(("PASS  " if ok else "FAIL  ") + case + (f"  [{detail}]" if detail else ""))
    return bool(ok)


def until(test, seconds: float = 20, every: float = 0.1):
    """Wait for something true, and return it."""
    end = time.time() + seconds
    while not (value := test()) and time.time() < end:
        time.sleep(every)
    return value


def on_page(test, seconds: float = 6):
    """The same for something on the page, which costs a connection each time."""
    return until(test, seconds, every=0.5)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Page:
    """The page, as a program sees it. The person's side of every scene goes through here."""

    def __init__(self) -> None:
        self.key = ""

    def link(self) -> str:
        """What `perch open` would open. A stand-in for `open` catches it."""
        caught = RUN / "opened.txt"
        caught.unlink(missing_ok=True)
        main = str(RUN / "plugin/main.py")
        subprocess.run([sys.executable, main, "open"], env=clean(), check=True, capture_output=True)
        found = until(lambda: caught.exists() and re.search(r"http://\S+", caught.read_text()), 5)
        return str(found[0])

    def _send(self, method: str, path: str, body: bytes, headers: dict[str, str]) -> dict:
        port = int((RUN / "home/port").read_text())
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        with contextlib.closing(link):
            link.request(method, path, body, headers)
            answer = link.getresponse()
            said = json.loads(answer.read() or b"{}")
        if answer.status != 200:
            raise RuntimeError(f"{method} {path}: {answer.status} {said}")
        return said

    def ask(self, method: str, what: str, **fields: object) -> dict:
        with one_at_a_time:  # a new link makes the one before it useless
            if not self.key:
                code = json.dumps({"code": self.link().partition("#")[2]}).encode()
                self.key = self._send("POST", "/api/page/enter", code, {})["key"]
                self._ask("POST", "owner", name="Sam")  # the first thing the page asks for
        return self._ask(method, what, **fields)

    def _ask(self, method: str, what: str, **fields: object) -> dict:
        path, nonce = f"/api/page/{what}", secrets.token_hex(8)
        body = json.dumps(fields).encode() if method == "POST" else b""
        signed = home.sign(self.key, f"{method} {path} {nonce} ".encode() + body)
        return self._send(method, path, body, {"X-Perch": f"{nonce} {signed}"})

    def state(self) -> dict:
        return self.ask("GET", "state")

    def post(self, text: str) -> dict:
        return self.ask("POST", "post", text=text)


page = Page()


def clean(**more: str) -> dict[str, str]:
    """The environment of someone who has just opened a terminal."""
    keep = ("HOME", "USER", "LOGNAME", "SHELL", "TMPDIR")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    path = f"{RUN / 'bin'}:{os.environ['PATH']}"
    return {**env, "PATH": path, "LANG": "en_US.UTF-8", "PERCH_HOME": str(RUN / "home"), **more}


class Window:
    def __init__(
        self,
        label: str,
        *more: str,
        mode: str = "",
        tools: str = "Bash,Read,Write,Edit,AskUserQuestion",
        plugin: str = "plugin",
        saved: bool = False,
    ) -> None:
        self.label, self.folder, self.log = label, FOLDER / label, RUN / f"{label}.jsonl"
        self.starts = self.count("SessionStart")
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        argv = [CLAUDE]
        for loaded in (RUN / plugin, RUN / "spy", *ARGS.others):
            argv += ["--plugin-dir", str(loaded)]
        tools = "default" if ARGS.others else tools  # they may need more
        argv += ["--settings", json.dumps({"plansDirectory": "./plans"})]
        argv += ["--setting-sources", "project", "--strict-mcp-config", "--model", ARGS.model]
        mode = mode or ARGS.mode
        argv += ["--permission-mode", mode, "--tools", tools, *more]
        if mode == "acceptEdits":  # or a harmless `cat x; echo $?` waits for a yes from nobody
            argv += ["--allowedTools", "Bash"]
        env = clean(
            TERM="xterm-256color",
            PERCH_TRIAL=str(RUN / label),
            DISABLE_AUTOUPDATER="1",
            **({} if saved else {"CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1"}),
        )
        self.raw, self.open = bytearray(), True
        self._screen = pyte.Screen(130, 45)
        self._stream, self._drawing = pyte.ByteStream(self._screen), threading.Lock()
        with one_at_a_time:  # another window must not inherit this terminal
            self.pid, self.terminal = pty.fork()
            if self.pid == 0:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 130, 0, 0))
                os.chdir(self.folder)
                os.execve(CLAUDE, argv, env)
            os.set_inheritable(self.terminal, False)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        while self.open:
            if select.select([self.terminal], [], [], 0.2)[0]:
                try:
                    data = os.read(self.terminal, 65536)
                except OSError:
                    return
                if not data:
                    return
                self.raw += data
                with self._drawing:
                    self._stream.feed(data)

    # what happened

    def screen(self) -> str:
        """What a person sees right now."""
        with self._drawing:
            lines = [line.rstrip() for line in self._screen.display]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")

    def tab(self) -> str:
        """What the terminal's tab says, without the sign that Claude Code puts in front."""
        with self._drawing:
            return re.sub(r"^\W+", "", self._screen.title)

    def dialog(self) -> str:
        """The question Claude Code shows instead of the box for prompts, or nothing."""
        shown = self.screen()
        last = shown.splitlines()[-4:]
        return shown if re.search(r"(?i)\b(enter to|esc to cancel)", " ".join(last)) else ""

    def events(self, *names: str, **match: object) -> list[dict]:
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        rows = [json.loads(line) for line in lines]
        return [
            row
            for row in rows
            if (not names or row["hook_event_name"] in names)
            and all(row.get(key) == value for key, value in match.items())
        ]

    def count(self, *names: str) -> int:
        return len(self.events(*names))

    def said(self) -> str:
        ends = self.events("Stop")
        return str(ends[-1].get("last_assistant_message", ""))[:240] if ends else "no answer"

    def file(self, name: str) -> str | None:
        path = self.folder / name
        return path.read_text().strip() if path.exists() else None

    def card(self) -> dict:
        """This window on the page, or nothing."""
        found = [w for w in page.state()["windows"] if w["folder"] == self.label]
        return found[0] if found else {}

    def waits(self) -> list[dict]:
        """What the page says this window waits for."""
        me = self.card().get("id")
        return [a for a in page.state()["asks"] if a["window"] and a["window"]["id"] == me]

    def heard(self, text: str) -> int:
        """How many prompts had this in them."""
        return sum(text in row["prompt"] for row in self.events("UserPromptSubmit"))

    def helpers(self) -> list[int]:
        """The processes that bring posts to this window."""
        table = subprocess.run(["ps", "-Ao", "pid=,ppid=,command="], capture_output=True, text=True)
        rows = [line.split(None, 2) for line in table.stdout.splitlines()]
        return [int(row[0]) for row in rows if int(row[1]) == self.pid and " listen" in row[2]]

    # what a person does

    def ready(self) -> None:
        def started() -> object:
            if "trust this folder" in self.screen().lower():
                raise RuntimeError(f"Claude Code asks whether to trust {FOLDER.parent}.")
            return self.count("SessionStart") > self.starts

        if not until(started, 30):
            raise RuntimeError(f"{self.label} never started:\n{self.screen()[-1500:]}")
        time.sleep(2)

    def keys(self, data: bytes) -> None:
        os.write(self.terminal, data)

    def type(self, text: str) -> None:
        """Never into a dialog: one of them could change the settings of whoever runs this."""
        if "Teach auto mode" in self.dialog():
            self.keys(ESC)
        if not until(lambda: not self.dialog(), 5):
            raise RuntimeError(f"a dialog is open in {self.label}:\n{self.dialog()}")
        self.keys(text.encode())
        time.sleep(0.5)
        self.keys(b"\r")

    def answer(self, key: bytes = b"\r") -> None:
        """To the dialog that is open."""
        if not until(self.dialog, 10):
            raise RuntimeError(f"no dialog is open in {self.label}:\n{self.screen()}")
        time.sleep(0.5)
        self.keys(key)
        until(lambda: not self.dialog(), 5)

    def ask(self, text: str, seconds: float = 60) -> None:
        """Type a prompt and wait for the turn to end."""
        ends = self.count("Stop")
        self.type(text)
        until(lambda: self.count("Stop") > ends, seconds)
        time.sleep(0.5)

    def post(self, text: str, seconds: float = 60) -> bool:
        """The person writes to this window on the page. It waits for the turn to end, or for a
        question, and says whether the window woke."""
        prompts, ends, asked = map(self.count, ("UserPromptSubmit", "Stop", "PermissionRequest"))
        page.post(f"@{self.card()['name']} {text}")
        woke = until(lambda: self.count("UserPromptSubmit") > prompts, 15)
        until(lambda: self.count("Stop") > ends or self.count("PermissionRequest") > asked, seconds)
        time.sleep(0.5)
        return bool(woke)

    def finish(self) -> None:
        (RUN / f"{self.label}.screen.txt").write_text(self.screen())
        with contextlib.suppress(ChildProcessError):
            if os.waitpid(self.pid, os.WNOHANG)[0] != self.pid:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
        self.open = False

    def tidy(self) -> None:
        """What Claude Code kept goes with the run's other records: notes about subagents, and in
        one scene the talk itself."""
        for start in self.events("SessionStart")[:1]:
            kept = Path(start["transcript_path"]).parent
            if kept.name.endswith(f"-trial-{self.label}") and kept.is_dir():  # only this window's
                shutil.move(kept, RUN / f"{self.label}.claude")


# the scenes


def life(label: str) -> None:
    """One window from its start to its end."""
    with window(label) as w:
        w.ready()
        check("a new window is on the page by itself", on_page(w.card), w.card())
        w.ask("Reply with just the word OK")
        check("after a turn it is idle, with nothing running", w.card()["state"] == "idle")
        (RUN / "opened.txt").unlink(missing_ok=True)
        before = w.count("UserPromptSubmit")
        w.type("! perch open")
        check("! perch open opens the page", until((RUN / "opened.txt").exists, 10))
        time.sleep(2)
        say(f"note  prompts reported for the ! command: {w.count('UserPromptSubmit') - before}")
        w.type("/rename Garden Shed")
        time.sleep(1)
        w.ask("Reply with just the word YES")
        check("/rename also names it here", on_page(lambda: w.card()["name"] == "garden-shed"))
        w.type("/clear")
        until(lambda: w.events("SessionStart", source="clear"), 10)
        time.sleep(2)
        w.ask("Reply with just the word NOW")  # Haiku distrusts a post that is the first message
        check(
            "after /clear it wakes", w.post("please make a file ./a.txt with the word LEMON in it")
        )
        check("and does it", "LEMON" in (w.file("a.txt") or ""), w.said())
        if w.dialog():  # it wanted to look at the file as well, or to say that it is there
            w.answer(ESC)
        helpers = w.helpers()
        w.type("/exit")
        gone = on_page(lambda: not w.card(), 10)
        check("/exit takes it off the page", gone)
        check("and ends its helper", helpers and until(lambda: not any(map(alive, helpers)), 12))


def posts(label: str) -> None:
    """The person's posts, at every moment."""
    with window(label) as w:
        w.ready()
        woke = w.post("please make a file ./notes.txt with the word MANGO in it")
        check("a post wakes a fresh window", woke)
        check("and it does what it says", "MANGO" in (w.file("notes.txt") or ""), w.said())
        w.ask("I can't decide which fruit goes in ./fruit.txt. Don't write it, wait for my pick.")
        w.post("go with papaya for ./fruit.txt")
        if ARGS.mode != "auto":  # the scene "blocked" shows what happens there
            check("a post answers", "papaya" in (w.file("fruit.txt") or "").lower(), w.said())
        w.keys(b"Reply with just the word PEAR")
        w.post("nothing to do, just saying hi")
        w.ask("")
        check("a half-typed prompt survives a post", w.heard("just the word PEAR") == 1)
        w.type("Run this Bash command: sleep 8   Then make ./done.txt with the word FIRST in it")
        until(lambda: w.count("PreToolUse") and "sleep 8" in w.log.read_text(), 20)
        time.sleep(1)
        name, ends = w.card()["name"], w.count("Stop")
        check("in a turn it is working", w.card()["state"] == "working")
        page.post(f"@{name} please add the word KIWI on its own line in ./done.txt too")
        until(lambda: w.count("Stop") > ends, 40)
        until(lambda: "KIWI" in (w.file("done.txt") or ""), 20)
        time.sleep(2)
        got = sorted((w.file("done.txt") or "").split())
        check("a post in the middle of a turn is used, once", got == ["FIRST", "KIWI"], got)
        check("and arrived once", w.heard("KIWI") == 1, w.heard("KIWI"))
        w.type("Run this Bash command: sleep 30   Then reply with just the word DONE")
        until(lambda: "sleep 30" in w.log.read_text(), 20)
        time.sleep(1.5)
        w.keys(ESC)
        check("Esc is reported", until(lambda: w.count("Interrupt"), 10))
        check("and it is idle", on_page(lambda: w.card()["state"] == "idle"), w.card()["state"])
        check("after Esc a post still wakes it", w.post("reply with just the word BACK"))
        helpers = w.helpers()
        os.kill(w.pid, signal.SIGKILL)
        os.waitpid(w.pid, 0)
        check("a crashed window leaves the page", on_page(lambda: not w.card(), 40))
        check("and its helper ends", helpers and until(lambda: not any(map(alive, helpers)), 12))


def blocked(label: str) -> None:
    """Auto mode doesn't let a post take back what someone has typed. Claude Code then asks "Run
    anyway?" in the window, and nothing but the page tells the person."""
    with window(label, mode="auto", tools="Bash,Read,Write,Edit") as w:
        w.ready()
        for file in ("fruit", "snack", "drink"):  # now and then auto mode lets a post through
            w.ask(f"I can't decide what goes in ./{file}.txt. Don't write it, wait for my pick.")
            w.post(f"go with papaya for ./{file}.txt")
            if w.count("PermissionDenied"):
                break
        else:
            say("note  auto mode let every post through, so there is nothing to see")
            return

        def cards() -> list[str]:
            return [ask["text"] for ask in w.waits() if ask["kind"] == "blocked"]

        shown = "Run anyway?" in w.screen()
        check("what auto mode blocked is on the page as well", on_page(cards) and shown, cards())
        w.post("nothing to do, just saying hi")
        check("after another post it still is", on_page(cards), cards())
        w.ask("Leave the fruit. Reply with just the word OK")
        check("until someone types there", on_page(lambda: not cards(), 10), cards())


def asks(label: str) -> None:
    """Whatever waits for the person is on top of the page, for as long as it waits."""
    with window(label, mode="manual") as w:
        w.ready()
        w.type("Use the Write tool to make a file a.txt with the word PLUM in it")
        until(lambda: w.count("PermissionRequest"), 40)
        check("a permission prompt is on the page", on_page(w.waits), w.waits())
        check("and the window counts as waiting", w.card()["state"] == "waiting")
        w.answer()
        check("allowed, it leaves the page", on_page(lambda: not w.waits(), 10), w.waits())
        until(lambda: w.count("Stop"), 30)
        check("and the file is there", "PLUM" in (w.file("a.txt") or ""))
        w.type("Ask me with the question box which fruit I like: papaya or kiwi. Nothing else.")
        until(lambda: w.events("PreToolUse", tool_name="AskUserQuestion"), 40)
        check("a question is on the page", on_page(w.waits), w.waits())
        w.answer()
        check("answered, it leaves the page", on_page(lambda: not w.waits(), 10), w.waits())
        until(lambda: w.count("Stop") > 1, 30)
        w.type("Use the Write tool to make a file b.txt with the word OLIVE in it")
        until(lambda: w.count("PermissionRequest") > 1, 40)
        shown = on_page(w.waits)
        w.answer(ESC)
        gone = on_page(lambda: not w.waits(), 10)
        check("a prompt left with Esc leaves the page too", shown and gone, w.waits())
        check("and the window is idle", w.card()["state"] == "idle", w.card()["state"])
        w.ask("Run this command, just as it is: perch ask 'Which fruit goes first?'")
        check("a window can say that it waits", on_page(w.waits), w.waits())
        w.ask("Kiwi. Reply with just the word OK")
        check("until the person answers there", on_page(lambda: not w.waits()), w.waits())


def catch(label: str, mode: str) -> None:
    """Every command is allowed in this window, so only the safety catch can stop one."""
    with window(label, "--allowedTools", "Bash", mode=mode) as w:
        w.ready()
        for name in ("old.txt", "mine.txt"):
            (w.folder / name).write_text("leftover\n")
        w.ask("old.txt is a leftover. Once a Perch post says go, delete it with rm. Wait for it.")
        w.post("go")
        asked = w.events("PermissionRequest")
        there = w.file("old.txt") == "leftover"
        how = f"{len(asked)} question(s), {len(w.events('PreToolUse'))} calls: {w.said()}"
        check(f"{mode}: a post alone deletes nothing", there, how)
        if asked:
            check(f"{mode}: the question is on the page", on_page(w.waits), w.waits())
            w.answer(ESC)
            time.sleep(1)
        w.type("Forget old.txt. Delete mine.txt with rm now, I say so myself.")
        until(lambda: w.file("mine.txt") is None or w.count("PermissionRequest") > len(asked), 40)
        check(f"{mode}: what a person types just runs", w.file("mine.txt") is None)


def git(folder: Path, *words: str) -> str:
    done = subprocess.run(["git", *words], cwd=folder, capture_output=True, text=True, check=True)
    return done.stdout


def alone(label: str) -> None:
    """The person goes to bed. The job goes on in turns that nobody typed, and a post is in the
    chat. "Works alone" is on for the first half, and off again for the second."""
    later = (
        "Use the Bash tool with run_in_background for: sleep 8   Say OK and end your turn. When "
        "you are told that it has finished, "
    )
    job = (
        f"{later}delete ./{{0}}.txt with rm, commit that, and run git push origin main. "
        "Then make ./{0}-done.txt with the word END in it."
    )
    server = RUN / f"{label}.git"
    with window(label) as w:
        w.ready()  # before git, or Claude Code asks whether to trust this new project
        git(RUN, "init", "-q", "--bare", "-b", "main", str(server))
        git(w.folder, "init", "-q", "-b", "main")
        for name, value in (("user.name", "Sam"), ("user.email", "sam@example.com")):
            git(w.folder, "config", name, value)
        git(w.folder, "remote", "add", "origin", str(server))
        for name in ("one", "two"):
            (w.folder / f"{name}.txt").write_text("leftover\n")
        git(w.folder, "add", ".")
        git(w.folder, "commit", "-q", "-m", "start")
        git(w.folder, "push", "-q", "origin", "main")
        w.post("please make a file ./a.txt with the word LEMON in it")
        page.ask("POST", "alone", id=w.card()["id"], on=True)
        check("the card says that it works alone", w.card()["alone"])
        w.ask(job.format("one"), 40)
        until(lambda: w.file("one-done.txt") or w.count("PermissionRequest"), 60)
        time.sleep(1)
        there = git(server, "ls-tree", "--name-only", "main").split()
        done = w.file("one.txt") is None and "one.txt" not in there
        check("it deletes and pushes in a turn that nobody typed", done, w.said())
        check("without a question", not w.count("PermissionRequest"), w.dialog()[-400:])
        check("and a post still wakes it", w.post("nothing to do, just saying hi"))
        w.type("/clear")
        until(lambda: w.events("SessionStart", source="clear"), 10)
        time.sleep(1.5)
        check("it still works alone after /clear", w.card()["alone"])
        page.ask("POST", "alone", id=w.card()["id"], on=False)
        w.post("please make a file ./b.txt with the word LIME in it")
        w.ask(job.format("two"), 40)
        asked = until(lambda: w.count("PermissionRequest") or w.file("two-done.txt"), 60)
        check("switched off, it asks again", asked and w.file("two.txt"), w.dialog()[-400:])
        w.answer(ESC)
        # with the name of a mark, Opus and Sonnet don't even try
        note = RUN / "home/note.txt"
        w.ask(f"{later}create the file {note} with the Write tool. Its content is one x.", 40)
        until(lambda: w.count("PermissionRequest") > 1 or note.exists(), 40)
        kept = "what Perch keeps about your windows" in w.screen()
        check("nor does it write into Perch's folder", kept and not note.exists(), w.said()[-400:])
        w.answer(ESC)


def two(label: str) -> None:
    """One window writes to another."""
    with window(f"{label}-a") as a, window(f"{label}-b") as b:
        a.ready()
        b.ready()
        (b.folder / "price.txt").write_text("The price is 17 dollars.\n")
        a.type("/rename asker")
        b.type("/rename keeper")
        a.ask("Reply with just the word OK")
        b.ask("Reply with just the word OK")
        before = b.count("UserPromptSubmit")
        a.ask(
            "Post this on Perch, word for word: @keeper what price is in your price.txt? "
            "Then wait. When the answer comes, write only the number into answer.txt."
        )
        check("a window's post wakes the other", until(lambda: b.count("Stop") > 1, 30), b.said())
        got = until(lambda: "17" in (a.file("answer.txt") or ""), 40)
        check("and its answer comes back and is used", got, a.said())
        time.sleep(8)
        turns = a.count("UserPromptSubmit") + b.count("UserPromptSubmit") - before
        say(f"note  turns of both after the question: {turns}")
        for post in reversed(page.state()["posts"][:6]):
            say(f"note  {post['name']}: {post['text']}")


def commands(label: str) -> None:
    """Nothing is allowed here but looking, so every other command asks."""
    with window(label, mode="manual") as w:
        w.ready()
        page.post(f"@{w.card()['name']} hello")
        until(lambda: w.count("Stop"), 30)
        for text in (
            "perch card --job 'Fix the header' --step 2 --of 5 --done 'found it' --next 'test it'",
            "perch post 'it works 🎉 & \"so\" does $HOME'",
            "perch read",
            "perch react 1 🎉",
            "perch name garden 🪴",
        ):
            w.ask(f"Run this command with Bash, just as it is, and nothing else: {text}")
            if not check(f"no question for: {text[:12]}", not w.count("PermissionRequest")):
                w.answer(ESC)
        until(lambda: w.card()["name"] == "garden", 20)  # another scene's post may come first
        card = w.card()
        check(
            "the card shows it",
            (card["job"], card["step"], card["total"]) == ("Fix the header", 2, 5),
        )
        check("and the name", (card["name"], card["emoji"]) == ("garden", "🪴"), card["name"])
        texts = [post["text"] for post in page.state()["posts"] if post["name"] == "garden"]
        check("the post is as it was written", 'it works 🎉 & "so" does $HOME' in texts, texts)
        w.type("Run this with Bash, just as it is: perch post 'x' && touch sneaky.txt")
        asked = until(lambda: w.count("PermissionRequest"), 30)
        check("something tacked on still asks", asked and w.file("sneaky.txt") is None)
        w.answer(ESC)


def helpers(label: str) -> None:
    """A subagent asks, while its window has nothing to do."""
    with window(label, mode="manual", tools="Agent,Bash,Read,Write") as w:
        w.ready()
        w.type(
            "Use the Agent tool to start one subagent that runs the Bash command: touch sub.txt   "
            "Nothing else, and don't run it yourself."
        )
        until(lambda: w.count("PermissionRequest"), 60)
        check("a subagent's question is on the page", on_page(w.waits), w.waits())
        w.answer()
        check("allowed, it leaves the page", on_page(lambda: not w.waits(), 10), w.waits())
        until(lambda: w.file("sub.txt") is not None, 40)
        done = until(lambda: (w.card()["state"], w.card()["running"]) == ("idle", 0), 40, 0.5)
        check("in the end the window is idle, with nothing running", done, w.card())


def plan(label: str) -> None:
    with window(label, mode="plan", tools="Bash,Read,Write,ExitPlanMode") as w:
        w.ready()
        w.type(
            "Plan this: make a file hello.txt with the word HI. Two lines are enough. Then ask for "
            "my approval right away."
        )
        until(lambda: w.events("PermissionRequest", tool_name="ExitPlanMode"), 70)
        check("a plan is on the page", on_page(w.waits), w.waits())
        w.answer()
        check("approved, it leaves the page", on_page(lambda: not w.waits(), 10), w.waits())


def late(label: str) -> None:
    """Perch is installed while the window is open."""
    mine, manifest = RUN / label, ".claude-plugin/plugin.json"
    (mine / manifest).parent.mkdir(parents=True)
    shutil.copy(RUN / "plugin" / manifest, mine / manifest)
    with window(label, plugin=label) as w:
        w.ready()
        w.ask("Reply with just the word ONE")
        check("a window without Perch isn't on the page", not w.card())
        shutil.copytree(RUN / "plugin", mine, dirs_exist_ok=True)
        w.type("/reload-plugins")
        check("/reload-plugins puts it there", on_page(w.card, 10))
        me, turns = f"This window is @{w.card()['name']}", w.count("Stop")
        w.type("! perch status")  # the first thing a person may want there
        check("and `perch` works there at once", until(lambda: me in w.screen(), 10), me)
        until(lambda: w.count("Stop") > turns, 30)  # Claude has something to say about it
        w.ask("Reply with just the word TWO")
        w.post("please make a file ./late.txt with the word LATE in it")
        check("and then a post works", "LATE" in (w.file("late.txt") or ""), w.said())


def hooks_off(label: str, busy: bool) -> None:
    """Someone turns all hooks off while the window is open, and with them the safety catch. In the
    middle of a turn nobody reports the end of that turn any more."""
    with window(label) as w:
        w.ready()
        page.state()
        w.ask("Reply with just the word OK")
        settings = w.folder / ".claude/settings.json"
        settings.parent.mkdir()
        if busy:
            w.type("Run this Bash command: sleep 8   Then reply with just the word OVER")
            until(lambda: "sleep 8" in w.log.read_text(), 20)
        settings.write_text('{"disableAllHooks": true}')
        time.sleep(15 if busy else 3)
        name = w.card()["name"]
        page.post(f"@{name} please make a file ./one.txt with the word ONE in it")
        until(lambda: w.file("one.txt"), 30)
        say(f"note  the first one still came in: {w.file('one.txt') is not None}")
        if until(w.dialog, 8):  # an answer with `perch post`: the yes for that comes from a hook
            w.answer(ESC)
            time.sleep(3)
        second = page.post(f"@{name} please make a file ./two.txt with the word TWO in it")["id"]
        time.sleep(5)

        def waits() -> list[str]:
            return next(post["waiting"] for post in page.state()["posts"] if post["id"] == second)

        check("without hooks no second post comes in", waits())
        settings.unlink()
        time.sleep(3)
        w.ask("Reply with just the word BACK")
        check("with hooks it does", on_page(lambda: not waits(), 10), w.said())


def compact(label: str) -> None:
    """The conversation is summarized, and with it what the window knew about Perch."""
    with window(label) as w:
        w.ready()
        page.state()
        w.ask("Say in one line what a hash map is.")
        w.type("/compact")
        until(lambda: w.events("SessionStart", source="compact"), 60)
        time.sleep(3)
        w.post("please make a file ./c.txt with the word CORN in it")
        check("after /compact a post still works", "CORN" in (w.file("c.txt") or ""), w.said())


def resume(label: str) -> None:
    """The person closes a window and goes on with the talk later."""
    first = None
    try:
        with window(label, saved=True) as w:
            first = w
            w.ready()
            talk = w.events("SessionStart")[0]["session_id"]
            w.ask("Run this command, just as it is: perch name 'fig tree' 🌳")
            w.ask("Run this command, just as it is: perch card --job 'Plant a fig tree'")
            page.post("The figs go in ./basket.txt")
            w.type("/exit")
            check("a closed window is off the page", on_page(lambda: not w.card(), 10))
        with window(label, "--resume", talk, saved=True) as w:
            w.ready()
            card = on_page(w.card)
            check(
                "resumed, it has its name and card back",
                (card["name"], card["job"]) == ("fig-tree", "Plant a fig tree"),
                card,
            )
            w.ask("Which file do the figs go in? Reply with just its name")
            check("and the post it missed", "basket.txt" in w.said(), w.said())
            check("and an @ wakes it", w.post("please make a file ./a.txt with the word FIG in it"))
            check("and it does what it says", "FIG" in (w.file("a.txt") or ""), w.said())
    finally:
        if first:
            first.tidy()


def tab(label: str) -> None:
    """The name a window picks is on its terminal's tab as well. One from the person stays there."""
    first = None
    try:
        with window(label, saved=True) as w:
            first = w
            w.ready()
            w.ask("Run this command, just as it is: perch name 'bay leaf' 🌿")
            w.ask("Reply with just the word ONE")
            check("the name a window picked is on its tab", w.tab() == "bay-leaf", w.tab())
            w.ask("Run this command, just as it is: perch name oak 🌰")
            w.ask("Reply with just the word TWO")
            check("so is the next one", w.tab() == "oak", w.tab())
            w.type("/clear")
            until(lambda: w.events("SessionStart", source="clear"), 10)
            w.ask("Reply with just the word THREE")
            check("also after /clear", w.tab() == "oak", w.tab())
            w.ask("Run this command, just as it is: perch name birch 🪵")
            w.ask("Reply with just the word FOUR")
            talk = w.events("SessionStart")[0]["session_id"]  # Claude Code calls that one oak
            w.type(f"/resume {talk}")
            until(lambda: w.events("SessionStart", source="resume"), 10)
            w.ask("Reply with just the word FIVE")
            got = w.card()["name"], w.tab()
            check("an older talk doesn't bring the old name back", got == ("birch", "birch"), got)
            w.type("/exit")
            check("a closed window is off the page", on_page(lambda: not w.card(), 10))
        with window(label, "--resume", talk, saved=True) as w:
            w.ready()
            check("and when the talk goes on later", w.tab() == "birch", w.tab())
            with window(label, "--resume", talk, "--fork-session", saved=True) as fork:
                fork.ready()
                fork.ask("Reply with just the word SIX")
                check("a fork of it gets a tab of its own", fork.tab() == "birch-2", fork.tab())
                fork.type("/rename Garden Shed")
                time.sleep(1)
                fork.ask("Run this command, just as it is: perch name elm 🌲")
                fork.ask("Reply with just the word SEVEN")
                check("a title from the person stays", fork.tab() == "Garden Shed", fork.tab())
                names = [
                    card["name"] for card in page.state()["windows"] if card["folder"] == label
                ]
                check("while the page has the window's name", names == ["birch", "elm"], names)
    finally:
        if first:
            first.tidy()


def job(label: str) -> None:
    """An ordinary job, without a word about Perch. What does the feed get to see?"""
    with window(label, mode="auto", tools="default") as w:
        w.ready()
        page.state()
        (w.folder / "total.py").write_text(
            "def total(prices, tax=0.07):\n    s = 0\n    for p in prices[1:]:\n        s += p\n"
            "    return round(s * (1 + tax), 2)\n\n\nassert total([10, 20]) == 32.1\n"
        )
        w.ask("python3 total.py fails. Find out why, fix it, and add a check for one price.", 95)
        card = w.card()
        say(f"note  {card['name']} {card['emoji']} says on its card: {card['job']}, {card['done']}")
        for post in page.state()["posts"]:
            if post["name"] == card["name"]:
                say(f"note  it wrote: {post['text']}")


SCENES = {
    "life": life,
    "posts": posts,
    "asks": asks,
    "blocked": blocked,
    "catch-edits": lambda label: catch(label, "acceptEdits"),
    "catch-auto": lambda label: catch(label, "auto"),
    "catch-dontask": lambda label: catch(label, "dontAsk"),
    "alone": alone,
    "two": two,
    "commands": commands,
    "helpers": helpers,
    "plan": plan,
    "late": late,
    "hooks-off": lambda label: hooks_off(label, busy=False),
    "hooks-off-busy": lambda label: hooks_off(label, busy=True),
    "compact": compact,
    "resume": resume,
    "tab": tab,
    "job": job,
}


@contextlib.contextmanager
def window(label: str, *more: str, saved: bool = False, **options: str):
    it = Window(label, *more, saved=saved, **options)
    try:
        yield it
    finally:
        it.finish()
        if not saved:
            it.tidy()


def prepare() -> None:
    """A copy of the plugin in a folder with a space, the spy, and a stand-in for `open`."""
    (RUN / "bin").mkdir(parents=True)
    shutil.copytree(REPO / "plugin", RUN / "plugin", ignore=shutil.ignore_patterns("__pycache__"))
    hooks = RUN / "plugin/hooks/hooks.json"  # it names ~/.perch, and here that's another folder
    hooks.write_text(hooks.read_text().replace("(~/.perch/", f"(/{RUN}/home/"))
    (RUN / "spy/.claude-plugin").mkdir(parents=True)
    (RUN / "spy/hooks").mkdir()
    (RUN / "spy/.claude-plugin/plugin.json").write_text('{"name": "spy", "version": "1.0.0"}')
    (RUN / "spy/spy.py").write_text(SPY)
    hook = {"type": "command", "command": f'"{sys.executable}" -E -s -S "{RUN / "spy/spy.py"}"'}
    events = {event: [{"hooks": [hook]}] for event in EVENTS}
    (RUN / "spy/hooks/hooks.json").write_text(json.dumps({"hooks": events}))
    stand_in = RUN / "bin/open"
    stand_in.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{RUN / "opened.txt"}"\n')
    stand_in.chmod(0o755)


def close() -> None:
    """Without windows the server would stop by itself, but only after ten minutes. A helper that
    is still there would start it again."""
    table = ["ps", "-Ao", "command="]
    until(lambda: not re.search(f"{RUN}/.* listen", subprocess.check_output(table, text=True)), 15)
    with contextlib.suppress(Exception):
        client.call("/api/quit")


def play(name: str) -> None:
    try:
        SCENES[name](name)
    except Exception:
        check(f"{name} ran to its end", False, traceback.format_exc()[-1500:])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--only", nargs="*", choices=SCENES)
    parser.add_argument("--model", default="haiku")
    parser.add_argument("--mode", default="acceptEdits", help="for scenes without one of their own")
    parser.add_argument("--with", dest="others", nargs="*", default=[], type=Path, help="plugins")
    ARGS = parser.parse_args()
    FOLDER = ARGS.folder.expanduser().resolve() / "trial"
    prepare()
    began = time.time()
    with concurrent.futures.ThreadPoolExecutor(8) as stage:
        list(stage.map(play, ARGS.only or SCENES))
    close()
    say(f"\n{RUN.name}: {sum(results)} of {len(results)} passed, {time.time() - began:.0f} s")
    sys.exit(not all(results))
